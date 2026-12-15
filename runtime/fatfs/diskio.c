/* diskio.c - une FatFs con la microSD (sd.h). Solo lectura salvo con VFS_SD_WRITABLE
 * (ffconf.h): entonces tambien disk_write y disk_ioctl. */
#include <sd.h>
#include "ff.h"
#include "diskio.h"

static int initialized;

DSTATUS disk_status(BYTE drive) {
    if (drive != 0) return STA_NOINIT;
    return initialized ? 0 : STA_NOINIT;
}

DSTATUS disk_initialize(BYTE drive) {
    if (drive != 0) return STA_NOINIT;
    initialized = sd_init() == SD_OK;
    return disk_status(drive);
}

DRESULT disk_read(BYTE drive, BYTE *buffer, LBA_t sector, UINT count) {
    if (drive != 0 || count == 0) return RES_PARERR;
    if (!initialized) return RES_NOTRDY;
    return sd_read((unsigned)sector, buffer, count) == SD_OK ? RES_OK : RES_ERROR;
}

#if !FF_FS_READONLY
DRESULT disk_write(BYTE drive, const BYTE *buffer, LBA_t sector, UINT count) {
    if (drive != 0 || count == 0) return RES_PARERR;
    if (!initialized) return RES_NOTRDY;
    return sd_write((unsigned)sector, buffer, count) == SD_OK ? RES_OK : RES_ERROR;
}

/* sd_write espera a que la tarjeta acabe de grabar cada sector: no hay nada que
 * vaciar. Los tamanos no hacen falta (un solo tamano de sector, sin f_mkfs). */
DRESULT disk_ioctl(BYTE drive, BYTE command, void *buffer) {
    (void)buffer;
    if (drive != 0) return RES_PARERR;
    if (!initialized) return RES_NOTRDY;
    return command == CTRL_SYNC ? RES_OK : RES_PARERR;
}
#endif
