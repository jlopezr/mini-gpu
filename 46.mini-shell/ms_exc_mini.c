/*
 * MiniCPU: the exception report (ms_exc.h) as the shell sees it. The handler itself is in
 * ms_exc_mini.inc; this is the C side that installs it and picks up what it left.
 */
#include <string.h>

#include "ms_exc.h"
#include <mmio.h>

#define TIMER_BIT  (1u << 6)
#define INTC_BIT   (1u << 7)

/* The report block is plain RAM just under the program-environment block. */
#define REPORT ((volatile MsExcReport *)MS_EXC_REPORT)

/* ms_exc_mini.inc */
extern void ms_exc_install_handler(void);

int ms_exc_available(void)
{
    /* ISA_PROFILE has no bit for the extension yet; the prototypes that have it (48, 49) are the ones
     * with a timer and an interrupt controller, and the 45 gives an invalid opcode on the first CSRW. */
    unsigned devices = REG(SYSTEM_DEVICES);

    return (devices & (TIMER_BIT | INTC_BIT)) == (TIMER_BIT | INTC_BIT);
}

void ms_exc_install(void)
{
    ms_exc_install_handler();
}

unsigned ms_exc_memory_size(void)
{
    return *(volatile unsigned *)0x80000014u;   /* SYSTEM.MEM_SIZE; the read also drains the write buffer */
}

int ms_exc_read_word(unsigned address, unsigned *word)
{
    if ((address & 3u) != 0u || address + 4u > ms_exc_memory_size() || address + 4u < address)
        return 0;
    *word = *(volatile unsigned *)address;
    return 1;
}

const MsExcReport *ms_exc_take(void)
{
    static MsExcReport copy;
    volatile MsExcReport *r = REPORT;
    unsigned i;

    if (r->magic != MS_EXC_MAGIC || r->check != ((r->cause ^ r->epc) + MS_EXC_MAGIC))
        return 0;
    /* A copy: the block itself keeps its magic until the window is dismissed, so a second exception while
     * the first is on screen is a double fault, and the window is drawn with the TUI, which uses the stack. */
    copy.magic = r->magic;
    copy.cause = r->cause;
    copy.epc = r->epc;
    copy.badaddr = r->badaddr;
    copy.status = r->status;
    copy.irq_mask = r->irq_mask;
    copy.loaded_size = r->loaded_size;
    copy.check = r->check;
    copy.reg[0] = 0;
    for (i = 1; i < 32; ++i)
        copy.reg[i] = r->reg[i];
    for (i = 0; i < MS_EXC_NAME_CAP; ++i)
        copy.program[i] = r->program[i];
    copy.program[MS_EXC_NAME_CAP - 1] = '\0';
    return &copy;
}

void ms_exc_acknowledge(void)
{
    REPORT->magic = 0u;
    /* A program started after this must not be blamed for what the shell does by itself. */
    REPORT->loaded_size = 0u;
    REPORT->program[0] = '\0';
}

void ms_exc_note_program(const char *path, unsigned size)
{
    volatile MsExcReport *r = REPORT;
    unsigned i;

    if (r->magic == MS_EXC_MAGIC)
        return;                              /* a report is waiting: leave its program name alone */
    r->loaded_size = size;
    for (i = 0; i < MS_EXC_NAME_CAP - 1 && path[i] != '\0'; ++i)
        r->program[i] = path[i];
    r->program[i] = '\0';
}
