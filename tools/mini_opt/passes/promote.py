"""Variables de pila de un bucle a registros, tambien con llamadas dentro

lcc solo reparte R16..R29 entre las variables; lo que no cabe se lee y se escribe en la pila en cada vuelta, aunque
haya temporales que el bucle no toca. `stackslots` los aprovecha en funciones sin llamadas y kernels; este pase lo
hace bucle a bucle en el resto:

    preheader:  LOAD Rp, R30, k          (si el valor se lee antes de escribirse)
    bucle:      LOAD Rd, R30, k    ->    ADD Rd, Rp, R0
                STORE Rs, R30, k   ->    ADD Rp, Rs, R0
                STORE Rp, R30, k ; JAL f ; LOAD Rp, R30, k       (Rp es un temporal: la llamada lo destruye)
    salidas:    STORE Rp, R30, k         (si se escribe en el bucle y se lee despues)

y deja que `copyprop` y `dce` (que van detras) quiten las copias. Guardar y recuperar en cada llamada solo compensa
si se ejecuta menos que los accesos que se ahorran: se estima cuantas veces por vuelta se ejecuta cada bloque (cada
salto condicional parte la frecuencia por la mitad, y casi nada va hacia un bloque marcado como raro) y se compara.

Lo que domina una marca `COLD` (`__cold_mark = 0`, MINI_COLD en C) es el camino raro. Ahi las variables siguen en
la pila y los registros que solo se nombran ahi tambien valen para promocionar: se guardan al entrar en el tramo
(`STORE Rp`) y se recuperan al salir (`LOAD Rp`), y el tramo los usa como temporales.

Un hueco (una palabra a un desplazamiento fijo de R30) se puede promocionar en un bucle si todos sus accesos en el
son `LOAD`/`STORE` de palabra marcados por lcc como un local no `volatile`, y esta por debajo de toda direccion de
pila que la funcion calcule: asi nadie llega a el por un puntero, ni siquiera lo llamado. Los registros son los de
R5..R15 (y R1..R4 si el bucle no llama) que el bucle no nombra y que no llegan vivos a el."""
from __future__ import annotations

from ..flow import Block, build_cfg, dominators, live_in_blocks, liveness, natural_loops, predecessors
from ..isa import LINK, LOADS, STACK, STORES, defs_uses, instr, number, reg_of, use_slots
from ..model import Function, Line, Unit
from ..registry import register_pass
from .deadstores import analyse, is_local
from .kernels import KERNEL_PREFIX
from .licm import insert_in_preheader, marked_blocks, preheader
from .tailcalls import frame_size

CALLS = ("JAL", "JALR")
COLD_WEIGHT = 0.01          # de cada salto, lo que se supone que va hacia un bloque marcado
UNCONDITIONAL = ("BRA", "JR", "EXIT", "HALT", "TRAP")


def slot_of(line: Line) -> int | None:
    """La palabra de la pila que toca un LOAD/STORE (desplazamiento alineado a 4), o None."""
    if line.kind != "instr" or line.op not in LOADS | STORES or len(line.args) != 3 or reg_of(line.args[1]) != STACK:
        return None
    offset = number(line.args[2])
    return None if offset is None else offset & ~3


def slot_live_in(blocks: list[Block]) -> list[set[int]]:
    """Huecos cuyo valor aun se va a leer, a la entrada de cada bloque."""
    live_in: list[set[int]] = [set() for _ in blocks]
    changed = True
    while changed:
        changed = False
        for block in reversed(blocks):
            live = set().union(*(live_in[s] for s in block.succ)) if block.succ else set()
            for line in reversed(block.lines):
                slot = slot_of(line)
                if slot is None:
                    continue
                if line.op in LOADS:
                    live.add(slot)
                elif line.op == "STORE":            # un STOREB/STOREH solo cambia parte: no mata
                    live.discard(slot)
            if live != live_in[block.index]:
                live_in[block.index], changed = live, True
    return live_in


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


def named_registers(blocks: list[Block], body: set[int]) -> set[int]:
    """Los registros que las instrucciones del bucle escriben como operando (lo que una llamada destruye sin
    nombrarlo no cuenta: para eso se guarda alrededor)."""
    named: set[int] = set()
    for b in body:
        for line in blocks[b].lines:
            if line.kind != "instr":
                continue
            named.update(r for r in map(reg_of, line.args) if r is not None)
            if line.op not in CALLS:
                named |= set().union(*defs_uses(line))
    return named


def is_move(line: Line) -> bool:
    return line.op == "ADD" and len(line.args) == 3 and reg_of(line.args[2]) == 0 and reg_of(line.args[1]) != 0


def transfer(same: set, line: Line) -> None:
    """`same`: parejas de sitios (registro `int` o hueco `("s", k)`) que seguro valen lo mismo, tras `line`."""
    if line.kind != "instr":
        return
    target = source = None
    slot = slot_of(line)
    if slot is not None and line.op == "LOAD":
        target, source = reg_of(line.args[0]), ("s", slot)
    elif slot is not None and line.op == "STORE":
        target, source = ("s", slot), reg_of(line.args[0])
    elif is_move(line):
        target, source = reg_of(line.args[0]), reg_of(line.args[1])
    killed = set(defs_uses(line)[0])
    if slot is not None and line.op in STORES:
        killed.add(("s", slot))
    if target is not None and target == source:
        return
    equal = {source} | {x for pair in same if source in pair for x in pair} if source is not None else set()
    for pair in [pair for pair in same if pair & killed]:
        same.discard(pair)
    if target is not None:
        same.update(frozenset((target, x)) for x in equal - killed - {target})


def mirrors(blocks: list[Block], body: set[int], header: int, cold: set[int], reg_live: list[set[int]],
            slots: list[int]) -> dict[int, int]:
    """Registros que en el bucle solo son una copia de uno de `slots` (p. ej. lo que deja `cse` para no releerlo):
    cada escritura lo deja igual que el hueco y cada lectura ocurre cuando siguen iguales. {registro: hueco}.
    Lo que el tramo raro haga con el registro por su cuenta no cuenta (es un temporal suyo), salvo que lea lo que le
    llega del camino normal."""
    preds = predecessors(blocks)
    out: dict[int, set | None] = {b: None for b in body}

    def entering(b: int) -> set:
        known = [out[p] for p in preds[b] if p in body and out[p] is not None]
        return set() if b == header or not known else set.intersection(*known)

    changed = True
    while changed:
        changed = False
        for b in sorted(body):
            same = entering(b)
            for line in blocks[b].lines:
                transfer(same, line)
            if same != out[b]:
                out[b], changed = same, True

    leaving = [s for b, s in exit_edges(blocks, body)] + [s for b in body - cold for s in blocks[b].succ if s in cold]
    candidates = {r: set(slots) for r in range(5, 16) if r not in reg_live[header]
                  and not any(r in reg_live[s] for s in leaving)}
    seen: set[int] = set()
    for b in sorted(body):
        same = entering(b)
        for line in blocks[b].lines:
            if line.kind != "instr":
                continue
            named = set() if b in cold else {reg_of(a) for a in line.args} & candidates.keys()
            defs, uses = defs_uses(line)
            for r in named & uses:
                rewritable = use_slots(line) or []
                if not any(reg_of(line.args[i]) == r for i in rewritable) \
                        or any(reg_of(a) == r for i, a in enumerate(line.args) if i and i not in rewritable):
                    candidates[r] = set()
                candidates[r] = {k for k in candidates[r] if frozenset((r, ("s", k))) in same}
            transfer(same, line)
            for r in named & defs:
                slot = slot_of(line)
                if not (is_move(line) or slot is not None and line.op == "LOAD"):
                    candidates[r] = set()
                candidates[r] = {k for k in candidates[r] if frozenset((r, ("s", k))) in same}
                seen.add(r)
    return {r: min(found, key=slots.index) for r, found in candidates.items() if found and r in seen}


def drop_mirrors(blocks: list[Block], hot: set[int], copies: dict[int, str]) -> None:
    """Quita las escrituras de cada copia y hace que sus lecturas usen el registro de la variable."""
    for b in hot:
        out: list[Line] = []
        for line in blocks[b].lines:
            if line.kind == "instr":
                if line.op not in CALLS and line.args and reg_of(line.args[0]) in copies \
                        and reg_of(line.args[0]) in defs_uses(line)[0]:
                    continue
                for i in use_slots(line) or []:
                    register = reg_of(line.args[i])
                    if register in copies:
                        line.args[i] = copies[register]
            out.append(line)
        blocks[b].lines = out


def exit_edges(blocks: list[Block], body: set[int]) -> list[tuple[int, int]]:
    return [(b, s) for b in sorted(body) for s in blocks[b].succ if s not in body]


def edge_point(blocks: list[Block], b: int, s: int) -> tuple[int, str] | None:
    """Donde poner codigo que se ejecute al pasar de b a s y en ningun otro caso: (bloque, "start" | "bra" | "end");
    None si no hay sitio."""
    if predecessors(blocks)[s] == [b]:
        return s, "start"
    last = blocks[b].last_instr()
    target = last.args[-1] if last is not None and last.args else None
    jumps_there = any(line.kind == "label" and line.name == target for line in blocks[s].lines)
    if last is not None and last.op == "BRA" and jumps_there:
        return b, "bra"
    if s == b + 1 and not jumps_there and (last is None or last.op not in UNCONDITIONAL):
        return b, "end"                            # por donde se cae: detras del salto condicional
    return None


def insert_at(block: Block, mode: str, lines: list[Line]) -> None:
    if mode == "start":
        at = next((i for i, line in enumerate(block.lines) if line.kind != "label"), len(block.lines))
    elif mode == "bra":
        at = next(i for i, line in enumerate(block.lines) if line is block.last_instr())
    else:
        at = len(block.lines)
    block.lines[at:at] = lines


def promote_loop(blocks: list[Block], body: set[int], header: int, dom: list[set[int]], limit: int,
                 stats: dict, use_marks: bool = True) -> bool:
    pre = preheader(blocks, header, body)
    if pre is None or any(STACK in defs_uses(line)[0] for b in body for line in blocks[b].lines
                          if line.kind == "instr"):
        return False
    frequency = block_frequency(blocks, body, header, dom)
    marked = marked_blocks(blocks, body) if use_marks else set()
    cold = {b for b in body if dom[b] & marked} - {header}
    hot = body - cold
    hot_calls = [line for b in hot for line in blocks[b].lines if line.kind == "instr" and line.op in CALLS]
    calls = sum(frequency[b] for b in hot for line in blocks[b].lines if line.kind == "instr" and line.op in CALLS)
    gain: dict[int, float] = {}
    stored: set[int] = set()        # las que el camino normal escribe: su registro va por delante de la memoria
    bad: set[int] = set()
    for b in body:
        for line in blocks[b].lines:
            slot = slot_of(line)
            if slot is None:
                continue
            if line.op not in ("LOAD", "STORE") or not is_local(line) or number(line.args[2]) != slot \
                    or not 0 <= slot < limit or reg_of(line.args[0]) == STACK:
                bad.add(slot)
                continue
            if b in cold:
                continue            # ahi se queda en memoria
            gain[slot] = gain.get(slot, 0.0) + frequency[b]
            if line.op == "STORE":
                stored.add(slot)
    live = slot_live_in(blocks)
    inner = [(b, s) for b in sorted(body) for s in blocks[b].succ if s in body and (b in cold) != (s in cold)]
    outer = [(b, s) for b, s in exit_edges(blocks, body) if b not in cold]    # desde lo raro, la memoria ya esta bien
    points = {edge: edge_point(blocks, *edge) for edge in inner + outer}
    if cold and any(points[edge] is None for edge in inner):
        stats["promote.cold_ignored"] = stats.get("promote.cold_ignored", 0) + 1
        return promote_loop(blocks, body, header, dom, limit, stats, use_marks=False)
    boundary = sum(frequency[b] / 2 for b, s in inner if s in cold)            # entrar y salir del tramo raro
    chosen = []
    for slot in sorted(gain, key=lambda k: (-gain[k], k)):
        # lo que cuesta: guardar (si se escribe) y recuperar en cada llamada y en cada paso por el tramo raro
        cost = (calls + boundary) * (2 if slot in stored else 1)
        if slot in bad or gain[slot] <= cost:
            continue
        if slot in stored and any(slot in live[s] and points[(b, s)] is None for b, s in outer):
            continue
        chosen.append(slot)
    reg_live = live_in_blocks(blocks, liveness(blocks))
    named = named_registers(blocks, hot)
    pool = list(range(5, 16)) + ([] if hot_calls else [1, 2, 3, 4])
    if any(line.kind == "instr" and line.op in CALLS for b in cold for line in blocks[b].lines):
        pool = [r for r in pool if r > 4]
    free = [r for r in pool if r not in named and r not in reg_live[header] and r != LINK]
    # una copia de una variable que va a subir seguro (cabe en `free`) se funde con ella: su registro queda libre
    spare = mirrors(blocks, body, header, cold, reg_live, chosen[:len(free)])
    free += sorted(r for r in spare if r in pool and r not in free)
    slots = dict(zip(chosen, free))
    if not slots:
        return False
    if spare:
        drop_mirrors(blocks, hot, {r: f"R{slots[k]}" for r, k in spare.items()})
        stats["promote.mirrors"] = stats.get("promote.mirrors", 0) + len(spare)

    def access(op: str, slot: int) -> Line:
        return instr(op, f"R{slots[slot]}", "R30", str(slot))

    # las llamadas primero, con la vida de los huecos tal como esta antes de cambiar nada
    around: dict[int, tuple[list[int], list[int]]] = {}
    for b in hot:
        after = set().union(*(live[s] for s in blocks[b].succ)) if blocks[b].succ else set()
        for line in reversed(blocks[b].lines):
            if line.kind == "instr" and line.op in CALLS:
                kept = [k for k in slots if k in after]
                around[id(line)] = ([k for k in kept if k in stored], kept)
            slot = slot_of(line)
            if slot is not None and line.op in LOADS:
                after.add(slot)
            elif slot is not None and line.op == "STORE":
                after.discard(slot)

    edits: dict[tuple[int, str], list[Line]] = {}
    for b, s in inner + outer:
        if s in cold or s not in body:      # hacia lo raro o hacia fuera: a memoria
            lines = [access("STORE", k) for k in slots if k in stored and k in live[s]]
        else:                               # de vuelta de lo raro: al registro
            lines = [access("LOAD", k) for k in slots if k in live[s]]
        if lines:
            edits.setdefault(points[(b, s)], []).extend(lines)
    loads = [access("LOAD", k) for k in slots if k in live[header]]

    for b in hot:
        out: list[Line] = []
        for line in blocks[b].lines:
            slot = slot_of(line)
            if slot in slots:
                register = f"R{slots[slot]}"
                if line.op == "LOAD":
                    out.append(instr("ADD", line.args[0], register, "R0"))
                else:
                    out.append(instr("ADD", register, line.args[0], "R0"))
                stats["promote.accesses"] = stats.get("promote.accesses", 0) + 1
                continue
            if id(line) in around:
                before, after_call = around[id(line)]
                out += [access("STORE", k) for k in before]
                out.append(line)
                out += [access("LOAD", k) for k in after_call]
                continue
            out.append(line)
        blocks[b].lines = out
    for (b, mode), lines in edits.items():
        insert_at(blocks[b], mode, lines)
    for line in loads:
        insert_in_preheader(pre, line)
    stats["promote.slots"] = stats.get("promote.slots", 0) + len(slots)
    stats["promote.loops"] = stats.get("promote.loops", 0) + 1
    return True


@register_pass("promote", "variables de pila de un bucle a temporales libres, guardandolos alrededor de las llamadas")
def pass_promote(unit: Unit, stats: dict) -> None:
    for function in unit.functions():
        if function.opaque or function.name.startswith(KERNEL_PREFIX):
            continue
        frame = frame_size(function)
        if frame is None:
            continue
        found = analyse([line for line in function.body if line.kind == "instr"], frame)
        if found is None:
            continue
        limit = found[2]            # la direccion de pila mas baja que se calcula
        done: set[int] = set()      # cabeceras ya vistas, por la etiqueta (los indices cambian)
        while True:
            blocks = build_cfg(function)
            dom = dominators(blocks)
            loops = natural_loops(blocks, dom)
            pending = [(h, body) for h, body in sorted(loops.items(), key=lambda item: (-len(item[1]), item[0]))
                       if id(blocks[h].lines[0]) not in done]
            if not pending:
                break
            header, body = pending[0]
            done.add(id(blocks[header].lines[0]))
            if promote_loop(blocks, body, header, dom, limit, stats):
                function.body = [line for block in blocks for line in block.lines]
                # los de dentro ya van incluidos
                done.update(id(blocks[h].lines[0]) for h, inner in loops.items() if inner < body)


@register_pass("coldmarks", "borra las marcas internas de `__cold_mark` (ya las uso `promote`)")
def pass_coldmarks(unit: Unit, stats: dict) -> None:
    for function in unit.functions():
        function.body = [line for line in function.body if not (line.kind == "instr" and line.op == "COLD")]
