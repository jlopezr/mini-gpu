/* vfs.c - fopen y compania repartidos entre volumenes por la ruta.
 *
 * Se compila junto a stdio.c, vfs_sd.c, vfs_pc.c, vfs_dcache.inc, sd.c y runtime/fatfs/
 * (diskio.c, ff.c, ffunicode.c), con -D MINI_STDIO_FS para que stdio.c no ponga
 * sus versiones que siempre fallan. Las rutas y montajes, en minifs.h.
 */
#include <dirent.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <minifs.h>
#include "vfs.h"

#define MOUNTS      8
#define POINT_SIZE  32
#define SUB_SIZE    64
#define PATH_SIZE   256

struct Mount {
    char point[POINT_SIZE];     /* sin barra final; "" es la raiz */
    char sub[SUB_SIZE];         /* ruta dentro del volumen, "" o "/algo" */
    struct FsVolume *volume;    /* 0: hueco libre */
};

struct VfsFile {
    struct FsVolume *volume;    /* 0: libre */
    int end;                    /* la ultima lectura se quedo corta */
};

struct MiniDir {
    struct FsVolume *volume;    /* 0: libre */
    struct dirent entry;
};

static struct MiniDir dirs[VFS_DIRS];
static struct Mount mounts[MOUNTS];
static struct VfsFile files[VFS_FILES];
static int ready;

/* El runtime no trae strcpy. */
static void copy(char *out, const char *text) {
    memcpy(out, text, strlen(text) + 1u);
}

static void init(void) {
    if (ready) return;
    ready = 1;
    copy(mounts[0].point, "/sd");
    mounts[0].volume = &vfs_sd;
    copy(mounts[1].point, "/pc");
    mounts[1].volume = &vfs_pc;
}

/* Copia `path` como ruta absoluta y sin barras finales. -1 si no cabe. */
static int absolute(char *out, const char *path, unsigned room) {
    unsigned length = strlen(path);
    unsigned start = path[0] == '/' ? 0u : 1u;

    if (length + start >= room) return -1;
    out[0] = '/';
    copy(out + start, path);
    length += start;
    while (length != 0 && out[length - 1] == '/') out[--length] = '\0';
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
    copy(out, mount->sub);
    copy(out + strlen(out), rest);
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
    copy(mount->point, where);
    copy(mount->sub, inside);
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

FILE *fopen(const char *name, const char *mode) {
    char relative[PATH_SIZE];
    struct FsVolume *volume = locate(name, relative);
    int i;

    if (!volume || relative[0] == '\0') return 0;
    for (i = 0; i < VFS_FILES; i++) {
        if (files[i].volume) continue;
        if (volume->open(i, relative, mode) != 0) return 0;
        files[i].volume = volume;
        files[i].end = 0;
        return (FILE *)&files[i];
    }
    return 0;
}

int fclose(FILE *stream) {
    int slot = slot_of(stream);
    int result;

    if (slot < 0) return -1;
    result = files[slot].volume->close(slot);
    files[slot].volume = 0;
    return result;
}

size_t fread(void *ptr, size_t size, size_t count, FILE *stream) {
    int slot = slot_of(stream);
    unsigned wanted = (unsigned)(size * count);
    unsigned done;

    if (slot < 0 || wanted == 0) return 0;
    done = files[slot].volume->read(slot, ptr, wanted);
    if (done < wanted) files[slot].end = 1;
    return done / size;
}

size_t fwrite(const void *ptr, size_t size, size_t count, FILE *stream) {
    int slot = slot_of(stream);
    unsigned wanted = (unsigned)(size * count);

    if (slot < 0 || wanted == 0) return 0;
    return files[slot].volume->write(slot, ptr, wanted) / size;
}

int fseek(FILE *stream, long offset, int whence) {
    int slot = slot_of(stream);
    long base;

    if (slot < 0) return -1;
    if (whence == SEEK_SET) base = 0;
    else if (whence == SEEK_CUR) base = files[slot].volume->tell(slot);
    else if (whence == SEEK_END) base = files[slot].volume->size(slot);
    else return -1;
    if (base + offset < 0) return -1;
    files[slot].end = 0;
    return files[slot].volume->seek(slot, base + offset);
}

long ftell(FILE *stream) {
    int slot = slot_of(stream);
    return slot < 0 ? -1 : files[slot].volume->tell(slot);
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
    return files[slot].end ||
           files[slot].volume->tell(slot) >= files[slot].volume->size(slot);
}
