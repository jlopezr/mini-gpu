; ============================================================
; dcache_inv.asm - dcache_inv() hace visible a la CPU lo que la GPU escribio
;
; La D-cache de la CPU (dcache.v) no se entera de las escrituras de la GPU: si la CPU
; ya leyo una linea, la relee de la cache y ve el dato viejo. Este caso lo ejercita
; con el mismo buffer de principio a fin:
;
;   1. la CPU lee buf entero (2 lineas) y lo ve a cero: ahora esta en la cache;
;   2. la GPU hace memset de buf con PATTERN (gpu_run);
;   3. dcache_inv();
;   4. la CPU relee buf: tiene que ver PATTERN en las ocho palabras.
;
; Sin el paso 3 la lectura del 4 devuelve ceros en una CPU con D-cache; en el
; simulador, que no modela la cache, el caso pasa igual. Pide `rop` porque hoy
; dcache_inv es ROPWAIT INV (runtime/src/dcache.inc).
;
; Registros al terminar:
;   R1 = 0        palabras de buf distintas de 0 en el paso 1
;   R2 = GPU_OK   (0)
;   R3 = 0        palabras de buf distintas de PATTERN en el paso 4
;   R4 = PATTERN  buf[0] en el paso 4
; ============================================================

.include "mmio.inc"

.equ N,       8                     ; palabras: dos lineas de 16 bytes
.equ PATTERN, 0x11223344

start:
    ; ---- 1. leer buf: queda en la D-cache, a cero ----
    LI    R1, buf
    MOVI  R2, N
    MOVI  R3, 0
    JAL   R31, check_fill
    ADD   R21, R1, R0               ; R21 = palabras distintas de 0

    ; ---- 2. la GPU escribe PATTERN en buf ----
    LI    R3, job_args
    LI    R4, buf
    STORE R4, R3, 8
    LI    R4, PATTERN
    STORE R4, R3, 12
    MOVI  R4, N
    STORE R4, R3, 16
    LI    R1, gpu_k_memset
    MOVI  R2, 1
    JAL   R31, gpu_run
    ADD   R22, R1, R0               ; R22 = estado de gpu_run

    ; ---- 3. invalidar ----
    JAL   R31, dcache_inv

    ; ---- 4. releer ----
    LI    R1, buf
    MOVI  R2, N
    LI    R3, PATTERN
    JAL   R31, check_fill
    ADD   R23, R1, R0               ; R23 = palabras distintas de PATTERN
    LI    R5, buf
    LOAD  R24, R5, 0                ; R24 = buf[0]

    ADD   R1, R21, R0
    ADD   R2, R22, R0
    ADD   R3, R23, R0
    ADD   R4, R24, R0
    HALT

; ---- check_fill: R1 = ptr, R2 = nwords, R3 = valor -> R1 = palabras distintas ----
check_fill:
    MOVI  R4, 0
check_fill_loop:
    BEQ   R2, R0, check_fill_end
    LOAD  R5, R1, 0
    BEQ   R5, R3, check_fill_same
    ADDI  R4, R4, 1
check_fill_same:
    ADDI  R1, R1, 4
    ADDI  R2, R2, -1
    BRA   check_fill_loop
check_fill_end:
    ADD   R1, R4, R0
    RET

; ---- el runtime de CPU, la coherencia y los kernels de GPU: una sola imagen ----
.include "gpu_runtime.inc"
.include "dcache.inc"
.include "../gpu_kernels.inc"

; ---- datos: lo ultimo de la imagen ----
job_args:
    .space 32
    .align 16                       ; buf empieza en una linea de la D-cache
buf:
    .space 32                       ; 4 * N
