#ifndef MINI_ERRNO_H
#define MINI_ERRNO_H

/* Shared by the single-threaded C runtime. */
extern int errno;

#define EPERM    1
#define ENOENT   2
#define EIO      5
#define EBADF    9
#define ENOMEM  12
#define EACCES  13
#define EEXIST  17
#define ENOTDIR 20
#define EISDIR  21
#define EINVAL  22
#define EMFILE  24
#define ENOSPC  28
#define ESPIPE  29
#define EROFS   30
#define EDOM    33
#define ERANGE  34
#define ENAMETOOLONG 36
#define EILSEQ  84

#endif
