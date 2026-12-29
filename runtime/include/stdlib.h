/* stdlib.h - subconjunto mínimo de la biblioteca C para mini-lcc. */
#ifndef MINI_STDLIB_H
#define MINI_STDLIB_H

#include <stddef.h>

int atoi(const char *s);
long strtol(const char *s, char **end, int base);
unsigned long strtoul(const char *s, char **end, int base);
unsigned long long strtoull(const char *s, char **end, int base);
float strtof(const char *s, char **end);
double strtod(const char *s, char **end);
long double strtold(const char *s, char **end);
int abs(int n);
void qsort(void *base, size_t count, size_t size,
           int (*compare)(const void *, const void *));
void exit(int status);
int atexit(void (*function)(void));
void *malloc(size_t size);
void *calloc(size_t count, size_t size);
void *realloc(void *ptr, size_t size);
void free(void *ptr);
char *realpath(const char *path, char *resolved);

/* El programa entrega una región de RAM al heap antes de su primer malloc(). */
void mini_heap_init(void *base, size_t size);
size_t mini_heap_bytes_free(void);
size_t mini_heap_bytes_used(void);

#endif
