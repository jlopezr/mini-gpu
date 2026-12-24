/* Ejemplo minimo de /pc: lee un fichero de la carpeta del PC y escribe otro.
 *
 * La carpeta necesita `entrada.txt`; el programa imprime lo que lee y lo copia
 * a `salida.txt`. main devuelve 0, 1 si no puede leer o 2 si no puede escribir.
 *
 * Compilar y ejecutar: ver "Ficheros" y "Simulador" en ../README.md.
 */
#include <stdio.h>

static char buffer[1024];

int main(void) {
    FILE *file;
    unsigned n;

    file = fopen("/pc/entrada.txt", "r");
    if (!file) return 1;
    n = fread(buffer, 1, sizeof buffer - 1, file);
    buffer[n] = '\0';
    fclose(file);
    printf("leidos %u bytes:\n%s\n", n, buffer);

    file = fopen("/pc/salida.txt", "w");
    if (!file) return 2;
    fwrite(buffer, 1, n, file);
    fclose(file);
    return 0;
}
