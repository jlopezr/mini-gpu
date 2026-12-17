#include "mgr_stages.h"

/* Los seis planos del volumen de visión en coordenadas de recorte: el punto v
   está dentro del plano k si dist(k, v) >= 0. El cercano (z >= -w) es el que
   importa en perspectiva: detrás de él w se acerca a 0 o cambia de signo y la
   división de perspectiva no tiene sentido. Los demás dejan los vértices dentro
   del viewport, y así los enteros de raster3d.c no desbordan. */
#define PLANES 6

/* dist(k, v) = w + c o w - c, con c = z, x o y segun k >> 1 y el signo segun k & 1. La coordenada y el signo se
   sacan una vez por plano (PLANE_AXIS, k & 1): la distancia se queda en una suma o una resta, sin switch ni llamada.
   c es el indice en el vec4 (x, y, z, w). */
#define PLANE_AXIS(k) ((k) < 2 ? 2 : ((k) >> 1) - 1)
#define DIST(v) (minus ? (v)->w - ((const mgl_real_t *)(v))[axis] : (v)->w + ((const mgl_real_t *)(v))[axis])
/* dist(k, v) < 0 sin calcular dist: w + c < 0 es c < -w, y w - c < 0 es w < c. Dan lo mismo porque una suma
   redondeada tiene el signo de la exacta (una suma de floats distinta de cero es múltiplo de 2^-149 y no se
   redondea a 0; x + -x da +0; el desbordamiento conserva el signo), y con un NaN las dos son falsas. Una
   comparación en vez de una suma y una comparación: con float por software es lo más caro del vértice. */
#ifdef __MINIGPU__
#pragma miniopt inline mgr_outcode
#endif
unsigned int mgr_outcode(const mgl_vec4_t *v) {
    mgl_real_t w = v->w, nw = -v->w;
    unsigned int code = 0;
    if (v->z < nw) code |= 1U;  /* cercano */
    if (w < v->z) code |= 2U;   /* lejano */
    if (v->x < nw) code |= 4U;  /* izquierdo */
    if (w < v->x) code |= 8U;   /* derecho */
    if (v->y < nw) code |= 16U; /* inferior */
    if (w < v->y) code |= 32U;  /* superior */
    return code;
}

/* El punto de la arista de inside (dentro) a outside (fuera) que está en el
   plano, a la fracción t = di / (di - d_o) desde inside. Siempre desde el
   vértice de dentro: el resultado no depende del sentido en que la recorra el
   triángulo. */
static void intersect(const mgl_vec4_t *inside, const mgl_vec4_t *outside, mgl_real_t t, mgl_vec4_t *out) {
    out->x = inside->x + (outside->x - inside->x) * t;
    out->y = inside->y + (outside->y - inside->y) * t;
    out->z = inside->z + (outside->z - inside->z) * t;
    out->w = inside->w + (outside->w - inside->w) * t;
}

int mgr_clip_triangle(const mgl_vec4_t in[3], unsigned int all, mgl_vec4_t out[MGR_CLIP_MAX]) {
    mgl_vec4_t buffer[2][MGR_CLIP_MAX];
    const mgl_vec4_t *src, *a, *b;
    mgl_vec4_t *dst;
    mgl_real_t first, da, db;
    int n = 3, k, i, j, m, which = 0, axis, minus, a_in, b_in;
    for (i = 0; i < 3; i++) buffer[0][i] = in[i];
    /* El polígono no sale de la envolvente convexa del triángulo: si ningún
       vértice original está fuera de un plano, los cortes tampoco. */
    for (k = 0; k < PLANES; k++) {
        if (!(all & (1U << k))) continue;
        axis = PLANE_AXIS(k);
        minus = k & 1;
        src = buffer[which];
        dst = buffer[which ^ 1];
        m = 0;
        /* La distancia del final de una arista es la del principio de la siguiente: una por vértice. */
        first = da = DIST(&src[0]);
        a_in = da >= 0.0f;
        for (i = 0; i < n; i++, da = db, a_in = b_in) {
            j = i + 1;
            if (j == n) j = 0;
            a = &src[i];
            b = &src[j];
            db = j ? DIST(b) : first;
            b_in = db >= 0.0f;
            if (a_in) dst[m++] = *a;
            if (a_in != b_in) {
                if (a_in) intersect(a, b, da / (da - db), &dst[m++]);
                else intersect(b, a, db / (db - da), &dst[m++]);
            }
        }
        which ^= 1;
        n = m;
        if (n < 3) return 0;
    }
    for (i = 0; i < n; i++) out[i] = buffer[which][i];
    return n;
}