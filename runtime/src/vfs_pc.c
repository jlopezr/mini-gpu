/* vfs_pc.c - el volumen /pc: los ficheros los tiene el PC.
 *
 * Se piden por el puerto serie de la CPU y contesta tools/remote_fs.py, dentro
 * de `monitor.py` o del simulador. El formato esta alli: una trama empieza por
 * 0x1C 'F', y lo demas que sale por el puerto es texto del programa.
 *
 * El programa lleva la posicion de cada fichero; el PC no guarda ninguna, asi
 * que fseek no genera trafico. Todas las esperas tienen limite.
 *
 * Las transferencias grandes no pasan los datos por el puerto serie: se pide
 * "este trozo en esta direccion" ('r' y 'w') y el PC los lee o escribe
 * directamente en SDRAM con la CPU en marcha. Si contesta que no puede
 * (simulador, otro bitstream), todo va por el puerto como antes. Mandar la
 * peticion, que es MMIO, ya deja en SDRAM lo que la CPU hubiera escrito.
 */
#include <console.h>
#include <dirent.h>
#include <errno.h>
#include <mmio.h>
#include <string.h>
#include <minifs.h>
#include "vfs.h"

#define MAGIC0          0x1Cu
#define MAGIC1          0x46u
#define WAIT_HELLO      2000000u        /* en la placa, algo mas de medio segundo */
#define WAIT_REPLY      8000000u        /* con el PC presente: varios segundos */
#define READ_CHUNK      1024u
#define WRITE_CHUNK     256u
#define BLOCK_MIN       512u            /* por debajo no compensa la peticion */
#define BLOCK_CHUNK     32768u

static int presence;                    /* 0 sin preguntar, 1 hay, -1 no hay */
static unsigned handles[VFS_FILES];
static long positions[VFS_FILES];
static long sizes[VFS_FILES];
static unsigned dir_handles[VFS_DIRS];
static int no_blocks;                   /* el PC ha rechazado una directa */

static int receive(unsigned limit) {
    unsigned waited;
    for (waited = 0; waited < limit; waited++)
        if (REG(MMIO_SERIAL_STATUS_ADDR) & 0xFFu)
            return (int)(REG(MMIO_SERIAL_DATA_ADDR) & 0xFFu);
    return -1;
}

static void send_word(unsigned value, int bytes) {
    while (bytes-- > 0) {
        serial_putc((int)(value & 0xFFu));
        value >>= 8;
    }
}

static void send_header(int operation, unsigned length) {
    serial_putc((int)MAGIC0);
    serial_putc((int)MAGIC1);
    serial_putc(operation);
    send_word(length, 2);
}

/* Lee la respuesta. Devuelve los bytes guardados en `out`, o -1. */
static long reply(unsigned char *out, unsigned room, unsigned limit) {
    int status;
    int value;
    unsigned length;
    unsigned i;

    value = receive(limit);
    for (;;) {
        /* Hasta la marca; lo que llegue antes (teclas sueltas) se descarta. */
        while (value >= 0 && value != (int)MAGIC0) value = receive(limit);
        if (value < 0) return -1;
        value = receive(limit);
        if (value == (int)MAGIC1) break;
    }
    status = receive(limit);
    value = receive(limit);
    length = (unsigned)value;
    value = receive(limit);
    if (status < 0 || value < 0) return -1;
    length |= (unsigned)value << 8;
    for (i = 0; i < length; i++) {
        value = receive(limit);
        if (value < 0) return -1;
        if (i < room) out[i] = (unsigned char)value;
    }
    if (status != 0 || length > room) return -1;
    return (long)length;
}

int fs_host_present(void) {
    unsigned char answer[4];

    if (presence != 0) return presence > 0;
    presence = -1;
    if (!(REG(SYSTEM_DEVICES) & (1u << MMIO_DEV_SERIAL_BIT))) return 0;
    /* Con receive() y usando lo que devuelve: mini-lcc elimina una lectura
     * volatil cuyo valor se descarta, y la cola no se vaciaria nunca. */
    while (receive(1u) >= 0) {}
    send_header('H', 0);
    if (reply(answer, sizeof answer, WAIT_HELLO) == 3) presence = 1;
    return presence > 0;
}

/* Como fs_host_present, pero vuelve a preguntar aunque ya se hubiera decidido (el
 * PC puede haber llegado despues). Tarda lo del saludo si nadie contesta. */
int fs_host_rescan(void) {
    presence = 0;
    return fs_host_present();
}

static int pc_open(int slot, const char *path, const char *mode) {
    unsigned char answer[5];
    unsigned length = 0;
    unsigned i;

    if (mode[0] != 'r' && mode[0] != 'w' && mode[0] != 'a') return -1;
    if (mode[1] != '\0' && mode[1] != 'b') return -1;
    if (!fs_host_present()) return -1;
    while (path[length]) length++;
    send_header('O', length + 1u);
    serial_putc(mode[0]);
    for (i = 0; i < length; i++) serial_putc((unsigned char)path[i]);
    if (reply(answer, sizeof answer, WAIT_REPLY) != 5) return -1;
    handles[slot] = answer[0];
    sizes[slot] = (long)((unsigned)answer[1] | ((unsigned)answer[2] << 8) |
                         ((unsigned)answer[3] << 16) | ((unsigned)answer[4] << 24));
    positions[slot] = mode[0] == 'a' ? sizes[slot] : 0;
    return 0;
}

static int pc_close(int slot) {
    send_header('C', 1);
    serial_putc((int)handles[slot]);
    return reply(0, 0, WAIT_REPLY) == 0 ? 0 : -1;
}

/* Pide al PC que mueva `count` bytes entre el fichero y `address`. Devuelve
 * cuantos, o -1 si no puede. */
static long block(int operation, int slot, const void *address,
                  unsigned count) {
    unsigned char answer[2];

    send_header(operation, 11);
    serial_putc((int)handles[slot]);
    send_word((unsigned)positions[slot], 4);
    send_word(count, 2);
    send_word((unsigned)address, 4);
    if (reply(answer, sizeof answer, WAIT_REPLY) != 2) {
        no_blocks = 1;
        return -1;
    }
    return (long)((unsigned)answer[0] | ((unsigned)answer[1] << 8));
}

static long pc_read(int slot, void *buffer, unsigned count) {
    unsigned char *out = (unsigned char *)buffer;
    unsigned done = 0;

    while (done < count) {
        unsigned ask = count - done < READ_CHUNK ? count - done : READ_CHUNK;
        long got = -1;
        if (!no_blocks && count - done >= BLOCK_MIN) {
            ask = count - done < BLOCK_CHUNK ? count - done : BLOCK_CHUNK;
            got = block('r', slot, out + done, ask);
            if (got >= 0) vfs_dcache_invalidate();
            else ask = count - done < READ_CHUNK ? count - done : READ_CHUNK;
        }
        if (got < 0) {
            send_header('R', 7);
            serial_putc((int)handles[slot]);
            send_word((unsigned)positions[slot], 4);
            send_word(ask, 2);
            got = reply(out + done, ask, WAIT_REPLY);
        }
        if (got < 0) return done ? (long)done : -1;
        if (got == 0) break;
        done += (unsigned)got;
        positions[slot] += got;
        if ((unsigned)got < ask) break;
    }
    return (long)done;
}

static unsigned pc_write(int slot, const void *buffer, unsigned count) {
    const unsigned char *in = (const unsigned char *)buffer;
    unsigned done = 0;

    while (done < count) {
        unsigned char answer[2];
        unsigned part = count - done < WRITE_CHUNK ? count - done : WRITE_CHUNK;
        unsigned i;
        if (!no_blocks && count - done >= BLOCK_MIN) {
            unsigned whole = count - done < BLOCK_CHUNK ? count - done
                                                        : BLOCK_CHUNK;
            if (block('w', slot, in + done, whole) == (long)whole) {
                done += whole;
                positions[slot] += (long)whole;
                if (positions[slot] > sizes[slot]) sizes[slot] = positions[slot];
                continue;
            }
        }
        send_header('W', part + 5u);
        serial_putc((int)handles[slot]);
        send_word((unsigned)positions[slot], 4);
        for (i = 0; i < part; i++) serial_putc(in[done + i]);
        if (reply(answer, sizeof answer, WAIT_REPLY) != 2) break;
        done += part;
        positions[slot] += (long)part;
        if (positions[slot] > sizes[slot]) sizes[slot] = positions[slot];
    }
    return done;
}

static int pc_seek(int slot, long position) {
    positions[slot] = position;
    return 0;
}

static long pc_tell(int slot) { return positions[slot]; }

static long pc_size(int slot) { return sizes[slot]; }

static void send_text(const char *text) {
    while (*text) serial_putc((unsigned char)*text++);
}

static int pc_dir_open(int slot, const char *path) {
    unsigned char answer[1];

    if (!fs_host_present()) return -1;
    send_header('D', strlen(path));
    send_text(path);
    if (reply(answer, sizeof answer, WAIT_REPLY) != 1) return -1;
    dir_handles[slot] = answer[0];
    return 0;
}

static int pc_dir_read(int slot, struct dirent *entry) {
    static unsigned char answer[5 + 255];
    long got;

    send_header('N', 1);
    serial_putc((int)dir_handles[slot]);
    got = reply(answer, sizeof answer, WAIT_REPLY);
    if (got == 0) return 0;
    if (got < 6) return -1;
    entry->d_type = answer[0];
    entry->d_size = (unsigned long)answer[1] | ((unsigned long)answer[2] << 8) |
                    ((unsigned long)answer[3] << 16) |
                    ((unsigned long)answer[4] << 24);
    memcpy(entry->d_name, answer + 5, (unsigned)(got - 5));
    entry->d_name[got - 5] = '\0';
    return 1;
}

static int pc_dir_close(int slot) {
    send_header('C', 1);
    serial_putc((int)dir_handles[slot]);
    return reply(0, 0, WAIT_REPLY) == 0 ? 0 : -1;
}

/* Una operacion que solo lleva una ruta y no devuelve datos. */
static int on_path(int operation, const char *path) {
    if (!fs_host_present()) return -1;
    send_header(operation, strlen(path));
    send_text(path);
    return reply(0, 0, WAIT_REPLY) == 0 ? 0 : -1;
}

static int pc_make_dir(const char *path) { return on_path('M', path); }

static int pc_remove(const char *path) { return on_path('X', path); }
static int pc_unlink(const char *path) { return on_path('U', path) == 0 ? 0 : -EIO; }

static int pc_rename(const char *from, const char *to) {
    if (!fs_host_present()) return -1;
    send_header('V', strlen(from) + 1u + strlen(to));
    send_text(from);
    serial_putc(0);
    send_text(to);
    return reply(0, 0, WAIT_REPLY) == 0 ? 0 : -1;
}

struct FsVolume vfs_pc = {
    pc_open, pc_close, pc_read, pc_write, pc_seek, pc_tell, pc_size,
    pc_dir_open, pc_dir_read, pc_dir_close, pc_make_dir, pc_remove, pc_rename, pc_unlink
};
