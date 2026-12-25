# Notas del prototipo 47 (CPU + GPU segmentada de 4 carriles)

Aquí va **solo lo que `build-list` no puede decir**: problemas, observaciones en la placa y
pendientes. El estado de los builds (CURRENT o STALE, timing, suite en placa) se consulta con
`tools\build-list.ps1 --prototypes` y no se repite aquí. Cada entrada lleva fecha, herramienta y
una marca de evidencia: **[placa]**, **[banco]**, **[código]** o **[nota]** (heredado de una nota
anterior, sin recomprobar).

## Problema abierto: cuelgue con `dcache.pending = 7`

- **2026-12-20 · [placa, nota]** La CPU se cuelga con todas las peticiones respondidas y el adaptador
  libre, pero `pending = 7` (−1 en 3 bits), así que ningún `LOAD` se acepta. Ya vale 7 nada más
  configurar la FPGA, con la CPU parada: el adaptador hace una lectura a 0 que la dcache no cuenta.
- Depende del bitstream: con el mismo RTL unos cuelgan y otros no. Se descartaron el GSR y los
  cruces entre relojes (≤ 3,2 ns). Añadir un indicador dentro de la dcache hizo que no se colgara,
  así que cualquier diagnóstico mueve la colocación.
- **Decisión:** no poner parches que lo oculten (p. ej. saturar `pending`). Solo instrumentación
  para diagnosticar. La dcache es idéntica en 38, 42, 44, 45, 48 y 49.

## apio

- Nunca construido.

## Diamond

- **2026-12-21 · [código]** El registro de build figura como `RUNNING` y no cierra `clk_mem`
  (98,8 / 100 MHz). No queda ningún proceso de Diamond vivo, así que parece un registro huérfano.

## Corregido

- **2026-12-20 · [código]** `gpu_sm` ya no se interbloquea si un warp salta con un `LOAD` pendiente
  (`x_control_capture`, `3c0ec63`). Era la causa del *timeout* de `race/rotate-c`.
- **2026-12-21 · [banco]** Contadores del adaptador de memoria ampliados a 6 bits (`2922316`).

## Pendiente

- **Hueco GPU → CPU [código]:** nada invalida la D-cache de la CPU cuando acaba un kernel de GPU
  (`top.v:439`; `gpu_run` tampoco lo hace). Si la CPU tiene en cache líneas del búfer que escribió la
  GPU, lee datos viejos. No probado en la placa. Ver
  [coherencia-caches.md](../1.isa/coherencia-caches.md).
- Comentario desfasado en `instruction_buffer.v`; se corrige cuando haya que tocar el RTL.
