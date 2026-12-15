/* Prueba de la escritura en /sd. Hay que compilarlo con -D VFS_SD_WRITABLE=1
 * (sin eso /sd es de solo lectura y falla en el paso 1).
 *
 * La tarjeta necesita HOLA.TXT ("hola SD\n"). El programa crea NUEVO.TXT (700
 * bytes) y una carpeta con un fichero que renombra, amplia y borra. Al terminar
 * queda NUEVO.TXT en la tarjeta y nada mas de lo suyo: con --sd-output se puede
 * mirar despues (por ejemplo con el mini-shell, 46) que la escritura llego a la
 * imagen y no solo a la cache de FatFs.
 * main devuelve 0 si todo va bien, o el numero del paso que falla.
 */
#include <dirent.h>
#include <stdio.h>
#include <string.h>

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

int main(void) {
    FILE *file;
    int i;

    printf("empieza\n");
    if (!holds("/sd/HOLA.TXT", "hola SD\n", 8)) return 1;

    /* Crear, escribir, releer. */
    for (i = 0; i < 700; i++) data[i] = (unsigned char)(i * 3 + 1);
    file = fopen("/sd/NUEVO.TXT", "wb");
    if (!file) return 2;
    if (fwrite(data, 1, 700, file) != 700) return 3;
    if (ftell(file) != 700) return 4;
    if (fclose(file) != 0) return 5;
    if (look("/sd", "NUEVO.TXT") != DT_REG) return 6;
    memset(data, 0, sizeof data);
    file = fopen("/sd/NUEVO.TXT", "rb");
    if (!file) return 7;
    if (fread(data, 1, sizeof data, file) != 700) return 8;
    for (i = 0; i < 700; i++)
        if (data[i] != (unsigned char)(i * 3 + 1)) return 9;
    if (fseek(file, 0, SEEK_END) != 0 || ftell(file) != 700) return 10;
    fclose(file);

    /* "w" trunca lo que habia. */
    file = fopen("/sd/TEMP.TXT", "w");
    if (!file || fwrite("largo largo", 1, 11, file) != 11) return 11;
    fclose(file);
    file = fopen("/sd/TEMP.TXT", "w");
    if (!file || fwrite("corto", 1, 5, file) != 5) return 12;
    fclose(file);
    if (!holds("/sd/TEMP.TXT", "corto", 5)) return 13;

    /* Carpetas: crear, meter un fichero, renombrar, ampliar, borrar. */
    if (mkdir("/sd/CARPETA") != 0) return 14;
    if (mkdir("/sd/CARPETA") == 0) return 15;                /* ya existe */
    if (look("/sd", "CARPETA") != DT_DIR) return 16;
    if (look("/sd/CARPETA", 0) != 0) return 17;
    file = fopen("/sd/CARPETA/A.TXT", "w");
    if (!file || fwrite("abc", 1, 3, file) != 3) return 18;
    fclose(file);
    if (remove("/sd/CARPETA") == 0) return 19;               /* no esta vacia */
    if (rename("/sd/CARPETA/A.TXT", "/sd/CARPETA/B.TXT") != 0) return 20;
    if (look("/sd/CARPETA", "B.TXT") != DT_REG) return 21;
    if (look("/sd/CARPETA", "A.TXT") != 0) return 22;
    file = fopen("/sd/CARPETA/B.TXT", "a");
    if (!file || fwrite("def", 1, 3, file) != 3) return 23;
    fclose(file);
    if (!holds("/sd/CARPETA/B.TXT", "abcdef", 6)) return 24;
    if (rename("/sd/CARPETA/B.TXT", "/sd/HOLA.TXT") == 0) return 25;   /* existe */
    if (remove("/sd/CARPETA/B.TXT") != 0) return 26;
    if (remove("/sd/CARPETA") != 0) return 27;
    if (look("/sd", "CARPETA") != 0) return 28;
    if (remove("/sd/TEMP.TXT") != 0) return 29;
    if (remove("/sd/NOESTA.TXT") == 0) return 30;

    /* Lo que ya estaba sigue ahi. */
    if (!holds("/sd/HOLA.TXT", "hola SD\n", 8)) return 31;
    if (look("/sd", 0) != 2) return 32;                      /* HOLA y NUEVO */
    printf("fin\n");
    return 0;
}
