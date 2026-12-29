/* Descriptores POSIX sobre las mismas ranuras que usa stdio. */
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "vfs.h"

#define FIRST_FD 3

static int fail(int error) {
    errno = error;
    return -1;
}

static int descriptor_slot(int fd) {
    int slot;

    if (fd < FIRST_FD) return fail(EBADF);
    slot = fd - FIRST_FD;
    if (vfs_slot_flags(slot) < 0) return fail(EBADF);
    return slot;
}

int open(const char *path, int flags, ...) {
    const char *mode;
    int slot;

    /* Los volúmenes ofrecen lectura, creación con truncado y append. */
    if (flags == O_RDONLY) mode = "rb";
    else if (flags == (O_WRONLY | O_CREAT | O_TRUNC)) mode = "wb";
    else if (flags == (O_WRONLY | O_CREAT | O_APPEND)) mode = "ab";
    else return fail(EINVAL);

    slot = vfs_open_slot(path, mode, flags);
    return slot < 0 ? fail(-slot) : FIRST_FD + slot;
}

ssize_t read(int fd, void *buffer, size_t count) {
    int slot = descriptor_slot(fd);
    long done;

    if (slot < 0) return -1;
    if ((vfs_slot_flags(slot) & O_ACCMODE) != O_RDONLY) return fail(EBADF);
    if (count > (size_t)INT_MAX) return fail(EINVAL);
    done = vfs_read_slot(slot, buffer, (unsigned)count);
    return done < 0 ? fail(EIO) : (ssize_t)done;
}

off_t lseek(int fd, off_t offset, int whence) {
    int slot = descriptor_slot(fd);
    long position;

    if (slot < 0) return -1;
    position = vfs_seek_slot(slot, offset, whence);
    return position < 0 ? fail((int)-position) : position;
}

int close(int fd) {
    int slot = descriptor_slot(fd);

    if (slot < 0) return -1;
    return fclose(vfs_slot_stream(slot)) == 0 ? 0 : fail(EIO);
}

FILE *fdopen(int fd, const char *mode) {
    int slot = descriptor_slot(fd);
    int flags;

    if (slot < 0) return 0;
    flags = vfs_slot_flags(slot);
    if ((mode[0] == 'r' && (flags & O_ACCMODE) == O_RDONLY) ||
        (mode[0] == 'w' && (flags & O_ACCMODE) == O_WRONLY) ||
        (mode[0] == 'a' && (flags & O_APPEND))) {
        if (mode[1] == '\0' || (mode[1] == 'b' && mode[2] == '\0'))
            return vfs_slot_stream(slot);
    }
    errno = EINVAL;
    return 0;
}

int unlink(const char *path) {
    int result = vfs_unlink_path(path);
    return result < 0 ? fail(-result) : 0;
}

char *realpath(const char *path, char *resolved) {
    char name[VFS_PATH_SIZE];
    int result = vfs_absolute_path(path, name);

    if (result < 0) {
        errno = -result;
        return 0;
    }
    if (!resolved) {
        resolved = malloc(strlen(name) + 1);
        if (!resolved) {
            errno = ENOMEM;
            return 0;
        }
    }
    return strcpy(resolved, name);
}
