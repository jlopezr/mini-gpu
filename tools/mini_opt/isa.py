"""Que lee y escribe cada instruccion (`defs_uses`) y los conjuntos de mnemonicos."""
from __future__ import annotations

import re
from functools import lru_cache

from .model import Line, OptError

REGISTER_RE = re.compile(r"^R(\d+)$", re.IGNORECASE)

# ---------------------------------------------------------------------------
# Registros leidos y escritos por instruccion
# ---------------------------------------------------------------------------

R3 = {"ADD", "SUB", "MULFX", "AND", "OR", "XOR", "SHL", "SHR", "SAR", "MUL", "MULHI",
      "DIV", "DIVU", "REM", "REMU", "SLT", "SLTU", "FADD", "FSUB", "FMUL", "FDIV",
      "FEQ", "FLT", "FLE", "MIN", "MAX", "MINU", "MAXU"}

IMM2 = {"ADDI", "ANDI", "ORI", "XORI", "SHLI", "SHRI", "SARI"}

# Leen Ra y escriben Rd; FTOI/ITOF llevan ademas fbits, una constante.
UNARY = {"CLZ", "FTOI", "ITOF"}

LOADS = {"LOAD", "LOADB", "LOADUB", "LOADH", "LOADUH"}

STORES = {"STORE", "STOREB", "STOREH"}

BRANCHES = {"BEQ", "BNE", "BLT", "BGE", "BLTU", "BGEU"}

GETID = {"GETTID", "GETLANE", "GETWARP", "GETLWARP", "GETARG"}

WRITE_ONLY1 = {"MOVI", "MOVHI", "LI"} | GETID

ARG_REGS = tuple(range(1, 5))

CALLER_SAVED = tuple(range(1, 16))

CALLEE_SAVED = tuple(range(16, 30))

STACK, LINK = 30, 31

# ROP (isa.md §7.5). ROPSET y ROPSUBMIT leen los registros que llevan entre sus operandos (`P0`, `PMODE` o `SPAN`
# no lo son); escriben en el estado del ROP, asi que no son puras: ni se borran ni se mueven.
ROP_READS = {"ROPSET", "ROPSUBMIT", "ROPSUBMIT.F"}


def reg_of(arg: str) -> int | None:
    match = REGISTER_RE.match(arg.strip())
    return int(match.group(1)) if match else None


def reg(arg: str) -> int:
    """El numero de un operando que tiene que ser un registro."""
    number_ = reg_of(arg)
    if number_ is None:
        raise OptError(f"se esperaba un registro y es '{arg}'")
    return number_


def defs_uses(line: Line) -> tuple[frozenset[int], frozenset[int]]:
    """(escribe, lee) de una instruccion. Una llamada lee los argumentos y
    destruye los caller-saved; un `JR` (retorno) lee lo que el llamador espera.

    Se calcula una vez por (mnemonico, operandos): los pases piden esto millones de veces sobre las
    mismas instrucciones y cambian `args` en el sitio, asi que la clave son los valores de ahora. Los
    conjuntos son `frozenset`, compartidos entre llamadas."""
    if line.op == "JR" and line.ret32:
        return _defs_uses("JR.ret32", tuple(line.args))
    return _defs_uses(line.op, tuple(line.args))


# Rutinas a las que un `JAL` solo les cuesta R1-R6 (`; @miniopt leafcall NOMBRE`, ver model.FACT_RE). Los nombres
# son del runtime del compilador, globales: un mismo nombre es la misma rutina en todas las unidades.
LEAF_CALLS: set[str] = set()
LEAF_SAVED = tuple(range(1, 7))


def declare_leaf_call(name: str) -> None:
    if name not in LEAF_CALLS:
        LEAF_CALLS.add(name)
        _defs_uses.cache_clear()


@lru_cache(maxsize=None)
def _defs_uses(op: str, args: tuple[str, ...]) -> tuple[frozenset[int], frozenset[int]]:
    regs = [reg_of(a) for a in args]            # None donde el operando no es un registro
    defs: set[int] = set()
    uses: set[int] = set()

    def add(into: set[int], *numbers: int | None) -> None:
        into.update(n for n in numbers if n is not None)

    if op in R3:
        add(defs, regs[0]); add(uses, *regs[1:3])
    elif op in IMM2 or op in LOADS or op in UNARY:
        add(defs, regs[0]); add(uses, regs[1])
    elif op in WRITE_ONLY1:
        add(defs, regs[0])
    elif op in STORES or op in BRANCHES:
        add(uses, *regs[:2])
    elif op in ROP_READS:
        add(uses, *regs)
    elif op == "ROPSTATUS":
        add(defs, regs[0])
    elif op == "JAL":
        defs.update(LEAF_SAVED if args and args[-1].strip() in LEAF_CALLS else CALLER_SAVED)
        defs.add(LINK); add(defs, regs[0])
        uses.update(ARG_REGS)
    elif op == "JALR":
        defs.update(CALLER_SAVED); defs.add(LINK)
        uses.update(ARG_REGS); add(uses, *regs)
    elif op == "JR":
        add(uses, *regs)
        uses.update((1, 2, STACK, *CALLEE_SAVED))
    elif op == "JR.ret32":          # retorno de una funcion de 32 bits (`; @miniopt ret32`): R2 no se devuelve
        add(uses, *regs)
        uses.update((1, STACK, *CALLEE_SAVED))
    elif op == "CLOBBER":
        add(defs, regs[0])          # `; @miniopt clobber RN`: RN ya no vale nada (no emite codigo)
    elif op == "NOALIAS":
        add(uses, regs[0])          # marca interna (`__noalias_mark = p`): lee el puntero para que siga vivo hasta ella
    elif op == "EXIT":
        uses.add(STACK)             # el hilo desaparece: nadie recibe los R16..R29, como un `JR` recibiria
    elif op in ("HALT", "TRAP"):
        # el resultado del programa se queda en R1 (R1:R2 si es de 64 bits): lo leen quien lo para (el
        # simulador, la placa, los tests de u.lcc), como `JR` se lo da al llamante
        uses.update((1, 2, STACK, *CALLEE_SAVED))
    defs.discard(0); uses.discard(0)            # R0 es la constante cero
    return frozenset(defs), frozenset(uses)


def number(text: str) -> int | None:
    """Un desplazamiento numerico como los de lcc: `16`, `-8`, `-8+80` (un local mas el tamano del
    marco). None si lleva un nombre (una etiqueta)."""
    parts = re.findall(r"[+-]?[^+-]+", text.strip().replace(" ", ""))
    if not parts or "".join(parts) != text.strip().replace(" ", ""):
        return None
    try:
        return sum(int(part, 0) for part in parts)
    except ValueError:
        return None


def instr(op: str, *args: str) -> Line:
    return Line("instr", "", op=op, args=list(args))


PURE_OPS = (R3 - {"DIV", "DIVU", "REM", "REMU"}) | IMM2 | UNARY | {"MOVI", "MOVHI", "LI"}


def use_slots(line: Line) -> list[int] | None:
    """Posiciones de los operandos que son registros leidos; None si no se sabe reescribirlos."""
    op = line.op
    if op in R3:
        return [1, 2]
    if op in IMM2 or op in LOADS or op in UNARY:
        return [1]
    if op in STORES or op in BRANCHES:
        return [0, 1]
    if op in WRITE_ONLY1:
        return []
    if op in ROP_READS:
        return [i for i, arg in enumerate(line.args) if reg_of(arg) is not None]
    return None
