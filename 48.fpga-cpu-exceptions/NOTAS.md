# Notas del prototipo 48 (45 + excepciones, CSR, interrupciones y timer)

Aquí va **solo lo que `build-list` no puede decir**: problemas, observaciones en la placa y
pendientes. El estado de los builds (CURRENT o STALE, timing, suite en placa) se consulta con
`tools\build-list.ps1 --prototypes` y no se repite aquí. Cada entrada lleva fecha, herramienta y
una marca de evidencia: **[placa]**, **[banco]**, **[código]** o **[nota]** (heredado de una nota
anterior, sin recomprobar). Diseño: [excepciones-interrupciones.md](../1.isa/excepciones-interrupciones.md).

## apio

- **2026-12-25 · [placa]** Una excepción real funciona: un programa con una división por cero en dos
  llamadas anidadas hace que el manejador guarde el estado y el shell abra la ventana roja con
  `Division by zero (4)`, `EPC`, la instrucción `DIV`, `SP`, `RA` y las direcciones de retorno.
  Build `20261224-224545-939774-build`.
- **2026-12-25 · [placa]** La prueba de `JR` seguido de `BRA` sobre palabras de datos pasa
  (R1 = 0x1234 en 0x00200000 y en 0x01F00000).
- **2026-12-25 · [placa]** La suite en placa pasó 74 de 78. Un fallo se corrigió después. **Tres
  casos que necesitan `make` y el entorno de 32 bits de MSVC no se prepararon** y su resultado no
  quedó registrado: hay que volver a lanzarlos.
- **2026-12-25 · [placa]** Tras una parada por error el monitor deja de responder (`reset` y las
  demás órdenes dan *timeout*): hay que reprogramar la FPGA. Sin investigar si es del RTL del
  monitor o del cliente.

## Diamond

- **2026-12-25 · [placa]** Vídeo en negro; el timing y la suite no lo detectan. El mismo RTL con
  apio sí saca el patrón. **La prueba de `JR` + `BRA` no se ha ejecutado con este bitstream**, y
  habría que hacerlo para saber si el fallo del 49 de Diamond (error 5 al arrancar el shell) también
  aparece aquí.

## Pendiente

- Probar en la placa el temporizador y el controlador de interrupciones (solo hay simulador).
- Modo vectorizado de `TVEC`, NMI para HOME (hay que localizar el pin del botón en la serigrafía de la
  v3.1.8), depuración por hardware (breakpoints por PC, vigilancia de datos, buffer circular de
  saltos) y el bit `exceptions` en `ISA_PROFILE`. Todo diseñado, nada implementado.
- Comentario desfasado en `instruction_buffer.v`; se corrige cuando haya que tocar el RTL.
