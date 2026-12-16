"""Kernels de GPU: `__kernel_<nombre>` es una funcion C que ejecuta cada lane de la GPU

lcc compila un kernel como cualquier funcion, para la CPU: guarda y restaura los registros
preservados, retorna con `JR R31`, recibe los parametros en R1..R4 y tiene una pila. La GPU no
tiene nada de eso, asi que el pase deja solo lo que una lane necesita:

 - el retorno `JR R31` pasa a `EXIT` (una lane no vuelve a nadie);
 - `SHLI`/`SHRI`/`SARI` (que la GPU de `GPU_ISA` no tiene) pasan a `MOVI t,k ; SHL d,a,t` con un `t` libre;
 - se borran los guardados y restauraciones de R16..R29 y, si nada mas usa la pila, el marco
   entero (en la GPU cada acceso a la pila es de una lane y no se coalesce);
 - al entrar, `GETARG` y un `LOAD` por parametro leen R1..R4 del bloque de argumentos del
   trabajo, y, solo si el kernel usa pila, se calcula la de la lane (`__gpu_stack` + tid * 512);
 - se comprueba que solo hay instrucciones de la GPU del prototipo (`GPU_ISAS`) y que no hay
   mas de cuatro parametros (error si no).

Los demas pases usan `KERNEL_PREFIX` para tratar los kernels de forma distinta."""
from __future__ import annotations

from ..flow import Block, build_cfg, free_register, live_after, live_in_entry, liveness
from ..isa import ARG_REGS, LOADS, STACK, instr, number, reg, reg_of
from ..model import Function, Line, OptError, Unit
from ..registry import register_pass

KERNEL_PREFIX = "__kernel_"

# Bytes de pila por lane y simbolo de la zona; los define el runtime de C (gpu.c) y
# tienen que coincidir con `GPU_STACK_PER_LANE` de gpu.h.
GPU_STACK_PER_LANE = 512
GPU_STACK_SYMBOL = "__gpu_stack"

KERNEL_PARAMS = 4                       # R1..R4, del bloque de argumentos +8, +12, +16, +20
# Los 16 bytes justo encima del R30 de entrada son de quien llama, para que la funcion guarde ahi R1..R4 (lcc lo hace
# con un parametro que tiene que sobrevivir a una llamada). Un kernel no tiene quien llame: su pila empieza 16 bytes
# por debajo del tope de la de su lane, y ese hueco es suyo; si no, caeria en la pila de la lane siguiente.
HOME_AREA = 16

SHIFT_IMMEDIATE = {"SHLI": "SHL", "SHRI": "SHR", "SARI": "SAR"}

# Lo que ejecutan las lanes de la GPU en cada prototipo. `LI` es un pseudo del ensamblador.
GPU_ISAS = {
    "36": {"NOP", "ADD", "SUB", "MULFX", "AND", "OR", "XOR", "SHL", "SHR", "SAR", "MUL", "DIV",
           "MOVI", "ADDI", "ANDI", "ORI", "XORI", "LI", "MOVHI", "LOAD", "STORE", "LOADB",
           "LOADUB", "STOREB", "LOADH", "LOADUH", "STOREH", "BEQ", "BNE", "BLT", "BGE",
           "BLTU", "BGEU", "BRA", "GETTID", "GETLANE", "GETWARP", "GETLWARP", "GETARG",
           "SSY", "BAR", "EXIT", "TRAP", "HALT"},
}
GPU_ISA = "36"


def stack_adjust(line: Line) -> int | None:
    """N de `ADDI R30, R30, N` (lo que lcc hace al abrir y cerrar el marco), o None."""
    if (line.kind == "instr" and line.op == "ADDI" and len(line.args) == 3
            and reg_of(line.args[0]) == STACK and reg_of(line.args[1]) == STACK):
        return number(line.args[2])
    return None


def stack_levels(function: Function) -> dict[int, int] | None:
    """Cuanto vale R30 antes de cada instruccion respecto a la entrada (`id(linea) -> desplazamiento`), o None si
    no se sabe. Hace falta porque, con funciones expandidas (`kernelcalls`), hay marcos dentro del kernel: un
    `LOAD R29, R30, 0` de una de ellas no es la restauracion del R29 del kernel aunque se le parezca."""
    from .stackslots import frame_offsets      # aqui: stackslots importa este modulo
    blocks = build_cfg(function)
    return frame_offsets(blocks) if blocks else None


def drop_frame(function: Function, stats: dict) -> bool:
    """Quita de un kernel lo que lcc guarda y restaura de los registros preservados.

    El prologo de lcc (`ADDI R30,R30,-N` y un `STORE Rk,R30,off` por cada R16..R29 que usa) y el
    epilogo que lo deshace (los `LOAD` y el `ADDI R30,R30,N`) devuelven esos registros a quien
    llamo. Un kernel no vuelve a nadie: acaba con EXIT. Siempre se borran esos guardados y
    restauraciones (en la GPU cada uno es un acceso a la pila de la lane, con direcciones
    separadas por lane, es decir sin coalescer). Si tras eso NADA mas toca R30 (ni un local ni un
    derrame), se borra tambien el marco y el kernel no necesita pila. Solo cuenta lo que esta al
    nivel del marco del kernel: los marcos de las funciones expandidas son suyos.

    Devuelve True si ya no queda ninguna referencia a R30, y False si el kernel usa la pila de
    verdad (y se queda con su marco para los locales)."""
    refs = [l for l in function.body
            if l.kind == "instr" and any(reg_of(a) == STACK for a in l.args)]
    if not refs:
        return True
    first = refs[0]
    opening = stack_adjust(first)
    if opening is None or opening >= 0:
        return False
    level = stack_levels(function)
    if level is None or level.get(id(first)) != 0:
        return False                            # no se sabe donde esta cada acceso: no se toca
    size = -opening

    def in_frame(line: Line) -> bool:           # al nivel del marco del kernel
        return level.get(id(line)) == -size

    saves: dict[int, int] = {}                  # desplazamiento -> registro preservado
    for line in refs[1:]:
        if line.op != "STORE" or reg_of(line.args[1]) != STACK or not in_frame(line):
            break
        register, offset = reg_of(line.args[0]), number(line.args[2])
        if (register is None or not 16 <= register <= 29 or offset is None or offset in saves
                or not 0 <= offset < size):
            break
        saves[offset] = register
    remove = list(refs[1:1 + len(saves)])
    for line in refs[1 + len(saves):]:
        offset = number(line.args[2]) if len(line.args) == 3 else None
        if (line.op == "LOAD" and reg_of(line.args[1]) == STACK and offset is not None and in_frame(line)
                and saves.get(offset) == reg_of(line.args[0])):
            remove.append(line)
    rest = [l for l in refs[1:] if all(l is not r for r in remove)]
    epilogue = [l for l in rest if stack_adjust(l) == size and in_frame(l)]
    only_frame = len(rest) == len(epilogue)
    if only_frame:
        remove += [first] + epilogue
    if not remove:
        return False
    gone = {id(line) for line in remove}
    function.body = [line for line in function.body if id(line) not in gone]
    key = "kernels.frames" if only_frame else "kernels.saves"
    stats[key] = stats.get(key, 0) + 1
    return only_frame


def expand_immediate_shifts(blocks: list[Block], where: str, stats: dict) -> None:
    """`SHLI d,a,k` -> `MOVI t,k ; SHL d,a,t`: la GPU de `GPU_ISA` (36) solo tiene los desplazamientos con registro.
    La capability `shift_immediate` la tienen el RTL GPU de la 37 y la 44 y el simulador por ciclos (25); el
    funcional (11, el que usa la 32) no, y da ERROR_INVALID_ENCODING."""
    live_out = liveness(blocks)
    for block in blocks:
        i = 0
        while i < len(block.lines):
            line = block.lines[i]
            if line.kind == "instr" and line.op in SHIFT_IMMEDIATE:
                d, a, k = line.args
                busy = live_after(block, live_out[block.index], i) | {reg(d), reg(a)}
                t = free_register(busy, where)
                block.lines[i:i + 1] = [instr("MOVI", f"R{t}", k),
                                        instr(SHIFT_IMMEDIATE[line.op], d, a, f"R{t}")]
                stats["kernels.shifts"] = stats.get("kernels.shifts", 0) + 1
                i += 2
            else:
                i += 1


def check_isa(function: Function, where: str) -> None:
    allowed = GPU_ISAS[GPU_ISA]
    for line in function.body:
        if line.kind == "instr" and line.op not in allowed and line.op not in ("NOALIAS", "COLD"):    # marcas internas, las borran `noalias` y `coldmarks`
            raise OptError(f"{where}: la GPU del prototipo {GPU_ISA} no ejecuta {line.op} "
                           f"({line.render()})")


def check_parameter_count(function: Function, where: str) -> None:
    """Los parametros son R1..R4. Mas de cuatro irian a la pila del llamador, que un kernel no tiene: un `LOAD` de
    R30 de entrada + 16 o mas (con funciones expandidas, contando sus marcos). De +0 a +15 esta el hueco donde lcc
    guarda R1..R4 si los necesita tras una llamada: la entrada del kernel lo reserva (`HOME_AREA`)."""
    level = stack_levels(function)
    frame = next((-(stack_adjust(l) or 0) for l in function.body if stack_adjust(l) is not None), 0)
    for line in function.body:
        if line.kind == "instr" and line.op in LOADS and reg_of(line.args[1]) == STACK:
            offset = number(line.args[2]) or 0
            above = (level[id(line)] + offset >= HOME_AREA if level is not None and id(line) in level
                     else offset >= frame + HOME_AREA > HOME_AREA)
            if above:
                raise OptError(f"{where}: un kernel admite {KERNEL_PARAMS} parametros como maximo "
                               "(pasa un puntero a una estructura)")


def entry_code(function: Function, uses_stack: bool) -> list[Line]:
    """Lo que va justo despues de la etiqueta: la pila de la lane (solo si se usa) y los parametros."""
    blocks = build_cfg(function)
    params = sorted(r for r in live_in_entry(blocks, liveness(blocks)) if r in ARG_REGS)
    size = GPU_STACK_PER_LANE
    entry = ([instr("GETTID", "R5"), instr("MOVI", "R6", str(size)), instr("MUL", "R5", "R5", "R6"),
              instr("LI", "R30", f"{GPU_STACK_SYMBOL}+{size - HOME_AREA}"), instr("ADD", "R30", "R30", "R5")]
             if uses_stack else [])
    if params:
        entry.append(instr("GETARG", "R5"))
        entry += [instr("LOAD", f"R{r}", "R5", str(8 + 4 * (r - 1))) for r in params]
    return entry


@register_pass("kernels", "__kernel_*: desplazamientos con registro, ISA de la GPU, entrada (pila de "
                          "lane y parametros desde GETARG) y EXIT en vez de JR R31")
def pass_kernels(unit: Unit, stats: dict) -> None:
    for function in unit.functions():
        if not function.name.startswith(KERNEL_PREFIX):
            continue
        where = f"{unit.path}: {function.name}"
        for line in function.body:              # el retorno de un kernel es parar la lane
            if line.kind == "instr" and line.op == "JR" and [a.upper() for a in line.args] == ["R31"]:
                line.op, line.args = "EXIT", []
        blocks = build_cfg(function)
        expand_immediate_shifts(blocks, where, stats)
        function.body = [line for block in blocks for line in block.lines]
        check_isa(function, where)
        check_parameter_count(function, where)
        uses_stack = not drop_frame(function, stats)
        function.body[1:1] = entry_code(function, uses_stack)   # justo despues de la etiqueta de la funcion
        stats["kernels"] = stats.get("kernels", 0) + 1
