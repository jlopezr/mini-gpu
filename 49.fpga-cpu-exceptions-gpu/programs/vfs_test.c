/* Prueba de los montajes: /sd, /pc y la raiz. Se ejecuta con las dos cosas.
 *
 * La tarjeta necesita HOLA.TXT ("hola SD\n"). La carpeta del PC necesita
 * HOLA.TXT ("hola PC\n") y DATOS.BIN (3000 bytes, el byte i vale i*7 mod 256);
 * el programa escribe en ella SALIDA.BIN, y crea y borra la carpeta NUEVA.
 * main devuelve 0 si todo va bien, o el numero del paso que falla.
 */
#include <dirent.h>
#include <stdio.h>
#include <string.h>
#include <minifs.h>

static unsigned char data[3000];

/* 1 si el fichero empieza por los 8 bytes de `expected`. */
static int holds(const char *path, const char *expected) {
    char text[16];
    FILE *file = fopen(path, "r");
    int good;

    if (!file) return 0;
    good = fread(text, 1, sizeof text, file) == 8 &&
           memcmp(text, expected, 8) == 0 && feof(file);
    fclose(file);
    return good;
}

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

static int folders(void) {
    int before = look("/pc", 0);
    FILE *file;

    if (before < 2) return 30;
    if (look("/pc", "HOLA.TXT") != DT_REG) return 31;
    if (mkdir("/pc/NUEVA") != 0) return 32;
    if (mkdir("/pc/NUEVA") == 0) return 33;             /* ya existe */
    if (look("/pc", "NUEVA") != DT_DIR) return 34;
    if (look("/pc/NUEVA", 0) != 0) return 35;
    file = fopen("/pc/NUEVA/a.txt", "w");
    if (!file) return 36;
    fwrite("abc", 1, 3, file);
    fclose(file);
    if (remove("/pc/NUEVA") == 0) return 37;            /* no esta vacia */
    if (rename("/pc/NUEVA/a.txt", "/pc/NUEVA/b.txt") != 0) return 38;
    if (look("/pc/NUEVA", "b.txt") != DT_REG) return 39;
    if (look("/pc/NUEVA", 0) != 1) return 40;
    if (rename("/pc/NUEVA/b.txt", "/sd/b.txt") == 0) return 41;
    if (remove("/pc/NUEVA/b.txt") != 0) return 42;
    if (remove("/pc/NUEVA") != 0) return 43;
    if (look("/pc", 0) != before) return 44;
    if (look("/sd", "HOLA.TXT") != DT_REG || mkdir("/sd/x") == 0) return 45;
    return 0;
}

int main(void) {
    FILE *file;
    int i;

    printf("empieza\n");
    if (!fs_host_present()) return 1;
    if (!holds("HOLA.TXT", "hola PC\n")) return 2;      /* raiz = /pc */
    if (!holds("/HOLA.TXT", "hola PC\n")) return 3;
    if (!holds("/pc/HOLA.TXT", "hola PC\n")) return 4;
    if (!holds("/sd/HOLA.TXT", "hola SD\n")) return 5;

    file = fopen("/pc/DATOS.BIN", "rb");
    if (!file) return 6;
    if (fread(data, 1, sizeof data, file) != sizeof data) return 7;
    for (i = 0; i < 3000; i++)
        if (data[i] != (unsigned char)(i * 7)) return 8;
    if (fseek(file, 1000, SEEK_SET) != 0) return 9;
    if (fread(data, 1, 4, file) != 4 || data[0] != (unsigned char)7000) return 10;
    if (fseek(file, 0, SEEK_END) != 0 || ftell(file) != 3000) return 11;
    fclose(file);

    for (i = 0; i < 700; i++) data[i] = (unsigned char)(i + 28);   /* lleva 0x1C */
    file = fopen("/SALIDA.BIN", "wb");
    if (!file) return 12;
    if (fwrite(data, 1, 700, file) != 700) return 13;
    if (ftell(file) != 700) return 14;
    fclose(file);
    file = fopen("/pc/SALIDA.BIN", "rb");
    if (!file) return 15;
    memset(data, 0, sizeof data);
    if (fread(data, 1, sizeof data, file) != 700) return 16;
    for (i = 0; i < 700; i++)
        if (data[i] != (unsigned char)(i + 28)) return 17;
    fclose(file);

    if (fopen("/pc/NOESTA.TXT", "r")) return 18;
    if (fopen("/pc/../fuera.txt", "w")) return 19;
    if (fopen("/sd/HOLA.TXT", "w")) return 20;
    i = folders();
    if (i != 0) return i;

    if (fs_mount("/otra", "/sd") != 0) return 21;
    if (!holds("/otra/HOLA.TXT", "hola SD\n")) return 22;
    if (fs_mount("/", "/sd") != 0) return 23;
    if (!holds("HOLA.TXT", "hola SD\n")) return 24;
    if (!holds("/pc/HOLA.TXT", "hola PC\n")) return 25;
    printf("fin\n");
    return 0;
}
