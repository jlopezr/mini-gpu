/* vfs.h - lo que cada volumen implementa. Interno de vfs*.c. */
#ifndef MINI_VFS_H
#define MINI_VFS_H

#define VFS_FILES 4             /* abiertos a la vez, entre todos los volumenes */
#define VFS_DIRS  2             /* carpetas abiertas a la vez */

struct dirent;

/* `slot` es un indice 0..VFS_FILES-1: cada volumen guarda lo suyo en un array.
 * `path` llega sin el punto de montaje y sin barra inicial. */
struct FsVolume {
    int (*open)(int slot, const char *path, const char *mode);    /* 0 o -1 */
    int (*close)(int slot);                                       /* 0 o -1 */
    unsigned (*read)(int slot, void *buffer, unsigned count);
    unsigned (*write)(int slot, const void *buffer, unsigned count);
    int (*seek)(int slot, long position);                         /* 0 o -1 */
    long (*tell)(int slot);
    long (*size)(int slot);
    /* Carpetas; a 0 si el volumen no las tiene. Aqui `path` "" es su raiz. */
    int (*dir_open)(int slot, const char *path);
    int (*dir_read)(int slot, struct dirent *entry);              /* 1, 0, -1 */
    int (*dir_close)(int slot);
    int (*make_dir)(const char *path);
    int (*remove)(const char *path);
    int (*rename)(const char *from, const char *to);
};

extern struct FsVolume vfs_sd;
extern struct FsVolume vfs_pc;

/* En ensamblador (vfs_dcache.inc): ROPWAIT INV. */
void vfs_dcache_invalidate(void);

#endif
