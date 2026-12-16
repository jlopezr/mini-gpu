float inclinacion = -PI / 3;
float giro = -PI / 5;

void setup() {
    size(900, 650, P3D);
}

void draw() {

    background(198, 220, 232);
    noStroke();

    ambientLight(125, 125, 125);
    directionalLight(190, 180, 165, -0.5, 1, -0.6);

    translate(width / 2.0, height * 0.55, 0);
    rotateX(inclinacion);
    rotateY(giro);
    scale(0.50);

    // El suelo gris queda visible entre las manzanas.

    pushMatrix();
    translate(0, 12, 0);
    fill(77, 83, 91);
    box(1220, 8, 980);
    popMatrix();

    marcasViales();
    coche();

    for (int fila = -1; fila <= 1; fila++) {
        for (int columna = -1; columna <= 1; columna++) {
            pushMatrix();
            translate(columna * 400, 0, fila * 320);
            manzana(columna, fila);
            popMatrix();
        }
    }
}

void manzana(int columna, int fila) {
    pushMatrix();
    translate(0, 5, 0);
    fill(143, 166, 133);
    box(360, 10, 280);
    popMatrix();

    // Centro: 0 pasos. Laterales: 1 paso. Esquinas: 2 pasos.
    int distancia = abs(columna) + abs(fila);
    float factorAltura = 1.5 - distancia * 0.45;

    // Un pequeño cambio de altura y color según la posición.
    float variacion = noise((columna + 1) * 0.8, (fila + 1) * 0.8);
    float ajuste = map(variacion, 0, 1, -12, 12);
    int tonoCentral = lerpColor(color(247, 197, 119), color(202, 131, 157), variacion);

    edificio(-105, 35, 65, 95 * factorAltura + ajuste, 65, color(224, 137, 104));
    edificio(0, -45, 75, 150 * factorAltura - ajuste, 70, tonoCentral);
    edificio(100, 35, 70, 65 * factorAltura + ajuste, 80, color(116, 161, 176));
}

void edificio(float x, float z, float ancho, float alto, float fondo, int tono) {
    pushMatrix();
    translate(x, -alto / 2.0, z);
    fill(tono);
    box(ancho, alto, fondo);
    popMatrix();
}

void marcasViales() {
    fill(245, 239, 216);

    // Los cruces están en x = ±200 y z = ±160.
    for (int lado = -1; lado <= 1; lado += 2) {
        int xCalle = lado * 200;
        int zCalle = lado * 160;

        // Tres rayas por tramo. Dejamos libres los cruces.
        for (int tramo = -1; tramo <= 1; tramo++) {
            for (int raya = -1; raya <= 1; raya++) {
                marca(xCalle, tramo * 320 + raya * 60, 3, 28);
                marca(tramo * 400 + raya * 80, zCalle, 28, 3);
            }
        }

        // Cuatro pasos de peatones alrededor de cada cruce.
        for (int cruce = -1; cruce <= 1; cruce += 2) {
            int zCruce = cruce * 160;

            for (int franja = -2; franja <= 2; franja++) {
                marca(xCalle + franja * 6, zCruce - 32, 3, 14);
                marca(xCalle + franja * 6, zCruce + 32, 3, 14);
                marca(xCalle - 32, zCruce + franja * 6, 14, 3);
                marca(xCalle + 32, zCruce + franja * 6, 14, 3);
            }
        }
    }
}

void marca(float x, float z, float ancho, float fondo) {
    pushMatrix();
    // El asfalto empieza en y = 8. La pintura queda justo encima.
    translate(x, 7.8, z);
    box(ancho, 0.2, fondo);
    popMatrix();
}

void coche() {
    float radio = 14;
    float horizontal = 386 - 2 * radio;
    float vertical = 306 - 2 * radio;
    float arco = HALF_PI * radio;
    float mediaVuelta = horizontal + vertical + 2 * arco;

    float velocidad = 110;
    float d = (millis() * 0.001 * velocidad) % (2 * mediaVuelta);

    // La segunda mitad repite el recorrido girado 180 grados.
    int lado = 1;
    if (d >= mediaVuelta) {
        d -= mediaVuelta;
        lado = -1;
    }

    if (d < horizontal) {
        dibujarCoche(lado * (-193 + radio + d), lado * -153, lado * HALF_PI);
        return;
    }
    d -= horizontal;

    if (d < arco) {
        curvaCoche(193 - radio, -153 + radio, radio, -HALF_PI + d / radio, lado);
        return;
    }
    d -= arco;

    if (d < vertical) {
        dibujarCoche(lado * 193, lado * (-153 + radio + d), lado == 1 ? 0 : PI);
        return;
    }
    d -= vertical;

    curvaCoche(193 - radio, 153 - radio, radio, d / radio, lado);
}

void curvaCoche(float centroX, float centroZ, float radio, float angulo, int lado) {
    float x = centroX + cos(angulo) * radio;
    float z = centroZ + sin(angulo) * radio;

    // El coche apunta en la dirección en la que avanza por la curva.
    float rumbo = atan2(-sin(angulo) * lado, cos(angulo) * lado);
    dibujarCoche(x * lado, z * lado, rumbo);
}

void dibujarCoche(float x, float z, float rumbo) {
    pushMatrix();
    translate(x, 8, z); // La superficie del asfalto está en y = 8.
    rotateY(rumbo);

    pushMatrix();
    translate(0, -4, 0);
    fill(207, 64, 68);
    box(12, 8, 24);
    popMatrix();

    pushMatrix();
    translate(0, -10, -2);
    fill(54, 76, 94);
    box(10, 4, 12);
    popMatrix();

    fill(255, 236, 170);
    for (int lado = -1; lado <= 1; lado += 2) {
        pushMatrix();
        translate(lado * 4, -4, 12);
        box(3, 2, 1);
        popMatrix();
    }

    popMatrix();
}

void mouseDragged() {
    giro += (mouseX - pmouseX) * 0.01;
    inclinacion += (mouseY - pmouseY) * 0.01;
    inclinacion = constrain(inclinacion, -HALF_PI, -PI / 12);
}