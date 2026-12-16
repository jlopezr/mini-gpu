/* Cubo giratorio con una cara de cada color, con boxColor().
   Uso: colored_cube [-f frames] [-e K] [-o salida.ppm]   (plataforma 3D) */
#include "processing3d.h"

static float angle = 0.0f;

void setup(void) {
    size(320, 240, P3D);
}

void draw(void) {
    static const Color caras[6] = {
        {230, 40, 40},  /* BOX_FRONT */
        {40, 200, 60},  /* BOX_BACK */
        {40, 90, 230},  /* BOX_RIGHT */
        {240, 220, 40}, /* BOX_LEFT */
        {220, 60, 220}, /* BOX_TOP */
        {40, 220, 220}, /* BOX_BOTTOM */
    };

    background(20, 20, 20);

    translate(160, 120, 0);
    rotateX(angle * 0.6f);
    rotateY(angle);

    noStroke();
    boxColor(100, 100, 100, caras);

    angle += 0.02f;
}
