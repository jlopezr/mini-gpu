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
salto condicional parte la frecuencia por la mitad) y se compara.

Un hueco (una palabra a un desplazamiento fijo de R30) se puede promocionar en un bucle si todos sus accesos en el
son `LOAD`/`STORE` de palabra marcados por lcc como un local no `volatile`, y esta por debajo de toda direccion de
pila que la funcion calcule: asi nadie llega a el por un puntero, ni siquiera lo llamado. Los registros son los de
R5..R15 (y R1..R4 si el bucle no llama) que el bucle no nombra y que no llegan vivos a el."""
from __future__ import annotations

from ..flow import Block, build_cfg, dominators, live_in_blocks, liveness, natural_loops, predecessors
from ..isa import LINK, LOADS, STACK, STORES, defs_uses, instr, number, reg_of
from ..model import Function, Line, Unit
from ..registry import register_pass
from .deadstores import analyse, is_local
from .kernels import KERNEL_PREFIX
from .licm import insert_in_preheader, preheader
from .tailcalls import frame_size

CALLS = ("JAL", "JALR")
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
    """Veces que se ejecuta cada bloque por vuelta del bucle, repartiendo a partes iguales en cada salto."""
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
                ways = len([s for s in blocks[p].succ if s in body]) or 1
                total += visit(p, pending) / ways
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


def exit_edges(blocks: list[Block], body: set[int]) -> list[tuple[int, int]]:
    return [(b, s) for b in sorted(body) for s in blocks[b].succ if s not in body]


def edge_point(blocks: list[Block], body: set[int], b: int, s: int) -> tuple[Block, int] | None:
    """Donde poner codigo que se ejecute al salir de b hacia s y en ningun otro caso; None si no hay sitio."""
    if all(p in body for p in predecessors(blocks)[s]) and len(predecessors(blocks)[s]) == 1:
        lines = blocks[s].lines
        return blocks[s], next((i for i, line in enumerate(lines) if line.kind != "label"), len(lines))
    last = blocks[b].last_instr()
    target = last.args[-1] if last is not None and last.args else None
    jumps_there = any(line.kind == "label" and line.name == target for line in blocks[s].lines)
    if last is not None and last.op == "BRA" and jumps_there:
        return blocks[b], next(i for i, line in enumerate(blocks[b].lines) if line is last)
    if s == b + 1 and not jumps_there and (last is None or last.op not in UNCONDITIONAL):
        return blocks[b], len(blocks[b].lines)     # por donde se cae: detras del salto condicional
    return None


def promote_loop(blocks: list[Block], body: set[int], header: int, dom: list[set[int]], limit: int,
                 stats: dict) -> bool:
    pre = preheader(blocks, header, body)
    if pre is None or any(STACK in defs_uses(line)[0] for b in body for line in blocks[b].lines
                          if line.kind == "instr"):
        return False
    frequency = block_frequency(blocks, body, header, dom)
    calls = sum(frequency[b] for b in body for line in blocks[b].lines if line.kind == "instr" and line.op in CALLS)
    has_calls = any(line.kind == "instr" and line.op in CALLS for b in body for line in blocks[b].lines)
    gain: dict[int, float] = {}
    stored: set[int] = set()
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
            gain[slot] = gain.get(slot, 0.0) + frequency[b]
            if line.op == "STORE":
                stored.add(slot)
    live = slot_live_in(blocks)
    edges = exit_edges(blocks, body)
    points = {edge: edge_point(blocks, body, *edge) for edge in edges}
    chosen = []
    for slot in sorted(gain, key=lambda k: (-gain[k], k)):
        # lo que cuesta: guardar (si se escribe) y recuperar en cada llamada
        cost = calls * (2 if slot in stored else 1)
        if slot in bad or gain[slot] <= cost:
            continue
        if slot in stored and any(slot in live[s] and points[(b, s)] is None for b, s in edges):
            continue
        chosen.append(slot)
    reg_live = live_in_blocks(blocks, liveness(blocks))
    named = named_registers(blocks, body)
    pool = list(range(5, 16)) + ([] if has_calls else [1, 2, 3, 4])
    free = [r for r in pool if r not in named and r not in reg_live[header] and r != LINK]
    slots = dict(zip(chosen, free))
    if not slots:
        return False

    # las llamadas primero, con la vida de los huecos tal como esta antes de cambiar nada
    around: dict[int, tuple[list[int], list[int]]] = {}
    for b in body:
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

    def access(op: str, slot: int) -> Line:
        line = instr(op, f"R{slots[slot]}", "R30", str(slot))
        return line

    exits: dict[tuple[int, int], tuple[Block, int, list[Line]]] = {}
    for b, s in edges:
        stores = [access("STORE", k) for k in slots if k in stored and k in live[s]]
        if stores:
            block, at = points[(b, s)]
            exits[(b, s)] = (block, at, stores)
    loads = [access("LOAD", k) for k in slots if k in live[header]]

    for b in body:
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
    # de atras hacia delante dentro de cada bloque, para que las posiciones sigan valiendo
    for block, at, stores in sorted(exits.values(), key=lambda item: (item[0].index, -item[1])):
        if block.index in body:     # el bloque se ha reescrito: detras del salto condicional o delante del BRA
            last = block.last_instr()
            at = len(block.lines) - 1 if last is not None and last.op == "BRA" else len(block.lines)
        block.lines[at:at] = stores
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
