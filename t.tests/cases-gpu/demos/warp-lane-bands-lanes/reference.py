#!/usr/bin/env python3
"""Modelo de referencia de `warp_lane_bands.asm` (variante independiente de N).

Independiente del programa: sale de lo que el programa DICE que pinta, no de
ejecutarlo. Cada warp una banda de 30 filas con su color base; dentro de ella,
la lane `l` de un warp de N lanes pinta las palabras de indice `l, l+N, l+2N...`
con el color base escalado por `(l+1)/N` canal a canal. Cada palabra de 32 bits
son dos pixeles iguales.

La imagen depende de N, asi que hay un esperado por cada N que el kernel soporta:
`expected-{N}.bin`, para N = 1, 2, 4, 5 y 8 (4*N tiene que dividir a 640, el
ancho de una fila en bytes). Con N = 8 es el `expected.bin` de `warp-lane-bands`.

    python reference.py            # reescribe expected-{N}.bin (153 600 bytes cada uno)
"""
from pathlib import Path

WIDTH, HEIGHT = 320, 240
BASES = (0xF800, 0x07E0, 0x001F, 0xFFE0, 0x07FF, 0xF81F, 0xFC00, 0xFFFF)
ROWS_PER_WARP = 30
ROW_BYTES = WIDTH * 2
WARP_BYTES = ROWS_PER_WARP * ROW_BYTES
SUPPORTED_LANES = tuple(n for n in range(1, 9)
                        if ROW_BYTES % (4 * n) == 0 and WARP_BYTES % (4 * n) == 0)


def scaled(color: int, lane: int, lanes: int) -> int:
    factor = lane + 1
    red = ((color >> 11) & 0x1F) * factor // lanes
    green = ((color >> 5) & 0x3F) * factor // lanes
    blue = (color & 0x1F) * factor // lanes
    return (red << 11) | (green << 5) | blue


def frame(lanes: int) -> bytes:
    image = bytearray()
    for warp in range(len(BASES)):
        words = ROWS_PER_WARP * WIDTH // 2
        for index in range(words):
            pixel = scaled(BASES[warp], index % lanes, lanes)
            image += pixel.to_bytes(2, "little") * 2
    assert len(image) == WIDTH * HEIGHT * 2
    return bytes(image)


if __name__ == "__main__":
    for lanes in SUPPORTED_LANES:
        destino = Path(__file__).with_name(f"expected-{lanes}.bin")
        destino.write_bytes(frame(lanes))
        print(f"{destino} ({destino.stat().st_size} bytes)")