# mini-gl: rendimiento en MiniGPU

## Estado (17-dic-2026, placa 45, FP32 EXT ROP)

| | fps | Notas |
|---|---|---|
| `racer` | 20,6 | al principio 17,6 |
| `buildings` | 27,1 | 16,5 sin EXT ni ROP; medido antes de los últimos cambios |

En `racer`, unas 1,17 M de instrucciones y 2,45 M de ciclos por frame.

| Instrucciones | % | | Ciclos en la placa | % |
|---|---|---|---|---|
| Rasterizador | 40 | | Ejecutar instrucciones | 48 |
| Vértices y bucle de triángulos | 28 | | Esperar `MUL`/`DIV`/`float` | 25 |
| 2D (`rect`, texto, lotes) | 8 | | `EX` con memoria o MMIO | 7 |
| Preparar triángulos | 7 | | Saltos | 6 |
| Recorte | 6 | | `ID` vacío y dependencias | 5,5 |
| Resto (comandos, matrices, juego) | 12 | | Sin explicar | 8,5 |

La memoria no es el problema: búfer de instrucciones 99,9 % de aciertos, D-cache 98 %.

## Pendiente

### Medir

- **Contadores para el ROP** (hoy no hay): ciclos esperando en `ROPSUBMIT` (cola llena), en `ROPSUBMIT.F`
  (`STORE` pendientes) y en `ROPWAIT`. Se sospecha que son el 8,5 % sin explicar; sin comprobar.
- Medir `buildings` en la placa con el estado actual.

### Software (ganancias de un 1-2 % cada una)

- `CONFIG` parcial en `mgr_fragment_rop_begin`: si destino y modo no cambian, mandar solo color y Z
  (`P4`-`P7`; `P5` hay que reenviarlo porque los `SPAN` lo cambian). Pide una variante corta de
  `rop_submit_config_fenced`, que hoy manda los diez valores. Estimado ~1,5 %.
- Integrar `raster` (`draw.c`), que es casi solo una llamada intermedia. ~0,5 % estimado.

### Hardware

- **CPU que no pare en `FADD`/`FSUB`/`FMUL`** (idea, sin empezar). La unidad FP32 admite una por ciclo, pero
  `EX` espera el resultado. Emitir en orden y marcar cada registro como "pendiente": solo espera quien lo usa.
  `FDIV` seguiría ocupando la unidad entera.
  - Estimado por simulación de bloques (latencia 4 supuesta): ~5 % de los ciclos; con mini-opt reordenando,
    ~6 %; sin reutilizar registros, ~7 % (máximo teórico).
- **Rasterizador de triángulos en el ROP** (ver abajo).

### mini-opt

- Fundir copias en general (hoy solo las de variables que suben con `promote`) o renombrar temporales.

## Rasterizador por hardware (idea, sin empezar)

- Operación nueva: `ROPSUBMIT TRIANGLE` (la op 6 está libre, `isa.md` §7.5), delante del motor `SPAN`.
- Por triángulo: 3 vértices en 1/16 de píxel, rectángulo de recorte, plano de Z (Z inicial, dZ/dx, dZ/dy) y
  color. Bases, strides y modo vienen de `CONFIG`.
- Dos piezas separadas:
  - **Recorredor:** por fila da (`y`, `xi`, `xf`, último del triángulo), con valid/ready.
  - **Troceador** (solo con GPU): convierte los tramos en bloques con máscara (8x1; 4x2 si hay mipmaps).
- Recorrido sin divisiones: avanzar `xi`/`xf` píxel a píxel desde la fila anterior.
- Orden: primero en el simulador, comparando con el rasterizador de CPU, con la misma regla de relleno. Coste
  en FPGA sin estimar.
- Como la Voodoo 1: la CPU prepara los gradientes y el chip recorre.

## Ideas habladas, sin decidir

- Sufijos del ROP ortogonales: `ROPSUBMIT.W` (espera mis escrituras, hoy `.F`) y `ROPWAIT.D` (invalida mi
  D-cache, hoy `INV`). La codificación no cambia.
- Invalidación por hardware al terminar un trabajo grande (GPU, DMA, escritura del monitor), antes de marcar
  `DONE`. El ROP seguiría siendo explícito, porque manda cientos de trabajos por frame. Cierra el hueco de
  coherencia del DMA.
- Forzar el inline de una función en ensamblador (sin hacer ni probar).
- `#pragma miniopt inline f in g` (integrar solo en quien convenga).

## Hecho

### Librería

- Relleno de líneas con el ROP; `mgr_fragment_rop_span` en C con intrínsecos y `#pragma miniopt inline`.
- `rect()` grandes rellenados por el ROP.
- Rasterizador: preparación fuera del bucle de filas (9842658) y ancho calculado una vez por triángulo
  (`span_max`); estadística de fragmentos apagada en MiniGPU (`STATS=1` la enciende).
- `mgr_round` corto (`FADD` + `FTOI`) en las llamadas calientes.
- `draw_indexed`: los dos bucles de tres vértices desenrollados (`REPEAT3`).
- Recorte: `dist` sin `switch`, una distancia por vértice, sin `%`, outcodes pasados desde `draw.c`
  (`racer` -2,6 % de instrucciones).
- Integradas `mgr_outcode`, `mgr_transform_at` y `mgl_mat4_transform_point`.
- `racer` ponía los árboles distinto en host y MiniGPU: varios `rnd()` como argumentos de una misma llamada, y
  C no fija el orden en que se evalúan (9152f2f).

### mini-lcc y mini-opt

- Intrínsecos del ROP.
- `#pragma miniopt inline`, también entre ficheros; `forceinline` quita el marco de la función que copia.
- `deadstores`: escrituras a locales que nadie lee. Con ello se recuperaron los fps que se perdían frente a la
  macro (5º argumento por pila y otro reparto de lcc).
- `promote`: variables de pila de un bucle a registros libres, con las copias fundidas, guardando alrededor de
  cada `JAL` y usando los R16-R29 sobrantes; `__cold_mark` / `MINI_COLD()` marca los caminos raros.
- `licm`: no saca lo de los caminos fríos y prioriza por frecuencia; `licmkept` usa los R16-R29 que sobran.
- `copyprop` + `dce` tras `licmkept`.
- `romconst`: las constantes `float` pasan a inmediatos.
- Volcado por pasada: `MINI_OPT_DUMP=función`.

## Probado y descartado (no repetir)

- **Quitar las `DIV` por fila del rasterizador** (17-dic-2026, placa 45, FP32 EXT ROP, sobre bc3e676). Mismos
  píxeles, pero más lento: el estado de las aristas no cabe en registros y acaba en la pila.
  - Cociente y resto por arista: `buildings` 26,20 -> 24,31 fps (+18 % instr), `racer` 18,50 -> 17,70 (+9 %).
  - Caminar desde la fila anterior: `buildings` -> 23,63 fps (+16 % instr), `racer` -> 17,49 (+10 %).
  - Solo volver a intentarlo con muchos más registros libres, o en hardware.
- Renombrado o ejecución fuera de orden en la CPU: es casi otra CPU para ganar poco más que emitir sin parar.

## Referencia: el reparto al principio

Antes de usar el ROP, rellenar píxeles (`mgr_fragment_span`, 34 %) y preparar triángulos
(`mgr_raster_triangle_area`, 31 %) sumaban casi dos tercios. `mgr_raster_triangle_area` (598.000 instr, 32 %):

- Preparar cada triángulo (390 instr): unas 150.000 en total.
- Recorrer filas (5.842): unas 450.000, cerca de 75 por fila, con muchas variables leídas y guardadas en la pila.
  - En registro: `x0`, `lo`, `hi`, `w0`-`w2`, `step0`-`step2`, `start`, `x`, `y`, `depth_row`, `covered`,
    `incremental`, `row1`, `row2`.
  - En la pila: `row0`, `depth_dx`, `depth_dy`, `x1`, `y1`, `f` y `zi`.
- Divisiones: unas 14.000 por frame, para saber dónde empieza y acaba cada fila.
