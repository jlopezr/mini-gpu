; Exception handler of the shell (prototypes with the exceptions extension, see ms_exc.h).
;
; The CPU enters here with every register as the faulting code left it, so the first thing is to
; get one free: SCRATCH keeps R1. The report block is at 0x01EFC000 (MS_EXC_REPORT); the layout is
; ms_exc.h and the offsets below follow it: cause +4, epc +8, badaddr +12, status +16, irq_mask +20,
; check +28, Rn at +32+4n. loaded_size (+24) and the program name (+0xA0) belong to ms_exec and
; are left alone.
;
; ms_exc_install_handler()   TVEC = ms_exc_entry, STATUS.EE = 1. Only call it when the CPU has CSRs.
; ms_exc_entry                the handler. A report already waiting (magic set) is a second exception
;                             before the user saw the first one: TRAP inside the handler is a double
;                             fault, which stops the CPU with an error instead of looping.
; Leaves by ERET with EPC = 0x01F00000, so the shell restarts as crt0 does when main returns.

.globl ms_exc_install_handler
ms_exc_install_handler:
    LI    R1, ms_exc_entry
    CSRW  TVEC, R1
    LI    R1, 4                    ; STATUS.EE (bit 2); IE stays off, the shell has no interrupts yet
    CSRW  STATUS, R1
    JR    R31

.align 4
ms_exc_entry:
    CSRW  SCRATCH, R1              ; R1 is the only register we may need before saving
    LI    R1, 0x01EFC000
    LOAD  R1, R1, 0                ; magic of a report nobody has dismissed yet
    ADDI  R1, R1, -0x5845
    BNE   R1, R0, ms_exc_free
    TRAP                           ; double fault: the report on screen is worth more than this one
ms_exc_free:
    LI    R1, 0x01EFC000
    STORE R2, R1, 40               ; R2 and R3 next, then they are free for the CSRs
    STORE R3, R1, 44
    CSRR  R2, SCRATCH
    STORE R2, R1, 36               ; the program's R1
    CSRR  R2, CAUSE
    STORE R2, R1, 4
    CSRR  R3, EPC
    STORE R3, R1, 8
    XOR   R2, R2, R3
    ADDI  R2, R2, 0x5845           ; cause ^ epc, plus the magic: ms_exc_take() recomputes it
    STORE R2, R1, 28
    CSRR  R2, BADADDR
    STORE R2, R1, 12
    CSRR  R2, STATUS
    STORE R2, R1, 16
    CSRR  R2, IRQ_MASK
    STORE R2, R1, 20
    STORE R4, R1, 48
    STORE R5, R1, 52
    STORE R6, R1, 56
    STORE R7, R1, 60
    STORE R8, R1, 64
    STORE R9, R1, 68
    STORE R10, R1, 72
    STORE R11, R1, 76
    STORE R12, R1, 80
    STORE R13, R1, 84
    STORE R14, R1, 88
    STORE R15, R1, 92
    STORE R16, R1, 96
    STORE R17, R1, 100
    STORE R18, R1, 104
    STORE R19, R1, 108
    STORE R20, R1, 112
    STORE R21, R1, 116
    STORE R22, R1, 120
    STORE R23, R1, 124
    STORE R24, R1, 128
    STORE R25, R1, 132
    STORE R26, R1, 136
    STORE R27, R1, 140
    STORE R28, R1, 144
    STORE R29, R1, 148
    STORE R30, R1, 152
    STORE R31, R1, 156
    LI    R2, 0x01F00000           ; SHELL_BASE: the shell restarts, as crt0 does when main returns
    CSRW  EPC, R2
    LI    R2, 0x5845
    STORE R2, R1, 0                ; the magic goes last: a report is valid only when complete
    ERET
