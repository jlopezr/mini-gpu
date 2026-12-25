# Notas del prototipo 49 (48 + GPU de 4 carriles del 47)

Aquí va **solo lo que `build-list` no puede decir**: problemas, observaciones en la placa y
pendientes. El estado de los builds (CURRENT o STALE, timing, suite en placa) se consulta con
`tools\build-list.ps1 --prototypes` y no se repite aquí. Cada entrada lleva fecha, herramienta y
una marca de evidencia: **[placa]**, **[banco]**, **[código]** o **[nota]** (heredado de una nota
anterior, sin recomprobar). Las notas del [48](../48.fpga-cpu-exceptions/NOTAS.md) y del
[47](../47.fpga-cpu-gpu-pipelined-lanes4/NOTAS.md) también valen aquí.

## Diamond

- **2026-12-25 · [placa]** Vídeo en negro, aunque el timing pasa (informe
  `20261225-002321-699580-diamond`: 63.723 LUT4, el 76 %, 67 BRAM, holgura de setup +0,428 ns).
- **2026-12-25 · [placa]** **El shell no arranca:** la CPU se para con error 5 (codificación
  inválida) en `pc = 0x01F00008`, justo tras un `BRA` que salta sobre una firma de texto. La palabra
  que hay ahí es un `ADDI` legal, así que **no se explica por la codificación**. El mismo RTL (el del
  48) pasa esa prueba con apio, y el 45 con apio también: apunta al bitstream de Diamond
  (inicialización o memoria mal ajustada), no a la lógica.

## apio

- **2026-12-25 · [código]** Build `20261225-002321-477176-build` en marcha al escribir esto
  (nextpnr colocando). **Sin probar en la placa.**

## Pendiente

1. Cuando acabe el build de apio: cargarlo (`board-upload -p 49 -t apio -y`), comprobar el vídeo, el
   arranque del shell y la prueba de `JR` + `BRA`.
2. **Hueco GPU → CPU [código]:** nada invalida la D-cache al acabar un kernel de GPU
   (`top.v:453`). Ver [coherencia-caches.md](../1.isa/coherencia-caches.md). No probado en placa.
3. Comentario desfasado en `instruction_buffer.v`; se corrige cuando haya que tocar el RTL.
