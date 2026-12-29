# math_test

Prueba CPU-only de la biblioteca matemática: las cabeceras están en
[`runtime/include`](../../../../runtime/include/math.h) y la implementación, en `double` por software, en
[`runtime/src`](../../../../runtime/src/math.c). A diferencia de `string_test`, `math.c` no va en la lista común de
`c-program.mk`: este `Makefile` lo añade a `LIBC`.

```text
build-c t.tests/cases-cpu/libc/math_test/math_test.c     # -> _build/c/math_test.bin
sim-sys _build/c/math_test.bin
```

`main` devuelve un bit por cada comprobación que falla; `test.json` exige `R1 = 0`.

- **`fmod`** se compara bit a bit con el resultado exacto. `x - trunc(x/y)*y` redondea, y con `5.5 / 1.1` (que
  redondea a 5 exacto) o con un cociente mayor que 2^53 falla en una unidad entera.
- **Constante 0.0 y denormales:** `atan(0)` se llamaba a sí misma sin fin porque `rcc` confundía `0.0` con un
  denormal de la misma unidad (`mini-tst/178`). `ldexp` llega hasta el menor denormal.
- **Resto:** `sqrt`, `sin`, `exp`, `log`, `floor`, `ceil` y `trunc`, con tolerancia.
- **Conversiones:** desbordamiento de enteros y posición de `endptr`, redondeo directo a `float`,
  lectura del menor subnormal de `double` y escalado finito con `ldexpl`.

El caso de `fmod(1e300, 1e-5)` son unas 1.100 vueltas de coma flotante por software; por eso el límite de
instrucciones es mayor que el de `string_test`.
