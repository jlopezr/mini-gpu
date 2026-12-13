/* Prueba de sd.c: lee los sectores 0 y 1, escribe el 1 invertido y lo relee.
 * main devuelve 0 si todo va bien, o el numero del paso que falla.
 * OJO: en la placa escribe en el sector 1 de la tarjeta.
 */
#include <sd.h>

static unsigned char first[SD_SECTOR_SIZE];
static unsigned char second[SD_SECTOR_SIZE];
static unsigned char back[SD_SECTOR_SIZE];

int main(void) {
    int i;

    if (sd_read(0, first, 1) != SD_NOT_READY) return 1;
    if (sd_init() != SD_OK) return 2;
    if (sd_read(0, first, 1) != SD_OK) return 3;
    if (first[510] != 0x55 || first[511] != 0xAA) return 4;
    if (sd_read(1, second, 1) != SD_OK) return 5;
    for (i = 0; i < SD_SECTOR_SIZE; i++) second[i] = (unsigned char)~second[i];
    if (sd_write(1, second, 1) != SD_OK) return 6;
    if (sd_read(1, back, 1) != SD_OK) return 7;
    for (i = 0; i < SD_SECTOR_SIZE; i++)
        if (back[i] != second[i]) return 8;
    if (sd_read(0x1000000, back, 1) != SD_ERROR) return 9;
    return 0;
}
