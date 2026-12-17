#ifndef MGR_STAGES_H
#define MGR_STAGES_H

/* Interfaces entre las etapas del renderer. Cada una es un fichero y solo ve lo
   que recibe; ninguna guarda listas completas de la anterior: un triángulo pasa
   por todas antes de leer el siguiente (draw.c).

     commands.c   decodifica y valida el buffer; llama a state, draw y raster2d
     state.c      estado de los comandos SET_* y su valor inicial
     draw.c       DRAW_INDEXED: por triángulo, fetch -> transform -> clip -> viewport -> raster3d
     transform.c  lee posiciones de la RAM y las pasa a coordenadas de recorte
     clipping.c   recorta contra el volumen de visión, en coordenadas homogéneas
     viewport.c   división de perspectiva y paso a píxeles (punto fijo)
     raster3d.c   cobertura con funciones de borde enteras; entrega spans
     fragment.c   profundidad y color de un span; también los CLEAR
     raster2d.c   comandos 2D (BATCH) con el raster de V0 (src/render/2d/raster.c)

   Las candidatas a hardware son transform, viewport, raster3d y fragment: cada
   una recibe un lote de trabajo pequeño y sin punteros a estado ajeno. */

#include "mgr.h"

/* MINI_COLD(): este camino se ejecuta poco. Para mini-opt (`promote`); no genera codigo. */
#ifdef __MINIGPU__
extern volatile int __cold_mark;
#define MINI_COLD() (__cold_mark = 0)
#else
#define MINI_COLD() ((void)0)
#endif

/* ---- state.c ------------------------------------------------------------ */
void mgr_state_reset(mgr_state_t *s);
int mgr_state_target(mgr_state_t *s, const mgl_memory_t *m, const unsigned char *cmd);
int mgr_state_viewport(mgr_state_t *s, const unsigned char *cmd);
int mgr_state_matrix(mgr_state_t *s, const unsigned char *cmd);
int mgr_state_flags(mgr_state_t *s, const unsigned char *cmd);
int mgr_state_color(mgr_state_t *s, const unsigned char *cmd);
/* Projection * View * Model, recalculada solo si cambió alguna. */
const mgl_mat4_t *mgr_state_mvp(mgr_state_t *s);

/* ---- draw.c ------------------------------------------------------------- */
int mgr_draw_indexed(mgr_state_t *s, mgr_stats_t *st, const mgl_memory_t *m, const unsigned char *cmd);
/* Rasteriza, de lejos a cerca, los triángulos que han guardado los dibujos con MGL_STATE_DEPTH_SORT. Va
   antes de lo que tiene que quedar encima o cambia el destino (commands.c): CLEAR, BATCH, SET_RENDER_TARGET,
   SET_VIEWPORT, END_FRAME, un dibujo sin DEPTH_SORT y el final del buffer. */
void mgr_sort_flush(mgr_state_t *s, mgr_stats_t *st);
/* Olvida la lista sin pintarla: al empezar a ejecutar un buffer (uno anterior pudo acabar con un error). */
void mgr_sort_discard(void);

/* ---- transform.c -------------------------------------------------------- */
/* Un flujo de vértices ya validado: posiciones F32 XYZ little-endian. */
typedef struct {
    const unsigned char *base;
    mgl_u32 stride, count;
} mgr_vertices_t;

/* Lee el vértice index (< count, lo comprueba quien llama) y lo transforma:
   clip = mvp * (x, y, z, 1). */
void mgr_transform_vertex(const mgr_vertices_t *v, mgl_u32 index, const mgl_mat4_t *mvp,
    mgl_vec4_t *clip);
/* Lo mismo con el vértice ya localizado (p = base + index * stride): draw.c lo calcula una vez y lee de
   ahí también el color. */
void mgr_transform_at(const unsigned char *p, const mgl_mat4_t *mvp, mgl_vec4_t *clip);

/* ---- clipping.c --------------------------------------------------------- */
/* Un triángulo recortado por los seis planos es un polígono convexo de hasta
   3 + 6 vértices. */
#define MGR_CLIP_MAX 9

/* Bits de los planos que deja fuera (0: dentro de todos). */
unsigned int mgr_outcode(const mgl_vec4_t *v);

/* Recorta el triángulo in contra -w <= x, y, z <= w (Sutherland-Hodgman, plano
   a plano) y deja el polígono en out. Devuelve el número de vértices: 0 o de 3
   a MGR_CLIP_MAX. Los puntos de corte de una arista se calculan siempre desde
   su vértice interior, así que dos triángulos que la comparten obtienen el
   mismo punto (sin grietas). all es el OR de los outcodes de los tres
   vértices: quien llama ya los tiene. */
int mgr_clip_triangle(const mgl_vec4_t in[3], unsigned int all, mgl_vec4_t out[MGR_CLIP_MAX]);

/* ---- viewport.c --------------------------------------------------------- */
#define MGR_SUBPIXEL_BITS 4
#define MGR_SUBPIXEL (1 << MGR_SUBPIXEL_BITS)

/* Un vértice en el destino: x, y en 1/16 de píxel (el centro del píxel (i, j)
   está en (16 i + 8, 16 j + 8)), y hacia abajo; z de 0 (cerca) a 1 (lejos). */
typedef struct {
    mgl_s32 x, y;
    mgl_real_t z;
    mgl_s32 zq; /* z en Q16.16 (0..65536), solo con MGR_FIXED_DEPTH */
} mgr_window_vertex_t;

/* Profundidad del triángulo en enteros (fixed.c) en vez de float por triángulo (raster3d.c). Necesita
   MGR_INCREMENTAL_DEPTH=1. Experimental: los redondeos difieren de float. */
#ifndef MGR_FIXED_DEPTH
#define MGR_FIXED_DEPTH 0
#endif

/* mgl_round para las llamadas calientes del renderer: v tiene que ser finito y caber en un int (sin las
   comprobaciones de NaN ni la saturación). Solo se acorta con FP32; con float por software no ahorra nada.
   Definido en viewport.c y expandido en cada llamada. */
#if defined(__MINIGPU__) && defined(MGL_FP32)
mgl_s32 mgr_round(mgl_real_t v);
#else
#define mgr_round(v) mgl_round(v)
#endif

/* División de perspectiva y viewport. v debe estar dentro del volumen (w > 0). */
void mgr_viewport_map(const mgr_state_t *s, const mgl_vec4_t *v, mgr_window_vertex_t *out);

/* ---- fixed.c ------------------------------------------------------------ */
/* Geometría en Q16.16 en vez de float: transformar, outcode, recorte y viewport. Experimental: no da los mismos
   bits que float. */
#ifndef MGR_FIXED_GEOMETRY
#define MGR_FIXED_GEOMETRY 0
#endif

#if MGR_FIXED_GEOMETRY
typedef struct {
    mgl_s32 x, y, z, w;
} mgr_vec4q_t;

/* mgr_state_mvp en Q16.16. */
const mgr_mat4q_t *mgr_state_mvp_q(mgr_state_t *s);
void mgr_transform_vertex_q(const mgr_vertices_t *v, mgl_u32 index, const mgr_mat4q_t *mvp,
    mgr_vec4q_t *clip);
void mgr_transform_at_q(const unsigned char *p, const mgr_mat4q_t *mvp, mgr_vec4q_t *clip);
unsigned int mgr_outcode_q(const mgr_vec4q_t *v);
void mgr_viewport_map_q(const mgr_state_t *s, const mgr_vec4q_t *v, mgr_window_vertex_t *out);
/* Como mgr_clip_triangle, en Q16.16. */
int mgr_clip_triangle_q(const mgr_vec4q_t in[3], unsigned int all, mgr_vec4q_t out[MGR_CLIP_MAX]);
#endif

#if MGR_FIXED_DEPTH
/* El plano de profundidad de un triángulo, en las unidades de raster3d.c: row es la profundidad (Q12 sobre
   MGR_DEPTH_FRAC) en el píxel (px, py), dx y dy lo que cambia por píxel y por fila, y dzi lo que cambia por píxel
   dentro de un span (acotado). incremental: dx * w + dy * h y row caben en 32 bits; si no, solo vale origin. */
typedef struct {
    mgl_s32 dzi, row, dx, dy;
    int incremental;
    long long origin, dx64, dy64;
} mgr_depth_plane_t;

/* area > 0 (de raster3d.c), (px, py) en 1/16 de píxel y w, h el tamaño en píxeles de la caja del triángulo. */
void mgr_depth_plane(const mgr_window_vertex_t *a, const mgr_window_vertex_t *b, const mgr_window_vertex_t *c,
    mgl_s32 area, mgl_s32 px, mgl_s32 py, int w, int h, mgr_depth_plane_t *out);
#endif

/* ---- fragment.c --------------------------------------------------------- */
/* Lo que necesita la etapa de fragmentos para un dibujo: destino, estado y color. */
typedef struct {
    mgl_color_t *color;
    mgl_u16 *depth; /* 0: sin profundidad */
    int color_stride, depth_stride;
    mgl_u32 flags;
    mgl_color_t fill;
} mgr_fragment_t;

/* La profundidad interpolada: unidades del buffer (0..65535) con 8 bits de fracción. */
#define MGR_DEPTH_FRAC 8
#define MGR_DEPTH_MAX ((mgl_s32)65535 << MGR_DEPTH_FRAC)

/* Plano incremental por defecto. Definir a 0 al compilar recupera el inicio
   float por fila anterior para diagnósticos de precisión y rendimiento. */
#ifndef MGR_INCREMENTAL_DEPTH
#define MGR_INCREMENTAL_DEPTH 1
#endif

/* Los píxeles de x0 a x1 - 1 de la fila y (ya dentro del destino). z es la
   profundidad en x0 y dz lo que cambia por píxel. */
void mgr_fragment_span(const mgr_fragment_t *f, int y, int x0, int x1, mgl_s32 z, mgl_s32 dz);
/* Backend ROP opcional (ROP=1, solo en MiniGPU): Z16/C16 en los cuatro modos de test y escritura. Con el,
   el rasterizador configura el ROP una vez por triangulo y le manda todos los tramos; sin el, usa
   mgr_fragment_span. finish espera a lo pendiente antes de que la CPU toque los buffers. */
#if defined(MGR_USE_ROP) && defined(__MINIGPU__)
#define MGR_ROP 1
void mgr_fragment_rop_begin(const mgr_fragment_t *f, mgl_s32 dz);
#else
#define MGR_ROP 0
#endif
void mgr_fragment_rop_finish(void);

void mgr_clear_color(const mgr_state_t *s, mgl_color_t c);
void mgr_clear_depth(const mgr_state_t *s, mgl_u16 d);

/* ---- raster3d.c --------------------------------------------------------- */
/* Rectángulo de píxeles donde se puede escribir: [x0, x1) x [y0, y1). */
typedef struct {
    int x0, y0, x1, y1;
} mgr_rect_t;

/* Rasteriza un triángulo: aplica culling (flags de f), cubre los píxeles cuyo
   centro está dentro (regla top-left en las aristas) y entrega cada fila a
   mgr_fragment_span. Devuelve el número de píxeles cubiertos, o -1 si se
   descartó por cara o área nula. */
mgl_s32 mgr_raster_triangle(const mgr_window_vertex_t *a, const mgr_window_vertex_t *b,
    const mgr_window_vertex_t *c, const mgr_rect_t *clip, const mgr_fragment_t *f);
/* Lo mismo con el área ya calculada y el triángulo ya aceptado (área no nula y cara no descartada): lo
   que usa draw.c, que hace esas comprobaciones antes de llamarla. Devuelve los píxeles cubiertos (0 sin
   MGL_FRAGMENT_STATS). */
mgl_s32 mgr_raster_triangle_area(const mgr_window_vertex_t *a, const mgr_window_vertex_t *b,
    const mgr_window_vertex_t *c, const mgr_rect_t *clip, const mgr_fragment_t *f, mgl_s32 area);

/* ---- raster2d.c --------------------------------------------------------- */
/* Comandos 2D en el destino actual (sin profundidad, como V0). */
void mgr_raster2d_target(const mgr_state_t *s);
int mgr_raster2d_batch(const mgr_state_t *s, const unsigned char *cmd);

#endif
