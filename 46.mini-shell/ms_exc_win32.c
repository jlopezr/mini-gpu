/*
 * Windows build of the shell: there is no CPU to take an exception, so nothing is ever
 * reported. MS_FAKE_EXC in the environment makes ms_exc_take() return a made-up report,
 * which is how the window is checked in the scenario tests (test\console_script.c).
 */
#include <stdlib.h>
#include <string.h>

#include "ms_exc.h"

int ms_exc_available(void)
{
    return getenv("MS_FAKE_EXC") != 0;
}

void ms_exc_install(void)
{
}

static int acknowledged;

const MsExcReport *ms_exc_take(void)
{
    static MsExcReport fake;
    const char *which = getenv("MS_FAKE_EXC");
    unsigned i;

    if (which == 0 || acknowledged)
        return 0;
    memset(&fake, 0, sizeof fake);
    fake.magic = MS_EXC_MAGIC;
    fake.cause = (unsigned)atoi(which);
    fake.epc = 0x00001240u;
    fake.badaddr = 0x02000010u;
    fake.status = 8u;                        /* IN_EXC */
    fake.loaded_size = 0x6000u;
    for (i = 1; i < 32; ++i)
        fake.reg[i] = 0x1000u * i + i;
    fake.reg[30] = 0x00A00000u;              /* SP */
    fake.reg[31] = 0x00001100u;              /* R31 */
    strcpy(fake.program, "/pc/demos/FAULT.APP");
    return &fake;
}

unsigned ms_exc_memory_size(void)
{
    return 0x02000000u;
}

/* Just enough memory for the window to have something to show: a DIV at the EPC of the fake report,
 * a JAL R31 before 0x00001104 and that address sitting in the stack. */
int ms_exc_read_word(unsigned address, unsigned *word)
{
    if ((address & 3u) != 0u || address + 4u > ms_exc_memory_size())
        return 0;
    *word = 0u;
    if (address == 0x00001240u)
        *word = 0x30000000u;                 /* DIV R0, R0, R0 */
    else if (address == 0x00001100u)
        *word = 0xB3E00003u;                 /* JAL R31, +0 */
    else if (address == 0x00A00008u)
        *word = 0x00001104u;
    return 1;
}

void ms_exc_acknowledge(void)
{
    acknowledged = 1;
}

void ms_exc_note_program(const char *path, unsigned size)
{
    (void)path;
    (void)size;
}
