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

#endif
