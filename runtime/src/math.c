/* math.c - math.h sobre double, en C corriente (la coma flotante sale de softfloat o de --fp32).
 *
 * No busca el redondeo exacto de una libm: sqrt es Newton, sin/cos/tan salen de series tras reducir el argumento,
 * atan de una reduccion con identidades, exp y log de 2^k por un polinomio. El error es de unos pocos ulp, de sobra
 * para un juego. Los casos especiales (NaN, infinitos, ceros con signo) se tratan donde importan; los errores de
 * dominio devuelven NaN y no tocan errno.
 *
 * Los bits de un double se leen con una union: little-endian, la palabra baja en el primer .word.
 */
#include <math.h>

#undef fabs

typedef unsigned int u32;
typedef unsigned long long u64;

union dbits {
    double d;
    u64 u;
};

/* 1e999 se sale de rango: da +infinito (rcc avisa aqui, y solo aqui). */
const double __mini_inf = 1e999;
const double __mini_nan = 0.0 / 0.0;

static u64 bits_of(double x) {
    union dbits b;
    b.d = x;
    return b.u;
}

static double from_bits(u64 u) {
    union dbits b;
    b.u = u;
    return b.d;
}

int __mini_isnan(double x) {
    u64 b = bits_of(x);
    return (b & 0x7ff0000000000000ULL) == 0x7ff0000000000000ULL && (b & 0x000fffffffffffffULL) != 0;
}

int __mini_isinf(double x) {
    return (bits_of(x) & 0x7fffffffffffffffULL) == 0x7ff0000000000000ULL;
}

double fabs(double x) {
    return from_bits(bits_of(x) & 0x7fffffffffffffffULL);
}

/* ---- parte entera ---------------------------------------------------------------------------------------- */

double trunc(double x) {
    u64 b = bits_of(x);
    int e = (int)((b >> 52) & 0x7ff) - 1023;     /* exponente sin sesgo */

    if (e >= 52)
        return x;                                /* ya es entero, o infinito/NaN */
    if (e < 0)
        return from_bits(b & 0x8000000000000000ULL);   /* |x| < 1: cero con el signo de x */
    return from_bits(b & ~(0x000fffffffffffffULL >> e));
}

double floor(double x) {
    double t = trunc(x);
    return (x < t) ? t - 1.0 : t;
}

double ceil(double x) {
    double t = trunc(x);
    return (x > t) ? t + 1.0 : t;
}

double round(double x) {
    return x < 0 ? -floor(-x + 0.5) : floor(x + 0.5);
}

double modf(double x, double *ip) {
    double t = trunc(x);
    *ip = t;
    return x - t;
}

double frexp(double x, int *exp) {
    u64 b = bits_of(x);
    int e = (int)((b >> 52) & 0x7ff);

    if (e == 0x7ff || (b & 0x7fffffffffffffffULL) == 0) {
        *exp = 0;
        return x;
    }
    if (e == 0) {                                /* subnormal: normalizar */
        x *= 18014398509481984.0;                /* 2^54 */
        b = bits_of(x);
        e = (int)((b >> 52) & 0x7ff) - 54;
    }
    *exp = e - 1022;
    return from_bits((b & 0x800fffffffffffffULL) | 0x3fe0000000000000ULL);
}

double ldexp(double x, int exp) {
    const u64 hidden = (u64)1 << 52;
    u64 bits = bits_of(x);
    u64 sign = bits & ((u64)1 << 63);
    u64 fraction = bits & (hidden - 1);
    int field = (int)((bits >> 52) & 0x7ff);

    if (field == 0x7ff || (!field && !fraction)) return x;
    if (exp > 2200) return from_bits(sign | ((u64)0x7ff << 52));
    if (exp < -2200) return from_bits(sign);
    if (field) {
        fraction |= hidden;
    } else {
        field = 1;
        while (fraction < hidden) {
            fraction <<= 1;
            --field;
        }
    }
    field += exp;
    if (field >= 0x7ff) return from_bits(sign | ((u64)0x7ff << 52));
    if (field > 0) return from_bits(sign | ((u64)field << 52) | (fraction - hidden));
    if (field < -52) return from_bits(sign);

    /* A subnormal result needs exactly one rounding step. */
    {
        int shift = 1 - field;
        u64 half = (u64)1 << (shift - 1);
        u64 rest = fraction & ((half << 1) - 1);
        fraction >>= shift;
        if (rest > half || (rest == half && (fraction & 1))) ++fraction;
        return from_bits(sign | fraction);
    }
}

long double ldexpl(long double x, int exp) {
    return ldexp((double)x, exp);
}

double fmod(double x, double y) {
    double ax, ay, t, r;

    if (__mini_isnan(x) || __mini_isnan(y) || __mini_isinf(x) || y == 0.0)
        return __mini_nan;
    if (__mini_isinf(y))
        return x;
    ax = x < 0.0 ? -x : x;
    ay = y < 0.0 ? -y : y;
    if (ax < ay)
        return x;
    /* Resto exacto, sin dividir: x - trunc(x/y)*y redondea (q*y pierde bits) y, si x/y redondea a un entero de mas
       o pasa de 2^53, se equivoca en una unidad entera. Aqui solo se duplica y se divide por 2, que es exacto, y se
       resta t de r mientras quepa; r y t estan siempre a un factor 2, y entonces la resta no pierde ningun bit. */
    t = ay;
    while (t <= ax * 0.5)
        t *= 2.0;
    r = ax;
    for (;;) {
        if (r >= t)
            r -= t;
        if (t == ay)
            break;
        t *= 0.5;
    }
    return x < 0.0 ? -r : r;
}

/* ---- raices ---------------------------------------------------------------------------------------------- */

double sqrt(double x) {
    double r;
    int i;
    int e;

    if (__mini_isnan(x) || x < 0.0)
        return __mini_nan;
    if (x == 0.0 || __mini_isinf(x))
        return x;
    /* x = m * 2^(2k) con m en [0.25, 1): arranque cerca y Newton, que dobla las cifras en cada vuelta */
    x = frexp(x, &e);
    if (e & 1) {
        x *= 2.0;
        e--;
    }
    r = 0.5 + 0.5 * x;
    for (i = 0; i < 6; i++)
        r = 0.5 * (r + x / r);
    return ldexp(r, e / 2);
}

double hypot(double x, double y) {
    double big, small, ratio;

    x = fabs(x);
    y = fabs(y);
    if (__mini_isinf(x) || __mini_isinf(y))
        return __mini_inf;
    big = x > y ? x : y;
    small = x > y ? y : x;
    if (big == 0.0)
        return 0.0;
    ratio = small / big;
    return big * sqrt(1.0 + ratio * ratio);
}

/* ---- exp y log ------------------------------------------------------------------------------------------- */

double exp(double x) {
    double r, term, sum;
    int k, i;

    if (__mini_isnan(x))
        return x;
    if (x > 709.78)
        return __mini_inf;
    if (x < -745.2)
        return 0.0;
    /* x = k ln2 + r con |r| <= ln2/2; exp(x) = 2^k exp(r) */
    k = (int)floor(x * M_LOG2E + 0.5);
    r = x - k * 0.69314718055994530942;
    sum = 1.0;
    term = 1.0;
    for (i = 1; i < 14; i++) {
        term *= r / i;
        sum += term;
    }
    return ldexp(sum, k);
}

double log(double x) {
    double m, f, s2, term, sum;
    int e, i;

    if (__mini_isnan(x) || x < 0.0)
        return __mini_nan;
    if (x == 0.0)
        return -__mini_inf;
    if (__mini_isinf(x))
        return x;
    m = frexp(x, &e);                            /* x = m * 2^e con m en [0.5, 1) */
    if (m < 0.70710678118654752440) {
        m *= 2.0;
        e--;
    }
    /* ln m = 2 atanh(f), f = (m-1)/(m+1), |f| <= 0.1716 */
    f = (m - 1.0) / (m + 1.0);
    s2 = f * f;
    term = f;
    sum = f;
    for (i = 3; i < 33; i += 2) {
        term *= s2;
        sum += term / i;
    }
    return 2.0 * sum + e * 0.69314718055994530942;
}

double log2(double x) {
    return log(x) * M_LOG2E;
}

double log10(double x) {
    return log(x) * M_LOG10E;
}

double pow(double x, double y) {
    double yi;
    int n, neg;
    double r, b;

    if (y == 0.0)
        return 1.0;
    if (x == 1.0)
        return 1.0;
    if (__mini_isnan(x) || __mini_isnan(y))
        return __mini_nan;
    yi = trunc(y);
    if (yi == y && fabs(y) < 2147483647.0) {     /* exponente entero: cuadrados sucesivos, exacto en lo posible */
        n = (int)y;
        neg = n < 0;
        if (neg)
            n = -n;
        r = 1.0;
        b = x;
        while (n) {
            if (n & 1)
                r *= b;
            b *= b;
            n >>= 1;
        }
        return neg ? 1.0 / r : r;
    }
    if (x < 0.0)
        return __mini_nan;
    if (x == 0.0)
        return y > 0.0 ? 0.0 : __mini_inf;
    return exp(y * log(x));
}

/* ---- trigonometria --------------------------------------------------------------------------------------- */

/* sin y cos de un r con |r| <= pi/4, por series de Taylor */
static double sin_poly(double r) {
    double r2 = r * r, term = r, sum = r;
    int i;

    for (i = 1; i < 9; i++) {
        term *= -r2 / ((2 * i) * (2 * i + 1));
        sum += term;
    }
    return sum;
}

static double cos_poly(double r) {
    double r2 = r * r, term = 1.0, sum = 1.0;
    int i;

    for (i = 1; i < 9; i++) {
        term *= -r2 / ((2 * i - 1) * (2 * i));
        sum += term;
    }
    return sum;
}

/* r = x - k*pi/2 con |r| <= pi/4; devuelve k mod 4 (la reduccion pierde cifras si |x| es enorme) */
static int reduce(double x, double *r) {
    double k = floor(x * M_2_PI + 0.5);
    /* pi/2 en dos trozos para no perder cifras en k * pi/2 */
    *r = (x - k * 1.5707963267341256) - k * 6.077100506506192e-11;
    return (int)(k - 4.0 * floor(k * 0.25));
}

double sin(double x) {
    double r;
    int q;

    if (__mini_isnan(x) || __mini_isinf(x))
        return __mini_nan;
    q = reduce(x, &r);
    switch (q) {
    case 0:  return sin_poly(r);
    case 1:  return cos_poly(r);
    case 2:  return -sin_poly(r);
    default: return -cos_poly(r);
    }
}

double cos(double x) {
    double r;
    int q;

    if (__mini_isnan(x) || __mini_isinf(x))
        return __mini_nan;
    q = reduce(x, &r);
    switch (q) {
    case 0:  return cos_poly(r);
    case 1:  return -sin_poly(r);
    case 2:  return -cos_poly(r);
    default: return sin_poly(r);
    }
}

double tan(double x) {
    return sin(x) / cos(x);
}

double atan(double x) {
    double r, r2, term, sum;
    int i, inv = 0, shift = 0;

    if (__mini_isnan(x))
        return x;
    if (x < 0.0)
        return -atan(-x);
    if (__mini_isinf(x))
        return M_PI_2;
    if (x > 1.0) {                               /* atan x = pi/2 - atan(1/x) */
        x = 1.0 / x;
        inv = 1;
    }
    if (x > 0.41421356237309504880) {            /* atan x = pi/4 + atan((x-1)/(x+1)) */
        x = (x - 1.0) / (x + 1.0);
        shift = 1;
    }
    r = x;
    r2 = r * r;
    term = r;
    sum = r;
    for (i = 1; i < 18; i++) {
        term *= -r2;
        sum += term / (2 * i + 1);
    }
    if (shift)
        sum += M_PI_4;
    if (inv)
        sum = M_PI_2 - sum;
    return sum;
}

double atan2(double y, double x) {
    if (__mini_isnan(x) || __mini_isnan(y))
        return __mini_nan;
    if (x > 0.0)
        return atan(y / x);
    if (x < 0.0)
        return y >= 0.0 ? atan(y / x) + M_PI : atan(y / x) - M_PI;
    if (y > 0.0)
        return M_PI_2;
    if (y < 0.0)
        return -M_PI_2;
    return 0.0;
}

/* ---- float: las de double, redondeadas ------------------------------------------------------------------- */

float fabsf(float x)               { return (float)fabs(x); }
float floorf(float x)              { return (float)floor(x); }
float ceilf(float x)               { return (float)ceil(x); }
float truncf(float x)              { return (float)trunc(x); }
float fmodf(float x, float y)      { return (float)fmod(x, y); }
float sqrtf(float x)               { return (float)sqrt(x); }
float hypotf(float x, float y)     { return (float)hypot(x, y); }
float powf(float x, float y)       { return (float)pow(x, y); }
float expf(float x)                { return (float)exp(x); }
float logf(float x)                { return (float)log(x); }
float sinf(float x)                { return (float)sin(x); }
float cosf(float x)                { return (float)cos(x); }
float tanf(float x)                { return (float)tan(x); }
float asinf(float x)               { return (float)asin(x); }
float acosf(float x)               { return (float)acos(x); }
float atanf(float x)               { return (float)atan(x); }
float atan2f(float y, float x)     { return (float)atan2(y, x); }

double asin(double x) {
    if (__mini_isnan(x) || x > 1.0 || x < -1.0)
        return __mini_nan;
    if (x == 1.0)
        return M_PI_2;
    if (x == -1.0)
        return -M_PI_2;
    return atan(x / sqrt(1.0 - x * x));
}

double acos(double x) {
    if (__mini_isnan(x) || x > 1.0 || x < -1.0)
        return __mini_nan;
    return M_PI_2 - asin(x);
}
