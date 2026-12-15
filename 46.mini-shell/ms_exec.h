/*
 * ms_exec.h - how mini-shell starts a program.
 *
 * ms_exec() loads the file at `path` (a VFS path such as "/sd/GAMES/PLASMA.APP") and
 * runs it. If it works it does not come back: the program takes over the machine, and
 * crt0 jumps back to the shell when its main() returns (see runtime/src/crt0.s). It
 * only returns when it could not start, with -1 and a short message in *error.
 *
 *   ms_exec_mini.c    MiniCPU: loads at address 0, makes it visible to the CPU and jumps
 *   ms_exec_win32.c   Windows: nothing to run, always fails with a message
 */
#ifndef MS_EXEC_H
#define MS_EXEC_H

int ms_exec(const char *path, const char **error);

/*
 * Loading a big program takes a while (the 4.7 MB DOOM, seconds). If `fn` is set, ms_exec
 * calls it with the bytes read so far and the total, at the start, every 64 KB and at the
 * end, but only for files of at least `min_bytes`. The caller draws the bar.
 */
typedef void (*MsProgress)(const char *path, unsigned done, unsigned total);
void ms_exec_set_progress(MsProgress fn, unsigned min_bytes);

#endif
