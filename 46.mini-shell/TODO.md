- podemos poner en el shell en view, una opcion para cambiar de fuente de consola?
sino recuerdo mal teniamos 3 disponibles.

## Invalidación de la caché de instrucciones (el cuelgue de HOLA tras BASIC)

- **Síntoma:** lanzar `HOLA.APP` justo después de `BASIC.APP` (sale por el menú) para la CPU con
  error 3, `pc=0x47de0020`. `ICONVIEW` falló igual una vez (error 5). Se reproduce con un guion:
  `monitor.py input --script G --fs pc` (ver `dump` más abajo).
- **Demostrado en la placa:** la RAM tiene bien el código de `HOLA` mientras corre; con un `halt`
  y `run` por el monitor en mitad de la espera, el programa termina y vuelve al shell. Es la caché
  de instrucciones (`instruction_buffer.v`, solo se vacía con reset o parada).
- **El barrido por software no basta:** el trineo de NOP de `ms_exec_mini.c` no limpia las líneas
  `0x100..0x11F`, ni ejecutado dos veces. No sabemos por qué.
- **Arreglo previsto (RTL, sin hacer):** que el pulso de `ROPWAIT INV` (`rop_dcache_invalidate`,
  hoy solo para la D-cache) vacíe también la I-cache: `.cpu_halted(cpu_halted || rop_dcache_invalidate)`
  en `instruction_buffer` de `top.v`. Comprobar antes con `instruction_buffer_reset_tb.v` que un
  pulso de un ciclo basta para el detector de flanco. Bitstream nuevo del 45 (+10 min, timing justo).
  Después, el ejecutor llama a `rop_wait_invalidate` y se quita el trineo.
- **Hasta entonces:** entre dos programas, `monitor.py halt` y `run`.

## Operaciones de caché que no dependan del ROP

Revisar los opcodes que tenemos (`1.isa/isa.md`) y decidir qué ofrecer, quizá además de `ROPWAIT INV`:

- Hoy la única forma de invalidar es una función del ROP (`rop_wait_invalidate`), y solo toca la
  D-cache. Un programa sin ROP no tendría por qué usarla ni saber que existe.
- Ideas, sin decidir: una instrucción o un registro MMIO propio (en el bloque SYSTEM) para
  «invalidar I-cache», «invalidar D-cache» y «vaciar el buffer de escritura»; o una única
  «barrera de memoria» (`FENCE`) que haga las tres; o un registro de arranque (`run-at`) para
  saltar a un programa recién cargado sin pasar por el trineo.
- Afecta al ISA común de CPU y GPU, al simulador (que no modela las cachés), al ensamblador y a
  `mini-dbg`. Decidir antes si va en la ISA o solo en MMIO.

## Pendiente del shell y del monitor

- **Salida de BASIC:** F10 abre la barra de menús (`v.tui/tui_menu.c`), así que el «F10 Exit» de la
  barra de estado de BASIC no se ejecuta; se sale con F10, Enter, Down, Enter. Decidir si el
  atajo de salida debe ser otro o si F10 debe salir cuando no hay menú.
- **`/pc` a veces no aparece al arrancar:** si el monitor llega después de que el shell haya
  arrancado, el sondeo de cada 4 s (`PC_PROBE_MS`) no siempre lo detecta; F5 sí. Sin causa conocida.
  Los guiones lo esquivan con F5 al principio.
- **Guiones:** el paso `key press` espera hasta 5 s si el shell está ocupado cargando un programa
  (no lee la cola de teclas), así que un `dump` justo después llega tarde. Para mirar un programa
  en marcha, que espere mucho (una variante de `HOLA` de 60 s) y volcar al acabar el guion.
- **`monitor.py dump`:** ya hecho (estado, registros, código alrededor del `pc`, memoria opcional).
  Faltan los símbolos de `mini-cc` (nombres de función) y breakpoints por software.
- **DOOM** (`pc/games/doom/DOOM.APP`): sin probar en la placa; el WAD sigue incrustado, no sale
  al shell y no se sabe si apaga bien el texto (`MINIGPU_TEXT_OFF`).
- **`AXELF.APP`:** sin probar en la placa (audio y salida por tecla).
- **Raíz del shell:** decidir qué mostrar para `sd` y `pc` (icono del volumen o bienvenida) y si
  `NOMBRE.APP/` pasa a ser una carpeta con su icono dentro.
- **Windows:** `MS_PC_ROOT` sin valor por defecto (apuntarlo a `pc/`).