#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>

static int digit_value(int c) {
    if (c >= '0' && c <= '9') return c - '0';
    c |= 32;
    if (c >= 'a' && c <= 'z') return c - 'a' + 10;
    return -1;
}

static const char *skip_space(const char *s) {
    while (*s == ' ' || (*s >= '\t' && *s <= '\r')) ++s;
    return s;
}

static uint64_t parse_integer(const char *s, char **end, int base, uint64_t limit,
                              int signed_result) {
    const char *p = skip_space(s);
    uint64_t value = 0, cutoff;
    unsigned last;
    int negative = *p == '-';
    int overflow = 0, digit;
    const char *first;

    if (end) *end = (char *)s;
    if (base != 0 && (base < 2 || base > 36)) {
        errno = EINVAL;
        return 0;
    }
    if (*p == '+' || *p == '-') ++p;
    if (signed_result && negative) ++limit;
    if ((base == 0 || base == 16) && p[0] == '0' && (p[1] | 32) == 'x' &&
        digit_value(p[2]) >= 0 && digit_value(p[2]) < 16) {
        p += 2;
        base = 16;
    }
    if (!base) base = *p == '0' ? 8 : 10;
    cutoff = limit / (unsigned)base;
    last = (unsigned)(limit % (unsigned)base);
    first = p;
    while ((digit = digit_value(*p)) >= 0 && digit < base) {
        if (value > cutoff || (value == cutoff && (unsigned)digit > last))
            overflow = 1;
        if (!overflow) value = value * (unsigned)base + (unsigned)digit;
        ++p;
    }
    if (p == first) return 0;
    if (end) *end = (char *)p;
    if (overflow) {
        errno = ERANGE;
        if (!signed_result) return limit;
        value = limit;
    }
    return negative ? (uint64_t)0 - value : value;
}

long strtol(const char *s, char **end, int base) {
    /* parse_integer keeps the magnitude unsigned, including for LONG_MIN. */
    return (long)parse_integer(s, end, base, LONG_MAX, 1);
}

unsigned long strtoul(const char *s, char **end, int base) {
    return (unsigned long)parse_integer(s, end, base, ULONG_MAX, 0);
}

unsigned long long strtoull(const char *s, char **end, int base) {
    return parse_integer(s, end, base, (uint64_t)-1, 0);
}

/* Every binary64 rounding midpoint terminates within 900 significant decimal
   digits. Keep that prefix and whether the discarded suffix was nonzero. */
#define SIGNIFICANT_DIGITS 900
/* A hexadecimal prefix needs at most 3600 bits plus a carry during rounding.
   The decimal numerator and power-of-five denominator are smaller. */
#define BIG_WORDS 116

struct Big {
    uint32_t word[BIG_WORDS];
    int used;
};

static void big_mul_add(struct Big *x, unsigned factor, unsigned add) {
    uint64_t carry = add;
    int i;

    for (i = 0; i < x->used; ++i) {
        carry += (uint64_t)x->word[i] * factor;
        x->word[i] = (uint32_t)carry;
        carry >>= 32;
    }
    if (carry) x->word[x->used++] = (uint32_t)carry;
}

static int big_compare(const struct Big *a, const struct Big *b) {
    int i;

    if (a->used != b->used) return a->used < b->used ? -1 : 1;
    for (i = a->used; i-- > 0;)
        if (a->word[i] != b->word[i]) return a->word[i] < b->word[i] ? -1 : 1;
    return 0;
}

static void big_half(struct Big *a) {
    uint32_t carry = 0;
    int i;

    for (i = a->used; i-- > 0;) {
        uint32_t word = a->word[i];
        a->word[i] = (word >> 1) | carry;
        carry = word << 31;
    }
    if (!a->word[a->used - 1]) --a->used;
}

static void big_subtract(struct Big *a, const struct Big *b) {
    unsigned borrow = 0;
    int i;

    for (i = 0; i < a->used; ++i) {
        uint32_t word = a->word[i];
        uint32_t other = i < b->used ? b->word[i] : 0;
        a->word[i] = word - other - borrow;
        borrow = word < other || (borrow && word == other);
    }
    while (a->used && !a->word[a->used - 1]) --a->used;
}

static const char *match_word(const char *p, const char *word) {
    while (*word && (*p | 32) == *word) {
        ++p;
        ++word;
    }
    return *word ? 0 : p;
}

/* Convert numerator/denominator * 2^exp to IEEE round-to-nearest-even bits.
   The extra bit and remainder distinguish an exact tie from either side. */
static uint64_t round_ratio(struct Big *num, struct Big *den, int exp,
                            int fraction_bits, int min_exp, uint64_t infinity,
                            int sticky) {
    uint64_t bits = 0, hidden = (uint64_t)1 << fraction_bits;
    int count, relation, inexact;

    if (big_compare(num, den) < 0) {
        do {
            big_mul_add(num, 2, 0);
            --exp;
        } while (big_compare(num, den) < 0);
    } else {
        do {
            big_mul_add(den, 2, 0);
            ++exp;
        } while (big_compare(num, den) >= 0);
        big_half(den);
        --exp;
    }
    if (exp > 1 - min_exp) {
        errno = ERANGE;
        return infinity;
    }
    count = fraction_bits + 1;
    if (exp < min_exp) count -= min_exp - exp;
    if (count < 0) {
        errno = ERANGE;
        return 0;
    }
    while (count-- > 0) {
        bits <<= 1;
        if (big_compare(num, den) >= 0) {
            bits |= 1;
            big_subtract(num, den);
        }
        big_mul_add(num, 2, 0);
    }
    relation = big_compare(num, den);
    inexact = num->used || sticky;
    if (relation > 0 || (relation == 0 && (sticky || (bits & 1)))) ++bits;
    if (exp < min_exp) {
        if (inexact && bits < hidden) errno = ERANGE;
        return bits;
    }
    bits += (uint64_t)(exp - min_exp) << fraction_bits;
    if (bits == infinity) errno = ERANGE;
    return bits;
}

static uint64_t parse_float(const char *s, char **end, int fraction_bits, int min_exp) {
    const char *p = skip_space(s), *q;
    struct Big num, den;
    int radix = 10, digit, point = 0, any = 0, kept = 0, sticky = 0;
    int64_t exponent = 0, places = 0, order;
    uint64_t infinity = (uint64_t)(3 - 2 * min_exp) << fraction_bits;
    uint64_t sign = *p == '-' ? (uint64_t)1 << (fraction_bits == 52 ? 63 : 31) : 0;

    if (end) *end = (char *)s;
    if (*p == '+' || *p == '-') ++p;
    q = match_word(p, "inf");
    if (q) {
        const char *full = match_word(q, "inity");
        if (end) *end = (char *)(full ? full : q);
        return sign | infinity;
    }
    q = match_word(p, "nan");
    if (q) {
        if (*q == '(') {
            const char *tail = q + 1;
            while (digit_value(*tail) >= 0 || *tail == '_') ++tail;
            if (*tail == ')') q = tail + 1;
        }
        if (end) *end = (char *)q;
        return sign | infinity | ((uint64_t)1 << (fraction_bits - 1));
    }
    if (*p == '0' && (p[1] | 32) == 'x') {
        q = p + 2;
        if (*q == '.') ++q;
        digit = digit_value(*q);
        if (digit >= 0 && digit < 16) {
            radix = 16;
            p += 2;
        }
    }
    num.used = 0;
    for (;;) {
        if (*p == '.' && !point) {
            point = 1;
            ++p;
            continue;
        }
        digit = digit_value(*p);
        if (digit < 0 || digit >= radix) break;
        any = 1;
        ++p;
        if (point) --places;
        if (!kept && !digit) continue;
        if (kept == SIGNIFICANT_DIGITS) {
            ++places;
            sticky |= digit != 0;
        } else {
            ++kept;
            big_mul_add(&num, radix, digit);
        }
    }
    if (!any) return 0;
    if ((*p | 32) == (radix == 16 ? 'p' : 'e')) {
        int negative;
        q = p + 1;
        negative = *q == '-';
        if (*q == '+' || *q == '-') ++q;
        if (*q >= '0' && *q <= '9') {
            do {
                if (exponent < ((int64_t)1 << 40))
                    exponent = exponent * 10 + (*q - '0');
                ++q;
            } while (*q >= '0' && *q <= '9');
            if (negative) exponent = -exponent;
            p = q;
        }
    }
    if (end) *end = (char *)p;
    if (!kept) return sign;
    if (radix == 16) {
        exponent += 4 * places;
        order = exponent + 4 * (kept - 1);
    } else {
        exponent += places;
        order = exponent + kept - 1;
    }
    /* Loose bounds for binary64, also enough for the binary32 path. */
    if (order > (radix == 16 ? 1023 : 308)) {
        errno = ERANGE;
        return sign | infinity;
    }
    if (order < (radix == 16 ? -1078 : -324)) {
        errno = ERANGE;
        return sign;
    }
    den.used = 1;
    den.word[0] = 1;
    if (radix == 10) {
        int power = (int)exponent;
        struct Big *scaled = power < 0 ? &den : &num;
        if (power < 0) power = -power;
        while (power-- > 0) big_mul_add(scaled, 5, 0);
    }
    return sign | round_ratio(&num, &den, (int)exponent, fraction_bits, min_exp, infinity, sticky);
}

float strtof(const char *s, char **end) {
    union { uint32_t bits; float value; } result;
    result.bits = (uint32_t)parse_float(s, end, 23, -126);
    return result.value;
}

double strtod(const char *s, char **end) {
    union { uint64_t bits; double value; } result;
    result.bits = parse_float(s, end, 52, -1022);
    return result.value;
}

long double strtold(const char *s, char **end) {
    return strtod(s, end);
}
