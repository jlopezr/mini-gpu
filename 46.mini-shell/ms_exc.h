/*
 * Exception report: what the shell shows when a program (or the shell) takes an
 * exception on a prototype with the `exceptions` capability (48, 49; 1.isa/isa.md).
 *
 * The handler (ms_exc_mini.inc) runs on whatever state the faulting program left: no
 * stack, no free register. It does the least it can: it stores the 31 registers and the
 * CSRs in a fixed block of memory (the report), sets EPC to the shell's byte 0 and returns
 * with ERET, which restarts the shell. The shell is then in a known state and shows the
 * window with the normal TUI (ms_main.c). The report is cleared only when the user
 * dismisses the window: a second exception while it is still there stops the CPU with an
 * error (a double fault) instead of restarting forever.
 *
 * The layout is shared with ms_exc_mini.inc: change both together.
 */
#ifndef MS_EXC_H
#define MS_EXC_H

#define MS_EXC_REPORT   0x01EFC000u     /* just under the "CWD1" block (ms_exec_mini.c) */
/* Small on purpose: the handler tests it with one ADDI, and a 32-bit constant would need a
 * free register it does not have. A stale value in uninitialised RAM is guarded twice:
 * `check` must also equal (cause ^ epc) + MS_EXC_MAGIC. */
#define MS_EXC_MAGIC    0x5845u         /* "XE" */
#define MS_EXC_NAME_CAP 64

typedef struct MsExcReport {
    unsigned magic;                     /* MS_EXC_MAGIC while a report is waiting to be shown */
    unsigned cause;                     /* CAUSE: 1 invalid opcode, 2 memory, 3 TRAP, 4 div by 0, 5 encoding, 8 BREAK */
    unsigned epc;                       /* the instruction that took the exception */
    unsigned badaddr;                   /* BADADDR: the address of a memory fault */
    unsigned status;                    /* STATUS as the CPU left it: IN_EXC=1 */
    unsigned irq_mask;
    unsigned loaded_size;               /* bytes of the program file, 0 if the shell was running */
    unsigned check;                     /* (cause ^ epc) + MS_EXC_MAGIC: proves the handler wrote the block */
    unsigned reg[32];                   /* R0..R31 as they were when the exception happened */
    char program[MS_EXC_NAME_CAP];      /* the path ms_exec started, "" if none */
} MsExcReport;

/* 1 if this prototype has the timer and the interrupt controller, which is how we know it
 * has the exceptions extension (ISA_PROFILE has no bit for it yet). */
int ms_exc_available(void);
/* Points TVEC at the handler and sets STATUS.EE. Only when ms_exc_available(). */
void ms_exc_install(void);
/* A copy of the report that is waiting, or 0. Also forgets which program was running, so
 * that an exception in the shell itself is not blamed on the last program. */
const MsExcReport *ms_exc_take(void);
/* The window was dismissed: the next exception may be reported. */
void ms_exc_acknowledge(void);
/* Called by ms_exec just before it jumps to a program. */
void ms_exc_note_program(const char *path, unsigned size);

/* Bytes of RAM, and one word of it. The window never dereferences an address itself: the
 * address in a report can be anything, and a load from a device that is not there is an
 * exception inside the shell. ms_exc_read_word() is 0 for an address that is not aligned
 * or not in RAM. */
unsigned ms_exc_memory_size(void);
int ms_exc_read_word(unsigned address, unsigned *word);

#endif
