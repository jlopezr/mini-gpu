; Un bloque SIN dispositivo da error, no cero (mmio.md v2 §4.3).
; En v1 esto era "una ranura de 256 B vacia dentro de la pagina"; en v2 es un
; bloque entero del mapa que este prototipo no implementa.
.include "mmio.inc"

; 0x8090_0000 no es de ningun prototipo. Antes se usaba MMIO_TIMER_BASE, pero el
; temporizador ya existe en los prototipos con la capability exceptions (48).

    LI    R1, 0x80900000
    LOAD  R2, R1, 0
    HALT
