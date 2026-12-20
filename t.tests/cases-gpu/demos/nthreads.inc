; Cuantos hilos hay, sin saber de antemano las lanes por warp.
;
; Las demos reparten la pantalla por GETTID, y el numero de hilos es 8 warps
; por las lanes de la GPU: 64 con 8 lanes, 32 con 4. No hay instruccion base
; que lo diga (GPU_CAPS y gpu_ids no estan en todos los prototipos), asi que se
; deduce de que hilos existen: el 0 apunta 8, y despues, por turnos, el 8, el 16
; y el 32 apuntan 16, 32 y 64 si es que existen. El BAR entre turnos garantiza
; que gana el ultimo. Vale para 1, 2, 4 y 8 lanes con los 8 warps arrancados.
;
; Entrada: R1 = GETTID. Salida: R3 = numero de hilos, que queda tambien en
; `nthreads_word`. Usa R2 y R3. Lo ejecutan todos los hilos (lleva BAR).

        LI    R2, nthreads_word

        SSY   nthreads_8
        BNE   R1, R0, nthreads_8
        MOVI  R3, 8
        STORE R3, R2, 0
nthreads_8:
        BAR

        MOVI  R3, 8
        SSY   nthreads_16
        BNE   R1, R3, nthreads_16
        MOVI  R3, 16
        STORE R3, R2, 0
nthreads_16:
        BAR

        MOVI  R3, 16
        SSY   nthreads_32
        BNE   R1, R3, nthreads_32
        MOVI  R3, 32
        STORE R3, R2, 0
nthreads_32:
        BAR

        MOVI  R3, 32
        SSY   nthreads_64
        BNE   R1, R3, nthreads_64
        MOVI  R3, 64
        STORE R3, R2, 0
nthreads_64:
        BAR

        LOAD  R3, R2, 0

        .data
nthreads_word:
        .word 0
        .text
