# Tamaño de código de TinyCC y LCC en los casos 01–100

La [comparativa actual de los 185 casos](tcc-lcc-tamano-185.md) usa TinyCC con las pasadas internas desactivadas y mide ambos compiladores con y sin `mini-opt`.

En la medición base, TinyCC emitía 3261 instrucciones y LCC 1714. Tras omitir el marco en las funciones hoja sin pila, TinyCC emite 3086 instrucciones. Son 175 menos (−5,4 %) y el cociente frente a LCC baja de 1,90× a 1,80×.

Copiar structs por palabras cuando ambos offsets de pila están alineados reduce el total a 3026 instrucciones (60 menos). Cambian `30_struct_assign` (33 → 21), `39_struct_return` (66 → 54) y `47_struct_big_assign` (87 → 51). Las direcciones cuya alineación no se puede deducir de la pila y los bytes restantes conservan la copia byte a byte.

El paso directo de argumentos a registros y las ramas que comparan sus operandos redujeron el total a 2806 instrucciones (220 menos, −7,3 % frente a la medición anterior).

La aritmética y los desplazamientos con inmediatos, junto con las comparaciones que reutilizan R0, bajan el total a 2673 instrucciones (133 menos). LCC sigue en 1714 instrucciones. Los 100 casos pasan en el simulador de CPU.

Las funciones hoja que requieren un marco conservan R31 sin guardarlo ni restaurarlo. Esto reduce el total a 2525 instrucciones (148 menos). Los 100 casos siguen pasando en `sim-cpu`.

La promoción de huecos de pila a registros en funciones hoja elegibles reduce el total a 2330 instrucciones (195 menos). También sustituye las cargas y escrituras de esos huecos por copias entre registros.

Fusionar copias en esas funciones hoja, conservando los valores vivos en cada salto, baja el total a 2121 instrucciones (209 menos). Los 100 casos siguen pasando en `sim-cpu`.

En esta medición, `-fmini-postopt` activa la promoción de huecos y la fusión de copias. Las dos pasadas están desactivadas por defecto en el compilador actual. La selección de instrucciones durante la emisión y la eliminación de guardados innecesarios en funciones hoja siguen activas en ambos modos. La tabla de abajo conserva los resultados históricos con las pasadas internas activadas.

Se cuentan instrucciones estáticas MiniISA de 32 bits. Se excluyen el código de arranque, las secciones de datos, el relleno y las palabras que contienen direcciones reubicables insertadas en `.text`. La columna LCC usa el ensamblador producido por el compilador, sin `mini-opt`. La columna TinyCC usa el código emitido por el target MiniISA, con las llamadas reubicables del adaptador contadas como una instrucción. Los destinos de los casos están dentro del alcance del `JAL` corto.

## Por qué diferían en la medición base

- `01_return_const` (2 → 9) aísla el coste del marco fijo de TinyCC. Emite cuatro instrucciones al entrar y cuatro al salir incluso para una función hoja que solo devuelve una constante. LCC emite la carga de la constante y el retorno.
- En `53_deep_calls` (61 → 111), ese coste se repite en la cadena de funciones. TinyCC también ajusta la pila alrededor de cada llamada y vuelca los argumentos a la zona saliente antes de cargarlos en los registros de argumento.
- En `44_bubble_sort` (54 → 118), TinyCC accede a variables locales a través del marco y materializa comparaciones para dirigir los saltos. Los accesos y el control de flujo de los bucles amplifican la diferencia.
- En `39_struct_return` (24 → 66) y `47_struct_big_assign` (46 → 87), TinyCC emite un par de instrucciones por byte copiado. Pasar y devolver agregados también puede requerir temporales y movimientos de argumentos.
- Una referencia a un global puede costarle a TinyCC un `JAL` que salta sobre una palabra reubicable y una carga para recuperar la dirección, antes del acceso real. La palabra que contiene la dirección cuenta como dato. `96_const_char_pointer` (10 → 33) combina esta secuencia con varios accesos y el marco fijo.

Estas cifras sirven como línea base de tamaño. No miden instrucciones ejecutadas, ciclos ni velocidad de compilación.

## Tabla por caso

El porcentaje compara TinyCC actual con LCC: `(TinyCC actual − LCC) / LCC × 100`. La fila total usa el cociente de los totales.

| Caso | LCC | TinyCC base | TinyCC actual | Δ actual | Δ actual (%) |
|---|---:|---:|---:|---:|---:|
| `01_return_const` | 2 | 9 | 2 | 0 | 0,0 % |
| `02_add_args` | 13 | 30 | 13 | 0 | 0,0 % |
| `03_local_var` | 3 | 13 | 3 | 0 | 0,0 % |
| `04_if` | 14 | 34 | 18 | +4 | +28,6 % |
| `05_while` | 20 | 41 | 19 | -1 | -5,0 % |
| `06_cmp_expr` | 21 | 30 | 13 | -8 | -38,1 % |
| `07_big_const` | 3 | 10 | 3 | 0 | 0,0 % |
| `08_char_load` | 15 | 29 | 23 | +8 | +53,3 % |
| `09_global_int` | 4 | 13 | 5 | +1 | +25,0 % |
| `10_ptr_index` | 21 | 39 | 30 | +9 | +42,9 % |
| `11_for_loop` | 14 | 30 | 13 | -1 | -7,1 % |
| `12_unsigned_cmp` | 13 | 15 | 4 | -9 | +-69,2 % |
| `13_logical_and_or` | 18 | 35 | 13 | -5 | -27,8 % |
| `14_short_load` | 16 | 30 | 23 | +7 | +43,8 % |
| `15_global_array` | 9 | 19 | 12 | +3 | 33,3 % |
| `16_struct_field` | 10 | 15 | 4 | -6 | +-60,0 % |
| `17_ternary` | 21 | 37 | 20 | -1 | -4,8 % |
| `18_switch` | 20 | 44 | 27 | +7 | +35,0 % |
| `19_struct_ptr` | 17 | 34 | 27 | +10 | +58,8 % |
| `20_local_array` | 14 | 19 | 6 | -8 | +-57,1 % |
| `21_five_args` | 23 | 48 | 46 | +23 | +100,0 % |
| `22_mul_div_mod` | 13 | 19 | 10 | -3 | -23,1 % |
| `23_bitwise` | 12 | 19 | 6 | -6 | +-50,0 % |
| `24_shifts` | 6 | 15 | 4 | -2 | -33,3 % |
| `25_signed_shift` | 3 | 13 | 3 | 0 | 0,0 % |
| `26_signed_char` | 3 | 11 | 4 | +1 | +33,3 % |
| `27_unsigned_char_global` | 3 | 11 | 4 | +1 | +33,3 % |
| `28_string_literal` | 4 | 14 | 6 | +2 | +50,0 % |
| `29_global_struct` | 6 | 15 | 8 | +2 | +33,3 % |
| `30_struct_assign` | 16 | 33 | 19 | +3 | +18,8 % |
| `31_multi_array` | 9 | 19 | 12 | +3 | 33,3 % |
| `32_char_ptr_arith` | 5 | 16 | 13 | +8 | 160,0 % |
| `33_do_while` | 14 | 26 | 10 | -4 | -28,6 % |
| `34_break_continue` | 20 | 44 | 21 | +1 | +5,0 % |
| `35_enum` | 3 | 11 | 2 | -1 | -33,3 % |
| `36_static_local` | 14 | 33 | 21 | +7 | +50,0 % |
| `37_function_pointer` | 14 | 31 | 21 | +7 | +50,0 % |
| `38_struct_arg_value` | 20 | 35 | 24 | +4 | +20,0 % |
| `39_struct_return` | 24 | 66 | 48 | +24 | +100,0 % |
| `40_factorial` | 24 | 41 | 31 | +7 | +29,2 % |
| `41_fibonacci` | 30 | 51 | 25 | -5 | -16,7 % |
| `42_strlen` | 22 | 43 | 36 | +14 | +63,6 % |
| `43_sum_bytes` | 27 | 53 | 42 | +15 | +55,6 % |
| `44_bubble_sort` | 54 | 118 | 94 | +40 | +74,1 % |
| `45_memset_mini` | 47 | 83 | 70 | +23 | +48,9 % |
| `46_memcpy_mini` | 42 | 79 | 66 | +24 | +57,1 % |
| `47_struct_big_assign` | 46 | 87 | 49 | +3 | +6,5 % |
| `48_array_mutation` | 35 | 72 | 59 | +24 | +68,6 % |
| `49_struct_big_arg` | 44 | 67 | 65 | +21 | +47,7 % |
| `50_long_long_size` | 2 | 9 | 2 | 0 | 0,0 % |
| `51_pointer_to_pointer` | 26 | 49 | 42 | +16 | +61,5 % |
| `52_global_large_array` | 18 | 31 | 24 | +6 | +33,3 % |
| `53_deep_calls` | 61 | 111 | 72 | +11 | +18,0 % |
| `54_struct_mixed_fields` | 25 | 48 | 39 | +14 | +56,0 % |
| `55_struct_array` | 29 | 55 | 44 | +15 | +51,7 % |
| `56_union_basic` | 13 | 18 | 16 | +3 | +23,1 % |
| `57_union_store` | 12 | 17 | 15 | +3 | +25,0 % |
| `58_pointer_casts` | 21 | 39 | 33 | +12 | +57,1 % |
| `59_void_pointer_roundtrip` | 8 | 16 | 14 | +6 | 75,0 % |
| `60_void_pointer_arg` | 14 | 29 | 23 | +9 | +64,3 % |
| `61_cast_short_int_pointer` | 9 | 16 | 14 | +5 | 55,6 % |
| `62_cast_struct_int_pointer` | 13 | 21 | 18 | +5 | +38,5 % |
| `63_bitfield_read` | 30 | 44 | 20 | -10 | -33,3 % |
| `64_bitfield_update` | 44 | 91 | 43 | -1 | -2,3 % |
| `65_bitfield_mixed_width` | 38 | 59 | 29 | -9 | -23,7 % |
| `66_global_array_init` | 15 | 27 | 20 | +5 | +33,3 % |
| `67_global_struct_init` | 9 | 19 | 12 | +3 | 33,3 % |
| `68_global_pointer_init` | 4 | 12 | 5 | +1 | +25,0 % |
| `69_numeric_casts_sign` | 12 | 19 | 16 | +4 | +33,3 % |
| `70_numeric_casts_unsigned` | 11 | 16 | 13 | +2 | +18,2 % |
| `71_numeric_truncation` | 14 | 18 | 16 | +2 | +14,3 % |
| `72_goto_labels` | 18 | 35 | 15 | -3 | -16,7 % |
| `73_compound_inc_comma` | 18 | 44 | 13 | -5 | -27,8 % |
| `74_pointer_int_roundtrip` | 10 | 16 | 14 | +4 | +40,0 % |
| `75_pointer_unsigned_roundtrip` | 9 | 16 | 14 | +5 | 55,6 % |
| `76_cast_byte_arith_to_int` | 15 | 25 | 22 | +7 | +46,7 % |
| `77_void_pointer_return` | 24 | 48 | 27 | +3 | +12,5 % |
| `78_function_pointer_cast` | 16 | 33 | 23 | +7 | +43,8 % |
| `79_chained_numeric_cast` | 10 | 18 | 14 | +4 | +40,0 % |
| `80_global_nested_struct_init` | 12 | 23 | 16 | +4 | +33,3 % |
| `81_global_struct_array_init` | 18 | 31 | 24 | +6 | +33,3 % |
| `82_global_pointer_to_array_element` | 8 | 26 | 17 | +9 | 112,5 % |
| `83_global_pointer_table` | 12 | 22 | 15 | +3 | +25,0 % |
| `84_global_char_array_init` | 12 | 23 | 16 | +4 | +33,3 % |
| `85_local_array_init` | 20 | 27 | 12 | -8 | -40,0 % |
| `86_local_struct_init` | 12 | 17 | 6 | -6 | +-50,0 % |
| `87_local_nested_struct_init` | 20 | 27 | 12 | -8 | -40,0 % |
| `88_local_struct_array_init` | 20 | 27 | 12 | -8 | -40,0 % |
| `89_local_char_array_string_init` | 20 | 23 | 21 | +1 | +5,0 % |
| `90_local_union_init` | 8 | 13 | 4 | -4 | -50,0 % |
| `91_typedef_struct_pointer` | 17 | 34 | 27 | +10 | +58,8 % |
| `92_typedef_function_pointer` | 26 | 52 | 35 | +9 | +34,6 % |
| `93_enum_expressions` | 3 | 11 | 2 | -1 | -33,3 % |
| `94_sizeof_types` | 4 | 9 | 2 | -2 | -50,0 % |
| `95_static_local_aggregate` | 31 | 57 | 44 | +13 | +41,9 % |
| `96_const_char_pointer` | 10 | 33 | 23 | +13 | +130,0 % |
| `97_global_designated_struct_init` | 10 | 21 | 13 | +3 | +30,0 % |
| `98_global_designated_array_init` | 13 | 25 | 17 | +4 | +30,8 % |
| `99_partial_nested_init` | 13 | 25 | 17 | +4 | +30,8 % |
| `100_local_multi_array` | 26 | 37 | 17 | -9 | -34,6 % |
| **Total** | **1714** | **3261** | **2121** | **+407** | **+23,7 %** |
