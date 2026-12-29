.text
.globl _start
_start:
bss_start_address:
    MOVHI R5, 0
    ORI R5, R5, 0
bss_end_address:
    MOVHI R6, 0
    ORI R6, R6, 0
    ADDI R30, R6, 15
    ANDI R7, R30, 15
    SUB R30, R30, R7
    ADDI R30, R30, 8192
clear_bss:
    BGEU R5, R6, call_main
    STOREB R0, R5, 0
    ADDI R5, R5, 1
    BRA clear_bss
call_main:
    JAL R31, main_placeholder
main_placeholder:
    HALT
