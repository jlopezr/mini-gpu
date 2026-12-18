# gpu-mandelbrot-packed-lanes

El mismo kernel que [`mandelbrot-packed`](../mandelbrot-packed/README.md) y la misma
imagen (`expected.bin` es el suyo), pero **independiente del número de lanes**.

| | `mandelbrot-packed` | `mandelbrot-packed-lanes` |
|---|---|---|
| Hilos | 64 fijos (8 warps × 8 lanes) | 8 × N, con N lanes por warp |
| Paso del bucle | `ADDI R11, R11, 64` | `8 * N`, con N de `GETARG` |
| Necesita | `mul_div` | `mul_div` y `gpu_ids` |
| Placas | las de GPU sola, con 8 lanes | solo las que tienen `GETARG`: entre las de GPU sola, `smpipe`; entre las de CPU+GPU, la 47 (las 36 y 37 no las he comprobado) |

Un kernel no puede saber N: `GETTID` da `warp * N + lane`, y N no sale de ahí. El caso
se lo pasa por `GETARG`: `warps.json` pone `"arg": "$NUM_LANES"` en cada warp y
se sustituye (`resolve_lanes`, en `tools/lane_markers.py`): con el
`warp_size` del caso en los simuladores y en la GPU sola, y con el `NUM_LANES` de
`GPU_CAPS` en la placa (`fpga-sys`). Es un truco de test: un kernel de producción
recibe su geometría del lanzador, como hace `gpu_run` con su bloque de argumentos.

El mismo mecanismo (que también entienden `configure_warps` del simulador y `minigpu_sim.py --config`) da `"active_mask": "$ALL_LANES_MASK"`, que vale `(1 << N) - 1`: la
máscara de «todas las lanes que hay». Un `255` solo vale con 8 lanes, porque poner a 1
en `ACTIVE` una lane que no existe es un error de MMIO (`mmio.md` §14.2).

Hay dos casos y no uno porque `gpu_ids` no existe en las placas de GPU sola (12, 14, 17,
22), y `mandelbrot-packed` se escribió justo para correr en ellas. Exigir `gpu_ids`
al original lo habría omitido ahí.

Las vueltas son exactas, sin cola divergente, si `8 * N` divide a 19200:
N = 1, 2, 3, 4, 5, 6 u 8. **N = 7 no vale** (56 no divide a 19200).