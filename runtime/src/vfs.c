/* vfs.c - fopen y compania repartidos entre volumenes por la ruta.
 *
 * Se compila junto a stdio.c, vfs_sd.c, vfs_pc.c, vfs_dcache.inc, sd.c y runtime/fatfs/
 * (diskio.c, ff.c, ffunicode.c), con -D MINI_STDIO_FS para que stdio.c no ponga
 * sus versiones que siempre fallan. Las rutas y montajes, en minifs.h.
 */
#include <dirent.h>
#include <errno.h>
#include <limits.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <minifs.h>
#include "vfs.h"

#define MOUNTS      8
#define POINT_SIZE  32
#define SUB_SIZE    64
#define PATH_SIZE   VFS_PATH_SIZE

struct Mount {
    char point[POINT_SIZE];     /* sin barra final; "" es la raiz */
    char sub[SUB_SIZE];         /* ruta dentro del volumen, "" o "/algo" */
    struct FsVolume *volume;    /* 0: hueco libre */
};

struct VfsFile {
    struct FsVolume *volume;    /* 0: libre */
    int end;                    /* la ultima lectura se quedo corta */
    int descriptor_flags;       /* -1 si se abrio con fopen */
    int pushback;               /* un byte de ungetc, o EOF */
};

struct MiniDir {
    struct FsVolume *volume;    /* 0: libre */
    struct dirent entry;
};

static struct MiniDir dirs[VFS_DIRS];
static struct Mount mounts[MOUNTS];
static struct VfsFile files[VFS_FILES];
static int ready;

/* El directorio actual: ruta absoluta sin barra final ("" es la raiz). Las rutas sin barra
 * inicial cuelgan de aqui. Cada programa tiene el suyo; el mini-shell le deja el suyo en
 * un bloque de memoria al lanzarlo (ver init). */
static char cwd[PATH_SIZE];

#define ENV_ADDRESS  0x01EFD000u    /* bloque que deja el mini-shell: "CWD1" y la ruta */
#define ENV_MAGIC    0x31445743u
#define SYSID_MEM_SIZE (*(volatile unsigned *)0x80000014u)
#define ENV_MIN_MEMORY 0x02000000u  /* el bloque solo existe con 32 MiB de RAM */

static void init(void) {
    volatile unsigned *env;
    unsigned memory;
    unsigned i;

    if (ready) return;
    ready = 1;
    cwd[0] = '\0';
    /* Una lectura de SYSTEM que se usa: mini-lcc elimina las que se descartan. */
    memory = SYSID_MEM_SIZE;
    if (memory >= ENV_MIN_MEMORY) {
        env = (volatile unsigned *)ENV_ADDRESS;
        if (env[0] == ENV_MAGIC) {
            for (i = 0; i < PATH_SIZE - 1u && ((volatile char *)env)[4u + i] != '\0'; i++)
                cwd[i] = ((volatile char *)env)[4u + i];
            cwd[i] = '\0';
            env[0] = 0u;            /* se consume: el siguiente programa no lo hereda por error */
        }
    }
    strcpy(mounts[0].point, "/sd");
    mounts[0].volume = &vfs_sd;
    strcpy(mounts[1].point, "/pc");
    mounts[1].volume = &vfs_pc;
}

/* `path` como ruta absoluta normalizada: las relativas cuelgan del directorio actual, y "." y
 * ".." y las barras repetidas o finales se resuelven. La raiz queda como "". -1 si no cabe. */
static int absolute(char *out, const char *path, unsigned room) {
    char joined[PATH_SIZE];
    const char *p;
    const char *start;
    unsigned length = 0;
    unsigned size;

    if (path[0] == '/') {
        if (strlen(path) >= PATH_SIZE) return -1;
        strcpy(joined, path);
    } else {
        if (strlen(cwd) + 1u + strlen(path) >= PATH_SIZE) return -1;
        strcpy(joined, cwd);
        joined[strlen(cwd)] = '/';
        strcpy(joined + strlen(cwd) + 1u, path);
    }
    out[0] = '\0';
    p = joined;
    for (;;) {
        while (*p == '/') p++;
        start = p;
        while (*p != '\0' && *p != '/') p++;
        size = (unsigned)(p - start);
        if (size == 0u) break;
        if (size == 1u && start[0] == '.') continue;
        if (size == 2u && start[0] == '.' && start[1] == '.') {
            while (length != 0u && out[length - 1u] != '/') length--;
            if (length != 0u) length--;
            out[length] = '\0';
            continue;
        }
        if (length + 1u + size >= room) return -1;
        out[length++] = '/';
        memcpy(out + length, start, size);
        length += size;
        out[length] = '\0';
    }
    return 0;
}

static struct Mount *find(const char *path) {
    struct Mount *best = 0;
    unsigned best_length = 0;
    int i;

    for (i = 0; i < MOUNTS; i++) {
        unsigned length;
        if (!mounts[i].volume) continue;
        length = strlen(mounts[i].point);
        if (strncmp(path, mounts[i].point, length) != 0) continue;
        if (path[length] != '/' && path[length] != '\0') continue;
        if (!best || length > best_length) {
            best = &mounts[i];
            best_length = length;
        }
    }
    return best;
}

static struct Mount *free_mount(const char *point) {
    int i;
    for (i = 0; i < MOUNTS; i++)
        if (mounts[i].volume && strcmp(mounts[i].point, point) == 0)
            return &mounts[i];
    for (i = 0; i < MOUNTS; i++)
        if (!mounts[i].volume) return &mounts[i];
    return 0;
}

/* De una ruta absoluta al volumen y a la ruta dentro de el. */
static struct FsVolume *resolve(const char *path, char *out, unsigned room) {
    struct Mount *mount = find(path);
    const char *rest;

    if (!mount) {
        /* Nadie ha montado "/": se decide ahora, preguntando al PC. */
        mount = free_mount("");
        if (!mount) return 0;
        mount->point[0] = '\0';
        mount->sub[0] = '\0';
        mount->volume = fs_host_present() ? &vfs_pc : &vfs_sd;
    }
    rest = path + strlen(mount->point);
    if (strlen(mount->sub) + strlen(rest) >= room) return 0;
    strcpy(out, mount->sub);
    strcpy(out + strlen(out), rest);
    return mount->volume;
}

int fs_mount(const char *point, const char *target) {
    char where[POINT_SIZE];
    char path[PATH_SIZE];
    char inside[SUB_SIZE];
    struct FsVolume *volume;
    struct Mount *mount;

    init();
    if (point[0] != '/' || absolute(where, point, sizeof where) != 0) return -1;
    if (absolute(path, target, sizeof path) != 0) return -1;
    volume = resolve(path, inside, sizeof inside);
    mount = free_mount(where);
    if (!volume || !mount) return -1;
    strcpy(mount->point, where);
    strcpy(mount->sub, inside);
    mount->volume = volume;
    return 0;
}

static int slot_of(FILE *stream) {
    int i;
    for (i = 0; i < VFS_FILES; i++)
        if ((FILE *)&files[i] == stream && files[i].volume) return i;
    return -1;
}

/* De una ruta del programa al volumen; en `inside` (PATH_SIZE) queda la ruta
 * dentro de el, sin barra inicial. "" es la raiz del volumen. */
static struct FsVolume *locate(const char *name, char *inside) {
    char path[PATH_SIZE];
    struct FsVolume *volume;

    init();
    if (absolute(path, name, sizeof path) != 0) return 0;
    volume = resolve(path, inside, PATH_SIZE);
    if (volume && inside[0] == '/')
        memmove(inside, inside + 1, strlen(inside));
    return volume;
}

int vfs_open_slot(const char *name, const char *mode, int descriptor_flags) {
    char relative[PATH_SIZE];
    struct FsVolume *volume = locate(name, relative);
    int i;

    if (!volume) return -ENOENT;
    if (relative[0] == '\0') return -EISDIR;
    for (i = 0; i < VFS_FILES; i++) {
        if (files[i].volume) continue;
        if (volume->open(i, relative, mode) != 0)
            return mode[0] == 'r' ? -ENOENT : -EACCES;
        files[i].volume = volume;
        files[i].end = 0;
        files[i].descriptor_flags = descriptor_flags;
        files[i].pushback = EOF;
        return i;
    }
    return -EMFILE;
}

FILE *vfs_slot_stream(int slot) {
    return (FILE *)&files[slot];
}

int vfs_slot_flags(int slot) {
    if (slot < 0 || slot >= VFS_FILES || !files[slot].volume) return -1;
    return files[slot].descriptor_flags;
}

FILE *fopen(const char *name, const char *mode) {
    int slot = vfs_open_slot(name, mode, -1);
    return slot < 0 ? 0 : vfs_slot_stream(slot);
}

int fclose(FILE *stream) {
    int slot = slot_of(stream);
    int result;

    if (slot < 0) return -1;
    result = files[slot].volume->close(slot);
    files[slot].volume = 0;
    return result;
}

long vfs_read_slot(int slot, void *ptr, unsigned wanted) {
    unsigned char *out = ptr;
    unsigned pushed = 0;
    long done;

    if (!wanted) return 0;
    if (files[slot].pushback != EOF) {
        *out++ = (unsigned char)files[slot].pushback;
        files[slot].pushback = EOF;
        pushed = 1;
        if (--wanted == 0) return 1;
    }
    done = files[slot].volume->read(slot, out, wanted);
    if (done < 0 || (unsigned long)done < wanted) files[slot].end = 1;
    return done < 0 ? (pushed ? 1 : -1) : done + (long)pushed;
}

size_t fread(void *ptr, size_t size, size_t count, FILE *stream) {
    int slot = slot_of(stream);
    long done;

    if (slot < 0 || !size || count > (size_t)LONG_MAX / size) return 0;
    done = vfs_read_slot(slot, ptr, (unsigned)(size * count));
    return done < 0 ? 0 : (size_t)done / size;
}

size_t fwrite(const void *ptr, size_t size, size_t count, FILE *stream) {
    int slot = slot_of(stream);
    unsigned wanted = (unsigned)(size * count);

    if (slot < 0 || wanted == 0) return 0;
    return files[slot].volume->write(slot, ptr, wanted) / size;
}

int getc(FILE *stream) {
    unsigned char byte;
    return fread(&byte, 1, 1, stream) == 1 ? byte : EOF;
}

int ungetc(int c, FILE *stream) {
    int slot = slot_of(stream);

    if (slot < 0 || c == EOF || files[slot].pushback != EOF) return EOF;
    files[slot].pushback = (unsigned char)c;
    files[slot].end = 0;
    return files[slot].pushback;
}

static long stream_position(int slot) {
    long pos = files[slot].volume->tell(slot);
    return pos > 0 && files[slot].pushback != EOF ? pos - 1 : pos;
}

long vfs_seek_slot(int slot, long offset, int whence) {
    long base;

    if (whence == SEEK_SET) base = 0;
    else if (whence == SEEK_CUR) base = stream_position(slot);
    else if (whence == SEEK_END) base = files[slot].volume->size(slot);
    else return -EINVAL;
    if (base < 0) return -EIO;
    if (offset < -base || offset > LONG_MAX - base) return -EINVAL;
    if (files[slot].volume->seek(slot, base + offset) != 0) return -EIO;
    files[slot].end = 0;
    files[slot].pushback = EOF;
    return files[slot].volume->tell(slot);
}

int fseek(FILE *stream, long offset, int whence) {
    int slot = slot_of(stream);
    return slot < 0 || vfs_seek_slot(slot, offset, whence) < 0 ? -1 : 0;
}

long ftell(FILE *stream) {
    int slot = slot_of(stream);
    return slot < 0 ? -1 : stream_position(slot);
}

DIR *opendir(const char *name) {
    char relative[PATH_SIZE];
    struct FsVolume *volume = locate(name, relative);
    int i;

    if (!volume || !volume->dir_open) return 0;
    for (i = 0; i < VFS_DIRS; i++) {
        if (dirs[i].volume) continue;
        if (volume->dir_open(i, relative) != 0) return 0;
        dirs[i].volume = volume;
        return &dirs[i];
    }
    return 0;
}

struct dirent *readdir(DIR *dir) {
    if (!dir || !dir->volume) return 0;
    if (dir->volume->dir_read((int)(dir - dirs), &dir->entry) != 1) return 0;
    return &dir->entry;
}

int closedir(DIR *dir) {
    int result;
    if (!dir || !dir->volume) return -1;
    result = dir->volume->dir_close((int)(dir - dirs));
    dir->volume = 0;
    return result;
}

/* Cambia el directorio actual. La carpeta tiene que existir (la raiz siempre). 0 o -1. */
int chdir(const char *name) {
    char full[PATH_SIZE];
    DIR *dir;

    init();
    if (absolute(full, name, sizeof full) != 0) return -1;
    if (full[0] != '\0') {
        dir = opendir(full);
        if (!dir) return -1;
        closedir(dir);
    }
    strcpy(cwd, full);
    return 0;
}

char *getcwd(char *buffer, size_t size) {
    size_t length;

    init();
    length = cwd[0] == '\0' ? 1u : strlen(cwd);
    if (!buffer || size <= length) return 0;
    if (cwd[0] == '\0') strcpy(buffer, "/");
    else strcpy(buffer, cwd);
    return buffer;
}

int mkdir(const char *name) {
    char relative[PATH_SIZE];
    struct FsVolume *volume = locate(name, relative);

    if (!volume || !volume->make_dir || relative[0] == '\0') return -1;
    return volume->make_dir(relative);
}

int remove(const char *name) {
    char relative[PATH_SIZE];
    struct FsVolume *volume = locate(name, relative);

    if (!volume || !volume->remove || relative[0] == '\0') return -1;
    return volume->remove(relative);
}

int vfs_unlink_path(const char *name) {
    char relative[PATH_SIZE];
    struct FsVolume *volume = locate(name, relative);

    if (!volume) return -ENOENT;
    if (!relative[0]) return -EISDIR;
    if (!volume->unlink_file) return -EROFS;
    return volume->unlink_file(relative);
}

int vfs_absolute_path(const char *name, char *out) {
    char path[PATH_SIZE], inside[PATH_SIZE];
    struct FsVolume *volume;
    const char *prefix;
    DIR *dir;
    int slot;

    init();
    if (!name[0]) return -ENOENT;
    if (absolute(path, name, sizeof path) != 0) return -ENAMETOOLONG;
    if (!path[0]) {
        strcpy(out, "/");
        return 0;
    }
    volume = resolve(path, inside, sizeof inside);
    if (!volume) return -ENOENT;
    prefix = volume == &vfs_pc ? "/pc" : "/sd";
    if (strlen(prefix) + strlen(inside) >= PATH_SIZE) return -ENAMETOOLONG;

    dir = opendir(path);
    if (dir) {
        closedir(dir);
    } else {
        slot = vfs_open_slot(path, "rb", -1);
        if (slot < 0) return slot;
        fclose(vfs_slot_stream(slot));
    }
    strcpy(out, prefix);
    strcat(out, inside);
    return 0;
}

int rename(const char *from, const char *to) {
    char old_path[PATH_SIZE];
    char new_path[PATH_SIZE];
    struct FsVolume *volume = locate(from, old_path);

    /* No se mueve nada de un volumen a otro. */
    if (!volume || locate(to, new_path) != volume || !volume->rename) return -1;
    if (old_path[0] == '\0' || new_path[0] == '\0') return -1;
    return volume->rename(old_path, new_path);
}

int feof(FILE *stream) {
    int slot = slot_of(stream);
    if (slot < 0) return 1;
    if (files[slot].pushback != EOF) return 0;
    return files[slot].end ||
           files[slot].volume->tell(slot) >= files[slot].volume->size(slot);
}
