; ============================================================
; launch_start.asm - la CPU arranca warps de la GPU de uno en uno con WARP_START
;
; Comprueba las reglas de lanzamiento de mmio.md §14.1 que launch-run no toca:
;
;   * WARP_START arranca SOLO los warps pedidos, aunque haya otros configurados
;     (el warp 0 esta configurado y no corre hasta que se pide);
;   * en reposo, WARP_START pone la GPU en marcha sin RUN;
;   * WARP_DONE es pegajoso por warp: arrancar el warp 0 no borra el bit del 1;
;   * el descriptor no se consume al ejecutar, y GPU_CONTROL.RESET lo conserva
;     (y deja WARP_DONE a cero).
;
; El kernel escribe out[tid] = tid*tid + 1 con tid = warp*N + lane, y N (las lanes
; por warp) se lee de GPU_CAPS: el caso vale para cualquier N de 1 a 8.
;
; Registros al terminar:
;   R1 = out[N] - (N*N+1) = 0   tras arrancar solo el warp 1 (out[N] es su lane 0)
;   R2 = out[0]  = 0      el warp 0 aun no ha corrido
;   R3 = out2[0] = 1      tras arrancar el warp 0
;
; Nota: el kernel escribe cada resultado dos veces, en out y en out2, porque la CPU lee
; out[0] antes de lanzar el warp 0 (R2) y su D-cache solo se invalida al parar la CPU o con ROPWAIT INV (que exige la capacidad rop)
; (mmio.md, nota de coherencia del DMA): releer out[0] daria la linea vieja. out2 no se ha leido antes, asi que
; esa lectura va a memoria. En una CPU sin D-cache el resultado es el mismo.
;   R4 = ACTIVE del warp 0 tras ejecutar - mascara = 0   (mascara = (1<<N)-1)
;   R5 = WARP_DONE tras RESET = 0
;   R6 = ACTIVE del warp 0 tras RESET    - mascara = 0
; ============================================================

.include "mmio.inc"

start:
    LI    R10, MMIO_GPU_BASE
    LI    R11, MMIO_GPU_WARPS_BASE
    LI    R12, kernel
    ; Lanes de la GPU, de GPU_CAPS (mmio.md §14.1): R24 = N, R13 = mascara = (1<<N)-1.
    MOVI  R23, 8
    LOAD  R24, R10, MMIO_GPU_CAPS_OFF
    SHR   R24, R24, R23
    ANDI  R24, R24, 0xFF
    MOVI  R13, 1
    SHL   R13, R13, R24
    ADDI  R13, R13, -1

    MOVI  R16, 16                           ; GPU_CONTROL.RESET
    STORE R16, R10, MMIO_GPU_CONTROL_OFF
    MOVI  R17, 64
settle:
    ADDI  R17, R17, -1
    BNE   R17, R0, settle

    ; Apagar los warps 2 a 7 (RESET conserva descriptores de ejecuciones previas).
    MOVI  R18, 6
    ADDI  R19, R11, 32 + MMIO_GPU_WARPS_ACTIVE_OFF
off:
    STORE R0, R19, 0
    ADDI  R19, R19, 16
    ADDI  R18, R18, -1
    BNE   R18, R0, off

    ; Los warps 0 y 1 configurados con el mismo kernel.
    STORE R12, R11, MMIO_GPU_WARPS_PC_OFF
    STORE R13, R11, MMIO_GPU_WARPS_ACTIVE_OFF
    STORE R12, R11, 16 + MMIO_GPU_WARPS_PC_OFF
    STORE R13, R11, 16 + MMIO_GPU_WARPS_ACTIVE_OFF

    ; Arrancar solo el warp 1.
    MOVI  R14, 2
    STORE R14, R10, MMIO_GPU_WARP_START_OFF
wait1:
    LOAD  R15, R10, MMIO_GPU_WARP_DONE_OFF
    BNE   R15, R14, wait1                   ; WARP_DONE == 2: solo el warp 1

    LI    R20, out
    MOVI  R25, 2
    SHL   R26, R24, R25                     ; N * 4
    ADD   R26, R20, R26
    LOAD  R1, R26, 0                        ; out[N], lane 0 del warp 1
    MUL   R27, R24, R24
    ADDI  R27, R27, 1                       ; N*N + 1
    SUB   R1, R1, R27                       ; 0 si coincide
    LOAD  R2, R20, 0                        ; out[0]  = 0

    ; Ahora el warp 0. El bit del warp 1 sigue en WARP_DONE.
    MOVI  R21, 1
    STORE R21, R10, MMIO_GPU_WARP_START_OFF
    MOVI  R22, 3
wait2:
    LOAD  R15, R10, MMIO_GPU_WARP_DONE_OFF
    BNE   R15, R22, wait2                   ; WARP_DONE == 3

    LOAD  R3, R20, 64                       ; out2[0] = 1  (copia sin leer antes: ver nota)
    LOAD  R4, R11, MMIO_GPU_WARPS_ACTIVE_OFF
    SUB   R4, R4, R13                       ; 0 si ACTIVE == mascara

    ; RESET: descarta WARP_DONE y conserva el descriptor.
    STORE R16, R10, MMIO_GPU_CONTROL_OFF
    MOVI  R17, 64
settle2:
    ADDI  R17, R17, -1
    BNE   R17, R0, settle2
    LOAD  R5, R10, MMIO_GPU_WARP_DONE_OFF
    LOAD  R6, R11, MMIO_GPU_WARPS_ACTIVE_OFF
    SUB   R6, R6, R13                       ; 0 si ACTIVE == mascara
    HALT

; ---- GPU: out[tid] = tid*tid + 1 ----
kernel:
    GETTID R1
    MUL    R2, R1, R1
    ADDI   R2, R2, 1
    MOVI   R3, 2
    SHL    R4, R1, R3                       ; tid * 4
    LI     R5, out
    ADD    R4, R4, R5
    STORE  R2, R4, 0                        ; out[tid]
    STORE  R2, R4, 64                       ; out2[tid], 16 palabras mas alla
    HALT

; ---- datos: out (16 palabras) y out2 (otras 16), lo ultimo de la imagen ----
out:
    .word 0, 0, 0, 0, 0, 0, 0, 0
    .word 0, 0, 0, 0, 0, 0, 0, 0
out2:
    .word 0, 0, 0, 0, 0, 0, 0, 0
    .word 0, 0, 0, 0, 0, 0, 0, 0
