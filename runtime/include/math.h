/* math.h - biblioteca matematica de C sobre double (implementada en runtime/src/math.c).
 *
 * double y float salen de coma flotante en software (o de FADD..FDIV con --fp32); estas funciones son codigo C
 * corriente y no pretenden el redondeo exacto de una libm de verdad: el error es de unos pocos ulp.
 * Para usarlas hay que pasar `runtime/src/math.c` a mini-cc.
 *
 * `fabs` sigue siendo una macro: el core de Doom la usa sin enlazar math.c, y asi su unica operacion en coma
 * flotante no arrastra la libm. La macro evalua dos veces el argumento; `math.c` tambien define la funcion
 * (por si hace falta su direccion, `(fabs)(x)`).
 */
#ifndef MINI_MATH_H
#define MINI_MATH_H

#define fabs(value) ((value) < 0 ? -(value) : (value))

extern const double __mini_inf;     /* +infinito */
extern const double __mini_nan;     /* un NaN silencioso */

#define HUGE_VAL   (__mini_inf)
#define HUGE_VALF  ((float)__mini_inf)
#define INFINITY   ((float)__mini_inf)
#define NAN        ((float)__mini_nan)

#define M_E        2.7182818284590452354
#define M_LOG2E    1.4426950408889634074
#define M_LOG10E   0.43429448190325182765
#define M_LN2      0.69314718055994530942
#define M_LN10     2.30258509299404568402
#define M_PI       3.14159265358979323846
#define M_PI_2     1.57079632679489661923
#define M_PI_4     0.78539816339744830962
#define M_1_PI     0.31830988618379067154
#define M_2_PI     0.63661977236758134308
#define M_SQRT2    1.41421356237309504880
#define M_SQRT1_2  0.70710678118654752440

double floor(double x);
double ceil(double x);
double trunc(double x);
double round(double x);
double fmod(double x, double y);
double frexp(double x, int *exp);
double ldexp(double x, int exp);
double modf(double x, double *ip);

double sqrt(double x);
double hypot(double x, double y);
double pow(double x, double y);
double exp(double x);
double log(double x);
double log2(double x);
double log10(double x);

double sin(double x);
double cos(double x);
double tan(double x);
double asin(double x);
double acos(double x);
double atan(double x);
double atan2(double y, double x);

int __mini_isnan(double x);
int __mini_isinf(double x);

#define isnan(x)     __mini_isnan(x)
#define isinf(x)     __mini_isinf(x)
#define isfinite(x)  (!__mini_isnan(x) && !__mini_isinf(x))

/* float: las mismas funciones, computadas en double y redondeadas a float */
float fabsf(float x);
float floorf(float x);
float ceilf(float x);
float truncf(float x);
float fmodf(float x, float y);
float sqrtf(float x);
float hypotf(float x, float y);
float powf(float x, float y);
float expf(float x);
float logf(float x);
float sinf(float x);
float cosf(float x);
float tanf(float x);
float asinf(float x);
float acosf(float x);
float atanf(float x);
float atan2f(float y, float x);

#endif
