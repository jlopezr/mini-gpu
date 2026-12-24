# mini-shell

Un gestor de ficheros a lo Norton Commander para la MiniCPU, con la TUI de
`../v.tui` (sin copiarla). Lista `/sd` y `/pc`, **ejecuta programas `.APP`** y, en el
panel de la derecha, **enseña una vista previa** del fichero seleccionado (los `.ICO`
se dibujan). No copia ni borra todavía.

```text
 File  View  Help
╔═ /sd/ICONS ══════════════════════════╗┌─ Preview ────────────────────────────┐
║..                               <DIR>║│ CHIP.ICO                             │
║APP.ICO                             766║│ Icon, 32x32 in 16 colors             │
║CHIP.ICO                            766║│ 766 bytes                            │
║FOLDER.ICO                          766║│                                      │
║GAME.ICO                            766║│      (el icono, 32 x 16 celdas)      │
╚══════════════════════════════════════╝└──────────────────────────────────────┘
 F1 Help  F3 Preview  F5 Reload  F10 Exit                         CHIP.ICO  766 bytes
```

## Un solo árbol, como en Unix

Es el del VFS del runtime (`../runtime/src/vfs.c`): la raíz `/` tiene los puntos de
montaje `sd` (la microSD) y `pc` (una carpeta del PC). El panel izquierdo (y el derecho,
cuando es una lista) se mueve libre por ese árbol; el activo lleva doble borde.

- `/` no pertenece a ningún volumen: la dibuja el shell. `sd` siempre sale (la tarjeta
  puede no contestar al abrirla: «Cannot read this folder»). `pc` solo si hay un PC
  sirviendo ficheros (`fs_host_present`); **F5 en la raíz vuelve a preguntar**.
- Las carpetas van primero, luego por nombre sin distinguir mayúsculas. `..` sube.
- Los nombres de 100 caracteres o más y lo que pase de 256 entradas se omiten, y la barra
  de estado dice cuántas.

## La vista previa

Por defecto el panel derecho es una vista previa de la fila seleccionada del izquierdo:
el nombre, el tipo (carpeta, programa, icono, fichero) y el tamaño. **F3** la cambia por
una segunda lista, que empieza en la carpeta del panel izquierdo, y vuelve.

- **Iconos:** los `.ICO` de Windows 3.x (32×32 píxeles, 16 colores, 766 bytes; los dibuja
  `icons/make_icons.py`) se pintan con medios bloques: cada celda lleva el píxel de arriba
  como color de texto y el de abajo como fondo, y el icono ocupa 32 columnas por 16 filas.
  El código que los decodifica es `ms_icon.h`, que comparte con `apps/iconview.c`. Las
  celdas las muestra un `TuiCanvas` de `v.tui`.
- **Cuándo lee:** una vez por selección nueva (un `.ICO` en `/pc` son 766 bytes por la
  UART); F5 fuerza otra lectura.
- **Sitio:** en la placa el interior del panel es de 38×26 celdas; en Windows, el que dé
  la consola.
- **Bienvenida:** en la raíz (al arrancar) no hay nada que previsualizar, y el panel enseña
  el rótulo «MiniGPU» del logo (`1.isa/minigpu.png`), con sus colores, y lo que la máquina
  dice de sí misma: versión del shell, número de prototipo (`SYSTEM_ID`), núcleos, RAM,
  versión del MMIO y del monitor, dispositivos (`DEVICES`) y si hay PC. Solo lee el bloque
  SYSTEM: el 45 no tiene el de la CPU, y leer un bloque ausente para el núcleo.
- En Windows, `MS_PANELS=2` arranca con las dos listas (los guiones de prueba 1 a 10).

| Tecla | |
|---|---|
| flechas, letra | mover; una letra salta al siguiente nombre que empieza por ella |
| Enter | entrar en la carpeta, o ejecutar el `.APP` |
| Backspace | subir (deja seleccionada la carpeta de la que vienes) |
| F3 | vista previa / dos listas |
| Tab | cambiar de panel (con dos listas) |
| / | buscar por el nombre: cada letra salta al primer fichero que empieza así (si no, que lo contiene); Enter abre, Esc vuelve, Backspace borra una letra |
| F5 | recargar el panel activo (en la raíz, volver a buscar el PC) |
| F1 / F10 | About / salir |

## Programas

Enter sobre un fichero hace lo que diga su extensión (la tabla `openers` de `ms_main.c`);
hoy solo `.APP`, que se carga en la dirección 0 y se ejecuta. Si no hay acción dice «No
action for this file type»; en Windows un `.APP` dice «Programs only run on the
MiniCPU». Los errores se quedan en la barra de estado hasta la siguiente tecla.

El shell vive en el **último MB de la RAM** (`0x01F00000`), así que los programas se
ensamblan en 0 como siempre. Al cargar uno (`ms_exec_mini.c`): lo copia a 0, espera a que
terminen las escrituras, **recorre 8 KB de NOP** en `0x01EFE000` para vaciar la caché de
instrucciones (nada la invalida desde un programa) y salta a 0. Cuando el programa
termina, `crt0.s` mira si el shell sigue en `0x01F00000` y salta a él; si no, `HALT`.
El shell empieza con una cabecera (un salto y «MINI-SHELL») que `crt0` reconoce.

`../pc/` es la carpeta que se sirve como `/pc`; `..\pc\sync.ps1` la llena con los programas
de `apps/` (`HOLA.APP`, `ICONVIEW.APP`). Sus binarios no se suben a git.

## Compilar y probar

Desde un entorno de MSVC (`..\v.tui\import-vsdev-env.ps1`):

```powershell
nmake /f Makefile.msvc            # mini-shell.exe
nmake /f Makefile.msvc test       # 14 guiones sobre test\sd y test\pc
$env:MS_SD_ROOT = "test\sd"       # la carpeta que hace de tarjeta (por defecto .\sd)
$env:MS_PC_ROOT = "test\pc"       # la que hace de PC; sin ella no hay /pc
.\mini-shell.exe
```

`test\console_script.c` es un backend de consola con teclas guionizadas
(`MS_SCENARIO=1..14`; del 1 al 10 con dos listas, del 11 con vista previa): al agotarse
las teclas imprime la pantalla, y `test\run_scenarios.ps1` la compara con
`test\expected_N.txt` (`-Update` los regenera). La salida solo lleva caracteres, no
colores, y un medio bloque sale como `#`. `test\sd` y `test\pc` llevan `-text`
(`.gitattributes`): los tamaños de los ficheros cuentan.

## MiniCPU (prototipo 45)

```powershell
nmake /f Makefile.msvc mini       # con vcvars32.bat; deja _build\ms_mini.bin (~186 KB)
nmake /f Makefile.msvc mini-run   # la sube a la placa con run_top.ps1
```

`ms_mini.bin` está ensamblado para `0x01F00000` (`--base`) y **no sirve cargado en 0**.
`run_top.ps1` escribe en 0 un trampolín (`top_trampoline.asm`: `LI R1, 0x01F00000` y
`JR R1`), el shell en esa dirección, y arranca la CPU.

`ms_unity_mini.c` agrupa la TUI, la consola MMIO y la aplicación en una unidad; el
runtime del VFS, FatFs y el driver de la SD van como ficheros aparte (`mini-cc`). Los
datos estáticos del shell caben justo: pasados 128 KB entre el código y el `.inc` del
runtime, un `JAL` no llega y el ensamblador lo dice («offset de branch fuera de rango»).
Por eso `ROW_CAP` es 48 en la placa. `/sd` es de solo lectura salvo que se compile con
`-D VFS_SD_WRITABLE=1`, que el shell no usa todavía.

- **Con teclado de verdad:** `monitor.py input` (por la UART no llegan F5, F10 ni F1).
  Para tener `/pc`: `python 45.fpga-cpu-sd\monitor.py input --fs carpeta` (sin `--run`: con
  el shell ya corriendo, la CPU rechaza `run`).
- **`input --script` no sirve `--fs`**: el monitor ignora `--fs` y `--run` con un guion.
  Para probar `/pc` con teclas guionizadas, el simulador:

```powershell
python tools\mk_fat_image.py --fat32 card.img (ls test\sd | % FullName)
python 1.isa\asm2\mini-asm.py 46.mini-shell\top_trampoline.asm -o tramp.bin
python 2.cpu-sim-func\minicpu_sim.py tramp.bin --load 0x01F00000 _build\ms_mini.bin `
    --sd-image card.img --serial-fs test\pc --input-script test\mini_input_browse.txt `
    --console-output screen.txt --run-limit 70000000
```

El simulador va a ~200 K instrucciones por segundo: los guiones llevan esperas cortas.
No modela la caché de instrucciones: un fallo del barrido de 8 KB solo se vería en la
placa.

## Ocultos, `/pc` automático y barra de carga

- **F4** (View → Show hidden) muestra u oculta los nombres que empiezan por `.`. Por defecto
  están ocultos (salvo `..`).
- Si en la raíz no hay `pc`, el shell vuelve a preguntar si hay PC cada 4 s (`PC_PROBE_MS`),
  sin F5. Cada pregunta sin PC bloquea ~0,5 s.
- Los programas de 64 KB o más (`MS_PROGRESS_MIN`) muestran `NOMBRE [####....] NN%` en la
  barra de estado mientras se cargan. La barra debe caber en ~36 caracteres.

## Directorio actual

El runtime (`vfs.c`) tiene `chdir`/`getcwd` (`<unistd.h>`) y las rutas relativas cuelgan de
él. Al lanzar un `.APP` el shell deja su carpeta en `0x01EFD000` (`"CWD1"` + ruta) y el
runtime del programa la lee al primer uso. Por eso el límite de carga baja a `0x01EFD000`.

## Iconos

- Carpeta: `.directory.ico` dentro de ella. `/sd` y `/pc` llevan uno incorporado
  (`ms_builtin_icons.h`).
- Programa: `.NOMBRE.ICO` junto a `NOMBRE.APP` (p. ej. `pc/apps/.BASIC.ICO`).
- Todos se generan con `icons/make_icons.py` (32x32, 16 colores).
## Pendiente

- Más acciones por tipo (`.BAS`, `.FTH`…); `.app` o `.bin` como extensión final.
- «Set as root» (`fs_mount("/", carpeta)`) para elegir la raíz por defecto de los programas.
- Copiar, borrar, crear carpetas (la escritura en `/sd` ya existe en el runtime).
- Probar `/pc` y la vista previa en la placa con un teclado interactivo.
