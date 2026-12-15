/*
 * The file listing for the MiniCPU: opendir/readdir over the VFS (runtime/src/vfs.c).
 */
#include <dirent.h>
#include <stdio.h>
#include <string.h>
#include <minifs.h>
#include "ms_fs.h"

/* VIDEO_FRAMES counts frames at 60 per second. */
unsigned long ms_clock_ms(void)
{
    return (*(volatile unsigned *)0x80200014u) * 50ul / 3ul;
}

int ms_pc_present(int rescan)
{
    return rescan ? fs_host_rescan() : fs_host_present();
}

int ms_preview_default(void)
{
    return 1;
}

#define MMIO_WORD(address)  (*(volatile unsigned *)(address))
#define SYSTEM_MAGIC        0x4D474155u    /* "MGAU": MMIO v2 */
#define DEVICE_CPU          (1u << 9)
#define DEVICE_GPU          (1u << 10)

void ms_system_info(MsSystem *info)
{
    memset(info, 0, sizeof *info);
    if (MMIO_WORD(0x80000000u) != SYSTEM_MAGIC)
        return;
    info->known = 1;
    info->mmio_version = MMIO_WORD(0x80000004u);
    info->system_id = MMIO_WORD(0x80000008u) & 0xffu;
    info->devices = MMIO_WORD(0x8000000Cu);
    info->mem_size = MMIO_WORD(0x80000014u);
    info->monitor_version = MMIO_WORD(0x80000018u);
    info->has_cpu = (info->devices & DEVICE_CPU) != 0;
    info->has_gpu = (info->devices & DEVICE_GPU) != 0;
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
