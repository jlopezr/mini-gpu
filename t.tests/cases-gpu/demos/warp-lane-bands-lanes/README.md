# `warp-lane-bands-lanes`

El patrón de [`warp-lane-bands`](../warp-lane-bands/README.md) **independiente del
número de lanes N**. Con N = 8 la imagen es la del original, byte a byte.

## Qué cambia respecto al original

| | `warp-lane-bands` | `warp-lane-bands-lanes` |
|---|---|---|
| Warp y lane | `tid >> 3` y `tid & 7` | `tid / N` y `tid - warp*N`, con N de `GETARG` |
| Escalón de intensidad | `(lane+1)/8` | `(lane+1)/N` |
| Palabras de una lane | `l, l+8, l+16...` | `l, l+N, l+2N...` |
| Avance por `STORE` | 32 bytes | `4*N` bytes |
| Esperado | `expected.bin` | `expected-{lanes}.bin`, uno por N |
| Necesita | `mul_div` | `mul_div` y `gpu_ids` |

Hay dos casos y no uno porque `gpu_ids` no existe en las placas de GPU sola (12, 14, 17, 22),
y el original corre en ellas.

## Cómo sabe el kernel cuántas lanes hay

`GETTID` da `warp * N + lane`, y N no sale de ahí. `warps.json` pone `"arg": "$NUM_LANES"` en
cada warp y el runner lo sustituye (`resolve_lanes`, en `t.tests/backends/common.py`) por el N
real: el `warp_size` del caso en los simuladores, y el `NUM_LANES` de `GPU_CAPS` en la placa
(`fpga-sys`). El kernel lo lee con `GETARG`. Es un truco de test: un kernel de producción recibe
su geometría del lanzador.

## Cómo sabe el runner qué esperado usar

`test.json` pide `"file": "expected-{lanes}.bin"`. `load_case` carga todos los que existen y el
comparador elige el de las lanes **de verdad**: las que informa el backend (`fpga-sys` las lee de
`GPU_CAPS`) o, si no dice nada, el `warp_size` del caso. Un N sin fichero es un error que lo dice,
no un fallo de memoria.

Los `*.bin` están ignorados por git: [`reference.py`](reference.py) los genera, uno por N, y la
suite lo llama sola si falta alguno.

## N que valen

N = **1, 2, 4, 5 y 8**. Una fila son 640 bytes y cada `STORE` avanza `4*N`, así que `4*N` tiene
que dividir a 640 (y a los 19 200 bytes de la banda de un warp). **N = 3, 6 y 7 no valen**: el
bucle no llega nunca a su fin.

## Qué comprobar

Parada limpia sin error y el volcado de `0x01000000` contra el esperado de ese N. Probado en el
simulador con N = 1, 2, 4, 5 y 8, y en la placa 47 (N = 4) con basura previa en el framebuffer:
sin ella, un caso que pinta de menos pasa si el anterior dejó la imagen.