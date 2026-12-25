# Coherencia entre la CPU, sus caches y los demás maestros: invalidaciones y `FENCE`

**Estado:** borrador de diseño, 25-dic-2026. La parte «Qué hay hoy» (§1 y §2) describe lo
que hace el RTL de `45.fpga-cpu-sd`, `48.fpga-cpu-exceptions` y `49.fpga-cpu-exceptions-gpu`
(el código de estos tres es el mismo en lo que sigue) y se ha comprobado leyendo los
ficheros que se citan. La propuesta (§3 y §4) **no está implementada** ni forma parte de
[isa.md](isa.md) ni de [mmio.md](mmio.md). Lo que no está medido se marca como tal.

---

## 1. Qué hay hoy

| Elemento | Qué es | Cuándo se invalida o se vacía | Fichero |
|---|---|---|---|
| **D-cache** | 512 líneas de 16 bytes (8 KB), mapeo directo, *write-through*. Un `STORE` no reserva línea; si la línea ya está, la actualiza. | `reset`; CPU parada (el monitor puede escribir); `ROPWAIT INV`. Invalidar todo es sumar uno a la **época** de las etiquetas, un ciclo. Cada 63 invalidaciones (`EPOCH_BITS = 6`) un barrido de 512 ciclos pone a cero todas las etiquetas, y mientras dura la cache no atiende. | `dcache.v`, `cpu.v:2132` (`rop_dcache_invalidate`) |
| **I-cache** | 512 líneas de 16 bytes (8 KB), mapeo directo, con la misma época. | **Solo** en el flanco de `reset \|\| cpu_halted`. Ningún `STORE` ni escritura de otro maestro la invalida, y no hay instrucción para hacerlo. | `instruction_buffer.v` |
| **Búfer de combinación de escrituras** | Una línea de 16 bytes con máscara de byte, delante del puerto de datos. No es una cache: el vídeo lee la SDRAM por su cuenta y una cache diferida le escondería píxeles. | Se vuelca siempre ante (1) **cualquier acceso MMIO**, que espera a que no queden escrituras en vuelo; (2) **parar la CPU**, y el monitor espera a que quede limpio; (3) una **lectura de la misma línea**. `ROPSUBMIT.F` además espera a que los `STORE` anteriores hayan terminado (`mem_quiet`). | `cpu_dmem_adapter.v`, `cpu.v:2116-2130` |
| **Cola de captación (IF) y BTB** | Instrucciones ya pedidas y predicción de saltos. | `ctl_fetch_flush` (`ctl_abort`, `ctl_fault`, `ctl_retire_stop`, `ctl_eret`, `ctl_irq`) y las redirecciones de captación. Invalidar la I-cache **no** las toca. | `cpu.v:729`, `cpu.v:1001` |

`ROPWAIT INV` está documentado en [isa.md §7.5](isa.md#75-rop--0x37-capability-rop-contrato-propuesto):
`ROPWAIT` espera a que terminen los trabajos del ROP y, con `INV` (bit 0), invalida la
D-cache. Los bits `[11:1]` están reservados a cero.

---

## 2. Quién escribe sin pasar por la cache, y qué hace falta hoy

| Escribe | Lee | Qué se hace hoy |
|---|---|---|
| Monitor (`WRITE_BLOCK`), CPU **parada** | CPU (datos o código) | Nada: parar la CPU invalida las dos caches y vacía el búfer de escritura. |
| Monitor, CPU **en marcha** (la lectura directa `'r'` de `/pc`) | CPU, datos | `vfs_pc.c` llama a `vfs_dcache_invalidate()` tras cada trozo, que es `ROPWAIT INV` (`runtime/src/vfs_dcache.inc`). Solo existe con ROP. |
| Monitor, CPU en marcha | CPU, **instrucciones** | No hay forma. Solo vale parar y arrancar la CPU. |
| La CPU copia un programa y salta a él (`ms_exec`) | I-cache | Un «trineo»: 2048 instrucciones en una zona de 8 KB alineada (`SLED_ADDRESS`, `ms_exec_mini.c:146`) que sustituyen las 512 líneas. Después de copiar el programa (`memcpy`, línea 128) y de escribir el trineo se lee un registro de sistema (líneas 151-152) para vaciar el búfer de escritura antes de saltar. |
| ROP | CPU, datos | `ROPWAIT`, y `ROPWAIT INV` si la CPU puede tener esas líneas. |
| CPU o monitor escriben un kernel | I-cache de la GPU (`gpu_imem_buffer.v`, el mismo `instruction_buffer` con 4 líneas) | Seguro **si se escribe con la GPU parada**: el búfer se invalida en el flanco de `halted` y una GPU parada no capta, así que no se rellena antes de lanzar. El lanzamiento (`WARP_START` o `RUN`) es MMIO y vacía el búfer de escritura de la CPU. Escribir un kernel mientras la GPU lo ejecuta no está definido. |
| GPU escribe en la SDRAM | CPU, por su D-cache | **Sin cobertura.** La D-cache solo se invalida con `cpu_halted` y `ROPWAIT INV` (`49/top.v:453`); nada la invalida al acabar un kernel y `gpu_run` (`runtime/src/gpu_runtime.inc`) no lo hace. Si la CPU tiene en cache líneas del búfer que escribió la GPU, lee datos viejos. `ROPWAIT INV` serviría. **No probado en la placa.** Solo afecta a los prototipos con D-cache y GPU (47 y 49). |
| CPU | ROP, vídeo, DMA, audio | Cualquier acceso MMIO vacía el búfer (el `SWAP` de vídeo es MMIO). Para el ROP, `ROPSUBMIT.F`. |
| CPU | Monitor en marcha (la escritura directa `'w'` de `/pc`) | `block()` manda la cabecera de la trama con `serial_putc` **después** de que el programa haya escrito sus datos. La UART es MMIO, y cualquier acceso MMIO vacía el búfer de escritura antes de salir, así que la SDRAM ya tiene los datos cuando el PC los lee. Lo dice también la cabecera de `vfs_pc.c`. |
| Monitor en marcha (`'r'` de `/pc`) | CPU, sobre un búfer que la CPU escribió antes | Igual: la cabecera de la petición es MMIO y vacía el búfer antes de que el PC escriba, así que un volcado tardío de la CPU no puede pisar lo que escribe el PC. |

**Una cabecera desfasada.** `instruction_buffer.v` dice que «esta CPU no escribe su propio
código, así que no hay más casos de incoherencia». Ya no es cierto: `ms_exec` copia el
programa a la dirección 0 con `STORE` (`memcpy`, `ms_exec_mini.c:128`) y escribe con
`STORE` el trineo que luego ejecuta (líneas 147-149).

Estado de la corrección del comentario de `instruction_buffer.v`:

| Prototipos | Estado |
|---|---|
| 38, 42, 44 | Corregido. Sus bitstreams ya estaban STALE, así que no se pierde ninguno vigente. |
| 45, 47, 48, 49 | **Pendiente.** Cambiar un comentario deja STALE un bitstream vigente (el 45 y el 48 con apio, el 47 con Diamond) y el 49 está sintetizándose. Se hará la próxima vez que haya que tocar su RTL. |
| `gpu_imem_buffer.v` (22, 29, 36, 37, 44, 47, 49) | Revisado, sin cambios. Dice que «la GPU no escribe su propio código» y es cierto; lo que le falta decir es que el código que escriben la CPU o el monitor solo es seguro con la GPU parada (ver §2). No se toca para no dejar STALE los bitstreams vigentes de 36 y 37. |
| READMEs de 18, 19, 21 y 30 | Sin cambios: en esas CPUs ningún programa carga código con `STORE`, y lo que dicen sigue siendo cierto. |

---

## 3. Propuesta: la instrucción `FENCE`

Una instrucción, en la **familia del opcode `0x3E`** (la de `TRAP`, `BREAK`, `ERET` y los
CSR de [excepciones-interrupciones.md](excepciones-interrupciones.md)), con `type = 6` y
tres indicadores en los bits bajos:

```text
31      26 25   21 20   16 15  12 11        3 2 1 0
+---------+-------+-------+------+-----------+-+-+-+
|  0x3E   |  Ra   |  Rb   |  6   |     0     |I|D|W|
+---------+-------+-------+------+-----------+-+-+-+
```

| Indicador | Qué garantiza |
|---|---|
| `W` | La instrucción **no retira** hasta que todos los `STORE` anteriores han llegado a la memoria: búfer de combinación vaciado y `mem_quiet`. Lo que hoy se consigue con un acceso a MMIO o con `ROPSUBMIT.F`. |
| `D` | Invalida la D-cache (época + 1). Es lo que hoy hace `ROPWAIT INV`, sin esperar a ningún trabajo del ROP. |
| `I` | Invalida la I-cache, **vacía la cola IF y el BTB** y vuelve a captar desde la instrucción siguiente. Sin lo último, instrucciones viejas ya captadas seguirían ejecutándose. |

Se combinan (`FENCE W|I` tras copiar un programa; `FENCE D` tras una escritura de otro
maestro). Con los tres a cero no hace nada. Ningún indicador implica a otro: `I` no
vacía el búfer de escritura, así que quien ha escrito el código con `STORE` pide `W|I`.

Ensamblador: `FENCE W`, `FENCE D`, `FENCE I`, `FENCE WDI`.

**Compatibilidad.** En el 45 el opcode `0x3E` solo es `TRAP` (`[25:0] = 0`), así que un
`FENCE` allí es una codificación inválida (error 5). Habría que declararlo con un bit del
perfil de ISA, junto al de excepciones, y el software (`ms_exec`, `vfs_pc`) usaría
`FENCE` si está y el truco actual si no.

**Rango (fase 2, opcional).** Con `Ra` y `Rb` distintos de `R0`, `D` e `I` actuarían solo
sobre `[Ra, Ra + Rb)` redondeado a líneas; con los dos a `R0`, sobre todo. Ver §4.

---

## 4. ¿Merecen la pena las invalidaciones parciales?

**Lo que cuesta cada cosa**

| Pieza | Coste |
|---|---|
| `W` | Casi nada: la espera por `mem_quiet` y la petición de vaciado ya existen para `ROPSUBMIT.F`. Es decodificarlo. |
| `D`, entera | Ya existe (`rop_dcache_invalidate`). Solo cambia quién la pide. |
| `I`, entera | La cache ya invalida con un pulso (hoy el de `reset \|\| cpu_halted`); hay que añadir otro origen y el vaciado de la cola IF y del BTB, que es lo que ya hace un salto. Pequeño. Elimina el trineo. |
| Rango en `D` o `I` | Un contador de índices y un comparador que reutilicen el estado de **barrido** que ya tiene cada cache para la vuelta de época (escribe época 0 en una línea por ciclo). Cuesta unos `N / 16` ciclos con la cache parada, hasta 512. El riesgo no es el área sino el **timing**: en el 45 el reloj de memoria (`clk_mem`) cierra con 100,2 MHz sobre 100 requeridos. No medido. |

**Lo que se ganaría**

- **I-cache:** nada con el rango. Cargar un programa cuesta mucho más que invalidar 512
  líneas, y el trineo de 2048 instrucciones tampoco es el cuello de botella. Basta la
  invalidación completa.
- **D-cache:** una lectura directa de `/pc` invalida hoy toda la cache aunque solo haya
  escrito un trozo. Con trozos de hasta 32 KB (`BLOCK_CHUNK`) la cache es de 8 KB y se
  habría vaciado igualmente. El rango solo ayudaría a las lecturas pequeñas (nombres de
  directorio, tamaños). **No está medido** cuántos fallos más hay por culpa de eso.

**Recomendación:** hacer `W`, `D` e `I` completas, que son baratas y quitan trucos del
software. Dejar el rango como una opción que solo se hace si se mide primero que las
invalidaciones completas cuestan fallos de cache apreciables. Los contadores de
rendimiento de la CPU ya los cuentan: `IMEM_MISSES` (`+0x0C`) y `DMEM_MISSES` (`+0x34`,
solo con D-cache), [mmio.md](mmio.md), bloque CPU PERF.

---

## 5. Lo que cambiaría en el software

| Hoy | Con `FENCE` |
|---|---|
| `vfs_dcache_invalidate()` = `ROPWAIT INV` (solo con ROP) | `FENCE D`, sin depender del ROP. |
| El trineo de 2048 instrucciones y la lectura del registro de sistema en `ms_exec` | `FENCE W\|I` después de copiar el programa. |
| Parar y arrancar la CPU para que el monitor vea código nuevo | Sigue valiendo, pero un programa en marcha podría pedirse a sí mismo `FENCE I` tras una carga por `/pc`. |
| `ROPWAIT INV` | Sigue funcionando. Se mantiene como alias para los programas existentes. |

---

## 6. Preguntas abiertas

- **GPU → CPU.** El hueco de la D-cache descrito en §2. Hay que comprobar en la placa
  (47 y 49) si de verdad se lee un dato viejo y, si es así, decidir si lo arregla el
  runtime (`gpu_run` con `ROPWAIT INV` al final) o el RTL (invalidar al acabar un kernel).
  Con `FENCE D` sería una instrucción más en `gpu_run`.
- **Semántica de `FENCE` para los warps.** Queda fuera de este documento.
- **Monitor.** No hay forma de que el PC pida una invalidación. Un comando del monitor
  que haga el equivalente de `FENCE D\|I` resolvería la escritura con la CPU en marcha
  sin pasar por el software de la placa. No se ha estudiado.
- **Perfil de ISA.** Falta decidir el bit y dónde se declara.
- **Medida.** Fallos de D-cache antes y después de cada invalidación completa en una
  carga real (el shell leyendo un directorio y cargando un juego).
