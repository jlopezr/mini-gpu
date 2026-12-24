# CPU con excepciones, interrupciones, microSD y GPU de 4 lanes

Prototipo 49: junta el [48](../48.fpga-cpu-exceptions/) (el 45 con excepciones precisas,
interrupciones, timer y microSD) con la GPU de 4 lanes del
[47](../47.fpga-cpu-gpu-pipelined-lanes4/). Es una copia del 48 a la que se añade la GPU;
el 47 viene de una línea más antigua que el 45 y de él solo se toma lo propio de la GPU
(`gpu_*.v`, el handshake lento de `mmio_mux.v` y la parte de GPU de `mmio_decoder.v`
y `top.v`). `audio_dma`, `monitor`, `uart` y demás son los del 48.

**Estado: sin sintetizar ni probar en placa.** Los bancos de RTL pasan, incluidos los de
la GPU; la ocupación y el timing de la suma están por medir (estimación previa: unos
61.000 LUT4 de 83.640, con Diamond).

## Lo que añade la 49 al 48

| Pieza | Fichero | Qué hace |
|---|---|---|
| GPU | `gpu_system.v` y `gpu_*.v` | `NUM_LANES = 4`, en el reloj de 25 MHz del oscilador. |
| Puente CPU↔GPU | `gpu_mmio_bridge.v` | Cruce `clk` ↔ `clk_25mhz` del MMIO de la GPU (`0x82000000`..`0x8203FFFF`). |
| Dispositivo lento | `mmio_mux.v` | `slow_start`/`slow_done`: el `ack` espera al puente. |
| Memoria | `top.v` | Puertos 4 (LSU) y 5 (fetch) del fabric para la GPU, en lugar de los generadores de tráfico. |
| Restricciones | `diamond-constraints.txt` | `BLOCK PATH` entre `clk`/`clk_mem` y `clk_25mhz_c`. |
| Identidad | `sysid_params.vh` | Carpeta `0x31`, `DEVICES = 0x3EF7` (con el bit de GPU), monitor `6.49`. |

Los bancos de la GPU leen sus kernels de `sim/`, copiada del 47.
## Lo que añade el 48 (heredado)

| Pieza | Fichero | Qué hace |
|---|---|---|
| CSR | `cpu_csr.v` | `STATUS`, `EPC`, `CAUSE`, `TVEC`, `BADADDR`, `IRQ_MASK` y `SCRATCH`. |
| Familia `0x3E` | `cpu.v` | `BREAK`, `ERET`, `CSRR`, `CSRW` y `CSRRW`; `TRAP` no cambia. |
| Excepciones precisas | `cpu.v` | Con `STATUS.EE = 1` un fallo salta a `TVEC` con `EPC` en la instrucción que falló. Con `EE = 0` (reset) la CPU para con error, como el 45. |
| Interrupción | `cpu.v` | Una línea `irq`, aceptada entre dos instrucciones. |
| Timer | `timer_mmio.v` (`0x80300000`) | Reloj de pared de 64 bits con comparador, un disparo o periódico. |
| Controlador | `intc_mmio.v` (`0x80400000`) | 32 fuentes, `PENDING`/`ENABLE`/`CLAIM` y `MASTER_ERR`. |
| `LOW_WATER` | `audio_mmio.v` (`0x80700044`) | Umbral en frames para la fuente `AUDIO_LOW`. |

Fuentes del controlador: 0 `TIMER`, 1 `VBLANK`, 2 `MASTER_ERROR` (errores de memoria
de vídeo, audio y ROP, que antes se ignoraban), 3 `SERIAL_RX`, 4 `INPUT` y
5 `AUDIO_LOW`. `DEVICES` anuncia `TIMER` e `INTERRUPT_CONTROLLER` (`0x3AF7`).

**Bancos** (`apio test`, 29 en total): `cpu_csr_tb`, `cpu_exception_tb`,
`cpu_interrupt_tb`, `timer_intc_tb` y `level_sources_tb` son los nuevos.

**Ensamblador, simulador y depurador:** `asm1` y `asm2` ensamblan la familia por nombre
de CSR, `mini-dis` la desensambla y el simulador funcional (`2.cpu-sim-func`) la ejecuta
con las mismas reglas.

**Síntesis (24-dic-2026).** Diamond: cumple los cuatro relojes, `clk_mem` a 104,58 MHz
(exigido 100), holgura de setup de 0,438 ns y 37.063 LUT4 (45 %), unas 1.100 más que el
45. Es de antes de cablear `SERIAL_RX`, `INPUT` y `AUDIO_LOW`. El build con apio
(`nextpnr`) **no ha terminado**: el enrutado no convergía en 40 minutos y se paró al
modificar el RTL. **No hay bitstream de apio del 48** ni se ha probado en la placa.

**Pendiente:** la NMI del botón HOME, los puntos de parada y la vigilancia de datos por
hardware, y la traza de saltos (`excepciones-interrupciones.md` §7 y §8), que no
están implementadas.

Además, aquí el monitor accede a la SDRAM **también con la CPU en marcha**
(`monitor_mem_adapter_128.v`), para que `/pc` mueva bloques sin pasar por el
puerto serie de la CPU.

## Estado

- Fase 1: un byte SPI cada vez, por sondeo. Sin DMA.
- RTL simulado con `sd_spi_tb.v`; driver y `fopen` probados en el simulador de CPU.
  En la placa funcionan la SD (lectura) y `/pc`.

## Registros (`0x8080_0000`, EXPERIMENTAL)

| Offset | Registro | R/W | Contenido |
|---|---|---|---|
| `+0x00` | `ID` | R | `"SDS1"` |
| `+0x04` | `CAPS` | R | bit 0 SPI, bit 1 DMA (0), bit 2 SD nativo (0) |
| `+0x08` | `CTRL` | R/W | bit 0 CS (1 = seleccionada); bits 5:4 modo (0); bits 15:8 `DIV` |
| `+0x0C` | `STATUS` | R | bit 0 `BUSY`, bit 1 `DONE` |
| `+0x10` | `DATA` | R/W | escribir envía un byte; leer da el último recibido |

`f_sck = f_clk / (2*(DIV+1))`, con `f_clk` = 50 MHz: `DIV=62` da 397 kHz y
`DIV=0`, 25 MHz. Tras el reset, `DIV=255` y CS alto.

Dan error, sin efecto: escribir `CTRL` o `DATA` con `BUSY`, escribir un
registro de solo lectura, poner un bit reservado, una máscara parcial y
cualquier offset por encima de `+0x10`.

Reservado: `+0x20` en adelante para el DMA y `+0x40` para el modo nativo.

`SYSTEM.DEVICES` enciende el bit 13.

## Pines

| Puerto | SPI | Site |
|---|---|---|
| `sd_clk` | SCK | H2 |
| `sd_cmd` | MOSI | J1 |
| `sd_d[0]` | MISO | J3 |
| `sd_d[3]` | CS | K2 |
| `sd_d[1]`, `sd_d[2]` | sin usar, sin asignar en `top.v` | H1, K1 |
| `wifi_en` | 0: ESP32 apagado | J5 |

Los de la SD son iguales en `ulx3s_v20.lpf` y en los PCB v3.0.x y v3.1.7.

`wifi_en` **no**: en v2.0 y v3.0.x es F1, y en la serie 3.1 es J5. El `.lpf`
de esta carpeta es para la v3.1.8 (serigrafía), sacado del
`ulx3s.kicad_pcb` v3.1.7 de [emard/ulx3s](https://github.com/emard/ulx3s). El
FTDI de la placa dice `v3.0.8`: no sirve para saber la revisión.

El jumper `J3` de la placa ("WIFI_OFF") desactiva el ESP32 por hardware.

Ojo con los `inout` en Yosys: `assign sd_d[2:0] = 3'bzzz;` deja esos bits como
constante también al leerlos, y MISO no llegaba a leerse del pin. El banco de
simulación no lo ve; se vio en la netlist.

## Primera prueba en la placa

Con el bitstream cargado, desde el PC y sin programa en la CPU:

```powershell
.\tools\sd-probe.ps1
```

Hace CMD0 y CMD8 ([`tools/sd_probe.py`](../tools/sd_probe.py)); no escribe en
la tarjeta.

## Banco

```powershell
iverilog -g2012 -o sd.vvp sd_spi_tb.v sd_spi.v mmio_mux.v mmio_decoder.v sysid.v
vvp sd.vvp
```

## Software

| Fichero | Qué es |
|---|---|
| [`sd.h`](../runtime/include/sd.h), [`sd.c`](../runtime/src/sd.c) | Driver: `sd_init`, `sd_read`, `sd_write`, por sectores |
| [`runtime/fatfs/`](../runtime/fatfs/) | FatFs R0.15 de ChaN (ver `LICENSE.txt`), con nombres largos (página 437); de solo lectura salvo `VFS_SD_WRITABLE=1` (ver abajo); `diskio.c` la une al driver |
| [`vfs.c`](../runtime/src/vfs.c), [`vfs_sd.c`](../runtime/src/vfs_sd.c), [`vfs_pc.c`](../runtime/src/vfs_pc.c) | `fopen`, `fread`, `fwrite`, `fseek`, `ftell`, `feof`, `fclose`, las carpetas de [`dirent.h`](../runtime/include/dirent.h) y los montajes |
| [`remote_fs.py`](../tools/remote_fs.py) | El lado PC de `/pc`; ahí está el formato de las tramas |

## Ficheros

| Ruta | Qué es |
|---|---|
| `/sd/...` | La microSD: lectura y carpetas (`opendir`, `readdir`); escritura solo con `VFS_SD_WRITABLE=1` |
| `/pc/...` | Una carpeta del PC: lectura, escritura, `opendir`, `mkdir`, `remove`, `rename` |
| `/...` y relativas | `/pc` si el PC contesta al primer `fopen`; si no, `/sd` |

`fs_mount("/", "/sd/doom")` ([`minifs.h`](../runtime/include/minifs.h)) cambia
lo que cuelga de una ruta; gana el montaje de prefijo más largo.

Un programa que abra ficheros compila además estas fuentes, con
`-D MINI_STDIO_FS`:

```powershell
python tools\mini-cc 45.fpga-cpu-sd\programs\vfs_test.c runtime\src\vfs.c runtime\src\vfs_sd.c runtime\src\vfs_pc.c runtime\src\vfs_dcache.inc runtime\src\sd.c runtime\fatfs\diskio.c runtime\fatfs\ff.c runtime\fatfs\ffunicode.c runtime\src\stdio.c runtime\src\string.c -D MINI_STDIO_FS -o vfs_test.bin
```

En la placa, la carpeta la sirve el monitor, por el puerto serie de la CPU.
`--run` arranca la CPU cuando ya se está escuchando:

Las transferencias de 512 bytes o más van **directas a la SDRAM**: el programa
pide por `SERIAL` «este trozo del fichero, en esta dirección», el PC usa
`WRITE_BLOCK` o `READ_BLOCK` y contesta cuántos bytes fueron. Mandar la petición
ya vacía el búfer de escrituras de la CPU; al recibir datos, `vfs_pc.c` invalida
la D-cache con `ROPWAIT INV`. Con el simulador o con otra placa el PC rechaza la
petición y todo va por el puerto serie.

```powershell
python 45.fpga-cpu-sd\monitor.py uart --fs carpeta --run    # terminal y ficheros
python 45.fpga-cpu-sd\monitor.py input --fs carpeta --run   # teclado, ratón y ficheros
```

## Escribir en la SD

`/sd` es de **solo lectura** salvo que se compile con `-D VFS_SD_WRITABLE=1` (o se
cambie el valor por defecto en [`runtime/fatfs/ffconf.h`](../runtime/fatfs/ffconf.h)).
Entonces FatFs deja de ser `FF_FS_READONLY` y `/sd` admite `fopen` con `"w"` y `"a"`,
`fwrite`, `mkdir`, `remove` (un fichero o una carpeta vacía) y `rename` (no pisa un
destino que existe). Sin la constante ese código ni se compila (unos 8,5 KB menos) y
esas funciones fallan. `mini-cc -D` la pasa a todas las unidades, y la tienen que ver todas.

Probado con [`programs/vfs_sd_write_test.c`](programs/vfs_sd_write_test.c) (34 pasos, devuelve 0
o el que falla), que trabaja solo en `/sd/WTEST` y deja ahí `NUEVO.TXT` (700 bytes):

- Simulador: `--sd-image` y `--sd-output` para ver cómo queda la imagen.
- **Placa (2026-12-15)**, con una microSD de macOS sin nada que conservar: los 34 pasos pasan
  (`R1 = 0` con la CPU parada) y, tras recargar el mini-shell (46), que monta la tarjeta de
  nuevo, `SD:/WTEST` muestra `NUEVO.TXT 700`: lo escrito está en la tarjeta, no solo en la
  caché de FatFs.

Una escritura mal hecha puede estropear la tarjeta, así que con una que no importe.
## Simulador

`--sd-image FICHERO` pone una microSD simulada ([`tools/sim_sd.py`](../tools/sim_sd.py))
en el simulador de CPU; `--sd-output` guarda cómo queda. La imagen no se
modifica. Para crear una con ficheros:

```powershell
python tools\mk_fat_image.py card.img HOLA.TXT DATOS.BIN "Un nombre largo.text" --fat32
python 2.cpu-sim-func\minicpu_sim.py fs_test.bin --sd-image card.img
python 2.cpu-sim-func\minicpu_sim.py vfs_test.bin --sd-image card.img --serial-fs carpeta
```

Para empezar, [`programs/vfs_pc_demo.c`](programs/vfs_pc_demo.c) lee un fichero de la
carpeta del PC y escribe otro; no necesita tarjeta.

[`programs/sd_test.c`](programs/sd_test.c) prueba el driver y
**escribe en el sector 1**: en la placa, solo con una tarjeta sin nada que
conservar. [`programs/fs_test.c`](programs/fs_test.c) solo lee y
[`programs/vfs_test.c`](programs/vfs_test.c) escribe `SALIDA.BIN` en la carpeta del PC.

## Medido en la placa (2026-12-13)

Con el *latency timer* del FTDI a 1 ms (Administrador de dispositivos; de
fábrica son 16 ms y domina todo).

| `/pc` | Trozo | KB/s |
|---|---|---|
| `fread` directo | 32 KiB / 4 KiB / 512 B | 280 / 250 / 122 |
| `fread` por serie | 256 B | 68 |
| `fwrite` directo | 32 KiB / 4 KiB | 124 / 118 |
| `fwrite` por serie | 256 B | 42 |

Cargar un programa: 286 KB/s. Las escrituras van a menos porque `READ_BLOCK`
devuelve como mucho 256 bytes por comando.

SD (2026-12-14): `sd_read` lee a unos 400 KB/s (256 KiB en 651 ms, `DIV=1`,
12,5 MHz). Una SanDisk SC32G rechazó `CMD58` hasta que se sacó de la ranura
(se quedó sin alimentación); la causa no está comprobada. Si pasa, `sd.c` saca
el tipo de direccionamiento del `CSD`.

## Síntesis

- **apio no cierra timing**: CLK se queda en 49,56 MHz de 50 con la semilla 1. El
  bitstream funciona en la placa, sin margen.
- **El bitstream de Diamond no sirve**, aunque cierra timing: la FIFO de entrada
  de `SERIAL` devuelve bytes antiguos (la cuenta es correcta). Sin causa
  conocida.

## Pendiente

- `fopen` sobre ficheros de la SD sin probar en la placa: hace falta una tarjeta
  con los ficheros de `fs_test.c`.
- Fase 2: DMA a SDRAM, con `ROPWAIT.INV` para invalidar la D-cache.
- Escritura en la SD **en la placa** (ver "Escribir en la SD"), y un volumen `/ram`, si hace falta.
- La SD solo está emulada en el simulador de CPU (no en `sim-sys`).
