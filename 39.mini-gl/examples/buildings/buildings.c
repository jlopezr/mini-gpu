/* Ciudad de 3x3 manzanas con un coche dando vueltas. Arrastrando con el ratón
   se gira. Adaptación a MiniProcessing de buildings.pde (Processing Java):
   - 320x240 en vez de 900x650, con la escala ajustada.
   - Las luces se calculan aquí: un color plano por cara (orientar()).
   - Las cajas son boxColor(), con la luz ya puesta en el color, y
     las marcas viales, planas y algo más anchas (a esta escala las originales
     no llegan a un píxel).
   - El coche avanza por frames, no con millis().
   Uso: buildings [-f frames] [-e K] [-o salida.ppm]   (plataforma 3D) */
#include "processing3d.h"

#define ESCALA 0.18f
#define PASO_COCHE (110.0f / 30.0f) /* unidades por frame: la velocidad original a 30 fps */

/* Las caras que puede ver la cámara: todas las BOX_* menos la de abajo. */
#define CARAS 5

static float inclinacion = -PI / 3.0f;
static float giro = -PI / 5.0f;
static float luz[CARAS][3]; /* factor r, g, b de cada cara con la orientación actual */

/* La luz de Processing: ambiente 125 y una direccional (190, 180, 165) hacia
   (-0.5, 1, -0.6), fija respecto a la cámara. guinada es el giro en y del
   objeto, sumado al de la ciudad. */
static void orientar(float guinada) {
    static const float normales[CARAS][3] = {
        {0.0f, 0.0f, 1.0f}, {0.0f, 0.0f, -1.0f}, {1.0f, 0.0f, 0.0f}, {-1.0f, 0.0f, 0.0f}, {0.0f, -1.0f, 0.0f},
    };
    float cy = cos(guinada), sy = sin(guinada);
    float cx = cos(inclinacion), sx = sin(inclinacion);
    int i;
    for (i = 0; i < CARAS; i++) {
        float x = normales[i][0] * cy + normales[i][2] * sy;
        float y = normales[i][1];
        float z = normales[i][2] * cy - normales[i][0] * sy;
        float yv = y * cx - z * sx;
        float zv = y * sx + z * cx;
        float d = 0.394f * x - 0.788f * yv + 0.473f * zv; /* hacia la luz */
        if (d < 0.0f) d = 0.0f;
        luz[i][0] = (125.0f + 190.0f * d) / 255.0f;
        luz[i][1] = (125.0f + 180.0f * d) / 255.0f;
        luz[i][2] = (125.0f + 165.0f * d) / 255.0f;
    }
}

static int canal(float v) {
    return v > 255.0f ? 255 : (int)v;
}

static void color_cara(int cara, Color c) {
    fill(canal(c.r * luz[cara][0]), canal(c.g * luz[cara][1]), canal(c.b * luz[cara][2]));
}

/* Caja centrada en (x, y, z), con cada cara sombreada según orientar(). */
static void caja(float x, float y, float z, float ancho, float alto, float fondo, Color c) {
    Color caras[6];
    int i;

    for (i = 0; i < CARAS; i++) {
        caras[i].r = (unsigned char)canal(c.r * luz[i][0]);
        caras[i].g = (unsigned char)canal(c.g * luz[i][1]);
        caras[i].b = (unsigned char)canal(c.b * luz[i][2]);
    }
    caras[BOX_BOTTOM] = c; /* nunca se ve */

    pushMatrix();
    translate(x, y, z);
    boxColor(ancho, alto, fondo, caras);
    popMatrix();
}

/* Pintura en el asfalto (y = 8), dentro de un beginShape(QUADS). */
static void marca(float x, float z, float ancho, float fondo) {
    float x0 = x - ancho * 0.5f, x1 = x + ancho * 0.5f;
    float z0 = z - fondo * 0.5f, z1 = z + fondo * 0.5f;
    vertex(x0, 8.0f, z0), vertex(x1, 8.0f, z0), vertex(x1, 8.0f, z1), vertex(x0, 8.0f, z1);
}

static void marcasViales(void) {
    static const Color pintura = {245, 239, 216};
    int lado, tramo, raya, cruce, franja;

    /* Los cruces están en x = ±200 y z = ±160. Una figura por lado: caben 256 vértices. */
    for (lado = -1; lado <= 1; lado += 2) {
        float xCalle = lado * 200.0f;
        float zCalle = lado * 160.0f;

        beginShape(QUADS);
        color_cara(BOX_TOP, pintura);

        /* Tres rayas por tramo. Dejamos libres los cruces. */
        for (tramo = -1; tramo <= 1; tramo++) {
            for (raya = -1; raya <= 1; raya++) {
                marca(xCalle, tramo * 320.0f + raya * 60.0f, 6.0f, 28.0f);
                marca(tramo * 400.0f + raya * 80.0f, zCalle, 28.0f, 6.0f);
            }
        }

        /* Cuatro pasos de peatones alrededor de cada cruce. */
        for (cruce = -1; cruce <= 1; cruce += 2) {
            float zCruce = cruce * 160.0f;

            for (franja = -1; franja <= 1; franja++) {
                marca(xCalle + franja * 12.0f, zCruce - 32.0f, 6.0f, 14.0f);
                marca(xCalle + franja * 12.0f, zCruce + 32.0f, 6.0f, 14.0f);
                marca(xCalle - 32.0f, zCruce + franja * 12.0f, 14.0f, 6.0f);
                marca(xCalle + 32.0f, zCruce + franja * 12.0f, 14.0f, 6.0f);
            }
        }
        endShape();
    }
}

static void manzana(int columna, int fila) {
    /* En el original, noise() y lerpColor(): aquí, un valor fijo por manzana. */
    static const float variacion[9] = {0.31f, 0.62f, 0.44f, 0.73f, 0.52f, 0.27f, 0.39f, 0.68f, 0.57f};
    static const Color cesped = {143, 166, 133};
    static const Color teja = {224, 137, 104};
    static const Color azul = {116, 161, 176};
    float v = variacion[(fila + 1) * 3 + columna + 1];
    /* Centro: 0 pasos. Laterales: 1 paso. Esquinas: 2 pasos. */
    int distancia = (columna < 0 ? -columna : columna) + (fila < 0 ? -fila : fila);
    float factorAltura = 1.5f - distancia * 0.45f;
    float ajuste = v * 24.0f - 12.0f;
    float alto1 = 95.0f * factorAltura + ajuste;
    float alto2 = 150.0f * factorAltura - ajuste;
    float alto3 = 65.0f * factorAltura + ajuste;
    Color central;
    central.r = (unsigned char)(247.0f - 45.0f * v);
    central.g = (unsigned char)(197.0f - 66.0f * v);
    central.b = (unsigned char)(119.0f + 38.0f * v);

    caja(0.0f, 5.0f, 0.0f, 360.0f, 10.0f, 280.0f, cesped);
    caja(-105.0f, -alto1 * 0.5f, 35.0f, 65.0f, alto1, 65.0f, teja);
    caja(0.0f, -alto2 * 0.5f, -45.0f, 75.0f, alto2, 70.0f, central);
    caja(100.0f, -alto3 * 0.5f, 35.0f, 70.0f, alto3, 80.0f, azul);
}

static void dibujarCoche(float x, float z, float rumbo) {
    static const Color carroceria = {207, 64, 68};
    static const Color cristal = {54, 76, 94};
    static const Color faro = {255, 236, 170};
    int lado;

    pushMatrix();
    translate(x, 8.0f, z); /* La superficie del asfalto está en y = 8. */
    rotateY(rumbo);
    orientar(giro + rumbo);

    caja(0.0f, -4.0f, 0.0f, 12.0f, 8.0f, 24.0f, carroceria);
    caja(0.0f, -10.0f, -2.0f, 10.0f, 4.0f, 12.0f, cristal);
    for (lado = -1; lado <= 1; lado += 2) caja(lado * 4.0f, -4.0f, 12.0f, 3.0f, 2.0f, 1.0f, faro);

    popMatrix();
}

static void curvaCoche(float centroX, float centroZ, float radio, float angulo, int lado) {
    float x = centroX + cos(angulo) * radio;
    float z = centroZ + sin(angulo) * radio;

    /* El coche apunta en la dirección en la que avanza por la curva:
       atan2(-sin(angulo) * lado, cos(angulo) * lado). */
    float rumbo = (lado > 0 ? 0.0f : PI) - angulo;
    dibujarCoche(x * lado, z * lado, rumbo);
}

static void coche(void) {
    float radio = 14.0f;
    float horizontal = 386.0f - 2.0f * radio;
    float vertical = 306.0f - 2.0f * radio;
    float arco = HALF_PI * radio;
    float mediaVuelta = horizontal + vertical + 2.0f * arco;
    float d = frameCount * PASO_COCHE;
    int lado = 1;

    d -= (int)(d / (2.0f * mediaVuelta)) * (2.0f * mediaVuelta);

    /* La segunda mitad repite el recorrido girado 180 grados. */
    if (d >= mediaVuelta) {
        d -= mediaVuelta;
        lado = -1;
    }

    if (d < horizontal) {
        dibujarCoche(lado * (-193.0f + radio + d), lado * -153.0f, lado * HALF_PI);
        return;
    }
    d -= horizontal;

    if (d < arco) {
        curvaCoche(193.0f - radio, -153.0f + radio, radio, -HALF_PI + d / radio, lado);
        return;
    }
    d -= arco;

    if (d < vertical) {
        dibujarCoche(lado * 193.0f, lado * (-153.0f + radio + d), lado == 1 ? 0.0f : PI);
        return;
    }
    d -= vertical;

    curvaCoche(193.0f - radio, 153.0f - radio, radio, d / radio, lado);
}

static void mouseDragged(void) {
    giro += (mouseX - pmouseX) * 0.01f;
    inclinacion += (mouseY - pmouseY) * 0.01f;
    if (inclinacion < -HALF_PI) inclinacion = -HALF_PI;
    if (inclinacion > -PI / 12.0f) inclinacion = -PI / 12.0f;
}

void setup(void) {
    size(320, 240, P3D);
    mouseDraggedFunc(mouseDragged);
}

void draw(void) {
    static const Color asfalto = {77, 83, 91};
    int fila, columna;

    background(198, 220, 232);
    noStroke();

    translate(width * 0.5f, height * 0.55f, 0.0f);
    rotateX(inclinacion);
    rotateY(giro);
    scale(ESCALA);
    orientar(giro);

    /* Suelo y pintura, de atrás adelante y sin Z-buffer: la cámara siempre mira
       desde arriba, y así la pintura no parpadea contra el asfalto. */
    hint(DISABLE_DEPTH_TEST);
    caja(0.0f, 12.0f, 0.0f, 1220.0f, 8.0f, 980.0f, asfalto);
    marcasViales();
    hint(ENABLE_DEPTH_TEST);

    for (fila = -1; fila <= 1; fila++) {
        for (columna = -1; columna <= 1; columna++) {
            pushMatrix();
            translate(columna * 400.0f, 0.0f, fila * 320.0f);
            manzana(columna, fila);
            popMatrix();
        }
    }

    coche();
}
