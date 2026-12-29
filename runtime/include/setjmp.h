#ifndef MINI_SETJMP_H
#define MINI_SETJMP_H

/* R16–R29, SP (R30) y la dirección de retorno (R31). */
typedef unsigned int jmp_buf[16];

#if defined(__GNUC__) && !defined(__TINYC__)
__attribute__((returns_twice))
#endif
int setjmp(jmp_buf env);
void longjmp(jmp_buf env, int value);

#endif
