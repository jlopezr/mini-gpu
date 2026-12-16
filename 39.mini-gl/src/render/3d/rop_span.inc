; mgr_fragment_rop_span en ensamblador (solo ROP=1): manda un tramo de fila al ROP sin pasar por una
; estructura en la pila ni llamar a rop_submit_span_compact. 17 instrucciones en vez de unas 36.
;
;   void mgr_fragment_rop_span(const mgr_fragment_t *f, int y, int x0, int x1, mgl_s32 z);
;
; f en R1, y en R2, x0 en R3, x1 en R4 y z en la pila, en 16(R30). De mgr_fragment_t (mgr_stages.h) usa
; color_stride (+8) y depth_stride (+12). Solo toca R5 y R6: hoja, sin pila propia.
; El ROP ya esta configurado por mgr_fragment_rop_begin.
    .once
    .text

    .globl mgr_fragment_rop_span
mgr_fragment_rop_span:
    LOAD R5, R1, 8              ; offset de color: (y * color_stride + x0) * 2
    MUL R5, R2, R5
    ADD R5, R5, R3
    SHLI R5, R5, 1
    LOAD R6, R1, 12             ; offset de Z: (y * depth_stride + x0) * 2
    MUL R6, R2, R6
    ADD R6, R6, R3
    SHLI R6, R6, 1
    ROPSET P0, R5, P1, R6
    SUB R5, R4, R3              ; pixeles
    MOVI R6, 1                  ; filas
    ROPSET P2, R5, P3, R6
    LOAD R5, R30, 16            ; z del primer pixel
    LI R6, 0x1200               ; compacto, sustituye la Z inicial de la configuracion
    ROPSET P5, R5, PMODE, R6
    ROPSUBMIT SPAN
    JR R31
