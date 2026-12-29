; MiniABI: R1 apunta al jmp_buf. Estas rutinas no crean marco de pila.
.once
.text
.globl setjmp
setjmp:
    STORE R16, R1, 0
    STORE R17, R1, 4
    STORE R18, R1, 8
    STORE R19, R1, 12
    STORE R20, R1, 16
    STORE R21, R1, 20
    STORE R22, R1, 24
    STORE R23, R1, 28
    STORE R24, R1, 32
    STORE R25, R1, 36
    STORE R26, R1, 40
    STORE R27, R1, 44
    STORE R28, R1, 48
    STORE R29, R1, 52
    STORE R30, R1, 56
    STORE R31, R1, 60
    MOVI R1, 0
    JR R31

.globl longjmp
longjmp:
    LOAD R16, R1, 0
    LOAD R17, R1, 4
    LOAD R18, R1, 8
    LOAD R19, R1, 12
    LOAD R20, R1, 16
    LOAD R21, R1, 20
    LOAD R22, R1, 24
    LOAD R23, R1, 28
    LOAD R24, R1, 32
    LOAD R25, R1, 36
    LOAD R26, R1, 40
    LOAD R27, R1, 44
    LOAD R28, R1, 48
    LOAD R29, R1, 52
    LOAD R30, R1, 56
    LOAD R31, R1, 60
    ; El estándar exige que longjmp(env, 0) haga retornar 1.
    SLTU R3, R0, R2
    XORI R3, R3, 1
    OR R1, R2, R3
    JR R31
