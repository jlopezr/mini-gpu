#include <libtcc.h>
#include <stdlib.h>
#include <string.h>
#include "vfs.h"

#define INPUT_ADDRESS 0x01800000u
#define OUTPUT_ADDRESS 0x00400000u
#define OBJECT_CAPACITY 65536u

struct InputFile {
    char name[64];
    unsigned offset, size;
};

struct Input {
    unsigned files, cases;
    struct InputFile entries[];
};

struct Output {
    unsigned size, status;
    char diagnostic[256];
    unsigned char data[OBJECT_CAPACITY];
};

struct File {
    long position;
    const struct InputFile *input;
};

static const struct Input *const input = (const struct Input *)INPUT_ADDRESS;
static struct Output *object;
static unsigned char heap[1024 * 1024];

#ifndef MINI_LIBTCC_PC
static struct File files[VFS_FILES];

static int open_file(int slot, const char *path, const char *mode) {
    unsigned i;
    if (mode[0] == 'w' && strcmp(path, "result.o") == 0) {
        files[slot].position = 0;
        files[slot].input = 0;
        object->size = 0;
        return 0;
    }
    if (mode[0] == 'r') {
        for (i = 0; i < input->files; ++i) {
            if (strcmp(path, input->entries[i].name) != 0) continue;
            files[slot].position = 0;
            files[slot].input = &input->entries[i];
            return 0;
        }
    }
    return -1;
}

static int close_file(int slot) {
    (void)slot;
    return 0;
}

static long size_file(int slot) {
    const struct InputFile *entry = files[slot].input;
    return entry ? (long)entry->size : (long)object->size;
}

static long read_file(int slot, void *data, unsigned count) {
    long position = files[slot].position;
    long remaining = size_file(slot) - position;

    const struct InputFile *entry = files[slot].input;
    if (!entry) return -1;
    if (remaining <= 0) return 0;
    if (count > (unsigned)remaining) count = (unsigned)remaining;
    memcpy(data, (const unsigned char *)input + entry->offset + position, count);
    files[slot].position += count;
    return count;
}

static unsigned write_file(int slot, const void *data, unsigned count) {
    unsigned position = files[slot].position;

    if (files[slot].input || position > OBJECT_CAPACITY ||
        count > OBJECT_CAPACITY - position)
        return 0;
    memcpy(object->data + position, data, count);
    position += count;
    files[slot].position = position;
    if (position > object->size) object->size = position;
    return count;
}

static int seek_file(int slot, long position) {
    files[slot].position = position;
    return 0;
}

static long tell_file(int slot) {
    return files[slot].position;
}

struct FsVolume vfs_pc = {
    open_file, close_file, read_file, write_file, seek_file, tell_file, size_file
};
int fs_host_present(void) {
    return 1;
}
#endif

struct FsVolume vfs_sd;

static void save_diagnostic(void *unused, const char *message) {
    (void)unused;
    strncpy(object->diagnostic, message, sizeof object->diagnostic - 1);
    object->diagnostic[sizeof object->diagnostic - 1] = '\0';
}

static int compile_file(const char *name) {
    TCCState *compiler;
    int status;
    char path[sizeof input->entries[0].name + 4];
    const char *output_path = "/pc/result.o";
#ifdef MINI_LIBTCC_PC
    char result[sizeof input->entries[0].name + sizeof "/pc/resultados/" + 2];
    strcpy(result, "/pc/resultados/");
    strcat(result, name);
#ifdef MINI_LIBTCC_APP
    strcpy(result + strlen(result) - 1, "APP");
#else
    result[strlen(result) - 1] = 'o';
#endif
    output_path = result;
#endif

    strcpy(path, "/pc/");
    strcat(path, name);
    compiler = tcc_new();
    if (!compiler) return 1;
    tcc_set_error_func(compiler, 0, save_diagnostic);
#ifdef MINI_LIBTCC_APP
    tcc_set_options(compiler, "-nostdinc -nostdlib -static -fno-asynchronous-unwind-tables "
                              "-I/pc -Wl,-Ttext=0,-oformat=binary");
    status = 2;
    if (tcc_set_output_type(compiler, TCC_OUTPUT_EXE) == 0 &&
        tcc_add_file(compiler, "/pc/crt0.o") == 0) {
#else
    tcc_set_options(compiler, "-nostdinc -nostdlib -fno-asynchronous-unwind-tables -I/pc");
    status = 2;
    if (tcc_set_output_type(compiler, TCC_OUTPUT_OBJ) == 0) {
#endif
        status = 3;
        if (tcc_add_file(compiler, path) == 0) {
            status = 4;
            if (tcc_output_file(compiler, output_path) == 0)
                status = 0;
        }
    }
    tcc_delete(compiler);
    return status;
}

int main(void) {
    unsigned i;

    mini_heap_init(heap, sizeof heap);
    object = (struct Output *)OUTPUT_ADDRESS;
    for (i = 0; i < input->cases; ++i, ++object) {
        object->size = 0;
        object->diagnostic[0] = '\0';
        object->status = compile_file(input->entries[i].name);
    }
    return 42;
}
