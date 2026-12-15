/*
 * ms_list_dir for the MiniCPU: opendir/readdir over /sd (runtime/src/vfs.c).
 */
#include <dirent.h>
#include <string.h>
#include "ms_fs.h"

#define FULL_CAP 300

int ms_list_dir(const char *path, MsEntry *out, int max, int *skipped)
{
    char full[FULL_CAP];
    DIR *dir;
    struct dirent *entry;
    unsigned length;
    unsigned room;
    int count;

    *skipped = 0;

    /* "/" is "/sd", "/A" is "/sd/A". */
    length = strlen(path);
    if (length + 4u >= FULL_CAP)
        return -1;
    memcpy(full, "/sd", 3);
    room = (length == 1u && path[0] == '/') ? 0u : length;
    memcpy(full + 3, path, room);
    full[3 + room] = '\0';

    dir = opendir(full);
    if (dir == 0)
        return -1;

    count = 0;
    while ((entry = readdir(dir)) != 0) {
        length = strlen(entry->d_name);
        if (length >= MS_NAME_MAX || count >= max) {
            ++*skipped;
            continue;
        }
        memcpy(out[count].name, entry->d_name, length + 1u);
        out[count].is_dir = entry->d_type == DT_DIR;
        out[count].size = out[count].is_dir ? 0ul : entry->d_size;
        ++count;
    }
    closedir(dir);
    return count;
}
