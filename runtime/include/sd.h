/* sd.h - la microSD de la placa, por sectores de 512 bytes (45.fpga-cpu-sd).
 *
 *   if (sd_init() == SD_OK) sd_read(0, buffer, 1);
 *
 * La implementacion es sd.c. Hoy mueve los datos byte a byte por sondeo; con
 * el DMA cambiara por dentro y no esta interfaz.
 */
#ifndef MINI_SD_H
#define MINI_SD_H

#define SD_SECTOR_SIZE 512

#define SD_OK            0
#define SD_NO_DEVICE   (-1)     /* el bitstream no tiene bloque SD */
#define SD_NO_CARD     (-2)     /* nadie contesta a CMD0 */
#define SD_UNSUPPORTED (-3)     /* tarjeta que no sabemos inicializar */
#define SD_TIMEOUT     (-4)
#define SD_ERROR       (-5)     /* la tarjeta rechaza el comando o los datos */
#define SD_NOT_READY   (-6)     /* falta sd_init() */

int sd_init(void);
int sd_read(unsigned sector, void *buffer, unsigned count);
int sd_write(unsigned sector, const void *buffer, unsigned count);

#endif
