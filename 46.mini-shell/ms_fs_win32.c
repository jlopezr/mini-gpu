/*
 * The file listing for Windows: host folders stand in for the volumes. "/sd" is the
 * folder in MS_SD_ROOT ("sd" if it is not set); "/pc" is the one in MS_PC_ROOT, and
 * without it there is no PC.
 */
#include <windows.h>
#include <stdlib.h>
#include <string.h>
#include "ms_fs.h"

#define FULL_CAP 600

/* The host folder of a volume, or 0 if it has none. */
static const char *volume_root(const char *name)
{
    const char *root;

    if (strcmp(name, "sd") == 0) {
        root = getenv("MS_SD_ROOT");
        return (root != 0 && root[0] != '\0') ? root : "sd";
    }
    root = getenv("MS_PC_ROOT");
    return (root != 0 && root[0] != '\0') ? root : 0;
}

int ms_pc_present(int rescan)
{
    const char *root;
    DWORD attributes;

    (void)rescan;
    root = volume_root("pc");
    if (root == 0)
        return 0;
    attributes = GetFileAttributesA(root);
    return attributes != INVALID_FILE_ATTRIBUTES &&
           (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
}

int ms_list_dir(const char *path, MsEntry *out, int max, int *skipped)
{
    char pattern[FULL_CAP];
    char volume[3];
    const char *root;
    const char *rest;
    WIN32_FIND_DATAA found;
    HANDLE handle;
    size_t length;
    size_t i;
    int count;

    *skipped = 0;

    /* "/sd/A/B" is volume "sd" and rest "/A/B". */
    if (path[0] != '/' || path[1] == '\0' || path[2] == '\0' ||
        (path[3] != '/' && path[3] != '\0'))
        return -1;
    volume[0] = path[1];
    volume[1] = path[2];
    volume[2] = '\0';
    if (strcmp(volume, "sd") != 0 && strcmp(volume, "pc") != 0)
        return -1;
    root = volume_root(volume);
    if (root == 0)
        return -1;
    rest = path + 3;

    length = strlen(root);
    if (length + strlen(rest) + 3 >= FULL_CAP)
        return -1;

    /* root + rest with backslashes + "\*" */
    memcpy(pattern, root, length);
    for (i = 0; rest[i] != '\0'; ++i)
        pattern[length + i] = rest[i] == '/' ? '\\' : rest[i];
    length += i;
    if (length > 0 && pattern[length - 1] != '\\')
        pattern[length++] = '\\';
    pattern[length++] = '*';
    pattern[length] = '\0';

    handle = FindFirstFileA(pattern, &found);
    if (handle == INVALID_HANDLE_VALUE)
        return -1;

    count = 0;
    do {
        if (strcmp(found.cFileName, ".") == 0 || strcmp(found.cFileName, "..") == 0)
            continue;
        length = strlen(found.cFileName);
        if (length >= MS_NAME_MAX || count >= max) {
            ++*skipped;
            continue;
        }
        memcpy(out[count].name, found.cFileName, length + 1);
        out[count].is_dir = (found.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
        out[count].size = out[count].is_dir ? 0ul : (unsigned long)found.nFileSizeLow;
        ++count;
    } while (FindNextFileA(handle, &found));

    FindClose(handle);
    return count;
}
