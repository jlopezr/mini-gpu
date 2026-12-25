# Excepciones, interrupciones y depuración por hardware en MiniCPU

**Estado:** borrador de diseño, 24-dic-2026. Parte del documento
`diseno_interrupciones_risc.md` del autor y lo corrige con lo que hace hoy
`45.fpga-cpu-sd/cpu.v`. Nada de esto está implementado ni forma parte aún de
[isa.md](isa.md) ni de [mmio.md](mmio.md). El destino es un prototipo nuevo, el
**48**, copiado del 45 (CPU escalar, SD, vídeo, audio; sin GPU).

El apéndice A contiene el texto propuesto para `isa.md`. El apéndice B lista lo
que cambia respecto al documento original.

---

## 1. Decisiones tomadas

| Tema | Decisión |
|---|---|
| Acceso a los registros de sistema | **Instrucciones CSR nuevas** (`CSRR`, `CSRW`, `CSRRW`), no MMIO. |
| Dónde se codifican | **Familia en el opcode `0x3E`** (hoy `TRAP`), con un campo `type`. No se gasta ningún opcode primario. |
| Excepción sin manejador instalado | **La CPU se para con error, como hoy.** Las excepciones solo se toman con `STATUS.EE = 1`, y `EE` vale 0 tras el reset. |
| Fallo dentro de un manejador | **Doble fallo: para con error** (el mecanismo que ya existe). |
| Escrituras *posted* | **No hace falta tratarlas como caso aparte:** solo se envían así las escrituras a SDRAM, que no pueden fallar (§5.2). |
| Errores de otros maestros (vídeo, audio, ROP) | Se reúnen en un registro `MASTER_ERR` del controlador, con una fuente de interrupción (§5.5). |
| Líneas de interrupción | **Una línea IRQ hacia la CPU, un controlador MMIO de 32 fuentes, más la NMI.** |
| NMI | Botón **HOME** en `BTN_FIRE2` (pin `T1`), con vector fijo. |
| Alcance del primer prototipo | Excepciones precisas, `ERET`, IRQ con controlador y timer, NMI y depuración por hardware. |
| Orden de trabajo | Especificación, simulador con pruebas y después RTL del 48. |

---

## 2. Lo que ya hace la CPU del 45

Resumen de lo comprobado en `cpu.v`. Sobre esto se apoya el diseño.

- **Cinco etapas en orden:** IF (con una cola de cuatro entradas y predictor de saltos),
  ID, EX, MEM y WB.
- **Los fallos viajan marcados hasta WB.** Un opcode o una codificación inválidos se
  detectan en ID, la división por cero en EX, y un acceso desalineado en ID. El error
  de bus de una carga llega a MEM. Todos se convierten en `wb_error` y se atienden en
  WB, **en orden de programa**.
- **`ctl_fault` vacía el pipeline.** Con `wb_valid && wb_error` se anula todo lo más
  joven, `architectural_pc` pasa a ser `wb_pc` y la CPU para. Las instrucciones
  anteriores ya habían retirado.
- **Nada posterior llega a memoria.** El propio `cpu.v` indica que un acceso más
  joven no empieza mientras WB tiene una instrucción que para la máquina.
- **`STEP` ya es una frontera de interrupción.** Retira exactamente una instrucción
  y vacía lo posterior (`ctl_retire_stop`). Una IRQ es ese mismo punto con un salto
  al vector en vez de parar.
- **Solo son *posted* las escrituras a SDRAM** (`mem_result[31:25] == 0`, los
  primeros 32 MiB). El adaptador las toma en su búfer de combinación y, según
  `cpu.v`, ya no puede hacerlas fallar. Una escritura a **MMIO o a una dirección
  fuera de la SDRAM espera su respuesta**, y su error lleva el PC del `STORE`:
  es preciso hoy. El término `!mem_posted && dmem_error` solo descarta el error de
  las escrituras *posted*.
- **Los códigos de error ya existen:** 1 opcode inválido, 2 acceso a memoria,
  3 `TRAP`, 4 división por cero, 5 codificación inválida, 7 ROP.

[mmio.md](mmio.md) ya reserva `TIMER` en `0x80300000`, `INTERRUPT CONTROLLER` en
`0x80400000` y `CPU DEBUG` en `0x81020000`. Además dice que una futura arquitectura
de excepciones podrá convertir `ACCESS_FAULT` y `ALIGNMENT_FAULT` en traps (§4.3).

---

## 3. Registros de sistema (CSR)

Se acceden solo con `CSRR`, `CSRW` y `CSRRW`. Hay un único nivel de privilegio.
Un número de CSR no definido produce `ERROR_INVALID_ENCODING` (excepción o parada,
según `EE`).

| CSR | Nombre | Función |
|---:|---|---|
| `0x000` | `STATUS` | Estado general (ver abajo). |
| `0x001` | `EPC` | PC de retorno. **Escribible**, para que el manejador pueda avanzarlo. |
| `0x002` | `CAUSE` | Causa. El bit 31 distingue interrupción (1) de excepción (0). |
| `0x003` | `TVEC` | Dirección del manejador, alineada a palabra. |
| `0x004` | `BADADDR` | Dirección que provocó un fallo de memoria o saltó una vigilancia. |
| `0x005` | `IRQ_MASK` | Máscara de líneas IRQ de la CPU (un bit hoy; el RTL es parametrizable). |
| `0x006` | `SCRATCH` | Registro libre del manejador. Con `CSRRW` permite intercambiarlo por un registro general. |
| `0x010` | `NMI_EPC` | PC de retorno de la NMI. |
| `0x011` | `NMI_SCRATCH` | Como `SCRATCH`, para la NMI. |

**`STATUS`:**

| Bit | Campo | Significado |
|---:|---|---|
| 0 | `IE` | Habilitación global de IRQ normales. |
| 1 | `PIE` | Valor anterior de `IE`, guardado al entrar. |
| 2 | `EE` | Excepciones habilitadas. 0 tras el reset: el comportamiento es el actual (parar con error). |
| 3 | `IN_EXC` | Dentro de un manejador (puesto al entrar, borrado por `ERET`). Detecta el doble fallo. |

Los demás bits son reservados y se leen como cero. Escribir un reservado no cambia nada.

`SCRATCH` y `CSRRW` resuelven el problema de que el hardware guarda un contexto
mínimo y no hay registros bancados: el manejador intercambia un registro general
con `SCRATCH` y ya tiene uno libre con el que cargar la dirección de su pila.

**Cuándo se ejecuta un CSR.** `CSRR` y `CSRW` se ejecutan **al retirar** (en WB), en
orden y sin especulación. Un `CSRW` a `STATUS` que activa `IE` tiene efecto tras
retirar. Una IRQ pendiente se acepta en la frontera siguiente a esa instrucción, y no
antes ni entre dos instrucciones.

---

## 4. Entrada y retorno

**Entrada** (excepción síncrona, con `STATUS.EE = 1`):

```text
EPC            <- PC de retorno (ver la tabla de abajo)
CAUSE          <- causa
BADADDR        <- dirección implicada, si la hay
STATUS.PIE     <- STATUS.IE
STATUS.IE      <- 0
STATUS.IN_EXC  <- 1
PC             <- TVEC
```

**Entrada de IRQ:** igual, con `CAUSE = 0x80000000 | línea` y `EPC` igual a la
siguiente instrucción por ejecutar.

**Retorno, `ERET`:**

```text
STATUS.IE      <- STATUS.PIE
STATUS.IN_EXC  <- 0
PC             <- EPC
```

`IE` y `PC` cambian a la vez. Por eso `ERET` es una instrucción y no basta con un
`JR`: entre las dos operaciones podría colarse otra interrupción.

**Valor de `EPC`:**

| Origen | `EPC` |
|---|---|
| Fallo (opcode, codificación, memoria, división por cero) | La instrucción que falló. |
| `TRAP` | La propia instrucción. |
| `BREAK` | La propia instrucción. El manejador suma 4 a `EPC` para saltársela. |
| Punto de parada por PC | La instrucción antes de ejecutarla. |
| Vigilancia de datos y paso a paso | La instrucción siguiente a la que accedió. |
| IRQ y NMI | La siguiente instrucción por ejecutar. |

**Doble fallo.** Una excepción síncrona con `IN_EXC = 1` no se toma. La CPU para con
error, como hoy, con el código de la segunda causa. `EPC` y `CAUSE` conservan los
valores de la primera, para que se vea qué se estaba atendiendo. La NMI no cuenta como
doble fallo porque tiene registros propios (§7).

**Sin manejador instalado.** Con `EE = 0`, todo fallo se comporta como hoy: la CPU
para con `error` y su código, sin tocar `EPC`, `CAUSE` ni el resto. Los programas
actuales no cambian.

---

## 5. Excepciones precisas

### 5.1 Qué es preciso

| Causa | Código | ¿Precisa? | Dónde se detecta |
|---|---:|---|---|
| Opcode inválido | 1 | Sí | ID |
| Acceso desalineado | 2 | Sí | ID |
| Error de bus en una **carga** | 2 | Sí | MEM, vuelve marcado a WB |
| Error de bus en una escritura a **MMIO o fuera de la SDRAM** | 2 | Sí | MEM (la escritura espera su respuesta) |
| `TRAP` explícito | 3 | Sí | ID |
| División por cero | 4 | Sí | EX |
| Codificación inválida, CSR inexistente | 5 | Sí | ID |
| `BREAK` | 8 | Sí | ID |
| Punto de parada por PC | 9 | Sí | ID (marca la instrucción) |
| Vigilancia de datos | 10 | Sí, **después** del acceso | MEM |
| Errores de la ROP | 7 | **No en esta versión** | ver §5.3 |

Todas las precisas siguen el mecanismo que la CPU ya usa para parar: la instrucción
lleva su marca hasta WB y allí se vacía lo posterior. Al activar `EE`, ese mismo
punto carga `EPC`, `CAUSE` y `BADADDR`, y redirige la búsqueda al vector.

### 5.2 Escrituras *posted*

Una escritura *posted* se da por hecha cuando el adaptador la acepta, antes de que
llegue a la memoria. Un error posterior no se podría atribuir a su instrucción.
Lo que importa es **cuándo puede fallar una escritura así**, y según el RTL del 45
casi nunca:

- Solo se envían como *posted* las escrituras a SDRAM (`mem_result[31:25] == 0`, los
  primeros 32 MiB, `SDRAM_SIZE_BYTES` en `cpu_dmem_adapter.v`). **Esa memoria existe
  entera**, así que ninguna dirección de ese rango falla por inexistente.
- Una escritura a una dirección que no es SDRAM ni MMIO recibe el error en cuanto el
  adaptador ve la dirección (`!address_in_sdram`). **No es *posted***: espera su
  respuesta y el error llega a WB con el PC del `STORE`. Es preciso.
- Una escritura a MMIO tampoco es *posted* y falla igual, de forma precisa.
- Las desalineadas se detectan en ID y no llegan a memoria.

Quedan dos casos en los que una escritura *posted* podría fallar sin que nadie lo vea.
Ninguno es alcanzable por un programa:

1. **SDRAM sin inicializar** (`!init_done`). El adaptador contestaría con error y esa
   respuesta se descarta (`mem_drop`). No ocurre en la práctica: el programa se carga
   por el monitor, que necesita la SDRAM inicializada, antes de que la CPU arranque.
2. **Error en la malla de memoria o en el controlador SDRAM.** Revisado en
   `memory_fabric_fifo_6.v`: la malla marca un comando como error solo si la dirección
   es `>= SDRAM_SIZE_BYTES` o no está alineada a 16 bytes (`cmd_error`). El adaptador
   solo manda a la malla direcciones de SDRAM ya comprobadas (`address_in_sdram`) y
   alineadas a línea cuando vacía el búfer de escritura. El controlador
   `sdram_controller_128.v` no genera errores de respuesta; sus `$error` son
   aserciones de simulación. **Una escritura de la CPU no puede provocar ese error.**
   Otros maestros (ROP, DMA de vídeo y audio, monitor) sí podrían, pero no son
   instrucciones de la CPU.

`dcache.v` no cambia nada: es *write-through*, las escrituras a SDRAM pasan directas
al adaptador y su `cpu_error` es el `mem_error` del adaptador sin filtrar.

**Conclusión.** Todo error de memoria que una instrucción de la CPU puede provocar es
**preciso** en el 45: desalineado (ID), dirección sin dispositivo y MMIO (la escritura
espera), cargas (MEM). Las únicas escrituras *posted* son las de SDRAM, que no fallan.
Por eso:

- **No hace falta una excepción asíncrona** ni un bit que fuerce escrituras síncronas,
  ni un CSR para este caso.
- **Si alguien cambia el adaptador** y una escritura *posted* pudiera fallar, el RTL
  tendría que mirar el `dmem_error` de las respuestas que `mem_drop` descarta y
  anotarlo en el registro `MASTER_ERR` del controlador (§5.5, bit de la CPU).

### 5.3 ROP

Los comandos de la ROP ya pueden haber ejecutado parte de su efecto cuando se
detecta el error. En esta versión `ERROR_ROP` y los errores de codificación de la ROP
**siguen parando la CPU con error**, incluso con `EE = 1`. Se revisará cuando haya
un caso de uso.

### 5.4 Lecturas con efectos secundarios

Una carga a un registro MMIO con efecto (sacar un byte de la cola serie, por ejemplo)
ocurre en MEM. Como ninguna instrucción más joven empieza su acceso mientras WB tiene
una que para la máquina, una excepción o una IRQ nunca deja una lectura con efecto
ejecutada a medias para una instrucción anulada. La carga que ya terminó en MEM
retira o es la que falló.

### 5.5 Errores de los demás maestros

La malla de memoria atiende, además de la CPU, al vídeo, al DMA de audio, a la ROP y
al monitor. **Ninguno genera una excepción de CPU**, y hoy dos de los cuatro no
pueden avisar de un error. Estado en el 45 (revisado en el RTL):

| Maestro | Qué hace con un error de la malla | ¿Lo ve el software? |
|---|---|---|
| Monitor (`monitor_mem_adapter_128.v`) | Devuelve `mem_error` y el monitor rechaza la transacción (código `0x02`). | Sí, el monitor |
| ROP (`rop_core.v`) | Anota un error pegajoso (`failed`), que `cpu.v` convierte en `ERROR_ROP` en el siguiente `ROPWAIT`. | Sí, asíncrono, en el `WAIT` |
| DMA de audio (`audio_dma.v`) | Cuenta el error en `errors` y sigue. **Nadie lee ese contador:** `audio_dma_errors` solo se declara y se conecta en `top.v`; `audio_mmio.v` no lo expone. | **No** |
| Vídeo (`video_line_source_burst.v`) | Declara `rsp_error` y **lo ignora**. | **No** |

El anillo de audio de Doom, alineado a 8 bytes en vez de 16, es el caso que lo
habría delatado. La malla marca como error toda dirección con `intake_addr[3:0] != 0`,
y el cursor de lectura de audio se quedaba en 0 con los *underruns* subiendo, que es lo
que se observó. No comprobé que `errors` contara en aquel momento, pero un contador
legible lo habría confirmado en segundos.

**Propuesta para el 48:**

- Registro `MASTER_ERR` en el controlador de interrupciones (§6.2): un bit por maestro
  no CPU (0 vídeo, 1 audio, 2 ROP), con la regla de captura y borrado de los eventos.
- La fuente 2 del controlador pasa a ser `MASTER_ERROR` y se activa con cualquiera
  de esos bits.
- El bloque AUDIO expone el contador `errors` en un registro nuevo (`ERRORS`, offset por
  decidir) y lo suma al bit 1 de `MASTER_ERR`.
- El vídeo deja de ignorar `rsp_error`: lo anota en el bit 0 y sigue pintando.

---

## 6. Interrupciones

### 6.1 Aceptación

La CPU acepta una IRQ en la frontera de retirada, con la misma condición que usa
`STEP`:

```text
IRQ_ACEPTADA = STATUS.IE && IRQ_LINEA && (IRQ_MASK[0] == 1) && !IN_EXC
```

`!IN_EXC` impide anidar IRQ dentro de un manejador. Se puede anidar a mano activando
`IE` explícitamente, siempre que el manejador haya guardado `EPC` y `STATUS`.

### 6.2 Controlador MMIO: `0x80400000`

Un controlador de **32 fuentes** y una salida hacia la CPU.

| Offset | Registro | Acceso | Función |
|---:|---|---|---|
| `+0x00` | `PENDING` | R / W1C | Eventos pendientes, un bit por fuente. |
| `+0x04` | `ENABLE` | R/W | Habilitación individual. |
| `+0x08` | `ACTIVE` | R | `PENDING & ENABLE`. |
| `+0x0C` | `CLAIM` | R | Número de la fuente activa de menor índice, o `0xFFFFFFFF`. |
| `+0x10` | `MASTER_ERR` | R / W1C | Error de un maestro de la malla distinto de la CPU: bit 0 vídeo, bit 1 audio, bit 2 ROP (§5.5). |

```text
IRQ_LINEA = |(PENDING & ENABLE)
```

- **Fuentes de evento** (`TIMER`, `VBLANK`, `BUS_ERROR`): se capturan aunque estén
  deshabilitadas y se borran escribiendo un 1 (W1C). Si llega un evento en el mismo
  ciclo en que se borra su bit, **gana la captura**:
  `PENDING_next = (PENDING & ~CLEAR) | NUEVOS`.
- **Fuentes de nivel** (`SERIAL_RX`, `INPUT`, `AUDIO_LOW`): su bit refleja la señal del
  periférico y escribir un 1 no tiene efecto. El manejador debe eliminar la causa en
  el propio periférico (vaciar la cola, rellenar el anillo).

| Fuente | Tipo | Origen |
|---:|---|---|
| 0 | evento | `TIMER` (§6.3) |
| 1 | evento | `VBLANK`: fin de frame de vídeo (`FRAME_COUNT` incrementa) |
| 2 | evento | `MASTER_ERROR`: algún bit de `MASTER_ERR` (§5.5) |
| 3 | nivel | `SERIAL_RX`: hay datos en la cola serie |
| 4 | nivel | `INPUT`: hay eventos de teclado o ratón |
| 5 | nivel | `AUDIO_LOW`: el anillo de audio está bajo (abajo) |
| 6–31 | — | Reservadas |

**`AUDIO_LOW` y `LOW_WATER`.** «Bajo» necesita un umbral, y lo fija el software con un
registro nuevo del bloque de audio, `LOW_WATER` (`0x80700044`, R/W, 32 bits). Se mide
en **frames**, la misma unidad que los cursores del anillo (un frame son 4 bytes de
audio estéreo):

```
AUDIO_LOW = AUDIO_CTRL.ENABLE && LOW_WATER != 0 && (WRITE_CURSOR - READ_CURSOR) < LOW_WATER
```

- `LOW_WATER = 0` (reset) desactiva la fuente: el comportamiento de hoy.
- Es un nivel, así que baja solo cuando el manejador escribe audio suficiente para que
  `WRITE_CURSOR - READ_CURSOR` alcance `LOW_WATER`.
- Si `WRITE_CURSOR - READ_CURSOR` supera el tamaño del anillo, el lector se resincroniza
  (`audio_dma.v`) y el nivel deja de estar bajo: no se interpreta como `AUDIO_LOW`.
- El simulador funcional no modela audio, así que esta fuente solo existe en el RTL.

`DEVICES.INTC` pasa a 1 cuando el controlador existe. Hasta entonces los accesos a
este bloque siguen generando error, como indica `mmio.md` §11.

### 6.3 Timer: `0x80300000`

El timer es el **reloj de pared** que `mmio.md` §10 reserva, independiente de si los
núcleos corren.

| Offset | Registro | Acceso | Función |
|---:|---|---|---|
| `+0x00` | `TIME_LO` | R | Contador de 64 bits, parte baja. Leer `TIME_LO` congela `TIME_HI`. |
| `+0x04` | `TIME_HI` | R | Parte alta, la del instante en que se leyó `TIME_LO`. |
| `+0x08` | `COMPARE_LO` | R/W | Valor de comparación. |
| `+0x0C` | `COMPARE_HI` | R/W | |
| `+0x10` | `CTRL` | R/W | Bit 0 `ENABLE`; bit 1 `PERIODIC`. |
| `+0x14` | `PERIOD` | R/W | Intervalo de recarga en modo periódico. |
| `+0x18` | `HZ` | R | Frecuencia del contador en Hz. |

El evento `TIMER` se activa cuando `TIME >= COMPARE`. En modo periódico se suma
`PERIOD` a `COMPARE` al dispararse. Escribir `COMPARE` con el contador ya pasado
dispara en el ciclo siguiente.

---

## 7. NMI y botón HOME

**Objetivo:** cancelar el programa en marcha y volver al shell aunque haya
desactivado las IRQ o esté en un bucle infinito.

- **Entrada:** `BTN_FIRE2`, pin `T1` (según `12.fpga-gpu/ulx3s_v20.lpf`; hay que
  comprobar la polaridad y el pull del botón en la placa v3.1.8).
- **Condicionado:** sincronizador de dos etapas, filtro antirrebote (unos 10 ms,
  parámetro del RTL) y detección de flanco. El evento se **captura**, de modo que una
  pulsación breve no se pierde.
- **Prioridad:** sobre las IRQ normales. No depende de `IE`, de `IRQ_MASK` ni de
  `IN_EXC`.
- **Vector fijo**, parámetro del RTL `NMI_VECTOR`. Por defecto, la entrada de
  recuperación del shell (`0x01F00000`). No es modificable por software.
- **Contexto propio:** `NMI_EPC` y `NMI_SCRATCH`. No pisa `EPC` ni `CAUSE`. Una
  segunda NMI mientras se atiende la primera se captura en un bit y se entrega al
  salir.
- **Frontera de aceptación:** la misma de la IRQ (retirada). No es instantánea.

**Rutina de recuperación** (en el shell):

1. Cargar una **pila de emergencia** con `NMI_SCRATCH` (con `CSRRW` para tener un
   registro libre) y no depender de la pila del programa.
2. Restablecer el estado que dejó el programa: `STATUS` (`IE`, `EE`, `IN_EXC`),
   `IRQ_MASK`, `ENABLE` del controlador, el timer, los puntos de parada y las
   vigilancias, el audio (`AUDIO_CTRL = 0`, como ya hace `ms_exec_forget()`) y la ROP.
3. Saltar a la entrada normal del shell, como ahora hace `exit()`. No se vuelve al
   programa.

**Límites.** La NMI necesita que el pipeline llegue a la frontera de retirada. No
recupera un **bus bloqueado** (el caso del anillo de audio mal alineado, en el que la
ruta a la SDRAM se quedaba sin respuesta), ni un reloj parado, ni un programa que
haya destruido el código del shell. `RESET` físico (`BTN_PWR`) sigue siendo la salida
de último recurso.

---

## 8. Depuración por hardware: `0x81020000`

Bloque MMIO `CPU DEBUG`, visible también para el monitor (`read-word`, `write-word`),
de modo que se usa sin instrucciones nuevas.

### 8.1 Puntos de parada por PC

Cuatro comparadores: `BPC[n]` (dirección) y `BP_CTRL` (bit de habilitación por
comparador). Se marca la instrucción en ID cuando su PC coincide, y se atiende en WB
**solo si la instrucción no se anula antes**. Así un salto mal predicho no dispara
un punto de parada que nunca se ejecutó.

### 8.2 Vigilancia de datos

Dos comparadores: `WPA[n]` (inicio), `WPL[n]` (longitud en bytes, potencia de dos) y
`WP_CTRL` (lectura, escritura o ambas, por comparador). Se compara la dirección de
cada `LOAD` y `STORE` en MEM.

Es una vigilancia **después del acceso**: la escritura ya salió hacia memoria cuando
se informa. `EPC` es la instrucción siguiente, `BADADDR` la dirección accedida, y
`DBG_LAST_PC` guarda la dirección de la instrucción que accedió.

### 8.3 Traza circular de saltos

Una RAM de 64 entradas de (origen, destino), alimentada por cada JAL, JALR, JR y
salto tomado que retira. Se lee por MMIO: `TRACE_CTRL` (habilitar, congelar al
parar), `TRACE_COUNT` (entradas válidas), `TRACE_PTR` (siguiente a leer) y
`TRACE_DATA` (lectura de la entrada y avance del puntero).

Con la CPU parada por un error, la traza muestra los últimos 64 saltos y por
tanto el camino hasta el fallo. Para un registro corrompido lejos de donde cae, es la
herramienta que faltaba.

### 8.4 Qué hacen al saltar

| `STATUS.EE` | Resultado |
|---|---|
| 0 | La CPU **para** (`halt`) con el estado intacto y `DBG_STATUS` indica la causa. El monitor lo ve. |
| 1 | **Excepción** con `CAUSE` 9 (parada por PC) o 10 (vigilancia). Un depurador residente puede atenderla. |

---

## 9. Impacto y orden de trabajo

**Piezas que cambian**

- `1.isa/isa.md` (apéndice A) y `1.isa/mmio.md` (§10, §11, §13.3, `DEVICES`).
- Ensambladores `1.isa/asm1` y `1.isa/asm2`, desensamblador `mini-dis` y `mini-objdump`.
- Simulador funcional de CPU (Python y Codon) y el de la CPU+GPU (`32`), que debe
  mantener `CSRR` etc. como inválidos si no hay capability.
- `mini-dbg`: mostrar los CSR y avisar de `EE`.
- `runtime/`: macros de entrada y salida de manejador y un `crt0` que inicialice
  `STATUS`.
- Shell (46): restablecer el estado de excepciones e interrupciones al lanzar y al
  recuperar (§7).
- RTL del 48: `cpu.v`, `top.v`, el controlador, el timer, el bloque de depuración y
  `ulx3s.lpf`.

**Fases**

1. **Especificación.** Esta nota convertida en secciones de `isa.md` y `mmio.md`.
2. **Simulador y herramientas** con pruebas por cada comportamiento de §4 a §8.
3. **RTL del 48** con bancos de pruebas equivalentes (frontera de retirada, doble
   fallo, IRQ con `STEP`, NMI durante una carga en vuelo) y síntesis.
4. **Placa:** programa de prueba de excepciones, timer en Stunts y recuperación con HOME.

**Riesgos**

- **Timing del 48.** Hoy toda redirección sale de EX. Una redirección desde WB añade
  una entrada al multiplexor del PC y al vaciado. El 45 cierra con 0,2 MHz de margen
  en `clk_mem` (el reloj de la CPU es otro y no se ha medido para esto).
- **Estado fuera del pipeline.** Las peticiones en vuelo del adaptador de memoria y los
  comandos de la ROP no se vacían con `ctl_flush`. Hay que decidir cómo ve esto un
  manejador (para la ROP, de momento, no hay excepciones, §5.3).
- **El software es parte del diseño.** Sin registros bancados, un error en el prólogo
  del manejador reproduce justo el tipo de fallo que hoy es difícil de localizar.
  Conviene que el `runtime` aporte el prólogo y el epílogo ya probados.

---

## 10. Pendiente de decidir

1. **Frecuencia del timer** (`HZ`): la del reloj de la CPU, o una escala fija como 1 MHz
   con un divisor.
2. **Antirrebote de HOME:** unos 10 ms, como parámetro, o un valor distinto.
3. **Numeración de los CSR**, que es provisional.
4. **`EE` como bit frente a `TVEC != 0`** para activar las excepciones. Se propone el
   bit porque permite un vector en la dirección 0.
5. **Nombre de la capability** en `isa.md` y si se reparte en varias (`exceptions`,
   `irq`, `debug`) o es una sola.
6. **Errores de la ROP** y su paso a excepciones, una vez haya un caso de uso.
7. **Prioridad entre fuentes** del controlador: hoy la de menor índice. Una prioridad
   fija o configurable queda para una segunda versión.

---

## Apéndice A. Texto propuesto para `isa.md`

### Sistema: excepciones y CSR (capability `exceptions`)

El opcode `0x3E` pasa a ser una **familia de instrucciones de sistema**, con el mismo
esquema que `GETID` (`0x30`). Formato I-Type:

```text
31          26 25    21 20    16 15    12 11                 0
┌─────────────┬────────┬────────┬────────┬────────────────────┐
│    0x3E     │   X    │   Y    │  type  │        csr         │
└─────────────┴────────┴────────┴────────┴────────────────────┘
      6           5         5        4             12
```

| `type` | Mnemónico | Operandos | `X` | `Y` | `csr` |
|---:|---|---|---|---|---|
| 0 | `TRAP` | — | 0 | 0 | 0 |
| 1 | `BREAK` | — | 0 | 0 | 0 |
| 2 | `ERET` | — | 0 | 0 | 0 |
| 3 | `CSRR` | `Rd, csr` | `Rd` | 0 | número |
| 4 | `CSRW` | `csr, Ra` | 0 | `Ra` | número |
| 5 | `CSRRW` | `Rd, csr, Ra` | `Rd` | `Ra` | número |

- **`TRAP` no cambia.** Con todos los campos a cero sigue siendo el `TRAP` de hoy.
  Los binarios existentes se ejecutan igual.
- Una implementación **sin** la capability `exceptions` solo admite `type = 0`. Los
  demás tipos producen `ERROR_INVALID_ENCODING`, igual que `GETID` con tipos que no
  admite.
- Un `type` mayor que 5 (el 6 queda reservado a la propuesta `FENCE`, ver
  [coherencia-caches.md](coherencia-caches.md)), o campos que deben valer cero con otro valor, producen
  `ERROR_INVALID_ENCODING`.
- `CSRRW` lee el CSR en `Rd` y escribe `Ra` en él **de forma atómica**. Si `Rd` es
  `R0` no se lee. `CSRW` es `CSRRW R0, csr, Ra`.
- `CSRR`, `CSRW` y `CSRRW` se ejecutan al retirar, en orden.
- `ERET` restaura `IE` desde `PIE`, borra `IN_EXC` y salta a `EPC` en una sola
  operación.
- `BREAK` es una excepción síncrona con `CAUSE = 8`, independiente de `IE`. Con
  `EE = 0` se comporta como `TRAP`.

**Estado arquitectónico nuevo:** los CSR de §3 y los bits de `STATUS`. El reset deja
`STATUS = 0` y el resto a cero.

**Códigos de causa:**

| Código | Causa |
|---:|---|
| 1 | Opcode inválido |
| 2 | Acceso a memoria (desalineado o error de bus) |
| 3 | `TRAP` |
| 4 | División por cero |
| 5 | Codificación inválida o CSR inexistente |
| 7 | ROP (no resumible, §5.3) |
| 8 | `BREAK` |
| 9 | Punto de parada por PC |
| 10 | Vigilancia de datos |
| `0x80000000 + n` | Interrupción de la línea `n` |

Los códigos 1 a 7 son los `ERROR_*` que la CPU ya usa, de modo que `CAUSE` coincide
con el `error_code` que ve hoy el monitor.

---

## Apéndice B. Qué cambia respecto al documento original

| # | Hueco del original | Cómo queda |
|---:|---|---|
| 1 | No había forma de mantener el comportamiento actual. | `STATUS.EE` y reset a 0 (§4). |
| 2 | Una excepción dentro del manejador pisaba `EPC`. | `IN_EXC` y doble fallo que para con error (§4). |
| 3 | `ERET` sobre `BREAK` repetía el `BREAK`. | `EPC` escribible; el manejador lo avanza (§3). |
| 4 | `CAUSE` mezclaba excepciones y líneas. | Bit 31 de `CAUSE` (§3). |
| 5 | No se decía cómo se acceden los registros. | Instrucciones CSR en la familia `0x3E` (Apéndice A). |
| 6 | «Excepciones precisas» parecía no cubrir las escrituras *posted*. | Revisado en `cpu.v`, el adaptador, `dcache.v` y la malla de memoria: las *posted* son solo las de SDRAM y no pueden fallar; las demás esperan y son precisas. No hace falta ningún CSR para ello (§5.2). Los errores de los demás maestros, hoy invisibles en vídeo y audio, van a `MASTER_ERR` (§5.5). |
| 7 | Un programa podía dejar `IE`, máscaras y timer activos al salir. | El shell los restablece (§7, §9). |
| 8 | La NMI no tenía registro libre para cambiar la pila. | `NMI_SCRATCH` y `CSRRW` (§3, §7). |
| 9 | Los puntos de parada por hardware no tenían contrato con el pipeline. | Se marcan en ID y se atienden en WB (§8). |
| 10 | El paso a paso por excepción solapaba el `STEP` del monitor. | Se mantienen los dos: el `STEP` del monitor para parar y la excepción de paso para un depurador residente. |
