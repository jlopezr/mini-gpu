# Estado de los prototipos

Este documento es un **índice**. No repite lo que ya dice la herramienta ni lo que dice cada
prototipo:

| Quiero saber... | Dónde mirar |
|---|---|
| Si el bitstream está al día, el timing, las frecuencias y cuántos casos pasa la suite en la placa | `tools\build-list.ps1 --prototypes` (una fila por prototipo y herramienta) |
| Qué hace cada prototipo y su mapa de direcciones | [resumen-prototipos.md](resumen-prototipos.md) (de noviembre) |
| Problemas, observaciones en la placa y pendientes de un prototipo | El `NOTAS.md` de su carpeta |
| Diseño de excepciones, interrupciones y timer | [excepciones-interrupciones.md](../1.isa/excepciones-interrupciones.md) |
| Coherencia de las caches y la propuesta de `FENCE` | [coherencia-caches.md](../1.isa/coherencia-caches.md) |

`build-list` no puede decir lo que el timing y la suite no ven (por ejemplo, un bitstream de
Diamond con timing correcto que deja el HDMI en negro). Eso va en los `NOTAS.md`.

## Prototipos con notas

| Prototipo | Notas | Resumen |
|---|---|---|
| 45 | [NOTAS.md](../45.fpga-cpu-sd/NOTAS.md) | Con Diamond: vídeo en negro y una FIFO de la UART que devolvió bytes antiguos. Con apio: margen justo de `clk_mem`. |
| 47 | [NOTAS.md](../47.fpga-cpu-gpu-pipelined-lanes4/NOTAS.md) | Cuelgue abierto por `dcache.pending`, que depende de la colocación. |
| 48 | [NOTAS.md](../48.fpga-cpu-exceptions/NOTAS.md) | Excepciones probadas en la placa con apio. Diamond con vídeo en negro. |
| 49 | [NOTAS.md](../49.fpga-cpu-exceptions-gpu/NOTAS.md) | Con Diamond: vídeo en negro y el shell no arranca. Con apio: sin probar. |

Los demás prototipos no tienen notas porque no hay nada que anotar más allá de la tabla. Al
añadir un `NOTAS.md`, enlazarlo aquí.

## Reglas para escribir notas

- Una entrada lleva **fecha**, **herramienta** (apio o Diamond) y una marca de evidencia:
  **[placa]** observado en la ULX3S, **[banco]** reproducido en simulación o banco de RTL,
  **[código]** leído en el código sin ejecutarlo, **[nota]** heredado de una nota anterior sin
  recomprobar.
- No copiar el estado de los builds ni los resultados de la suite: se quedan viejos. Si hace falta
  citar un build concreto, poner su identificador de `reports/`.
- Un `.md` no marca el bitstream como STALE ni estropea un barrido (solo cuentan `*.v`, `*.sv`,
  `*.vh`, `*.lpf`, `*.ini`, `*.ps1`, `*.py`, `sim/*.vh`, `fonts/*.hex` y `diamond-constraints.txt`,
  y solo en la raíz del prototipo), así que se pueden editar durante una síntesis.

## Huecos de diseño que afectan a varios prototipos

| Hueco | Dónde | Detalle |
|---|---|---|
| **La D-cache no se invalida al acabar un kernel de GPU.** Solo se invalida con `cpu_halted` y `ROPWAIT INV`, y `gpu_run` no lo hace. | 47 y 49 | [código]. No probado en la placa. |
| **Marca de trama de `/pc` sin escape.** `0x1C 'F'` va en el mismo canal que el texto; un programa que imprima esos dos bytes confunde al servicio de ficheros. | 45, 48 y 49 | [código]. Propuesta barata: validar operación, longitud y tiempo antes de aceptar la trama. |
| **La I-cache solo se invalida con `reset` o al parar la CPU.** Cargar un programa exige un «trineo» de 2048 instrucciones. | 38 a 49 | Propuesta: `FENCE`. |
| **Comentario desfasado** en `instruction_buffer.v`. Corregido en 38, 42 y 44. | Pendiente en 45, 47, 48 y 49 | Corregirlo cuando haya que tocar su RTL por otro motivo. |
| **Diamond deja el HDMI en negro** con timing correcto. | 45 (13-dic), 48 y 49 | [placa]. Para pruebas con vídeo, usar bitstreams de apio. |
| **Tras una parada por error el monitor deja de responder.** | 48 y 49 | [placa]. Sin investigar si es del RTL o del cliente. |

Los problemas de un solo prototipo (cuelgue del 47, arranque del shell del 49 con Diamond) están
en su `NOTAS.md`.

## Pendientes de RTL

| Pendiente | Prototipos |
|---|---|
| Diagnosticar el cuelgue de `dcache.pending` sin ocultarlo | 47 y herederos |
| `FENCE` con indicadores `I`, `D` y `W` (`type = 6` de la familia `0x3E`) | nuevo |
| Modo vectorizado de `TVEC` | 48 y 49 |
| NMI para HOME (localizar el pin del botón en la serigrafía de la v3.1.8) | 48 y 49 |
| Depuración por hardware: breakpoints por PC, vigilancia de datos, buffer circular de saltos | 48 y 49 |
| Bit `exceptions` en `ISA_PROFILE` | 48 y 49 |
| Probar en la placa el temporizador y el controlador de interrupciones | 48 y 49 |
