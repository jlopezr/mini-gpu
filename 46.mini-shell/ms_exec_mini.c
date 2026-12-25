/*
 * MiniCPU: load a program at address 0 and jump to it.
 *
 * The shell lives in the last MB of RAM (0x01F00000, see README.md), so the programs
 * keep being built for address 0 as always. What has to be right is what the CPU sees
 * after we copy the program there:
 *
 *   - STORE data. The data port combines writes in a 16-byte buffer that reaches the
 *     SDRAM later. Any MMIO access makes it drain first (cpu_dmem_adapter.v), so one
 *     read of a system register after the last store is the fence. Without it the
 *     first instruction fetches could see the memory from before.
 *
 *   - The instruction cache. 512 lines of 16 bytes, direct mapped, 8 KB. It is only
 *     invalidated by reset or by the CPU halting (instruction_buffer.v), never by a
 *     STORE: a line of the previous program at the same address would run as if it were
 *     the new one. There is no instruction for it, so we replace every line: a sled of
 *     2048 instructions (8 KB, aligned to 8 KB) that only returns at the end. Its tag is
 *     the same in all 512 lines and different from the program's (it is out of the way,
 *     just under the shell), so after it nothing of the old program is left.
 *     (A one-line RTL change to invalidate it on ROPWAIT INV would make this sled
 *     unnecessary.)
 */
#include <stdio.h>
#include <string.h>

#include "ms_exec.h"
#include "ms_exc.h"
#include <mmio.h>

#define SLED_BYTES   8192u
#define SLED_ADDRESS 0x01EFE000u            /* 8 KB aligned, just below the shell */
#define ENV_ADDRESS  0x01EFD000u            /* 4 KB under the sled: "CWD1" and the folder (vfs.c) */
#define ENV_MAGIC    0x31445743u
#define ENV_CAP      256u
#define LOAD_LIMIT   MS_EXC_REPORT          /* a program must fit under the exception report (ms_exc.h) */
#define MIN_MEMORY   0x02000000u            /* the shell is in the last MB of 32 MiB */
#define SYSID_MEM_SIZE (*(volatile unsigned *)0x80000014u)
#define JR_R31       0xB81F0000u            /* what `JR R31` assembles to */
#define CHUNK        4096

#define DEVICE_AUDIO (1u << 12)              /* SYSTEM.DEVICES: mmio.md 5.4 */

/* Not every system has the HDMI audio engine (the simulator does not): a write to a register of a device
 * that is not there is a memory-access error, and in the shell's start-up that stopped it dead. */
static void audio_idle(void)
{
    if ((REG(SYSTEM_DEVICES) & DEVICE_AUDIO) != 0u)
        *(volatile unsigned *)MMIO_AUDIO_CTRL_ADDR = 0u;
}

static unsigned char chunk[CHUNK];
static MsProgress progress_fn;
static unsigned progress_min;

void ms_exec_forget(void)
{
    if (SYSID_MEM_SIZE >= MIN_MEMORY)
        *(volatile unsigned *)ENV_ADDRESS = 0u;
    /* A program that ends with exit() comes back through crt0 to the shell's byte 0, not to the call site in
     * ms_exec_run, so the stop after the call never runs for it. The shell starts here every time, so make sure
     * no program leaves the HDMI audio DMA running over a ring that is no longer its own. */
    audio_idle();
}

/* The folder of `path`: "/pc/games/doom/DOOM.APP" -> "/pc/games/doom"; "/X.APP" -> "/". */
static void leave_folder(const char *path)
{
    volatile unsigned *block = (volatile unsigned *)ENV_ADDRESS;
    volatile char *text = (volatile char *)ENV_ADDRESS + 4;
    unsigned length = (unsigned)strlen(path);
    unsigned i;

    while (length > 1 && path[length - 1] != '/')
        --length;
    if (length > 1)
        --length;                            /* the slash before the name */
    if (length >= ENV_CAP)
        return;                              /* does not fit: the program keeps "/" */
    for (i = 0; i < length; ++i)
        text[i] = path[i];
    text[length] = '\0';
    *block = ENV_MAGIC;
}

void ms_exec_set_progress(MsProgress fn, unsigned min_bytes)
{
    progress_fn = fn;
    progress_min = min_bytes;
}

int ms_exec(const char *path, const char **error)
{
    FILE *f;
    unsigned total, n, i, mem, size, tick;
    volatile unsigned *sled;

    mem = SYSID_MEM_SIZE;
    if (mem < MIN_MEMORY) {
        *error = "Not enough RAM to run programs";
        return -1;
    }
    f = fopen(path, "rb");
    if (f == 0) {
        *error = "Cannot open the file";
        return -1;
    }
    size = 0;
    if (progress_fn != 0) {
        if (fseek(f, 0, SEEK_END) == 0)
            size = (unsigned)ftell(f);
        fseek(f, 0, SEEK_SET);
        if (size < progress_min)
            size = 0;                        /* small: no bar */
    }
    if (size != 0)
        progress_fn(path, 0, size);
    tick = 0;
    total = 0;
    for (;;) {
        n = (unsigned)fread(chunk, 1, CHUNK, f);
        if (n == 0)
            break;
        if (total + n > LOAD_LIMIT) {
            fclose(f);
            *error = "Program too big";
            return -1;
        }
        memcpy((void *)total, chunk, n);
        total += n;
        if (size != 0 && ++tick == 16) {     /* every 64 KB */
            tick = 0;
            progress_fn(path, total, size);
        }
    }
    fclose(f);
    if (size != 0)
        progress_fn(path, total, size);
    if (total == 0) {
        *error = "Empty file";
        return -1;
    }

    leave_folder(path);
    if (ms_exc_available())
        ms_exc_note_program(path, total);    /* so an exception report can say whose it is */
    sled = (volatile unsigned *)SLED_ADDRESS;
    for (i = 0; i < SLED_BYTES / 4 - 1; ++i)
        sled[i] = 0;                         /* NOP */
    sled[SLED_BYTES / 4 - 1] = JR_R31;

    /* Fence: drains the write buffer; the value is used so the read is not dropped. */
    if (SYSID_MEM_SIZE != mem) {
        *error = "Memory size changed?";
        return -1;
    }
    ((void (*)(void))SLED_ADDRESS)();        /* replaces the cached instructions */
    /* The program; crt0 brings us back. It gets argc = 0 and argv = NULL: crt0 passes R1 and R2 straight to
     * main(argc, argv), and with a void call they would hold whatever the shell had in them (a program that
     * walks argv[] then reads a wild pointer: STUNTS.APP stopped with a memory-access error). */
    ((void (*)(int, const char **))0)(0, 0);
    /* The program may leave peripherals running: Doom's HDMI audio DMA keeps reading its SDRAM ring if the
     * program leaves through exit() without S_Shutdown. Put the audio engine back to idle before the shell
     * takes over again. */
    audio_idle();
    return 0;
}
