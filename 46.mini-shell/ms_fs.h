/*
 * What mini-shell needs from the file system. The paths are the ones of the VFS of
 * the runtime: "/sd/..." is the microSD and "/pc/..." a folder served by the PC.
 * "/" itself is not a directory of either: the shell draws it (see ms_main.c).
 *
 * Two implementations: ms_fs_mini.c (the MiniCPU: dirent.h over the VFS) and
 * ms_fs_win32.c (Windows: host folders stand in, MS_SD_ROOT and MS_PC_ROOT).
 */
#ifndef MS_FS_H
#define MS_FS_H

#define MS_NAME_MAX 100   /* bytes of a name, with the terminating zero */

typedef struct MsEntry {
    char name[MS_NAME_MAX];
    unsigned long size;   /* bytes; 0 for a directory */
    int is_dir;
} MsEntry;

/*
 * Reads the directory `path` ("/sd", "/sd/A/B", "/pc/..."). Fills out[] with at
 * most `max` entries, in no particular order and without "." and "..". Returns how
 * many it wrote, or -1 if the directory cannot be read (no card, no PC, not a
 * directory).
 *
 * *skipped gets the entries left out: those past `max` and the ones whose name
 * does not fit in MS_NAME_MAX.
 */
int ms_list_dir(const char *path, MsEntry *out, int max, int *skipped);

/*
 * 1 if there is a PC serving files (/pc works). The answer is kept after the first
 * time, which on the board may wait about half a second if nobody answers; with
 * `rescan` it asks again, because the PC may have arrived since.
 */
int ms_pc_present(int rescan);

/* A clock in milliseconds, only for measuring intervals (it wraps; subtract, do not compare). */
unsigned long ms_clock_ms(void);

/*
 * Reads the file `path` into buf, up to `max` bytes; a longer file is cut (the caller
 * knows its size from the listing). Returns how many bytes it read, or -1 if the file
 * cannot be opened.
 */
int ms_read_file(const char *path, unsigned char *buf, int max);

/*
 * What the machine says about itself: the SYSTEM block (mmio.md 5), the only one every
 * prototype has. The CPU and GPU blocks (versions, warps) are not read: the 45 has no
 * CPU block, and reading one that is not there stops the core. Which cores there are
 * comes from DEVICES.
 * `known` is 0 when there is no MMIO at all (Windows), and the rest is then zero.
 */
typedef struct MsSystem {
    int known;
    unsigned system_id;         /* the number of the prototype folder: 45 */
    unsigned mmio_version;      /* major << 8 | minor */
    unsigned monitor_version;   /* of the monitor protocol */
    unsigned devices;           /* DEVICES bitmap, bit n as in mmio.md 5.4 */
    unsigned long mem_size;     /* bytes of main memory */
    int has_cpu;                /* DEVICES says so */
    int has_gpu;
} MsSystem;

void ms_system_info(MsSystem *info);

/*
 * 1 if the shell starts with the preview on the right, 0 with two lists of files.
 * Always 1 on the MiniCPU; on Windows MS_PANELS=2 asks for the two lists (the test
 * scenarios of the lists use it).
 */
int ms_preview_default(void);

#endif
