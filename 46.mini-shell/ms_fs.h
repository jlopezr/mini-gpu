/*
 * What mini-shell needs from the file system: the entries of a directory of the
 * microSD. Two implementations: ms_fs_mini.c (the MiniCPU: dirent.h over /sd) and
 * ms_fs_win32.c (Windows: a host folder that stands in for the card).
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
 * Reads the directory `path` of the card: "/" is its root, "/A/B" a directory
 * inside it. Fills out[] with at most `max` entries, in no particular order and
 * without "." and "..". Returns how many it wrote, or -1 if the directory cannot
 * be read (no card, not a directory).
 *
 * *skipped gets the entries left out: those past `max` and the ones whose name
 * does not fit in MS_NAME_MAX.
 */
int ms_list_dir(const char *path, MsEntry *out, int max, int *skipped);

#endif
