# Audio DMA y escrituras pendientes

## El síntoma

El reproductor MOD de `41.MODPlay` se oye correctamente en la placa usando el
mismo RTL de la 42. Doom, en cambio, configura el dispositivo AUDIO y llena su
ring PCM, pero la FIFO que alimenta HDMI permanece vacía.

Esto descarta como causa el cable HDMI, el televisor, los paquetes HDMI o el
formato PCM básico. La diferencia está en el tráfico de memoria: el MOD solo
genera audio; Doom genera audio y, al mismo tiempo, escribe continuamente el
framebuffer.

## Dos caminos hacia la SDRAM

La CPU no manda cada `STORE` directamente a la SDRAM. Primero los agrupa en un
pequeño buffer de combinación de escrituras. Esto acelera mucho el dibujo: una
línea de 16 bytes del framebuffer se puede mandar junta al controlador de
memoria.

Mientras el buffer contiene algo que todavía no ha sido confirmado por SDRAM,
la señal `wb_dirty` vale uno.

El dispositivo AUDIO tiene un DMA: lee la SDRAM por su cuenta para llevar
frames PCM a una FIFO y de ahí a HDMI. El diseño inicial protegía al DMA así:

```verilog
can_read = enabled && !wb_dirty && ...;
```

La intención es razonable: si la CPU acaba de escribir una muestra pero aún la
tiene en su buffer, AUDIO no debe leer la versión vieja de SDRAM.

El problema es que `wb_dirty` es global. No dice *qué* dirección está pendiente.
Si Doom está escribiendo el framebuffer, también bloquea al DMA aunque las
muestras de audio ya estén guardadas correctamente en otra zona de SDRAM.

```text
Doom escribe vídeo       -> wb_dirty = 1
DMA AUDIO quiere leer PCM -> espera
Doom sigue escribiendo vídeo -> wb_dirty sigue siendo 1
DMA AUDIO sigue esperando -> FIFO HDMI se vacía
```

El MOD no pinta vídeo de forma continua. Su buffer de escrituras llega a
vaciarse y AUDIO puede leer, que es por qué sirve como comparación directa.

## El ring PCM

El software y el DMA comparten un anillo de frames estéreo de 32 bits:

```text
CPU escribe frames -> WRITE_CURSOR -> DMA lee frames -> READ_CURSOR
```

`WRITE_CURSOR` indica hasta qué frame puede consumir AUDIO. `READ_CURSOR`
indica hasta cuál ya ha consumido. El productor no puede sobrescribir un frame
que aún no haya pasado `READ_CURSOR`.

Para arrancar sin cortes, Doom debe llenar una parte apreciable del ring antes
de activar AUDIO. En la implementación del backend:

- se configura el ring con AUDIO todavía apagado;
- el primer `mini_update()` lo llena hasta 6144 frames;
- entonces se habilita AUDIO.

Esto evita empezar a reproducir un ring vacío. Es necesario, pero no basta si
el DMA queda bloqueado por escrituras de vídeo posteriores.

## Publicar datos de forma segura

El contrato correcto entre un productor CPU y un consumidor DMA es:

```text
1. CPU escribe los frames PCM.
2. Esos STORE llegan realmente a SDRAM.
3. CPU publica el nuevo WRITE_CURSOR.
4. AUDIO puede leer cualquier frame anterior a WRITE_CURSOR.
```

El paso 3 es un *doorbell* o publicación. Debe tener semántica **release**:
cuando AUDIO observa el cursor nuevo, también debe poder observar todos los
frames anteriores.

En la 42, los accesos MMIO ya se serializan: antes de permitir una escritura
MMIO, `cpu_dmem_adapter` vacía el buffer de combinación y espera las respuestas
de las escrituras anteriores. Por tanto, la escritura de `AUDIO_WRITE_CURSOR`
puede definir directamente la publicación segura:

```c
/* Las stores de PCM ocurren antes de que este MMIO sea visible. */
REG(AUDIO_WRITE_CURSOR) = cursor;
```

Esto es mejor que exigir a cada programa un `FENCE` manual antes del cursor.
Si un programa lo olvidase, podría publicar datos que todavía no llegaron a
SDRAM. Si el propio MMIO es la barrera, no hay nada adicional que olvidar.

Un `FENCE` general sigue teniendo sentido para otros usos de RAM compartida,
pero no debe ser requisito para que la API de audio sea correcta.

## Cambio RTL propuesto

Una vez que `AUDIO_WRITE_CURSOR` tenga documentada y probada esa semántica de
publicación, AUDIO no necesita bloquearse por cualquier `wb_dirty` posterior.
Su condición de lectura puede pasar de:

```verilog
enabled && !wb_dirty && datos_disponibles
```

a:

```verilog
enabled && datos_disponibles
```

Es seguro porque `datos_disponibles` se calcula únicamente respecto de
`WRITE_CURSOR`, y todo lo anterior a ese cursor ya estaba confirmado cuando se
publicó.

No es necesario reservar una región especial no cacheada ni hacer que AUDIO
conozca las direcciones del framebuffer. El mecanismo sirve igual para un DMA
de GPU, red o almacenamiento: escribir datos primero y publicar después por un
registro MMIO con semántica release.

## Verificación necesaria

El cambio debe quedar cubierto por un banco de pruebas que compruebe:

1. Los STORE PCM se confirman antes de que cambie `WRITE_CURSOR`.
2. AUDIO puede empezar una lectura después de publicar el cursor aunque la CPU
   tenga escrituras posteriores de vídeo pendientes.
3. AUDIO nunca lee por delante de `WRITE_CURSOR`.
4. Un productor no puede alcanzar o adelantar `READ_CURSOR` sin que el
   software respete el espacio libre del ring.

La prueba en placa debe ejecutar Doom con `monitor.py input`, que además de
mandar teclado drena la salida serie de la CPU. Sin ese drenaje, los `printf`
de arranque pueden llenar la FIFO serie y detener aparentemente el programa
antes de que llegue a sus actualizaciones normales.
