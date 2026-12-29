/* unistd.h - el directorio actual (runtime/src/vfs.c).
 *
 * Las rutas sin barra inicial de fopen, opendir, mkdir... cuelgan de el. Cada programa tiene el
 * suyo; el mini-shell lanza los programas en la carpeta donde estan. */
#ifndef MINI_UNISTD_H
#define MINI_UNISTD_H

#include <stddef.h>

#if !defined(__TINYC__) || !defined(_STDDEF_H)
typedef ptrdiff_t ssize_t;
#endif
typedef long off_t;

#ifndef SEEK_SET
#define SEEK_SET 0
#define SEEK_CUR 1
#define SEEK_END 2
#endif

ssize_t read(int fd, void *buffer, size_t count);
off_t lseek(int fd, off_t offset, int whence);
int close(int fd);
int unlink(const char *path);

int chdir(const char *path);                      /* 0, o -1 si no es una carpeta */
char *getcwd(char *buffer, size_t size);          /* buffer, o 0 si no cabe */

#endif
