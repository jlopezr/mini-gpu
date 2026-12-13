/* vfs_sd.c - el volumen /sd: FatFs sobre la microSD. Solo lectura. */
#include "../fatfs/ff.h"
#include "vfs.h"

static FATFS volume;
static int mounted;
static FIL files[VFS_FILES];

static int sd_volume_open(int slot, const char *path, const char *mode) {
    if (mode[0] != 'r' || (mode[1] != '\0' && mode[1] != 'b')) return -1;
    if (!mounted) {
        if (f_mount(&volume, "", 1) != FR_OK) return -1;
        mounted = 1;
    }
    return f_open(&files[slot], path, FA_READ) == FR_OK ? 0 : -1;
}

static int sd_volume_close(int slot) {
    return f_close(&files[slot]) == FR_OK ? 0 : -1;
}

static unsigned sd_volume_read(int slot, void *buffer, unsigned count) {
    UINT done = 0;
    if (f_read(&files[slot], buffer, (UINT)count, &done) != FR_OK) return 0;
    return done;
}

static unsigned sd_volume_write(int slot, const void *buffer, unsigned count) {
    (void)slot; (void)buffer; (void)count;
    return 0;
}

static int sd_volume_seek(int slot, long position) {
    return f_lseek(&files[slot], (FSIZE_t)position) == FR_OK ? 0 : -1;
}

static long sd_volume_tell(int slot) { return (long)f_tell(&files[slot]); }

static long sd_volume_size(int slot) { return (long)f_size(&files[slot]); }

struct FsVolume vfs_sd = {
    sd_volume_open, sd_volume_close, sd_volume_read, sd_volume_write,
    sd_volume_seek, sd_volume_tell, sd_volume_size,
    0, 0, 0, 0, 0, 0            /* sin carpetas ni cambios, por ahora */
};
