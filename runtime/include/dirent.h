/* dirent.h - carpetas (runtime/src/vfs.c). Hoy solo las de /pc: en /sd todo
 * esto falla. Borrar y renombrar son remove() y rename(), de stdio.h; remove()
 * tambien quita una carpeta vacia.
 */
#ifndef MINI_DIRENT_H
#define MINI_DIRENT_H

#define DT_DIR 4
#define DT_REG 8

struct dirent {
    char d_name[256];
    unsigned char d_type;       /* DT_DIR o DT_REG */
    unsigned long d_size;       /* bytes; 0 en una carpeta */
};

typedef struct MiniDir DIR;

DIR *opendir(const char *path);
struct dirent *readdir(DIR *dir);       /* 0 al terminar */
int closedir(DIR *dir);

/* Crea una carpeta; la que la contiene tiene que existir. 0 o -1. */
int mkdir(const char *path);

#endif
