# Notas del prototipo 45 (CPU con microSD)

Aquí va **solo lo que `build-list` no puede decir**: problemas, observaciones en la placa y
pendientes. El estado de los builds (CURRENT o STALE, timing, suite en placa) se consulta con
`tools\build-list.ps1 --prototypes` y no se repite aquí. Cada entrada lleva fecha, herramienta y
una marca de evidencia: **[placa]**, **[banco]**, **[código]** o **[nota]** (heredado de una nota
anterior, sin recomprobar).

## apio

- **2026-12-21 · [placa]** El cuelgue del *racer* con *billboards* (contadores de 4 bits en
  `cpu_dmem_adapter`) quedó corregido (`2922316`): contadores de 6 bits y un banco que falla sin el
  arreglo. Build `20261221-000206-827955-build`.
- **2026-12-25 · [código]** Margen de `clk_mem` muy justo: 100,2 MHz alcanzados sobre 100 requeridos.
  Cualquier cambio de RTL en la ruta de memoria puede dejarlo sin cerrar.
- **2026-12-25 · [código]** La suite en placa no se ha pasado con este bitstream (`UNTESTED`).

## Diamond

- **2026-12-13 · [placa]** Vídeo en negro (`FRAME_COUNT = 0`). El mismo RTL con apio funciona.
- **2026-12-13 · [placa]** La FIFO de entrada de SERIAL (`byte_fifo` 64×8, RAM distribuida) devolvió
  bytes antiguos con la cuenta correcta, y una vez un `LOAD` MMIO dio error. Causa sin confirmar.
  Ante un fallo raro con Diamond, probar primero el mismo RTL con apio.

## Pendiente

- Comentario desfasado en `instruction_buffer.v` («la CPU no escribe su propio código»): se corrige
  la próxima vez que haya que tocar el RTL, porque cambiarlo deja STALE el bitstream vigente.
  Ver [coherencia-caches.md](../1.isa/coherencia-caches.md).
- `dcache.pending` se decrementa sin saturar (`dcache.v:327`), igual que en el 47. En el 45 no se
  ha visto el cuelgue. Ver las notas del 47.
