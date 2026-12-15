"""Volcado del estado de la CPU de la placa: `monitor.py dump` y el verbo `dump` de los guiones.

Un solo viaje por lo que hoy se hace a mano con una llamada por registro:

    CPU halted=True error=True code=0x03 pc=0x47de0020
    R0 =0x00000000 R1 =0x47deffe0 R2 =0xb81f0000 R3 =0x07a10000
    ...
    código alrededor de pc:
      0x0000011c  b81f0000  JR R31          <--

Los registros solo se pueden leer con la CPU parada (la placa rechaza el comando si corre), así
que con la CPU en marcha el volcado dice dónde está el `pc` y avisa; `halt=True` (o `dump halt`
en un guion) la para antes. La memoria sí se lee en marcha.
"""
from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "1.isa" / "asm2"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from minigpu_isa import disassemble_word  # noqa: E402

REGISTERS = 32
RAM_END = 0x0200_0000           # la SDRAM del 45; fuera de ahí no hay código que leer
COLUMNS = 4


def _code(client, pc: int, around: int) -> list[str]:
    """Las `around` instrucciones antes del pc, la del pc y `around` después."""
    if pc % 4 or pc >= RAM_END:
        return [f"  (pc 0x{pc:08x} no apunta a la SDRAM: no hay código que mostrar)"]
    start = max(0, pc - 4 * around)
    end = min(RAM_END, pc + 4 * (around + 1))
    data = client.read_memory(start, end - start)
    lines = []
    for offset in range(0, len(data), 4):
        address = start + offset
        word = int.from_bytes(data[offset:offset + 4], "little")
        mark = "  <--" if address == pc else ""
        lines.append(f"  0x{address:08x}  {word:08x}  {disassemble_word(word, address)}{mark}")
    return lines


def dump(client, *, around: int = 6, halt: bool = False, memory: tuple[int, int] | None = None,
         log: Callable[[str], None] = print) -> bool:
    """Escribe el volcado con `log`. Devuelve si la CPU estaba parada (y hubo registros)."""
    if halt and not client.get_status().halted:
        client.halt_cpu()
    status = client.get_status()
    log(f"CPU halted={status.halted} error={status.error} "
        f"code=0x{status.error_code:02x} pc=0x{status.pc:08x}")
    if status.halted:
        values = [client.read_register(number) for number in range(REGISTERS)]
        for first in range(0, REGISTERS, COLUMNS):
            log(" ".join(f"R{number:<2}=0x{values[number]:08x}"
                         for number in range(first, first + COLUMNS)))
    else:
        log("La CPU está en marcha: los registros solo se leen parada (`dump halt` la para).")
    log("código alrededor de pc:")
    for line in _code(client, status.pc, around):
        log(line)
    if memory is not None:
        address, length = memory
        data = client.read_memory(address, length)
        log(f"memoria 0x{address:08x} + {length}:")
        for offset in range(0, len(data), 16):
            chunk = data[offset:offset + 16]
            log(f"  0x{address + offset:08x}  " + " ".join(f"{b:02x}" for b in chunk))
    return status.halted
