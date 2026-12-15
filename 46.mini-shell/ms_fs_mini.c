/*
 * The file listing for the MiniCPU: opendir/readdir over the VFS (runtime/src/vfs.c).
 */
#include <dirent.h>
#include <stdio.h>
#include <string.h>
#include <minifs.h>
#include "ms_fs.h"

int ms_pc_present(int rescan)
{
    return rescan ? fs_host_rescan() : fs_host_present();
}

int ms_preview_default(void)
{
    return 1;
}

int ms_read_file(const char *path, unsigned char *buf, int max)
{
    FILE *f;
    int n;

    f = fopen(path, "rb");
    if (f == 0)
        return -1;
    n = (int)fread(buf, 1, (unsigned)max, f);
    fclose(f);
    return n;
}

int ms_list_dir(const char *path, MsEntry *out, int max, int *skipped)
{
    DIR *dir;
    struct dirent *entry;
    unsigned length;
    int count;

    *skipped = 0;

    dir = opendir(path);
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
