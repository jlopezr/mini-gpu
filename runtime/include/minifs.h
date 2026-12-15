/* minifs.h - montajes del sistema de ficheros (runtime/src/vfs.c).
 *
 *   /sd     la microSD (solo lectura)
 *   /pc     una carpeta del PC, servida por el monitor (lectura y escritura)
 *   /       si nadie lo monta: /pc cuando el PC contesta y /sd si no
 *
 * Las rutas relativas cuelgan de "/". fopen y compania son los de stdio.h.
 */
#ifndef MINIFS_H
#define MINIFS_H

/* Hace que `point` lleve a `target`, que esta bajo /sd o /pc (o bajo otro
 * montaje). fs_mount("/", "/sd/doom"). Devuelve 0, o -1 si no cabe o la ruta
 * no vale. Gana el montaje de prefijo mas largo. */
int fs_mount(const char *point, const char *target);

/* 1 si hay alguien en el PC sirviendo ficheros. La primera vez pregunta. */
int fs_host_present(void);

/* Igual, pero vuelve a preguntar aunque ya se haya decidido que no hay nadie. */
int fs_host_rescan(void);

#endif
