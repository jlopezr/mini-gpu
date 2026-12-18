"""Marcadores de lanes en la configuración de warps (`warps.json`).

Un kernel de GPU no puede saber cuántas lanes tiene el warp (`GETTID` da
`warp * N + lane`, y N no sale de ahí), y escribir en `ACTIVE` una lane que no
existe es un error de MMIO. Un caso que quiera valer para cualquier N usa, en
vez de un número, uno de estos valores exactos en cualquier nivel del JSON:

  "$NUM_LANES"       N, el número de lanes. Va en `arg` para que el kernel lo
                     lea con GETARG.
  "$ALL_LANES_MASK"  (1 << N) - 1, la máscara de «todas las lanes que hay». Va
                     en `active_mask`.

Quien sabe cuántas lanes hay los sustituye: `configure_warps` de los
simuladores (con su `warp_size`) y el runner de la placa (con el `NUM_LANES` de
`GPU_CAPS`). Un `255` a secas solo vale con 8 lanes.
"""

LANES_MARKER = "$NUM_LANES"
ALL_LANES_MARKER = "$ALL_LANES_MASK"


def resolve_lanes(warp_config, lanes: int):
    """Copia de `warp_config` con los marcadores sustituidos para `lanes` lanes.

    Solo cambia el valor que es EXACTAMENTE un marcador, a un `int`. No modifica
    el original, y una configuración sin marcadores sale igual.
    """
    def walk(value):
        if value == LANES_MARKER:
            return lanes
        if value == ALL_LANES_MARKER:
            return (1 << lanes) - 1
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value
    return walk(warp_config)
