# Estado de los prototipos: builds, pruebas en placa y problemas conocidos

**Fecha:** 25-dic-2026. Complementa a [resumen-prototipos.md](resumen-prototipos.md), que dice
**qué hace** cada prototipo y qué mapa de direcciones implementa (y quedó en noviembre).
Este documento dice **cómo está** cada uno: qué bitstream tiene, qué se ha probado en la
placa, qué problemas se han visto y cuáles se entienden.

Cada hecho lleva su origen, porque no todos valen lo mismo:

| Marca | Significa |
|---|---|
| **[placa]** | Observado en la ULX3S. |
| **[banco]** | Reproducido en simulación o en un banco de RTL. |
| **[código]** | Leído en el RTL o en el runtime, sin ejecutarlo. |
| **[nota]** | Viene de una nota de sesión anterior y **no se ha vuelto a comprobar hoy**. |

El estado de los builds sale de `build-list --prototypes` (25-dic). Una línea de ese listado
puede estar desfasada si alguien ha cambiado fuentes después: `STALE` significa justo eso.

---

## 1. Foto rápida de la línea activa (36 a 49)

| Proto. | Qué es | apio | Diamond | Suite en placa (`BOARD`) |
|---|---|---|---|---|
| 36 | CPU + GPU | STALE, build fallido | vigente, pasa timing | 79/79 (24-nov) |
| 37 | CPU + GPU (mk2) | STALE, build fallido | vigente, pasa timing | 97/97 (24-nov) |
| 38 | CPU segmentada, D-cache e I-cache | STALE, interrumpido | STALE, pasaba timing | 79/79 (24-nov, sobre un bitstream ya STALE) |
| 42 | 38 con audio HDMI | nunca construido | STALE, pasaba timing | 77/77 (24-nov, STALE) |
| 44 | GPU segmentada, ROP y audio | sin bitstream (build fallido) | STALE, build fallido | sin probar |
| 45 | CPU con microSD (`/sd` y `/pc`) | **vigente**, pasa timing | STALE | sin probar |
| 47 | 44 con `NUM_LANES` (4 carriles) | nunca construido | «vigente» pero **no cierra timing** y figura como `RUNNING` desde el 21-dic: parece un registro huérfano [código] | sin probar |
| 48 | 45 + excepciones, CSR, IRQ y timer | **vigente**, pasa timing | vigente, pasa timing | apio: 74/78 (25-dic) |
| 49 | 48 + la GPU de 4 carriles del 47 | **en síntesis** (iteración ~1.050.000 del placer) | vigente, pasa timing | sin probar |

Timing de los vigentes (frecuencia alcanzada / requerida, MHz):

| Proto. | Herramienta | `clk` | `clk_mem` |
|---|---|---|---|
| 45 | apio | 53,0 / 50 | 100,2 / 100 |
| 48 | apio | 50,2 / 50 | 111,5 / 100 |
| 48 | Diamond | 54,3 / 50 | 109,3 / 100 |
| 49 | Diamond | 55,1 / 50 | 104,5 / 100 |

El 49 con Diamond usa 63.723 LUT4 de 83.640 (el 76 %).

**Qué usar para cada cosa**

| Quiero... | Usar |
|---|---|
| Probar el shell, `/pc`, vídeo o audio en la placa | Siempre un **bitstream de apio** (ver §3.1). Hoy: 45 o 48. |
| Ver una excepción en la placa | 48 con apio. |
| CPU + GPU con excepciones | 49, cuando acabe el build de apio. Con Diamond el vídeo sale en negro y el shell no arranca. |
| Solo comparar área y timing | Diamond. |

---

## 2. Probado en la placa hoy (25-dic)

- **48 apio, shell residente:** arranca y la CPU sigue en marcha [placa].
- **48 apio, excepción de verdad:** un programa de prueba (`DIV0.APP`, dos llamadas anidadas y
  una división por cero) provoca `Division by zero (4)`; el manejador guarda el estado, el
  shell se reinicia y abre la ventana roja con `EPC`, la instrucción `DIV`, `SP`, `RA` y las dos
  direcciones de retorno de la pila [placa]. Se leyó también la pantalla por el monitor
  (`monitor.py screen`, con un guion que pulsa las teclas).
- **Salto de `JR` a una dirección y `BRA` sobre palabras de datos:** pasa en el 45 y en el 48
  con apio, y falla en el 49 con Diamond (ver §3.2) [placa].
- **Vídeo (patrón de pruebas por HDMI):** sale con el 48 de apio; sale en **negro** con el 48 de
  Diamond y con el 49 de Diamond [placa, a ojo].

---

## 3. Problemas conocidos

### 3.1 Con causa conocida

| Problema | Prototipos | Estado |
|---|---|---|
| **Diamond deja el HDMI en negro.** El informe de timing da PASS aunque el vídeo no funcione, así que no se puede deducir el vídeo de los Fmax. La causa de fondo no se ha investigado. | 45 (Diamond 13-dic, `FRAME_COUNT=0`), 48 y 49 [placa] | **Abierto.** Evitar Diamond para pruebas con vídeo. |
| **Contadores de 4 bits en `cpu_dmem_adapter`**: con 16 o más peticiones en vuelo un `LOAD` recibía el acuse de una escritura. Causa de un cuelgue del *racer* en el 45. | 38, 42, 44, 45, 47 (48 y 49 lo heredan) | **Corregido** el 21-dic (`2922316`), con un banco que falla sin el arreglo [banco] y confirmado en placa (3/3 completaba, antes siempre se paraba) [nota]. Los prototipos 18 a 37 usan otro adaptador y **no se han revisado**. |
| **`gpu_sm` se interbloqueaba si un warp saltaba con un `LOAD` pendiente.** Era la causa del *timeout* de `race/rotate-c` en la 47. | 44 y 47 (49 lo hereda) | **Corregido** el 20-dic (`3c0ec63`, `x_control_capture`) [código]. La 36 y la 37 no tenían el fallo. |
| **Reset en el reloj de píxel con Diamond.** Diamond promovía el `reset` a recurso primario y la FPGA se colgaba al programarla. | 18 | **Apaño que funciona:** `PROHIBIT PRIMARY NET` en el reset (5/5 frente a 0/5). Falta descartar que fuera suerte de colocación. [nota] |

### 3.2 Visto, causa no encontrada

| Problema | Prototipos | Qué se sabe |
|---|---|---|
| **Cuelgue con `dcache.pending = 7`.** Todas las peticiones están respondidas y el adaptador libre, pero `pending` vale 7 (−1 en 3 bits), así que ningún `LOAD` se acepta. Ya vale 7 nada más configurar la FPGA, con la CPU parada: el adaptador hace una lectura a 0 que la dcache no cuenta. | 47 (la dcache es idéntica en 38, 42, 44, 45, 48 y 49) | Depende del bitstream: mismo RTL, unos cuelgan y otros no. Se descartaron el GSR y los cruces entre relojes. Añadir un indicador dentro de la dcache **hizo que no se colgara**, así que cualquier diagnóstico cambia la colocación. **Decisión: no poner parches defensivos que lo oculten** (p. ej. saturar `pending`); solo instrumentación para diagnosticar. [placa, nota del 20-dic] |
| **El shell no arranca con el 49 de Diamond.** La CPU se para con error 5 (codificación inválida) en `0x01F00008`, justo tras un `BRA` que salta sobre una firma de texto. La palabra que hay ahí es un `ADDI` legal, así que **no se explica por la codificación**. | 49 con Diamond | Con el mismo RTL (el del 48), el 48 de apio y el 45 de apio lo pasan. Apunta al bitstream de Diamond (inicialización o memoria mal ajustada), no a la lógica. **Falta probar el 48 de Diamond y el 49 de apio.** [placa] |
| **Tras una parada por error el monitor deja de responder** (`reset` y las demás órdenes dan *timeout*). Hay que reprogramar la FPGA. También se vio tras una carga completa con `board-load` sin `--no-run`. | 48 y 49 (no comprobado en el 45) | Sin investigar si es del RTL del monitor o del cliente. [placa] |
| **Banco de registros en RAM (35):** en la placa falla (45 de 70, bits 8 y 9) aunque la simulación y el timing pasan. Con la CPU parada, `memory-test` también falla en la SDRAM. | 35 | Sin causa. Nota explícita: **no propagar** ese cambio. [nota del 9-oct] |
| **Respuesta fantasma en los puentes:** justo tras programar sobra una respuesta en el *hold* de los puentes 0 y 1; `instruction_buffer` la toma por la suya y los programas acaban con el `pc` desplazado 0x10. | 36 y 37 (y la 36 con Diamond) | Detectado el 8-nov, con una defensa en el RTL. **No he comprobado hoy si el arreglo está en las demás carpetas.** [nota] |

### 3.3 Huecos de diseño (sin fallo observado)

| Hueco | Dónde | Detalle |
|---|---|---|
| **La D-cache no se invalida al acabar un kernel de GPU.** Solo se invalida con `cpu_halted` y `ROPWAIT INV`, y `gpu_run` no lo hace. Si la CPU tiene en cache líneas del búfer que escribió la GPU, lee datos viejos. | 47 y 49 | [código]. **No probado en la placa.** Ver [coherencia-caches.md](../1.isa/coherencia-caches.md). |
| **Marca de trama de `/pc` sin escape.** La marca es `0x1C 'F'` en el mismo canal que el texto; un programa que imprima esos dos bytes confunde al servicio de ficheros, que además se queda esperando la longitud que lea. | 45, 48, 49 (y todo el que use `/pc`) | [código]. Propuesta barata: validar operación, longitud y tiempo antes de aceptar la trama. |
| **Comentario desfasado** en `instruction_buffer.v` («la CPU no escribe su propio código»): `ms_exec` copia programas con `STORE`. | Corregido en 38, 42 y 44; **pendiente en 45, 47, 48 y 49** para no dejar STALE builds vigentes. | [código] |
| **La I-cache solo se invalida con `reset` o al parar la CPU.** Cargar un programa exige un «trineo» de 2048 instrucciones. | 38 a 49 | Propuesta: `FENCE` ([coherencia-caches.md](../1.isa/coherencia-caches.md)). |

---

## 4. Lo que falta por hacer en RTL

| Pendiente | Prototipos | Nota |
|---|---|---|
| Diagnosticar el cuelgue de `dcache.pending` sin ocultarlo | 47 y herederos | Exponer el estado por MMIO sin cambiar la colocación. |
| Probar el 49 con apio (vídeo, shell, suite) | 49 | Cuando acabe la síntesis. |
| Probar el 48 con Diamond con el test de `JR` + `BRA` | 48 | Para separar «Diamond» de «RTL del 48». |
| `FENCE` con indicadores `I`, `D` y `W` | nuevo | Opcode: `type = 6` de la familia `0x3E`, reservado. |
| Modo vectorizado de `TVEC` (hoy todas las excepciones e interrupciones entran por la misma dirección) | 48 y 49 | Diseñado, no implementado; el reparto de la tabla está en [excepciones-interrupciones.md](../1.isa/excepciones-interrupciones.md). |
| NMI para HOME | 48 y 49 | Falta localizar el pin del botón en la serigrafía de la v3.1.8. |
| Depuración por hardware (breakpoints por PC, vigilancia de datos, buffer circular de saltos) | 48 y 49 | Diseñado, no implementado. |
| Bit `exceptions` en `ISA_PROFILE` | 48 y 49 | Toca el generador de sysid, la documentación y las pruebas. |
| Probar en la placa el temporizador y el controlador de interrupciones | 48 y 49 | Hasta ahora solo en el simulador. |
| Corregir el comentario de `instruction_buffer.v` | 45, 47, 48, 49 | Cuando haya que tocar su RTL por otro motivo. |

Pendiente no de RTL: los **tres casos de la suite que no se pudieron preparar** en el 48
(necesitan `make` y el entorno de 32 bits de MSVC); el resultado de la última ejecución no
está registrado, hay que volver a lanzarlos.

---

## 5. Cómo mirar el estado

```powershell
tools\build-list.ps1 --prototypes                # builds, STALE/CURRENT y suite en placa
board-upload -p 48 -t apio -y                    # carga el último build de apio con fuentes vigentes
python 48.fpga-cpu-exceptions\monitor.py status  # CPU parada o en marcha, error y pc
python 48.fpga-cpu-exceptions\monitor.py screen  # lee la pantalla de texto por el monitor
```

Notas de uso:

- El monitor comparte el puerto serie con la ventana de entrada: para usar otro comando hay
  que cerrar la ventana, o lanzar un guion con `monitor.py input --script`.
- Tras una parada por error, reprogramar la FPGA antes de seguir.
- Cambiar un `.v` de un prototipo, aunque sea un comentario, deja su bitstream en `STALE`; no
  se toca una carpeta mientras se sintetiza.
