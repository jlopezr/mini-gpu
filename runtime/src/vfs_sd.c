/* vfs_sd.c - el volumen /sd: FatFs sobre la microSD, con carpetas. De solo lectura
 * salvo que se compile con VFS_SD_WRITABLE=1 (ver runtime/fatfs/ffconf.h). */
/* dirent.h y ff.h declaran los dos un tipo DIR: el de dirent.h se aparta aqui. */
#include <errno.h>
#define DIR MiniDirHandle
#include <dirent.h>
#undef DIR
#include "../fatfs/ff.h"
#include "vfs.h"

static FATFS volume;
static int mounted;
static FIL files[VFS_FILES];
static DIR folders[VFS_DIRS];

static int sd_mount(void) {
    if (!mounted) {
        if (f_mount(&volume, "", 1) != FR_OK) return -1;
        mounted = 1;
    }
    return 0;
}

/* "r", "w" y "a" (con una "b" opcional); "w" y "a" solo con VFS_SD_WRITABLE. */
static int sd_volume_open(int slot, const char *path, const char *mode) {
    BYTE flags;

    if (mode[1] != '\0' && mode[1] != 'b') return -1;
    if (mode[0] == 'r') flags = FA_READ;
#if VFS_SD_WRITABLE
    else if (mode[0] == 'w') flags = FA_WRITE | FA_CREATE_ALWAYS;
    else if (mode[0] == 'a') flags = FA_WRITE | FA_OPEN_APPEND;
#endif
    else return -1;
    if (sd_mount() != 0) return -1;
    return f_open(&files[slot], path, flags) == FR_OK ? 0 : -1;
}

static int sd_volume_close(int slot) {
    return f_close(&files[slot]) == FR_OK ? 0 : -1;
}

static long sd_volume_read(int slot, void *buffer, unsigned count) {
    UINT done = 0;
    if (f_read(&files[slot], buffer, (UINT)count, &done) != FR_OK)
        return done ? (long)done : -1;
    return (long)done;
}

static unsigned sd_volume_write(int slot, const void *buffer, unsigned count) {
#if VFS_SD_WRITABLE
    UINT done = 0;
    if (f_write(&files[slot], buffer, (UINT)count, &done) != FR_OK) return 0;
    return done;
#else
    (void)slot; (void)buffer; (void)count;
    return 0;
#endif
}

static int sd_volume_seek(int slot, long position) {
    return f_lseek(&files[slot], (FSIZE_t)position) == FR_OK ? 0 : -1;
}

static long sd_volume_tell(int slot) { return (long)f_tell(&files[slot]); }

static long sd_volume_size(int slot) { return (long)f_size(&files[slot]); }

/* `path` "" es la raiz de la tarjeta. */
static int sd_dir_open(int slot, const char *path) {
    if (sd_mount() != 0) return -1;
    return f_opendir(&folders[slot], path) == FR_OK ? 0 : -1;
}

static int sd_dir_read(int slot, struct dirent *entry) {
    static FILINFO info;
    unsigned length;

    if (f_readdir(&folders[slot], &info) != FR_OK) return -1;
    if (info.fname[0] == '\0') return 0;                /* se acabo */
    for (length = 0; info.fname[length] != '\0' && length < sizeof entry->d_name - 1u; length++)
        entry->d_name[length] = info.fname[length];
    entry->d_name[length] = '\0';
    entry->d_type = (info.fattrib & AM_DIR) ? DT_DIR : DT_REG;
    entry->d_size = (info.fattrib & AM_DIR) ? 0ul : (unsigned long)info.fsize;
    return 1;
}

static int sd_dir_close(int slot) {
    return f_closedir(&folders[slot]) == FR_OK ? 0 : -1;
}

#if VFS_SD_WRITABLE
static int sd_make_dir(const char *path) {
    if (sd_mount() != 0) return -1;
    return f_mkdir(path) == FR_OK ? 0 : -1;
}

/* Un fichero o una carpeta vacia, como remove() de C. */
static int sd_remove(const char *path) {
    if (sd_mount() != 0) return -1;
    return f_unlink(path) == FR_OK ? 0 : -1;
}

static int sd_unlink(const char *path) {
    FILINFO info;
    FRESULT status;

    if (sd_mount() != 0) return -EIO;
    status = f_stat(path, &info);
    if (status == FR_NO_FILE || status == FR_NO_PATH) return -ENOENT;
    if (status != FR_OK) return -EIO;
    if (info.fattrib & AM_DIR) return -EISDIR;
    return f_unlink(path) == FR_OK ? 0 : -EIO;
}

/* No pisa un destino que ya existe. */
static int sd_rename(const char *from, const char *to) {
    if (sd_mount() != 0) return -1;
    return f_rename(from, to) == FR_OK ? 0 : -1;
}
#endif

struct FsVolume vfs_sd = {
    sd_volume_open, sd_volume_close, sd_volume_read, sd_volume_write,
    sd_volume_seek, sd_volume_tell, sd_volume_size,
    sd_dir_open, sd_dir_read, sd_dir_close,
#if VFS_SD_WRITABLE
    sd_make_dir, sd_remove, sd_rename, sd_unlink
#else
    0, 0, 0, 0                  /* de solo lectura */
#endif
};
