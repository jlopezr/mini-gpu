/* Windows: the programs are MiniCPU binaries, there is nothing to run here. */
#include "ms_exec.h"

int ms_exec(const char *path, const char **error)
{
    (void)path;
    *error = "Programs only run on the MiniCPU";
    return -1;
}
