# runtime — código compartido por los programas

Cabeceras de C, trozos de ensamblador y el runtime de la GPU que usan los programas del repositorio. Estaba en
`t.tests/inc`, `t.tests/runtime` y `1.isa/runtime`; lo usan también `20.forth`, `2.cpu-sim-func`, `mini-cc` y los
ensambladores, así que no es de los tests.

```text
runtime/
  include/    lo que se incluye y no emite nada
  src/        código: lo que se pasa a mini-cc o se incluye en línea
```

La regla para elegir carpeta: **si emite bytes, va en `src/`**. `mmio.inc` solo tiene `.equ`, así que es el
equivalente en ensamblador de una cabecera; `drawline.inc` o `gpu_runtime.inc` contienen código y son fuentes.
Cuando haya enlazador, `src/` se compilará a `lib/` (objetos y bibliotecas), como en Unix; hoy no existe. Y cuando
una carpeta crezca, se divide en subcarpetas (`include/gpu/`…), con los nombres de cabecera con su prefijo.

## `include/`

| Fichero | Qué es |
|---|---|
| [`mmio.inc`](include/mmio.inc) | Las constantes del mapa MMIO para el ensamblador (`.equ`). **Generado** por `generate-mmio` desde `1.isa/mmio_map.vh` |
| [`mmio_map.h`](include/mmio_map.h) | Las mismas, para C (`#define`). **Generado** |
| [`mmio.h`](include/mmio.h) | Pone los nombres cortos (`VIDEO_SWAP`…) sobre `mmio_map.h` |
| [`gpu.h`](include/gpu.h) | `KERNEL`, `GPU_RUN`, `NOALIAS`, las variables `__gpu_*` |
| [`stdint.h`](include/stdint.h), [`stdbool.h`](include/stdbool.h) | Tipos de anchura fija y `bool` para `mini-lcc`. La librería de lcc no los trae, y sin ellos `cc -E` cogería los del sistema, que lcc no entiende. Aquí `bool` es un `int`, porque C89 no tiene `_Bool` |
| [`string.h`](include/string.h) | La biblioteca C mínima: memoria (`memset`, `memcpy`, `memcmp`) y cadenas (`strlen`, `strcmp`, `strncmp`, `strcpy`, `strncpy`, `strcat`, `strrchr`, `strstr`). `memset` rellena por palabras (cabeza y cola por bytes, 16 bytes por vuelta en el centro): el arranque de Stunts pasó de 3,3 M a 0,32 M de instrucciones. Se añade lo que algún programa vaya necesitando. La implementación es [`string.c`](src/string.c) |
| [`stdlib.h`](include/stdlib.h) | Utilidades (`atoi`, `abs`, `exit`, `atexit`) y heap freestanding (`mini_heap_init`, `malloc`, `free`, `calloc`, `realloc`). `exit` conserva su estado y ejecuta `HALT`. |
| [`ctype.h`](include/ctype.h) y [`strings.h`](include/strings.h) | Utilidades ASCII (`toupper`, `tolower`, `isspace`, `isprint`, `isalpha`, `isdigit`) y extensiones POSIX (`bzero`, `strcasecmp`, `strncasecmp`). |
| [`stdio.h`](include/stdio.h), [`console.h`](include/console.h) | Formatter mínimo (`printf`, `snprintf`, `fputs`) con salida serie por defecto; consola HDMI y espejo serie+consola como destinos explícitos. |
| [`math.h`](include/math.h) | La libm de `double` y de `float`: `fabs`, `floor`, `ceil`, `trunc`, `round`, `fmod`, `frexp`, `ldexp`, `modf`, `sqrt`, `hypot`, `pow`, `exp`, `log`, `log2`, `log10`, `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `atan2` y sus versiones `f`, más `INFINITY`, `NAN` y `HUGE_VAL`. Faltan `sinh`, `cosh`, `tanh`, `cbrt`. Las funciones actuales devuelven NaN en errores de dominio sin actualizar `errno`. El `double` es softfloat, así que `sin` o `exp` (series de potencias) son lentas; no está medido. `fmod` es exacto (resta `y·2^k`, sin dividir `x` entre `y`). |
| [`audio.h`](include/audio.h) | Ring PCM S16 estéreo a 48 kHz. El productor C publica `write_index` al DMA AUDIO y consulta su `read_index` por MMIO. |

## `src/`

| Fichero | Qué define | Depende de |
|---|---|---|
| [`crt0.s`](src/crt0.s) | `_start`: pone la pila, llama a `main` y para | — |
| [`gpu.c`](src/gpu.c) | `gpu_launch` y `__gpu_stack`, los 32 KiB de pila de las lanes de los kernels | `gpu.h`, `gpu_runtime.inc` |
| [`gpu_runtime.inc`](src/gpu_runtime.inc) | `gpu_run`: la CPU lanza un job en la GPU y lo espera | `mmio.inc`; con `BOARD`, la placa 36 |
| [`rop.h`](include/rop.h), [`rop.inc`](src/rop.inc) | API C y rutinas MiniABI para FILL, COPY, GENERATE, SPAN y CONFIG del ROP | capability `rop`, CPU 38 |
| [`bench.inc`](src/bench.inc) | `bench_init`, `bench_now`: los ciclos de CPU (cero en los simuladores) | `mmio.inc`; con `BOARD`, la placa |
| [`string.c`](src/string.c) | Memoria y cadenas de `string.h`. Código de CPU | `string.h` |
| [`stdlib.c`](src/stdlib.c) | Utilidades y heap con lista libre coalescente, inicializado sobre una arena del programa | `stdlib.h`, `string.h` |
| [`errno.c`](src/errno.c) | Variable compartida `errno`, inicializada a cero | [`errno.h`](include/errno.h) |
| [`stdio.c`](src/stdio.c) | Formatter y sinks de texto serie, consola HDMI o buffer | `stdio.h`, `console.h`, `mmio.h` |
| [`math.c`](src/math.c) | La libm de `math.h`. Se pasa a `mini-cc` como una fuente más; `mini-opt` (con `--whole-program`) deja solo lo que se usa, así que enlazarlo entero cuesta poco (en Doom, `fabs` suma 56 bytes). Test: [`math_test`](../t.tests/cases-cpu/libc/math_test/README.md) | `math.h`, softfloat |
| [`audio.c`](src/audio.c) | Configuración MMIO y productor C del ring PCM para el DMA AUDIO | `audio.h`, `mmio.h` |
| [`sd.c`](src/sd.c) | microSD por SPI, por sectores (45) | `sd.h`, `mmio.h` |
| [`vfs.c`](src/vfs.c), [`vfs_sd.c`](src/vfs_sd.c), [`vfs_pc.c`](src/vfs_pc.c), [`vfs_dcache.inc`](src/vfs_dcache.inc) | `fopen` sobre la microSD (`/sd`) y una carpeta del PC (`/pc`, con `dirent.h`), con `-D MINI_STDIO_FS` | `minifs.h`, `sd.c`, `fatfs/` |
| [`putpixel.inc`](src/putpixel.inc) | `putpixel` | `R1` = buffer trasero, `R24` = 640 |
| [`drawline.inc`](src/drawline.inc) | `drawline`, Bresenham de ocho octantes | `putpixel.inc`, que incluye él solo |
| [`sin256.inc`](src/sin256.inc) | `sin_table`, 256 entradas Q16.16 en `.rodata` | — |

`mini-cc` pone `crt0.s` solo. El runtime de la GPU se pide: `gpu.c`, `gpu_runtime.inc` y `bench.inc` (en los
Makefile, `$(GPU_RUNTIME)`). Un programa que no lanza trabajos en la GPU desde C no los necesita.

`gpu_runtime.inc` y `bench.inc` tienen una rama para la placa 36 y otra para los simuladores. Se elige con el
símbolo `BOARD`, antes del `.include`: `-D BOARD` en la línea de órdenes del ensamblador (así lo hacen `run-board`,
siempre, y `mini-cc -p N`) o `.define BOARD` en el propio `.asm`. Un `.asm` que valga para el simulador y para la
placa no necesita variante `_board`: usa `.ifdef BOARD` para lo que sea solo de la placa y no repite el `.define`.

### ROP desde C

`rop.h` declara descriptores y funciones con ABI C; `rop.inc` implementa las
rutas cortas en ensamblador. El C no necesita conocer `P0`–`P9`: cada
`rop_submit_*()` toma un puntero a descriptor, carga los parámetros y encola
el trabajo. Es asíncrono; termina con `rop_wait()` o `rop_wait_invalidate()` si
la CPU va a leer memoria que haya escrito el ROP.

La API no relaja las restricciones del hardware: `FILL` y `COPY` requieren
direcciones, anchos y strides múltiplos de 16; `SPAN` tiene las alineaciones de
píxel que fija `isa.md` §7.5. Los descriptores no se validan en software: un
error de ese tipo es asíncrono y aparece en el siguiente `rop_wait*`.

`rop_submit_copy_fenced()` es la variante que hay que usar si la CPU acaba de
escribir el origen: emite `ROPSUBMIT.F` y confirma esos `STORE` antes de que el
ROP lea `src`. El `rop_submit_copy()` normal evita esa espera cuando el origen
ya era visible para el ROP. `rop_submit_fill_fenced()` es lo mismo para `FILL`:
para rellenar memoria que la CPU acaba de escribir.

```c
#include "rop.h"

rop_fill_t clear = { framebuffer, bytes_per_row, rows, bytes_per_row, 0, 0 };
rop_submit_fill(&clear);
rop_wait_invalidate();
```

Incluye `rop.inc` una vez al ensamblar el programa que use estas funciones. La
fuente lleva `.once`, por lo que puede ser dependencia transitiva de otros
trozos del runtime sin duplicar símbolos. `mode` y `groups` son `rop_u32` (una
palabra de MiniABI), de modo que la CPU valida el valor entero de `PMODE`.

### Coherencia de la D-cache (`dcache.inc`)

La D-cache de la CPU no se entera de lo que escriben la GPU, el ROP o el DMA: si la CPU
ya leyó esa memoria, la relee de la caché y ve el dato viejo. `dcache.inc` ofrece dos
rutinas de ensamblador, `JAL R31, dcache_inv` y `JAL R31, dcache_flush`, que son hoja y
solo tocan `R31`.

- `dcache_inv`: la CPU va a **leer** lo que otro escribió. Hoy es `ROPWAIT INV`, de la
  capacidad `rop`; una CPU sin ROP da `ERROR_INVALID_OPCODE`, y una sin D-cache no la necesita.
- `dcache_flush`: otro va a **leer** lo que escribió la CPU. Hoy no hace nada: la caché es de
  escritura inmediata y cualquier acceso MMIO (como el lanzamiento de `gpu_run`) vacía el
  búfer de combinación antes de seguir.

Cuando exista una barrera de datos propia (ver `46.mini-shell/TODO.md`), solo cambian estos
cuerpos. El caso `t.tests/cases-cpu-gpu/dma/dcache-inv` lo comprueba: lee un buffer, deja que
la GPU lo escriba, invalida y lo relee; sin la llamada falla en la 47.

### Descriptores de archivo

Para usar `open`, `read`, `lseek` y `close`, añade `vfs_fd.c` y `errno.c` al
build del VFS e incluye `fcntl.h` y `unistd.h`. Los descriptores empiezan en 3
y comparten las cuatro ranuras del VFS con `fopen`. Cada apertura conserva su
propio cursor. `fdopen` permite usar `stdio` con un descriptor existente sin
abrir el archivo otra vez. `fclose` cierra también ese descriptor.

`open` acepta `O_RDONLY`, `O_WRONLY | O_CREAT | O_TRUNC` y
`O_WRONLY | O_CREAT | O_APPEND`. `O_BINARY` vale cero y los permisos de
creación siguen los del volumen. `lseek` comparte el desplazamiento y los
límites del volumen con `fseek`, y devuelve la posición alcanzada.

### Saltos no locales desde C

`setjmp.h` declara `jmp_buf`, `setjmp` y `longjmp`. Enlaza
`runtime/src/setjmp.s` con el programa. El buffer ocupa 64 bytes y guarda
los registros preservados del MiniABI, la pila y la dirección de retorno.
`longjmp` debe ejecutarse mientras sigue activa la función que guardó el
contexto. Las variables automáticas locales modificadas entre ambas llamadas
solo tienen un valor definido después del salto si son `volatile`.

### Conversiones numéricas

`strto.c` implementa `strtoul`, `strtoull`, `strtof`, `strtod` y `strtold`,
declaradas en `stdlib.h`. Enlázalo junto con `errno.c`. Las conversiones
flotantes aceptan decimales y hexadecimales con punto ASCII y redondean al
más cercano, con empate al par, en la precisión de destino. `long double`
tiene la misma precisión que `double` en MiniISA. `math.c` aporta `ldexpl`
sobre el mismo escalado binario que usa `ldexp`.

### Fecha y hora

`time.h` declara `time` y `localtime`. Añade `runtime/src/time.c` al
enlazado. Mientras MiniCPU no tenga reloj de calendario, `time()` devuelve
la época Unix (`0`). `localtime()` convierte la marca de 32 bits recibida a
calendario UTC. TinyCC usa ambas funciones para `__DATE__` y `__TIME__`.

## Cómo se buscan

Primero la carpeta del fichero que incluye, y **después** las carpetas de `-I`. Ese orden importa: un trozo local
con el mismo nombre tiene que ganar al compartido, o cambiar algo aquí rompería programas ajenos en silencio.

`runtime/include` y `runtime/src` van siempre en el `-I` del ensamblador (`run-board`, `run_tests.py`,
`mini-dbg`, `mini-cc`…); el compilador de C solo mira `runtime/include`. Desde un `.asm` o un `.c` del repo basta
con el nombre:

```asm
    .include "drawline.inc"     ; arrastra putpixel.inc por su cuenta
```

Las dos rutas están definidas en un solo sitio, [`1.isa/runtime_dirs.py`](../1.isa/runtime_dirs.py)
(`ASM_INCLUDE_DIRS`, `C_INCLUDE_DIRS`); lo que ya usa `mini_asm` lo importa de ahí. A mano, o desde fuera de los
lanzadores:

```bash
python 1.isa/mini_asm.py mi_programa.asm -I runtime/include -I runtime/src
```

## Dos cosas que hay que tener en la cabeza

**No hay espacios de nombres.** Las etiquetas de lo incluido son globales para todo el programa: `drawline`,
`dx_ready`, `line_step`, `putpixel`, `sin_table`… Cada `.inc` las lista en su cabecera. Un choque no pasa
desapercibido — el ensamblador dice los dos sitios:

```text
cube.asm:212: label duplicado: putpixel (ya definido en putpixel.inc:23)
```

**Los `.inc` que se incluyen en línea llevan `.once`**, así que uno puede arrastrar sus dependencias sin chocar con
el programa que también las incluya. `.once` lo pone el fichero incluido, no quien lo incluye: ser idempotente es
una propiedad suya, y así no hay que acordarse en cada sitio.

`putpixel.inc` y `drawline.inc` siguen siendo dos ficheros y no uno porque `bresenham_circles.asm` usa `putpixel` pero
no `drawline`, y así no se lleva código muerto.

## Al cambiar algo de aquí

Estos ficheros están en el camino de los casos de `t.tests`, así que un cambio se comprueba con la suite entera, no
sólo con el programa que se estaba tocando:

```bash
python t.tests/run_tests.py --backend sim-cpu t.tests/cases-cpu/video t.tests/cases-cpu/programs
test-board --prototype 21 -y t.tests/cases-cpu/video
```

Cuando el cambio pretende **no** alterar el código generado —como el que creó esta carpeta, y como moverla— lo que
hay que verificar es que el binario sale idéntico, que es más fuerte que pasar los tests:

```bash
python 1.isa/mini_asm.py <programa>.asm -o nuevo.bin -I runtime/include -I runtime/src
# y comparar nuevo.bin contra el de antes
```
