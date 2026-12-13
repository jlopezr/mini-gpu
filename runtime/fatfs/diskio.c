/* diskio.c - une FatFs con la microSD (sd.h). Solo lectura (FF_FS_READONLY). */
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
