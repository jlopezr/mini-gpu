/* sd.c - microSD en modo SPI sobre el bloque de 45.fpga-cpu-sd/sd_spi.v.
 *
 * Secuencia de arranque de la especificacion simplificada de SD: 74 pulsos,
 * CMD0, CMD8, ACMD41 hasta que sale de reposo, CMD58. Todo a 400 kHz como
 * mucho; despues se sube el reloj. Cada espera tiene un limite de intentos:
 * sin tarjeta, o si se saca, las llamadas vuelven con error.
 */
#include <mmio.h>
#include <sd.h>

#define SD_ID          0x53445331u
#define DIV_INIT       62u      /* 50 MHz / 126 = 397 kHz */
#define DIV_DATA       1u       /* 12,5 MHz; 0 daria 25 MHz, sin probar aun */

/* Limites en numero de bytes leidos; a 12,5 MHz un byte son 0,64 us. */
#define WAIT_TOKEN     200000u  /* > 100 ms */
#define WAIT_BUSY      800000u  /* > 500 ms */
#define WAIT_INIT      4000u    /* intentos de ACMD41: > 1 s a 400 kHz */

static unsigned divider = DIV_INIT;
static int ready;
static int high_capacity;       /* direcciona por sector y no por byte */

static unsigned transfer(unsigned out) {
    REG(MMIO_SD_DATA_ADDR) = out;
    while (REG(MMIO_SD_STATUS_ADDR) & 1u) {}
    return REG(MMIO_SD_DATA_ADDR);
}

static void select_card(void) {
    REG(MMIO_SD_CTRL_ADDR) = (divider << 8) | 1u;
}

static void release_card(void) {
    REG(MMIO_SD_CTRL_ADDR) = divider << 8;
    transfer(0xFFu);            /* la tarjeta suelta MISO */
}

/* Envia un comando con CS ya bajo y devuelve R1; 0xFF si no contesta. */
static unsigned command(unsigned index, unsigned argument, unsigned crc) {
    unsigned r1 = 0xFFu;
    int i;

    transfer(0x40u | index);
    transfer((argument >> 24) & 0xFFu);
    transfer((argument >> 16) & 0xFFu);
    transfer((argument >> 8) & 0xFFu);
    transfer(argument & 0xFFu);
    transfer(crc);
    for (i = 0; i < 8; i++) {
        r1 = transfer(0xFFu);
        if (!(r1 & 0x80u)) break;
    }
    return r1;
}

/* Comando suelto, con `extra` bytes de respuesta detras de R1. */
static unsigned simple(unsigned index, unsigned argument, unsigned crc,
                       unsigned char *extra, int count) {
    unsigned r1;
    int i;

    select_card();
    r1 = command(index, argument, crc);
    for (i = 0; i < count; i++) extra[i] = (unsigned char)transfer(0xFFu);
    release_card();
    return r1;
}

int sd_init(void) {
    unsigned char extra[4];
    unsigned r1;
    unsigned tries;
    int version2;
    int i;

    ready = 0;
    high_capacity = 0;
    if (!(REG(SYSTEM_DEVICES) & (1u << MMIO_DEV_SD_BIT))) return SD_NO_DEVICE;
    if (REG(MMIO_SD_ID_ADDR) != SD_ID) return SD_NO_DEVICE;

    divider = DIV_INIT;
    REG(MMIO_SD_CTRL_ADDR) = divider << 8;
    for (i = 0; i < 10; i++) transfer(0xFFu);

    r1 = 0xFFu;
    for (tries = 0; tries < 8 && r1 != 0x01u; tries++)
        r1 = simple(0, 0, 0x95u, extra, 0);
    if (r1 != 0x01u) return SD_NO_CARD;

    r1 = simple(8, 0x1AAu, 0x87u, extra, 4);
    version2 = !(r1 & 0x04u);
    if (version2 && (r1 != 0x01u || extra[2] != 0x01 || extra[3] != 0xAA))
        return SD_UNSUPPORTED;

    r1 = 0x01u;
    for (tries = 0; tries < WAIT_INIT && r1 == 0x01u; tries++) {
        simple(55, 0, 0x01u, extra, 0);
        r1 = simple(41, version2 ? 0x40000000u : 0u, 0x01u, extra, 0);
    }
    if (r1 == 0x01u) return SD_TIMEOUT;
    if (r1 != 0x00u) return SD_UNSUPPORTED;      /* MMC: no responde a ACMD41 */

    if (version2) {
        r1 = simple(58, 0, 0x01u, extra, 4);
        if (r1 == 0x00u) high_capacity = (extra[0] & 0x40) != 0;
        /* "Comando ilegal": una SanDisk lo contesto hasta que se le quito
         * la alimentacion. */
        else if (!(r1 & 0x04u) || capacity_from_csd() != SD_OK) return SD_ERROR;
    }
    if (!high_capacity && simple(16, SD_SECTOR_SIZE, 0x01u, extra, 0) != 0x00u)
        return SD_ERROR;

    divider = DIV_DATA;
    ready = 1;
    return SD_OK;
}

static unsigned card_address(unsigned sector) {
    return high_capacity ? sector : sector * SD_SECTOR_SIZE;
}

/* El bloque de datos que sigue a un R1 aceptado: marca, datos y CRC. */
static int read_data(unsigned char *out, int count) {
    unsigned token = 0xFFu;
    unsigned waited;
    int i;

    for (waited = 0; waited < WAIT_TOKEN && token == 0xFFu; waited++)
        token = transfer(0xFFu);
    if (token == 0xFFu) return SD_TIMEOUT;
    if (token != 0xFEu) return SD_ERROR;
    for (i = 0; i < count; i++) out[i] = (unsigned char)transfer(0xFFu);
    transfer(0xFFu);            /* CRC, que en modo SPI no se comprueba */
    transfer(0xFFu);
    return SD_OK;
}

static int read_sector(unsigned sector, unsigned char *out) {
    if (command(17, card_address(sector), 0x01u) != 0x00u) return SD_ERROR;
    return read_data(out, SD_SECTOR_SIZE);
}

/* Para la tarjeta que rechaza CMD58: el CSD 2.0 solo lo tienen las SDHC y
 * SDXC, que direccionan por sector. Deja high_capacity puesto. */
static int capacity_from_csd(void) {
    unsigned char csd[16];
    int status = SD_ERROR;

    select_card();
    if (command(9, 0, 0x01u) == 0x00u) status = read_data(csd, sizeof csd);
    release_card();
    if (status == SD_OK) high_capacity = (csd[0] >> 6) == 1;
    return status;
}

static int write_sector(unsigned sector, const unsigned char *in) {
    unsigned waited;
    unsigned value;
    int i;

    if (command(24, card_address(sector), 0x01u) != 0x00u) return SD_ERROR;
    transfer(0xFFu);
    transfer(0xFEu);
    for (i = 0; i < SD_SECTOR_SIZE; i++) transfer(in[i]);
    transfer(0xFFu);
    transfer(0xFFu);
    if ((transfer(0xFFu) & 0x1Fu) != 0x05u) return SD_ERROR;
    value = 0x00u;              /* 0 mientras la tarjeta graba */
    for (waited = 0; waited < WAIT_BUSY && value != 0xFFu; waited++)
        value = transfer(0xFFu);
    return value == 0xFFu ? SD_OK : SD_TIMEOUT;
}

int sd_read(unsigned sector, void *buffer, unsigned count) {
    unsigned char *out = (unsigned char *)buffer;
    int status = SD_OK;

    if (!ready) return SD_NOT_READY;
    while (count != 0 && status == SD_OK) {
        select_card();
        status = read_sector(sector, out);
        release_card();
        sector++;
        out += SD_SECTOR_SIZE;
        count--;
    }
    return status;
}

int sd_write(unsigned sector, const void *buffer, unsigned count) {
    const unsigned char *in = (const unsigned char *)buffer;
    int status = SD_OK;

    if (!ready) return SD_NOT_READY;
    while (count != 0 && status == SD_OK) {
        select_card();
        status = write_sector(sector, in);
        release_card();
        sector++;
        in += SD_SECTOR_SIZE;
        count--;
    }
    return status;
}
