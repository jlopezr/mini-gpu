/* Prueba de la escritura en /sd. Hay que compilarlo con -D VFS_SD_WRITABLE=1
 * (sin eso /sd es de solo lectura y falla en el paso 2).
 *
 * No depende de lo que haya en la tarjeta: trabaja en la carpeta /sd/WTEST (la crea,
 * y si quedo de otra vez, la deja limpia) y no toca nada de fuera. Al terminar queda
 * /sd/WTEST/NUEVO.TXT (700 bytes) a proposito: con --sd-output, o en la placa con el
 * mini-shell (46), se puede ver despues que la escritura llego a la tarjeta y no solo
 * a la cache de FatFs.
 * main devuelve 0 si todo va bien, o el numero del paso que falla.
 */
#include <dirent.h>
#include <stdio.h>
#include <string.h>

#define W "/sd/WTEST"

static unsigned char data[700];

/* Entradas de `path`; con `name`, su tipo o 0 si no esta. -1 si no abre. */
static int look(const char *path, const char *name) {
    DIR *dir = opendir(path);
    struct dirent *entry;
    int count = 0;
    int type = 0;

    if (!dir) return -1;
    while ((entry = readdir(dir)) != 0) {
        count++;
        if (name && strcmp(entry->d_name, name) == 0) type = entry->d_type;
    }
    closedir(dir);
    return name ? type : count;
}

/* 1 si el fichero tiene exactamente los `length` bytes de `expected`. */
static int holds(const char *path, const char *expected, int length) {
    char text[16];
    FILE *file = fopen(path, "r");
    int good;

    if (!file) return 0;
    good = fread(text, 1, sizeof text, file) == (size_t)length &&
           memcmp(text, expected, length) == 0 && feof(file);
    fclose(file);
    return good;
}

/* Crea el fichero con esos bytes. 1 si bien. */
static int put(const char *path, const char *text, int length) {
    FILE *file = fopen(path, "w");
    int good;

    if (!file) return 0;
    good = fwrite(text, 1, length, file) == (size_t)length;
    return fclose(file) == 0 && good;
}

int main(void) {
    FILE *file;
    int i;

    printf("empieza\n");

    /* Limpia lo de otra vez (aqui los fallos no importan) y empieza. */
    remove(W "/NUEVO.TXT");
    remove(W "/TEMP.TXT");
    remove(W "/SUB/B.TXT");
    remove(W "/SUB");
    remove(W);
    if (mkdir(W) != 0) return 1;
    if (mkdir(W) == 0) return 2;                             /* ya existe */
    if (look("/sd", "WTEST") != DT_DIR) return 3;
    if (look(W, 0) != 0) return 4;

    /* Crear, escribir, releer. */
    for (i = 0; i < 700; i++) data[i] = (unsigned char)(i * 3 + 1);
    file = fopen(W "/NUEVO.TXT", "wb");
    if (!file) return 5;
    if (fwrite(data, 1, 700, file) != 700) return 6;
    if (ftell(file) != 700) return 7;
    if (fclose(file) != 0) return 8;
    if (look(W, "NUEVO.TXT") != DT_REG) return 9;
    memset(data, 0, sizeof data);
    file = fopen(W "/NUEVO.TXT", "rb");
    if (!file) return 10;
    if (fread(data, 1, sizeof data, file) != 700) return 11;
    for (i = 0; i < 700; i++)
        if (data[i] != (unsigned char)(i * 3 + 1)) return 12;
    if (fseek(file, 0, SEEK_END) != 0 || ftell(file) != 700) return 13;
    fclose(file);

    /* "w" trunca lo que habia. */
    if (!put(W "/TEMP.TXT", "largo largo", 11)) return 14;
    if (!put(W "/TEMP.TXT", "corto", 5)) return 15;
    if (!holds(W "/TEMP.TXT", "corto", 5)) return 16;

    /* Carpetas: crear, meter un fichero, renombrar, ampliar, borrar. */
    if (mkdir(W "/SUB") != 0) return 17;
    if (look(W, "SUB") != DT_DIR) return 18;
    if (look(W "/SUB", 0) != 0) return 19;
    if (!put(W "/SUB/A.TXT", "abc", 3)) return 20;
    if (remove(W "/SUB") == 0) return 21;                    /* no esta vacia */
    if (rename(W "/SUB/A.TXT", W "/SUB/B.TXT") != 0) return 22;
    if (look(W "/SUB", "B.TXT") != DT_REG) return 23;
    if (look(W "/SUB", "A.TXT") != 0) return 24;
    file = fopen(W "/SUB/B.TXT", "a");
    if (!file || fwrite("def", 1, 3, file) != 3) return 25;
    fclose(file);
    if (!holds(W "/SUB/B.TXT", "abcdef", 6)) return 26;
    if (rename(W "/SUB/B.TXT", W "/TEMP.TXT") == 0) return 27;   /* ya existe */
    if (!holds(W "/TEMP.TXT", "corto", 5)) return 28;            /* intacto */
    if (remove(W "/SUB/B.TXT") != 0) return 29;
    if (remove(W "/SUB") != 0) return 30;
    if (look(W, "SUB") != 0) return 31;
    if (remove(W "/TEMP.TXT") != 0) return 32;
    if (remove(W "/NOESTA.TXT") == 0) return 33;

    /* Solo queda NUEVO.TXT. */
    if (look(W, 0) != 1 || look(W, "NUEVO.TXT") != DT_REG) return 34;
    printf("fin\n");
    return 0;
}
