"""Constantes de `.rodata` cargadas como inmediato

lcc no mete un literal `float` en la instruccion: lo guarda en `.rodata` y lo lee cada vez.

    LI R14, L.2.5105 ; LOAD R14, R14, 0      ->    LI R14, L.2.5105 ; MOVHI R14, 16128      (0.5f)

El valor se sabe al compilar y en MiniGPU un float va en los registros de siempre. Una palabra con los 16 bits
bajos a cero (0.5f, 1.0f, 16.0f...) es un `MOVHI`; cero es una copia de R0; el resto, `MOVI` o `LI`. Se ahorra la
lectura de memoria, y el `LI` de la direccion lo borra `dce` si nadie mas la usa. Va antes de `constprop`, `cse` y
`licm` para que vean un numero.

Vale cualquier etiqueta de `.rodata` (y no `volatile`) seguida de un `.word` numerico: escribir ahi no esta
definido. La direccion tiene que venir de un `LI` del mismo bloque. Los kernels de GPU no se tocan."""
from __future__ import annotations

from ..isa import defs_uses, instr, number, reg_of
from ..model import Function, Line, Unit
from ..registry import register_pass
from .kernels import KERNEL_PREFIX

SECTIONS = (".text", ".code", ".data", ".bss", ".rodata", ".rdata")


def constants_of(unit: Unit) -> dict[str, int]:
    """{etiqueta de .rodata: la palabra que hay en ella}."""
    found: dict[str, int] = {}
    labels: list[str] = []          # las que aun esperan su primer dato
    readonly = False
    for line in unit.chunks:
        if isinstance(line, Function):
            readonly, labels = False, []
            continue
        if line.kind == "label":
            labels.append(line.name)
            continue
        words = line.text.split()
        head = words[0].lower() if words else ""
        if head in SECTIONS:
            readonly, labels = head in (".rodata", ".rdata"), []
        elif head == ".align":
            continue
        else:
            value = number(words[1]) if head == ".word" and len(words) == 2 else None
            if readonly and value is not None:
                found.update({name: value & 0xFFFFFFFF for name in labels if name not in unit.volatile})
            labels = []
    return found


def load_value(dest: str, value: int) -> Line:
    signed = value - (1 << 32) if value & 0x80000000 else value
    if not value:
        return instr("ADD", dest, "R0", "R0")
    if -0x8000 <= signed < 0x8000:
        return instr("MOVI", dest, str(signed))
    if not value & 0xFFFF:
        return instr("MOVHI", dest, str(value >> 16))
    return instr("LI", dest, str(signed))


@register_pass("romconst", "lecturas de una constante de .rodata (los literales float) cambiadas por su valor")
def pass_romconst(unit: Unit, stats: dict) -> None:
    constants = constants_of(unit)
    for function in unit.functions():
        if function.opaque or function.name.startswith(KERNEL_PREFIX):
            continue
        address: dict[int, str] = {}        # registro -> etiqueta cuya direccion tiene
        for i, line in enumerate(function.body):
            if line.kind == "label":
                address.clear()
                continue
            if line.kind != "instr":
                continue
            value = None
            if line.op == "LOAD" and len(line.args) == 3 and number(line.args[2]) == 0:
                value = constants.get(address.get(reg_of(line.args[1])))
            if value is not None:
                new = load_value(line.args[0], value)
                new.origin = line.origin
                function.body[i] = line = new
                stats["romconst.loads"] = stats.get("romconst.loads", 0) + 1
            for written in defs_uses(line)[0]:
                address.pop(written, None)
            if line.op == "LI" and line.args[1] in constants:
                address[reg_of(line.args[0])] = line.args[1]
