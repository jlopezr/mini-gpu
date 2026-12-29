/* La biblioteca matematica (runtime/include/math.h, runtime/src/math.c), calculada en double por software.
   fmod se compara bit a bit con el resultado exacto (el de la libm del PC): x - trunc(x/y)*y redondea, y con un
   cociente que redondea a un entero de mas (5.5 / 1.1) o que pasa de 2^53 (1e17 / 3) se equivoca en una unidad
   entera. El resto, con tolerancia. main devuelve un bit por comprobacion que falla: 0 si todo va bien. */
#include <errno.h>
#include <math.h>
#include <stdlib.h>

union bits { double d; unsigned w[2]; };

static unsigned high(double x) { union bits b; b.d = x; return b.w[1]; }
static unsigned low(double x) { union bits b; b.d = x; return b.w[0]; }

static int near(double a, double b, double tolerance) {
    double d = a - b;
    return (d < 0.0 ? -d : d) <= tolerance;
}

int main(void) {
    int errors = 0;
    volatile double zero = 0.0;      /* que el compilador no pliegue las cuentas */
    double r;

    /* fmod exacto. Antes: 5.5 % 1.1 daba 0 y 1e17 % 3 daba 0. */
    if (fmod(5.5, 1.1) != 1.0999999999999996) errors |= 1;
    if (fmod(1e17, 3.0) != 1.0) errors |= 2;
    if (fmod(12345.678, 0.7) != 0.4780000000006668) errors |= 4;
    if (fmod(2.1, 0.7) != 2.220446049250313e-16) errors |= 8;
    if (fmod(-7.5, 2.0) != -1.5 || fmod(7.5, -2.0) != 1.5) errors |= 16;   /* el signo es el de x */
    if (fmod(3.0, 3.0) != 0.0 || fmod(1.0, 5.0) != 1.0) errors |= 32;
    if (fmod(1e30, 7.0) != 5.0) errors |= 64;
    if (fmod(1e300, 1e-5) != 6.148232504163852e-06) errors |= 128;         /* ~1100 vueltas */
    if (fmod(100.0, 0.1) != 0.09999999999999445) errors |= 256;
    r = fmod(-6.0, 3.0);                                                    /* -0.0: cero con el signo de x */
    if (r != 0.0 || high(r) != 0x80000000u) errors |= 512;
    r = fmod(zero, 5.0);
    if (r != 0.0) errors |= 1024;
    if (fmod(5.0, 1.0 / zero) != 5.0) errors |= 2048;                       /* y infinito: x */
    r = fmod(5.0, zero);                                                    /* y cero: NaN */
    if (r == r) errors |= 4096;
    r = fmod(1.0 / zero, 2.0);                                              /* x infinito: NaN */
    if (r == r) errors |= 8192;

    /* El 0.0 y un denormal de la misma unidad no son la misma constante (lcc las confundia, y atan(0) se llamaba
       a si misma sin fin), y ldexp llega a los denormales. */
    if (atan(zero) != 0.0) errors |= 16384;
    r = ldexp(1.0, -1074);                                                  /* el menor denormal */
    if (high(r) != 0 || low(r) != 1) errors |= 32768;
    r = ldexp(1.0, -1022);                                                  /* el menor normal */
    if (high(r) != 0x00100000u || low(r) != 0) errors |= 65536;

    /* Unos pocos valores del resto, con tolerancia. */
    if (!near(sqrt(2.0), 1.4142135623730951, 1e-15)) errors |= 131072;
    if (!near(sin(1.0), 0.8414709848078965, 1e-15)) errors |= 262144;
    if (!near(exp(1.0), 2.718281828459045, 1e-14)) errors |= 524288;
    if (!near(log(10.0), 2.302585092994046, 1e-15)) errors |= 1048576;
    if (floor(-1.5) != -2.0 || ceil(-1.5) != -1.0 || trunc(-1.5) != -1.0) errors |= 2097152;
    /* fabs es una funcion: evalua el argumento una vez y limpia el bit de signo (-0.0 pasa a +0.0). */
    {
        int calls = 0;
        r = fabs(-2.5);
        if (r != 2.5) errors |= 4194304;
        r = fabs(-zero);                                                    /* -0.0 */
        if (high(r) != 0 || low(r) != 0) errors |= 8388608;
        r = fabs(-(1.0 / zero));                                          /* -infinito pasa a +infinito */
        if (r != 1.0 / zero || r < 0.0) errors |= 16777216;
        r = fabs(calls++ ? 1.0 : -3.0);
        if (calls != 1 || r != 3.0) errors |= 33554432;
    }

    {
        char *end;
        union { float value; unsigned bits; } f;

        errno = 0;
        if (strtoul("42949672960!", &end, 10) != 0xffffffffUL ||
            *end != '!' || errno != ERANGE)
            errors |= 1 << 26;
        errno = 0;
        if (strtoull("18446744073709551616!", &end, 10) != (unsigned long long)-1 ||
            *end != '!' || errno != ERANGE)
            errors |= 1 << 27;
        /* Just above a binary32 midpoint, but rounds to the midpoint in binary64. */
        f.value = strtof("1.0000000596046448", &end);
        if (f.bits != 0x3f800001u || *end) errors |= 1 << 28;
        r = strtod("2.4703282292062328e-324!", &end);
        if (high(r) != 0 || low(r) != 1 || *end != '!') errors |= 1 << 29;
        r = ldexpl(2.0, 1001);
        if (high(r) != 0x7e900000u || low(r) != 0) errors |= 1 << 30;
    }
    return errors;
}
