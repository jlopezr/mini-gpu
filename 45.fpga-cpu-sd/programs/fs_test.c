/* Prueba de fopen sobre la microSD. La tarjeta necesita HOLA.TXT con el texto
 * "hola SD\n", DATOS.BIN con 3000 bytes, donde el byte i vale i*7 mod 256, y
 * "Un nombre largo.text" con el mismo contenido que HOLA.TXT.
 * main devuelve 0 si todo va bien, o el numero del paso que falla.
 */
#include <stdio.h>
#include <string.h>

static unsigned char data[3000];

int main(void) {
    char text[16];
    FILE *file;
    int i;

    file = fopen("HOLA.TXT", "r");
    if (!file) return 1;
    if (fread(text, 1, sizeof text, file) != 8) return 2;
    if (memcmp(text, "hola SD\n", 8) != 0) return 3;
    if (!feof(file)) return 4;
    if (fclose(file) != 0) return 5;

    file = fopen("datos.bin", "rb");            /* FAT no distingue mayusculas */
    if (!file) return 6;
    if (fseek(file, 0, SEEK_END) != 0 || ftell(file) != 3000) return 7;
    if (fseek(file, 0, SEEK_SET) != 0) return 8;
    if (fread(data, 1, sizeof data, file) != sizeof data) return 9;
    for (i = 0; i < 3000; i++)
        if (data[i] != (unsigned char)(i * 7)) return 10;
    if (fseek(file, 1000, SEEK_SET) != 0) return 11;
    if (fread(data, 1, 4, file) != 4 || data[0] != (unsigned char)7000) return 12;
    fclose(file);

    if (fopen("NOESTA.TXT", "r")) return 13;
    if (fopen("HOLA.TXT", "w")) return 14;      /* solo lectura */

    /* Nombre largo, sin distinguir mayusculas, y su alias 8.3. */
    file = fopen("un NOMBRE largo.text", "r");
    if (!file) return 15;
    if (fread(text, 1, sizeof text, file) != 8) return 16;
    if (memcmp(text, "hola SD\n", 8) != 0) return 17;
    fclose(file);
    file = fopen("UNNOMB~1.TEX", "r");
    if (!file) return 18;
    fclose(file);
    return 0;
}
