; crt0 de la CPU (MiniABI, abi.md seccion 3): el arranque que antes emitia mini-lcc
; en cada .s. Se usa con `mini-lcc --no-crt`:
;
;     .include "crt0.s"        ; primero: `_start` tiene que quedar en la direccion 0
;     .include "programa.s"    ; el .s de mini-lcc, con `main`
;
; `.include "crt0.s"` desde una carpeta distinta pide `-I runtime/src`.
;
; Pone la pila al final de `__stack`, llama a `main` y, cuando vuelve, o salta al mini-shell si esta
; residente en el ultimo MB de la RAM, o para. La pila va en .bss, despues de todo lo demas; cambiar
; `CRT_STACK_SIZE` cambia el tamano (8 KiB como el arranque del compilador; 32 KiB de RAM en total en el
; prototipo 6, 32 MiB en los que tienen SDRAM).
;
; Mini-shell residente (46.mini-shell): se ensambla con `--base 0x01F00000` y `-D CRT_SHELL`, que le
; pone una cabecera en su byte 0 (un salto sobre ella y la firma "MINI-SHELL"). Los demas programas, que
; se cargan en 0, miran al terminar si esa firma esta en `SHELL_BASE` y, si es asi, saltan a su byte 0;
; el shell vuelve a poner su pila y sigue. Sin firma, o con menos de 32 MiB de RAM, hacen `HALT`.
; Con `-D CRT_NO_SHELL_RETURN` un programa no lleva esa comprobacion y siempre para: el prototipo 6
; (32 KiB y sin bloque SYSID) la necesita.
    .once
    .ifndef CRT_STACK_CUSTOM                ; `mini-cc --stack N` define CRT_STACK_SIZE antes de incluir crt0
    .equ CRT_STACK_SIZE, 8192
    .endif
    .equ SHELL_BASE, 0x01F00000
    .equ SHELL_MAGIC_1, 0x494E494D          ; "MINI"
    .equ SHELL_MAGIC_2, 0x4548532D          ; "-SHE" (sigue "LL")
    .equ SHELL_MIN_MEMORY, 0x02000000       ; el shell vive en el ultimo MB de 32 MiB
    .equ SYSID_MEM_SIZE, 0x80000014
    .text
    .globl _start
_start:
    .ifdef CRT_SHELL
    BRA  _crt_entry                         ; byte 0: salta la cabecera
    .word SHELL_MAGIC_1                     ; +4
    .word SHELL_MAGIC_2                     ; +8
    .word 0x00004C4C                        ; +12: "LL"
_crt_entry:
    .endif
    LI   R30, __stack+CRT_STACK_SIZE
    JAL  R31, main
    .globl __mini_exit
__mini_exit:
    .ifndef CRT_SHELL
    .ifndef CRT_NO_SHELL_RETURN
    LI   R2, SYSID_MEM_SIZE
    LOAD R3, 0(R2)
    LI   R4, SHELL_MIN_MEMORY
    BLTU R3, R4, _crt_halt                  ; sin tanta RAM no puede haber shell
    LI   R2, SHELL_BASE
    LOAD R3, 4(R2)
    LI   R4, SHELL_MAGIC_1
    BNE  R3, R4, _crt_halt
    LOAD R3, 8(R2)
    LI   R4, SHELL_MAGIC_2
    BNE  R3, R4, _crt_halt
    JR   R2                                 ; vuelve al shell; el R1 de main se pierde
    .endif
    .endif
_crt_halt:
    HALT
    .bss
    .comm __stack, CRT_STACK_SIZE
