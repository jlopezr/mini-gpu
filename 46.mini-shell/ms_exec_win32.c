/* Windows: the programs are MiniCPU binaries, there is nothing to run here. */
#include "ms_exec.h"

void ms_exec_forget(void) {}

void ms_exec_set_progress(MsProgress fn, unsigned min_bytes)
{
    (void)fn;
    (void)min_bytes;
}

int ms_exec(const char *path, const char **error)
{
    (void)path;
    *error = "Programs only run on the MiniCPU";
    return -1;
}
