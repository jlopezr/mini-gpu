# mini-shell

Un gestor de ficheros a lo Norton Commander para la MiniCPU, con la TUI de
`../v.tui` (sin copiarla). Por ahora **solo mira**: no copia, borra ni ejecuta.

```text
 File  Help
╔═ /sd/DOCS ═══════════════════════════╗┌─ / ──────────────────────────────────┐
║..                               <DIR>║│pc                               <DIR>│
║alpha.txt                            1║│sd                               <DIR>│
║NOTES.TXT                           70║│                                      │
║Zeta.txt                             1║│                                      │
╚══════════════════════════════════════╝└──────────────────────────────────────┘
 F1 Help  F5 Reload  F10 Exit                                      Zeta.txt  1 bytes
```

## Un solo árbol, como en Unix

Es el del VFS del runtime (`../runtime/src/vfs.c`): la raíz `/` tiene los puntos de
montaje `sd` (la microSD) y `pc` (una carpeta del PC). Los dos paneles se mueven
libres por ese árbol; el activo lleva doble borde.

- `/` no pertenece a ningún volumen: la dibuja el shell. `sd` siempre sale (la tarjeta
  puede no contestar al abrirla: «Cannot read this folder»). `pc` solo si hay un PC
  sirviendo ficheros (`fs_host_present`); **F5 en la raíz vuelve a preguntar**.
- Las carpetas van primero, luego por nombre sin distinguir mayúsculas. `..` sube.
- Los nombres de 100 caracteres o más y lo que pase de 256 entradas se omiten, y la barra
  de estado dice cuántas.

| Tecla | |
|---|---|
| flechas, letra | mover; una letra salta al siguiente nombre que empieza por ella |
| Enter | entrar en la carpeta |
| Backspace | subir (deja seleccionada la carpeta de la que vienes) |
| Tab | cambiar de panel |
| F5 | recargar el panel activo (en la raíz, volver a buscar el PC) |
| F1 / F10 | About / salir |

## Compilar y probar

Desde un entorno de MSVC (`..\v.tui\import-vsdev-env.ps1`):

```powershell
nmake /f Makefile.msvc            # mini-shell.exe
nmake /f Makefile.msvc test       # 8 guiones sobre test\sd y test\pc
$env:MS_SD_ROOT = "test\sd"       # la carpeta que hace de tarjeta (por defecto .\sd)
$env:MS_PC_ROOT = "test\pc"       # la que hace de PC; sin ella no hay /pc
.\mini-shell.exe
```

`test\console_script.c` es un backend de consola con teclas guionizadas
(`MS_SCENARIO=1..8`): al agotarse las teclas imprime la pantalla, y
`test\run_scenarios.ps1` la compara con `test\expected_N.txt` (`-Update` los regenera).
`test\sd` y `test\pc` llevan `-text` (`.gitattributes`): los tamaños de los ficheros
cuentan.

## MiniCPU (prototipo 45)

```powershell
nmake /f Makefile.msvc mini       # con vcvars32.bat; deja _build\ms_mini.bin (~188 KB)
nmake /f Makefile.msvc mini-run   # la sube a la placa
```

`ms_unity_mini.c` agrupa la TUI, la consola MMIO y la aplicación en una unidad; el
runtime del VFS, FatFs y el driver de la SD van como ficheros aparte (`mini-cc`).
`/sd` es de solo lectura salvo que se compile con `-D VFS_SD_WRITABLE=1`, que el shell
no usa todavía.

- **Con teclado de verdad:** `monitor.py input` (por la UART no llegan F5, F10 ni F1).
  Para tener `/pc`: `python 45.fpga-cpu-sd\monitor.py input --fs carpeta --run`.
- **`input --script` no sirve `--fs`**: el monitor ignora `--fs` y `--run` con un guion.
  Para probar `/pc` con teclas guionizadas, el simulador:

```powershell
python tools\mk_fat_image.py card.img (ls test\sd | % FullName) --fat32
python tools\sim-cpu _build\ms_mini.bin --sd-image card.img --serial-fs test\pc `
    --keyboard --input-script test\mini_input_browse.txt --console-output screen.txt `
    --run-limit 70000000
```

El simulador va a ~200 K instrucciones por segundo: los guiones llevan esperas cortas.

## Pendiente

- Ejecutar según el tipo de fichero (tabla extensión → acción; `.app` o `.bin`), y con
  ello cargar binarios: hoy los programas se cargan en la dirección 0, donde vive el shell.
- «Set as root» (`fs_mount("/", carpeta)`) para elegir la raíz por defecto de los programas.
- Copiar, borrar, crear carpetas (la escritura en `/sd` ya existe en el runtime).
- Probar `/pc` en la placa con un teclado interactivo (`monitor.py input --fs`).
