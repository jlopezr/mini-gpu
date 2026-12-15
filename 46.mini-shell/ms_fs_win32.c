/*
 * ms_list_dir for Windows: a host folder stands in for the card. Its name comes
 * from the MS_SD_ROOT environment variable ("sd" if it is not set).
 */
#include <windows.h>
#include <stdlib.h>
#include <string.h>
#include "ms_fs.h"

#define FULL_CAP 600

int ms_list_dir(const char *path, MsEntry *out, int max, int *skipped)
{
    char pattern[FULL_CAP];
    const char *root;
    WIN32_FIND_DATAA found;
    HANDLE handle;
    size_t length;
    size_t i;
    int count;

    *skipped = 0;

    root = getenv("MS_SD_ROOT");
    if (root == 0 || root[0] == '\0')
        root = "sd";
    length = strlen(root);
    if (length + strlen(path) + 3 >= FULL_CAP)
        return -1;

    /* root + path with backslashes + "\*" */
    memcpy(pattern, root, length);
    for (i = 0; path[i] != '\0'; ++i)
        pattern[length + i] = path[i] == '/' ? '\\' : path[i];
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
