/* vfs.h - lo que cada volumen implementa. Interno de vfs*.c. */
#ifndef MINI_VFS_H
#define MINI_VFS_H

#include <stdio.h>

#define VFS_FILES 4             /* abiertos a la vez, entre todos los volumenes */
#define VFS_DIRS  2             /* carpetas abiertas a la vez */
#define VFS_PATH_SIZE 256

struct dirent;

/* `slot` es un indice 0..VFS_FILES-1: cada volumen guarda lo suyo en un array.
 * `path` llega sin el punto de montaje y sin barra inicial. */
struct FsVolume {
    int (*open)(int slot, const char *path, const char *mode);    /* 0 o -1 */
    int (*close)(int slot);                                       /* 0 o -1 */
    long (*read)(int slot, void *buffer, unsigned count);         /* bytes o -1 */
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
    int (*unlink_file)(const char *path);                         /* 0 o -errno */
};

extern struct FsVolume vfs_sd;
extern struct FsVolume vfs_pc;

/* El descriptor usa la misma ranura y el mismo cursor que el FILE. */
int vfs_open_slot(const char *path, const char *mode, int descriptor_flags);
FILE *vfs_slot_stream(int slot);
int vfs_slot_flags(int slot);
long vfs_read_slot(int slot, void *buffer, unsigned count);
long vfs_seek_slot(int slot, long offset, int whence);
int vfs_absolute_path(const char *path, char *out);
int vfs_unlink_path(const char *path);

/* En ensamblador (vfs_dcache.inc): ROPWAIT INV. */
void vfs_dcache_invalidate(void);

#endif
