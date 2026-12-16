"""LICM (loop-invariant code motion): sacar de un bucle lo que no cambia en el

lcc no hace nada entre bloques: la constante de una comparacion, el `MOVI` previo a cada
desplazamiento (los kernels no usan SHLI, ver `kernels.py`) o una cuenta con valores fijos se repiten en cada
vuelta. Para cada bucle sin bucles dentro y sin llamadas, una instruccion pura cuyos operandos
no se escriben en el bucle (una constante, `SHL t, a, c` con `a` y `c` fijos...) se calcula
una vez en el preheader, en un registro que el bucle no usa, y se borra de dentro. Cada uso
tiene que venir solo de esa definicion (definiciones que alcanzan), y el registro no puede
estar vivo al salir del bucle por otra via. No toca cargas (haria falta saber que nada las
modifica) ni lo que puede dar un fallo (DIV, REM). Un cero se sustituye por R0 sin gastar
registro.

Los registros libres son R5..R15, R1..R4 y R31 (si la vida de registros dice que lo estan); en
un kernel, tambien los R16..R29 que nadie usa."""
from __future__ import annotations

from dataclasses import dataclass

from ..flow import (
    Block,
    build_cfg,
    dominators,
    live_in_blocks,
    liveness,
    natural_loops,
    predecessors,
)
from ..isa import (
    PURE_OPS,
    REGISTER_RE,
    defs_uses,
    instr,
    number,
    reg,
    reg_of,
    use_slots,
)
from ..isa import BRANCHES, LOADS, STORES
from ..model import SYMBOL_RE, Line, Unit
from ..registry import register_pass
from .kernels import KERNEL_PREFIX
from .noalias import Tags, access_tags, loop_stores_apart
from .sharebase import split_address

ENTRY = frozenset({0})                      # "la definicion de fuera del bucle"
COLD_WEIGHT = 0.01          # de cada salto, lo que se supone que va hacia un bloque marcado

# `--assume-noalias`: en un kernel, lo que se escribe por un puntero que llega por los argumentos no pisa lo que el
# propio kernel lee por el nombre de una variable global. No se puede demostrar desde el ensamblador, asi que no
# es el comportamiento por defecto (ver `readonly_symbols`).
NOALIAS = False

# Nombres que mencionan ficheros ajenos a la unidad (el arranque, el runtime de ensamblador, el anfitrion a mano): sus
# accesos no se ven, asi que un simbolo que nombran no se puede dar por privado de la unidad.
EXTERNAL: frozenset[str] = frozenset()

Key = tuple[str, tuple[str, ...]]           # (mnemonico, operandos tras el destino): lo que se calcula
Candidate = tuple[Block, Line]


@dataclass
class Reaching:
    """Definiciones que alcanzan cada uso dentro de un bucle."""
    uses_of: dict[int, list[tuple[Line, int]]]      # id(def) -> (linea, registro) que esa def alcanza
    reach: dict[tuple[int, int], frozenset]         # (id(linea), registro) -> defs que llegan a ese uso
    out: dict[int, dict[int, frozenset]]            # bloque -> estado al salir


def reaching_in_loop(blocks: list[Block], body: set[int]) -> Reaching:
    """Definiciones que alcanzan cada uso dentro del bucle (ENTRY = la de antes del bucle)."""
    preds = predecessors(blocks)
    # None = aun sin calcular: no aporta nada. Empezar con {} (todo ENTRY) dejaria una ENTRY falsa atrapada en
    # cada ciclo cuando la definicion esta dentro del bucle (un bucle interior dentro del exterior).
    out: dict[int, dict[int, frozenset] | None] = {b: None for b in body}

    def entering(b: int) -> dict[int, frozenset]:
        states = [out[p] for p in preds[b] if p in body and out[p] is not None]
        states += [{} for p in preds[b] if p not in body]       # desde fuera: todo viene de ENTRY
        keys = set().union(*(s.keys() for s in states)) if states else set()
        return {k: frozenset().union(*(s.get(k, ENTRY) for s in states)) for k in keys}

    def run(state: dict[int, frozenset], block: Block) -> dict[int, frozenset]:
        for line in block.lines:
            if line.kind == "instr":
                for written in defs_uses(line)[0]:
                    state[written] = frozenset({id(line)})
        return state

    def ready(b: int) -> bool:
        return any(p not in body or out[p] is not None for p in preds[b])

    changed = True
    while changed:
        changed = False
        for b in sorted(body):
            if not ready(b):
                continue
            new = run(dict(entering(b)), blocks[b])
            if new != out[b]:
                out[b], changed = new, True
    for b in body:
        if out[b] is None:
            out[b] = {}                     # no lo alcanza ningun camino desde fuera del bucle
    uses_of: dict[int, list[tuple[Line, int]]] = {}
    reach: dict[tuple[int, int], frozenset] = {}
    for b in sorted(body):
        state = dict(entering(b))
        for line in blocks[b].lines:
            if line.kind != "instr":
                continue
            defs, uses = defs_uses(line)
            for used in uses:
                found = state.get(used, ENTRY)
                reach[(id(line), used)] = found
                for definition in found:
                    if definition:
                        uses_of.setdefault(definition, []).append((line, used))
            for written in defs:
                state[written] = frozenset({id(line)})
    return Reaching(uses_of, reach, out)


def can_move(line: Line, t: int, facts: Reaching, body: set[int], blocks: list[Block],
             live_in: list[set[int]]) -> bool:
    """Todo uso que alcanza `line` viene solo de ella, se sabe reescribir, y `t` no sale vivo del bucle
    con esta definicion."""
    reached = facts.uses_of.get(id(line), [])
    if not reached:
        return False
    for use, used in reached:
        slots = use_slots(use)
        if (facts.reach[(id(use), used)] != frozenset({id(line)}) or slots is None
                or not any(reg_of(use.args[i]) == t for i in slots)):
            return False
    for x in body:
        for s in blocks[x].succ:
            if s not in body and t in live_in[s] and id(line) in facts.out[x].get(t, ()):
                return False
    return True


def uses_of_definition(blocks: list[Block], block: int, start: int, register: int) -> list[Line]:
    """Las instrucciones que leen `register` tal como lo deja la que esta en `blocks[block].lines[start - 1]`,
    por cualquier camino y hasta que se reescriba."""
    found: list[Line] = []
    seen: set[int] = set()
    stack = [(block, start)]
    while stack:
        index, position = stack.pop()
        killed = False
        for line in blocks[index].lines[position:]:
            if line.kind != "instr":
                continue
            defs, uses = defs_uses(line)
            if register in uses:
                found.append(line)
            if register in defs:
                killed = True
                break
        if not killed:
            for s in blocks[index].succ:
                if s not in seen:
                    seen.add(s)
                    stack.append((s, 0))
    return found


def readonly_symbols(blocks: list[Block]) -> set[str]:
    """Simbolos que esta funcion solo lee: cada `LI Rx, simbolo+K` tiene como unicos usos `LOAD d, Rx, k`
    (ni una suma, ni un `STORE`, ni pasarlo a una llamada), por cualquier camino. No dice nada de lo que
    escribe otro codigo: la CPU puede escribir en el mientras el kernel no corre."""
    seen: set[str] = set()
    bad: set[str] = set()
    for b, block in enumerate(blocks):
        for position, line in enumerate(block.lines):
            if line.kind != "instr" or line.op != "LI" or len(line.args) != 2:
                continue
            address, register = split_address(line.args[1]), reg_of(line.args[0])
            if address is None or not register:
                continue
            seen.add(address[0])
            for use in uses_of_definition(blocks, b, position + 1, register):
                if not (use.op in LOADS and len(use.args) == 3 and reg_of(use.args[1]) == register):
                    bad.add(address[0])
    return seen - bad


DATA_WORDS = (".word", ".long", ".half", ".short", ".dword")


def escaped_symbols(unit: Unit) -> set[str]:
    """Simbolos cuya direccion puede acabar en un puntero, en cualquier funcion de la unidad: la direccion (`LI r,
    simbolo+K`) se usa para algo que no es la base de un `LOAD`/`STORE` (sumarla, copiarla, pasarla, devolverla), el
    nombre aparece en otra instruccion, o esta en una tabla de datos (`.word simbolo`). Sin eso, ningun puntero
    derivado puede apuntarle; solo uno fabricado a partir de un entero, que C no garantiza."""
    escaped: set[str] = set()
    for line in unit.lines():
        if line.kind == "directive" and line.text.split(None, 1)[0].lower() in DATA_WORDS:
            escaped.update(SYMBOL_RE.findall(line.text.split(None, 1)[1] if " " in line.text else ""))
    for function in unit.functions():
        blocks = build_cfg(function)
        where = {id(line): (b, position) for b, block in enumerate(blocks) for position, line in enumerate(block.lines)}
        for b, block in enumerate(blocks):
            for position, line in enumerate(block.lines):
                if line.kind != "instr":
                    continue
                if line.op != "LI" or len(line.args) != 2:
                    for arg in line.args:
                        escaped.update(SYMBOL_RE.findall(arg))     # un nombre fuera de un `LI`: etiquetas y registros tambien
                    continue
                address, register = split_address(line.args[1]), reg_of(line.args[0])
                if address is None or not register:
                    continue
                if not stays_local(blocks, where, b, position, register, set()):
                    escaped.add(address[0])
    return escaped


def derived_register(use: Line, register: int) -> int | None:
    """El registro que recibe `register` mas o menos algo (`ADD d, r, x`, `ADDI d, r, k`, `SUB d, r, x`, una copia):
    un puntero calculado a partir de otro, que sigue apuntando al mismo objeto."""
    if len(use.args) != 3:
        return None
    sources = [reg_of(a) for a in use.args[1:]]
    if use.op in ("ADD", "ADDI") and register in sources or use.op == "SUB" and sources[0] == register:
        return reg_of(use.args[0])
    return None


def stays_local(blocks: list[Block], where: dict[int, tuple[int, int]], b: int, position: int, register: int,
                seen: set[int]) -> bool:
    """La direccion que deja `blocks[b].lines[position]` en `register`, y las que se calculan a partir de ella, solo
    se usan como base de un `LOAD`/`STORE` o se comparan: no se guardan, ni se pasan, ni se devuelven. Un
    `LOAD r, r, k` sobre su propia base es el patron normal de lcc; `STORE r, ...` con la direccion como valor la
    guarda en memoria."""
    for use in uses_of_definition(blocks, b, position + 1, register):
        if (use.op in LOADS | STORES and len(use.args) == 3 and reg_of(use.args[1]) == register
                and (use.op in LOADS or reg_of(use.args[0]) != register)):
            continue
        if use.op in BRANCHES:
            continue
        derived = derived_register(use, register)
        if derived is None:
            return False
        if id(use) in seen:
            continue
        seen.add(id(use))
        if not stays_local(blocks, where, *where[id(use)], derived, seen):
            return False
    return True


def defined_symbols(unit: Unit) -> set[str]:
    """Los simbolos que esta unidad define: etiquetas de datos y `.comm`."""
    names: set[str] = set()
    for line in unit.lines():
        if line.kind == "label":
            names.add(line.name)
        elif line.kind == "directive" and line.text.split(None, 1)[0].lower() == ".comm":
            names.update(SYMBOL_RE.findall(line.text.split(None, 1)[1].split(",")[0]))
    return names


def provable_symbols(unit: Unit) -> set[str]:
    """Simbolos que ningun puntero puede alcanzar: los define la unidad, su direccion no escapa de ella, no son
    `volatile` (lcc lo dice con `; @miniopt volatile`) y ningun codigo ajeno a la unidad los nombra (`EXTERNAL`)."""
    return defined_symbols(unit) - escaped_symbols(unit) - unit.volatile - EXTERNAL


def invariant_load_ok(line: Line, pre: Block, readonly: set[str], arg_block: bool = False) -> bool:
    """Una carga cuya base es la direccion de un simbolo que el kernel solo lee (la ultima definicion de la base en
    el preheader es `LI base, simbolo+K`) es invariante mientras la base no cambie en el bucle. Con `arg_block`
    (los kernels), tambien la que lee el bloque de argumentos (`GETARG base`): por contrato, el bloque no se
    escribe mientras el kernel corre, como la memoria constante de CUDA."""
    if line.op not in LOADS or len(line.args) != 3:
        return False
    base = reg_of(line.args[1])
    for previous in reversed(pre.lines):
        if previous.kind == "instr" and base in defs_uses(previous)[0]:
            if previous.op == "GETARG":
                return arg_block
            address = split_address(previous.args[1]) if previous.op == "LI" and len(previous.args) == 2 else None
            return address is not None and address[0] in readonly
    return False


def invariant_groups(blocks: list[Block], body: set[int], facts: Reaching,
                     live_in: list[set[int]], loads_ok=None) -> dict[Key, list[Candidate]]:
    """Las instrucciones que se pueden sacar, agrupadas por lo que calculan (una por grupo en el preheader)."""
    written: set[int] = set()
    for b in body:
        for line in blocks[b].lines:
            if line.kind == "instr":
                written |= defs_uses(line)[0]
    groups: dict[Key, list[Candidate]] = {}
    for b in sorted(body):
        for line in blocks[b].lines:
            if line.kind != "instr" or (line.op not in PURE_OPS and line.op != "GETARG"
                                        and not (loads_ok and loads_ok(line))):
                continue                        # GETARG: la direccion del bloque de argumentos no cambia en el kernel
            defs, uses = defs_uses(line)
            if len(defs) != 1 or uses & written:
                continue
            if not can_move(line, next(iter(defs)), facts, body, blocks, live_in):
                continue
            operands = tuple(a.upper() if REGISTER_RE.match(a.strip()) else a for a in line.args[1:])
            groups.setdefault((line.op, operands), []).append((blocks[b], line))
    return groups


def free_registers(blocks: list[Block], body: set[int], header: int, allowed: list[int],
                   live_in: list[set[int]]) -> list[int]:
    """Registros de `allowed` que el bucle no toca y que no llegan vivos a el."""
    mentioned: set[int] = set()
    for b in body:
        for line in blocks[b].lines:
            if line.kind == "instr":
                mentioned |= set().union(*defs_uses(line))
    return [r for r in allowed if r not in mentioned and r not in live_in[header]]


def is_zero(key: Key) -> bool:
    return key[0] in ("MOVI", "LI") and number(key[1][0]) == 0


def choose_group(groups: dict[Key, list[Candidate]], free: list[int], weight: dict[int, float]) -> Key | None:
    """Los ceros no gastan registro; despues, lo que mas veces se ejecuta por vuelta (si queda registro).
    `weight`: id(bloque) -> veces por vuelta."""
    zeros = [k for k in groups if is_zero(k)]
    rest = sorted((k for k in groups if not is_zero(k)),
                  key=lambda k: -sum(weight[id(block)] for block, _ in groups[k]))
    return next(iter(zeros + (rest if free else [])), None)


def insert_in_preheader(pre: Block, line: Line) -> None:
    at = len(pre.lines)
    last = pre.last_instr()
    if last is not None and last.op == "BRA" and pre.lines[-1] is last:
        at -= 1                                   # antes del salto que entra al bucle
    pre.lines.insert(at, line)


def move_group(key: Key, members: list[Candidate], facts: Reaching, pre: Block, free: list[int],
               stats: dict, tags: Tags | None = None) -> None:
    """Calcula una vez en el preheader y hace que los usos lean el resultado; borra las originales. Una carga sacada
    lleva la procedencia de las que sustituye (`tags`), para poder salir tambien del bucle de fuera."""
    if is_zero(key):
        name = "R0"
        stats["licm.zeros"] = stats.get("licm.zeros", 0) + 1
    else:
        name = f"R{free[0]}"
        stats["licm.registers"] = stats.get("licm.registers", 0) + 1
        hoisted = instr(key[0], name, *members[0][1].args[1:])
        if tags is not None and all(id(line) in tags for _, line in members):
            tags[id(hoisted)] = frozenset().union(*(tags[id(line)] for _, line in members))
        insert_in_preheader(pre, hoisted)
    for block, line in members:
        t = reg(line.args[0])
        for use, _ in facts.uses_of[id(line)]:
            for slot in use_slots(use) or []:
                if reg_of(use.args[slot]) == t:
                    use.args[slot] = name
        block.lines = [l for l in block.lines if l is not line]
        stats["licm.removed"] = stats.get("licm.removed", 0) + 1


def marked_load_ok(line: Line, tags: Tags, blocks: list[Block], body: set[int], pre: Block,
                   volatile: frozenset[str]) -> bool:
    """Una carga que `__noalias_mark` deja fuera del alcance de los stores del bucle: va por un puntero marcado, o por
    la direccion de un simbolo que no es `volatile` (lo que se accede por un puntero marcado no se accede por nadie mas,
    tampoco por el nombre de una global), y ningun store del bucle puede tocar lo mismo. Sin marca ni simbolo no se
    sabria si lo que se lee es un registro de un dispositivo."""
    if line.op not in LOADS or len(line.args) != 3 or id(line) not in tags:
        return False
    if not tags[id(line)]:
        base = reg_of(line.args[1])
        for previous in reversed(pre.lines):
            if previous.kind == "instr" and base in defs_uses(previous)[0]:
                address = split_address(previous.args[1]) if previous.op == "LI" and len(previous.args) == 2 else None
                if address is None or address[0] in volatile:
                    return False
                break
        else:
            return False
    return loop_stores_apart(blocks, body, tags, line)


def marked_blocks(blocks: list[Block], body: set[int]) -> set[int]:
    """Los bloques del bucle con `__cold_mark`: lo que domina cada uno se ejecuta poco."""
    return {b for b in body if any(line.kind == "instr" and line.op == "COLD" for line in blocks[b].lines)}


def block_frequency(blocks: list[Block], body: set[int], header: int, dom: list[set[int]]) -> dict[int, float]:
    """Veces que se ejecuta cada bloque por vuelta del bucle, repartiendo a partes iguales en cada salto (menos a
    los bloques marcados como raros)."""
    marked = marked_blocks(blocks, body)
    weight = lambda b: COLD_WEIGHT if b in marked else 1.0
    preds = predecessors(blocks)
    forward = {b: [p for p in preds[b] if p in body and b not in dom[p]] for b in body}
    frequency = {header: 1.0}

    def visit(b: int, pending: set[int]) -> float:
        if b not in frequency:
            if b in pending:                        # un ciclo irreducible: da igual cuanto valga
                return 0.0
            pending.add(b)
            total = 0.0
            for p in forward[b]:
                ways = sum(weight(s) for s in blocks[p].succ if s in body) or 1.0
                total += visit(p, pending) * weight(b) / ways
            frequency[b] = total
        return frequency[b]

    for b in sorted(body):
        visit(b, set())
    return frequency


def licm_loop(blocks: list[Block], body: set[int], header: int, pre: Block, allowed: list[int],
              stats: dict, readonly: frozenset[str] = frozenset(), arg_block: bool = False,
              only_args: bool = False, volatile: frozenset[str] = frozenset(), tags: Tags | None = None,
              cold: frozenset[int] = frozenset(), frequency: dict[int, float] | None = None) -> None:
    """Saca lo invariante de un bucle hasta que no quede nada que sacar o registros. Con `only_args`, solo el
    bloque de argumentos: `GETARG` y las cargas que lo leen. `tags`: la procedencia de cada acceso (`access_tags`,
    una vez por funcion), o None si no hay `__noalias_mark`."""
    rare = {id(blocks[b]) for b in cold}
    weight = {id(blocks[b]): (frequency or {}).get(b, 1.0) for b in body}
    base_loads_ok = ((lambda line: invariant_load_ok(line, pre, readonly, arg_block))
                     if readonly or arg_block else None)
    while True:
        live_in = live_in_blocks(blocks, liveness(blocks))
        facts = reaching_in_loop(blocks, body)
        loads_ok = base_loads_ok
        if tags is not None and not only_args:
            loads_ok = (lambda line, tags=tags, first=base_loads_ok:
                        bool(first and first(line)) or marked_load_ok(line, tags, blocks, body, pre, volatile))
        groups = invariant_groups(blocks, body, facts, live_in, loads_ok)
        if only_args:
            groups = {k: v for k, v in groups.items() if k[0] == "GETARG" or k[0] in LOADS}
        # lo que solo esta en tramos raros no se saca: ahorraria poco y el registro hace falta (promote va detras)
        groups = {k: v for k, v in groups.items() if is_zero(k) or any(id(block) not in rare for block, _ in v)}
        free = free_registers(blocks, body, header, allowed, live_in)
        key = choose_group(groups, free, weight)
        if key is None:
            return
        move_group(key, groups[key], facts, pre, free, stats, tags)


def preheader(blocks: list[Block], header: int, body: set[int]) -> Block | None:
    """El unico bloque de fuera del bucle que entra en el, si solo va a el."""
    outside = [b for b in predecessors(blocks)[header] if b not in body]
    if len(outside) != 1 or blocks[outside[0]].succ != [header]:
        return None
    return blocks[outside[0]]


@register_pass("licm", "saca de los bucles lo que no cambia en ellos (constantes y cuentas con valores fijos)")
def pass_licm(unit: Unit, stats: dict) -> None:
    hoist(unit, stats, only_args=False)


@register_pass("argblock", "saca de los bucles de un kernel la lectura del bloque de argumentos (solo lectura por contrato)")
def pass_argblock(unit: Unit, stats: dict) -> None:
    """Va antes de `strength`: el paso de un bucle (`x += nlanes`) se relee del bloque en cada vuelta, y mientras no
    salga del bucle no es invariante. Como `licm` luego gastaria los registros libres, se hace aparte y primero."""
    hoist(unit, stats, only_args=True)


@register_pass("licmkept", "como `licm`, con los R16..R29 que hayan sobrado, tambien en bucles con llamadas")
def pass_licm_kept(unit: Unit, stats: dict) -> None:
    """Va detras de `promote`, que rinde mas por registro y elige primero. Las llamadas no pisan R16..R29, asi que
    aqui un bucle con `JAL` no estorba; de el no sale ninguna carga que no sea de un objeto `const`, porque lo
    llamado puede escribir en memoria. Los que la funcion no salva quedan fuera solos: el `JR` los da por vivos."""
    hoist(unit, stats, only_args=False, kept_only=True)


def hoist(unit: Unit, stats: dict, only_args: bool, kept_only: bool = False) -> None:
    provable = None
    for function in unit.functions():
        if (function.opaque or (only_args and not function.name.startswith(KERNEL_PREFIX))
                or (kept_only and function.name.startswith(KERNEL_PREFIX))):    # en un kernel ya los usa `licm`
            continue
        blocks = build_cfg(function)
        if len(blocks) < 2:
            continue
        dom = dominators(blocks)
        loops = natural_loops(blocks, dom)
        kernel = function.name.startswith(KERNEL_PREFIX)
        # los objetos `const` (lcc: `; @miniopt const`) no los escribe nadie, en cualquier funcion: escribirlos es
        # comportamiento indefinido. Un `volatile` nunca se saca.
        readonly = frozenset() if only_args else frozenset(unit.const - unit.volatile)
        if kernel and not only_args:
            # los que el propio kernel solo lee, y que ningun puntero puede alcanzar (o, con `--assume-noalias`, sin
            # demostrarlo: basta que el kernel no los escriba).
            if provable is None:
                provable = provable_symbols(unit)
            proved = frozenset(readonly_symbols(blocks)) - unit.volatile
            if not NOALIAS:
                proved &= provable
            readonly = readonly | proved
        # primero los temporales, luego los de argumentos y el enlace (la vida de registros dice cuando
        # estan libres: R1/R2 al retornar, R31 hasta su `JR`), y en un kernel los preservados sin uso
        allowed = list(range(5, 16)) + [1, 2, 3, 4, 31] + (list(range(16, 30)) if kernel else [])
        if kept_only:
            allowed = list(range(16, 30))
        tags = None if only_args else access_tags(blocks)
        # de dentro afuera: lo que el bucle interior deja en su preheader esta en el cuerpo del exterior, y si
        # tampoco cambia alli (las constantes, la base de una tabla, 4 * lane) sube otra vez
        for header, body in sorted(loops.items(), key=lambda item: (len(item[1]), item[0])):
            calls = any(l.kind == "instr" and l.op in ("JAL", "JALR") for b in body for l in blocks[b].lines)
            if calls and not kept_only:
                continue
            pre = preheader(blocks, header, body)
            if pre is None:
                continue
            marked = marked_blocks(blocks, body)
            cold = frozenset(b for b in body if dom[b] & marked) - {header}
            before = stats.get("licm.removed", 0)
            licm_loop(blocks, body, header, pre, allowed, stats, frozenset() if only_args else readonly,
                      arg_block=kernel, only_args=only_args, volatile=frozenset(unit.volatile), tags=None if calls else tags, cold=cold,
                      frequency=block_frequency(blocks, body, header, dom))
            if stats.get("licm.removed", 0) > before:
                stats["licm.loops"] = stats.get("licm.loops", 0) + 1
        function.body = [line for block in blocks for line in block.lines]
