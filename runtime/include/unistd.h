/* unistd.h - el directorio actual (runtime/src/vfs.c).
 *
 * Las rutas sin barra inicial de fopen, opendir, mkdir... cuelgan de el. Cada programa tiene el
 * suyo; el mini-shell lanza los programas en la carpeta donde estan. */
#ifndef MINI_UNISTD_H
#define MINI_UNISTD_H

#include <stddef.h>

int chdir(const char *path);                      /* 0, o -1 si no es una carpeta */
char *getcwd(char *buffer, size_t size);          /* buffer, o 0 si no cabe */

#endif