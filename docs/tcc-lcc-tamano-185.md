# Tamaño estático de LCC y TinyCC con mini-opt

Los 185 casos de `u.lcc/mini-tst` pasan en el simulador de CPU para ambos compiladores, antes y después de `mini-opt`. Las pasadas internas de TinyCC están desactivadas.

Se cuentan instrucciones MiniISA de 32 bits una vez resueltas las expansiones del ensamblador. La cuenta incluye las rutinas auxiliares incorporadas a cada programa y excluye el arranque, los datos, el relleno y las palabras con direcciones dentro del código. Cada columna optimizada usa los pases predeterminados de `mini-opt`. El delta es TinyCC menos LCC.

En TinyCC, el adaptador reconstruye instrucciones y etiquetas a partir del objeto ELF y conserva sus relocaciones. Los saltos sin enlace emitidos como `JAL R0` se presentan como `BRA` al optimizador. Se incorporan los bloques de punto flotante referenciados y sus dependencias, con sus anotaciones de llamada.

## Totales por bloque

| Casos | LCC | LCC + mini-opt | TinyCC | TinyCC + mini-opt | Δ bruto | Δ optimizado |
|---|---:|---:|---:|---:|---:|---:|
| 01–100 | 1714 | 1238 | 2267 | 1456 | +553 | +218 |
| 101–139 | 3544 | 2573 | 4563 | 3579 | +1019 | +1006 |
| 140–185 | 21075 | 15911 | 22058 | 17244 | +983 | +1333 |
| **Total** | 26333 | 19722 | 28888 | 22279 | +2555 | +2557 |

En los 185 casos, TinyCC emite +9,7 % frente a LCC en bruto y +13,0 % después de aplicar `mini-opt` a ambos. `mini-opt` reduce el tamaño de LCC un 25,1 % y el de TinyCC un 22,9 %.

TinyCC direcciona los locales de funciones hoja elegibles desde `R30`. Antes de ese cambio emitía 32945 instrucciones en bruto y 28621 con `mini-opt`. Se conservan los resultados de LCC de la misma comparación.

El paso directo de flotantes y pares de 64 bits, junto con la reutilización del área de argumentos del marco, reduce el recuento de TinyCC de 32477 a 29891 en bruto y de 27098 a 24626 con `mini-opt`.

La relocación del par `MOVHI` + `ORI` permite presentar las direcciones como `LI` simbólicos a `mini-opt`, sin el salto sobre un literal en `.text`. TinyCC queda en 29891 instrucciones en bruto y 22524 tras optimizar. En `162_const64` el tamaño bruto se mantiene en 382 instrucciones y el optimizado baja de 373 a 226.

Emitir la rama condicional directamente y parchear su destino cuando se resuelve la etiqueta deja el tamaño de TinyCC en 29165 instrucciones en bruto y 22518 tras `mini-opt`. Los destinos fuera del alcance de la rama se diagnostican durante el parcheo.


La copia compartida de agregados de al menos 20 bytes cuya alineación no se conoce deja TinyCC en 28996 instrucciones en bruto y 22359 tras `mini-opt`. Los casos `158_memcpy_helper_copy` y `159_memcpy_helper_arg` bajan de 215 a 103 y de 183 a 137 instrucciones optimizadas, respectivamente.

Con la segunda pasada interna desactivada, TinyCC puede conservar un temporal entero en `R28` al cruzar llamadas. En `161_softfloat_vectors`, esto evita volcar y recargar la máscara parcial de las comparaciones. TinyCC pasa de 4428 a 4413 instrucciones estáticas en bruto y de 3352 a 3334 tras `mini-opt`. En el simulador ejecuta 213755 y 133068 instrucciones, 405 y 502 menos que antes del cambio, respectivamente.

El emisor de TinyCC reutiliza la dirección de la fila al generar dos accesos consecutivos al mismo array con el mismo índice. En bruto, el caso 161 ahorra 87 instrucciones estáticas y 2955 ejecutadas, y el 164 ahorra 10 y 70. Tras `mini-opt`, los ahorros son 47 y 1535 en el 161, y 7 y 49 en el 164. Los otros 183 casos conservan sus recuentos en ambas modalidades.

## Casos donde TinyCC genera menos código

TinyCC gana en 21 casos en bruto y en 21 tras aplicar `mini-opt` a ambos. Hay 11 casos comunes, 14 empates en bruto y 36 tras optimizar. Estas listas sirven para investigar y mejorar el port de TinyCC. LCC se mantiene como referencia.

### Después de mini-opt

| Caso | LCC | TinyCC | Ahorro de TinyCC |
|---|---:|---:|---:|
| `151_float_convert` | 1609 | 1062 | 547 |
| `103_local_partial_array_init` | 27 | 3 | 24 |
| `100_local_multi_array` | 26 | 3 | 23 |
| `131_long_long_spill_across_call` | 159 | 138 | 21 |
| `104_local_partial_struct_init` | 19 | 3 | 16 |
| `163_switch64` | 177 | 161 | 16 |
| `86_local_struct_init` | 12 | 3 | 9 |
| `184_designated_init` | 157 | 150 | 7 |
| `17_ternary` | 14 | 8 | 6 |
| `85_local_array_init` | 9 | 3 | 6 |
| `87_local_nested_struct_init` | 9 | 3 | 6 |
| `88_local_struct_array_init` | 9 | 3 | 6 |
| `90_local_union_init` | 8 | 3 | 5 |
| `183_pragma_pack_8` | 980 | 976 | 4 |
| `138_long_long_divide_by_zero` | 110 | 107 | 3 |
| `140_float_param_return` | 39 | 36 | 3 |
| `06_cmp_expr` | 8 | 6 | 2 |
| `89_local_char_array_string_init` | 20 | 18 | 2 |
| `13_logical_and_or` | 3 | 2 | 1 |
| `70_numeric_casts_unsigned` | 11 | 10 | 1 |
| `141_float_arith` | 160 | 159 | 1 |

### En bruto

| Caso | LCC | TinyCC | Ahorro de TinyCC |
|---|---:|---:|---:|
| `151_float_convert` | 2306 | 1467 | 839 |
| `150_float_compare` | 837 | 775 | 62 |
| `153_float_special` | 1760 | 1700 | 60 |
| `163_switch64` | 193 | 173 | 20 |
| `149_float_bits` | 490 | 471 | 19 |
| `138_long_long_divide_by_zero` | 119 | 111 | 8 |
| `12_unsigned_cmp` | 13 | 10 | 3 |
| `103_local_partial_array_init` | 27 | 24 | 3 |
| `104_local_partial_struct_init` | 19 | 16 | 3 |
| `141_float_arith` | 163 | 160 | 3 |
| `06_cmp_expr` | 21 | 19 | 2 |
| `89_local_char_array_string_init` | 20 | 18 | 2 |
| `119_long_long_add_carry` | 24 | 22 | 2 |
| `121_long_long_compare_unsigned` | 25 | 23 | 2 |
| `126_long_long_sub_borrow` | 55 | 53 | 2 |
| `140_float_param_return` | 46 | 44 | 2 |
| `13_logical_and_or` | 18 | 17 | 1 |
| `70_numeric_casts_unsigned` | 11 | 10 | 1 |
| `71_numeric_truncation` | 14 | 13 | 1 |
| `117_long_long_return_low_high` | 20 | 19 | 1 |
| `176_double_div_int_expr_spill` | 1339 | 1338 | 1 |

### Casos para revisar

- `151_float_convert` ya gana en bruto (2306 → 1467). Queda por separar el tamaño de las conversiones emitidas y el de las rutinas auxiliares que enlaza cada compilador.
- `100_local_multi_array` pasa de 30 instrucciones en bruto a 3 con `mini-opt`, frente a 26 de LCC en ambos modos. Es un buen caso para identificar qué patrón de salida de TinyCC aprovecha el optimizador.

## Reproducción

Con `mini-tcc.exe` compilado y el entorno de C del host disponible para LCC:

```powershell
.\.venv\Scripts\python.exe u.lcc/run-mini-tst.py --compare-optimizer --simulate
.\.venv\Scripts\python.exe t.tests/run-mini-tcc-smoke.py u.tcc/mini-tcc.exe
.\.venv\Scripts\python.exe t.tests/run-mini-tcc-smoke.py u.tcc/mini-tcc.exe --mini-opt --sizes
```

## Tabla por caso

| Caso | LCC | LCC + mini-opt | TinyCC | TinyCC + mini-opt | Δ bruto | Δ optimizado |
|---|---:|---:|---:|---:|---:|---:|
| `01_return_const` | 2 | 2 | 2 | 2 | +0 | +0 |
| `02_add_args` | 13 | 6 | 19 | 6 | +6 | +0 |
| `03_local_var` | 3 | 2 | 7 | 2 | +4 | +0 |
| `04_if` | 14 | 7 | 21 | 13 | +7 | +6 |
| `05_while` | 20 | 14 | 27 | 15 | +7 | +1 |
| `06_cmp_expr` | 21 | 8 | 19 | 6 | -2 | -2 |
| `07_big_const` | 3 | 3 | 3 | 3 | +0 | +0 |
| `08_char_load` | 15 | 11 | 20 | 12 | +5 | +1 |
| `09_global_int` | 4 | 4 | 5 | 4 | +1 | +0 |
| `10_ptr_index` | 21 | 18 | 27 | 22 | +6 | +4 |
| `11_for_loop` | 14 | 8 | 21 | 11 | +7 | +3 |
| `12_unsigned_cmp` | 13 | 3 | 10 | 3 | -3 | +0 |
| `13_logical_and_or` | 18 | 3 | 17 | 2 | -1 | -1 |
| `14_short_load` | 16 | 12 | 20 | 12 | +4 | +0 |
| `15_global_array` | 9 | 7 | 12 | 7 | +3 | +0 |
| `16_struct_field` | 10 | 2 | 10 | 3 | +0 | +1 |
| `17_ternary` | 21 | 14 | 23 | 8 | +2 | -6 |
| `18_switch` | 20 | 17 | 27 | 19 | +7 | +2 |
| `19_struct_ptr` | 17 | 15 | 24 | 18 | +7 | +3 |
| `20_local_array` | 14 | 2 | 14 | 3 | +0 | +1 |
| `21_five_args` | 23 | 18 | 43 | 32 | +20 | +14 |
| `22_mul_div_mod` | 13 | 7 | 14 | 10 | +1 | +3 |
| `23_bitwise` | 12 | 2 | 14 | 3 | +2 | +1 |
| `24_shifts` | 6 | 2 | 8 | 2 | +2 | +0 |
| `25_signed_shift` | 3 | 2 | 7 | 2 | +4 | +0 |
| `26_signed_char` | 3 | 3 | 4 | 3 | +1 | +0 |
| `27_unsigned_char_global` | 3 | 3 | 4 | 3 | +1 | +0 |
| `28_string_literal` | 4 | 4 | 6 | 5 | +2 | +1 |
| `29_global_struct` | 6 | 5 | 8 | 5 | +2 | +0 |
| `30_struct_assign` | 16 | 15 | 16 | 15 | +0 | +0 |
| `31_multi_array` | 9 | 7 | 12 | 7 | +3 | +0 |
| `32_char_ptr_arith` | 5 | 5 | 13 | 10 | +8 | +5 |
| `33_do_while` | 14 | 8 | 18 | 9 | +4 | +1 |
| `34_break_continue` | 20 | 12 | 29 | 17 | +9 | +5 |
| `35_enum` | 3 | 2 | 6 | 2 | +3 | +0 |
| `36_static_local` | 14 | 16 | 21 | 17 | +7 | +1 |
| `37_function_pointer` | 14 | 10 | 23 | 17 | +9 | +7 |
| `38_struct_arg_value` | 20 | 13 | 28 | 18 | +8 | +5 |
| `39_struct_return` | 24 | 22 | 45 | 45 | +21 | +23 |
| `40_factorial` | 24 | 21 | 29 | 26 | +5 | +5 |
| `41_fibonacci` | 30 | 17 | 38 | 21 | +8 | +4 |
| `42_strlen` | 22 | 15 | 30 | 20 | +8 | +5 |
| `43_sum_bytes` | 27 | 17 | 38 | 24 | +11 | +7 |
| `44_bubble_sort` | 54 | 36 | 87 | 50 | +33 | +14 |
| `45_memset_mini` | 47 | 32 | 66 | 39 | +19 | +7 |
| `46_memcpy_mini` | 42 | 30 | 62 | 37 | +20 | +7 |
| `47_struct_big_assign` | 46 | 44 | 46 | 44 | +0 | +0 |
| `48_array_mutation` | 35 | 26 | 55 | 33 | +20 | +7 |
| `49_struct_big_arg` | 44 | 35 | 62 | 51 | +18 | +16 |
| `50_long_long_size` | 2 | 2 | 2 | 2 | +0 | +0 |
| `51_pointer_to_pointer` | 26 | 20 | 39 | 23 | +13 | +3 |
| `52_global_large_array` | 18 | 13 | 24 | 13 | +6 | +0 |
| `53_deep_calls` | 61 | 35 | 76 | 65 | +15 | +30 |
| `54_struct_mixed_fields` | 25 | 27 | 36 | 30 | +11 | +3 |
| `55_struct_array` | 29 | 28 | 40 | 33 | +11 | +5 |
| `56_union_basic` | 13 | 13 | 13 | 13 | +0 | +0 |
| `57_union_store` | 12 | 12 | 12 | 12 | +0 | +0 |
| `58_pointer_casts` | 21 | 16 | 30 | 26 | +9 | +10 |
| `59_void_pointer_roundtrip` | 8 | 7 | 11 | 9 | +3 | +2 |
| `60_void_pointer_arg` | 14 | 9 | 20 | 10 | +6 | +1 |
| `61_cast_short_int_pointer` | 9 | 9 | 11 | 10 | +2 | +1 |
| `62_cast_struct_int_pointer` | 13 | 11 | 15 | 13 | +2 | +2 |
| `63_bitfield_read` | 30 | 20 | 30 | 20 | +0 | +0 |
| `64_bitfield_update` | 44 | 31 | 62 | 43 | +18 | +12 |
| `65_bitfield_mixed_width` | 38 | 26 | 42 | 29 | +4 | +3 |
| `66_global_array_init` | 15 | 11 | 20 | 11 | +5 | +0 |
| `67_global_struct_init` | 9 | 7 | 12 | 7 | +3 | +0 |
| `68_global_pointer_init` | 4 | 4 | 5 | 4 | +1 | +0 |
| `69_numeric_casts_sign` | 12 | 11 | 13 | 12 | +1 | +1 |
| `70_numeric_casts_unsigned` | 11 | 11 | 10 | 10 | -1 | -1 |
| `71_numeric_truncation` | 14 | 10 | 13 | 11 | -1 | +1 |
| `72_goto_labels` | 18 | 10 | 23 | 12 | +5 | +2 |
| `73_compound_inc_comma` | 18 | 2 | 33 | 3 | +15 | +1 |
| `74_pointer_int_roundtrip` | 10 | 7 | 11 | 9 | +1 | +2 |
| `75_pointer_unsigned_roundtrip` | 9 | 7 | 11 | 9 | +2 | +2 |
| `76_cast_byte_arith_to_int` | 15 | 15 | 19 | 17 | +4 | +2 |
| `77_void_pointer_return` | 24 | 16 | 30 | 19 | +6 | +3 |
| `78_function_pointer_cast` | 16 | 10 | 25 | 19 | +9 | +9 |
| `79_chained_numeric_cast` | 10 | 6 | 11 | 11 | +1 | +5 |
| `80_global_nested_struct_init` | 12 | 9 | 16 | 9 | +4 | +0 |
| `81_global_struct_array_init` | 18 | 13 | 24 | 13 | +6 | +0 |
| `82_global_pointer_to_array_element` | 8 | 8 | 17 | 12 | +9 | +4 |
| `83_global_pointer_table` | 12 | 10 | 15 | 10 | +3 | +0 |
| `84_global_char_array_init` | 12 | 9 | 16 | 9 | +4 | +0 |
| `85_local_array_init` | 20 | 9 | 22 | 3 | +2 | -6 |
| `86_local_struct_init` | 12 | 12 | 12 | 3 | +0 | -9 |
| `87_local_nested_struct_init` | 20 | 9 | 22 | 3 | +2 | -6 |
| `88_local_struct_array_init` | 20 | 9 | 22 | 3 | +2 | -6 |
| `89_local_char_array_string_init` | 20 | 20 | 18 | 18 | -2 | -2 |
| `90_local_union_init` | 8 | 8 | 8 | 3 | +0 | -5 |
| `91_typedef_struct_pointer` | 17 | 15 | 24 | 18 | +7 | +3 |
| `92_typedef_function_pointer` | 26 | 20 | 38 | 32 | +12 | +12 |
| `93_enum_expressions` | 3 | 2 | 6 | 2 | +3 | +0 |
| `94_sizeof_types` | 4 | 4 | 4 | 4 | +0 | +0 |
| `95_static_local_aggregate` | 31 | 24 | 44 | 24 | +13 | +0 |
| `96_const_char_pointer` | 10 | 10 | 23 | 16 | +13 | +6 |
| `97_global_designated_struct_init` | 10 | 8 | 13 | 8 | +3 | +0 |
| `98_global_designated_array_init` | 13 | 10 | 17 | 10 | +4 | +0 |
| `99_partial_nested_init` | 13 | 10 | 17 | 10 | +4 | +0 |
| `100_local_multi_array` | 26 | 26 | 30 | 3 | +4 | -23 |
| `101_multi_array_parameter` | 46 | 38 | 66 | 53 | +20 | +15 |
| `102_global_multi_array_parameter` | 18 | 17 | 32 | 22 | +14 | +5 |
| `103_local_partial_array_init` | 27 | 27 | 24 | 3 | -3 | -24 |
| `104_local_partial_struct_init` | 19 | 19 | 16 | 3 | -3 | -16 |
| `105_global_byte_buffer_dump` | 39 | 27 | 56 | 39 | +17 | +12 |
| `106_global_int_array_dump` | 36 | 27 | 55 | 34 | +19 | +7 |
| `107_struct_array_memory_dump` | 44 | 32 | 72 | 40 | +28 | +8 |
| `108_big_struct_copy_dump` | 27 | 23 | 64 | 57 | +37 | +34 |
| `109_sort_bytes_memory_dump` | 61 | 42 | 94 | 72 | +33 | +30 |
| `110_multi_array_memory_dump` | 45 | 34 | 74 | 45 | +29 | +11 |
| `111_strlen_cases` | 37 | 31 | 54 | 44 | +17 | +13 |
| `112_strcmp_cases` | 68 | 57 | 100 | 67 | +32 | +10 |
| `113_memmove_overlap` | 53 | 42 | 84 | 52 | +31 | +10 |
| `114_atoi_decimal` | 54 | 43 | 79 | 50 | +25 | +7 |
| `115_find_in_table` | 47 | 38 | 62 | 45 | +15 | +7 |
| `116_tiny_tokenizer` | 37 | 25 | 53 | 35 | +16 | +10 |
| `117_long_long_return_low_high` | 20 | 7 | 19 | 14 | -1 | +7 |
| `118_long_long_arg_low_high` | 19 | 6 | 21 | 10 | +2 | +4 |
| `119_long_long_add_carry` | 24 | 2 | 22 | 3 | -2 | +1 |
| `120_long_long_memory_words` | 15 | 5 | 18 | 12 | +3 | +7 |
| `121_long_long_compare_unsigned` | 25 | 3 | 23 | 3 | -2 | +0 |
| `122_long_long_runtime_add` | 26 | 8 | 26 | 16 | +0 | +8 |
| `123_long_long_arg_runtime` | 31 | 10 | 35 | 15 | +4 | +5 |
| `124_long_long_memory_runtime` | 32 | 11 | 38 | 21 | +6 | +10 |
| `125_varargs_sum` | 43 | 33 | 64 | 59 | +21 | +26 |
| `126_long_long_sub_borrow` | 55 | 20 | 53 | 36 | -2 | +16 |
| `127_long_long_bitwise` | 91 | 82 | 142 | 131 | +51 | +49 |
| `128_long_long_negate` | 97 | 64 | 116 | 98 | +19 | +34 |
| `129_long_long_compare_signed` | 147 | 103 | 290 | 253 | +143 | +150 |
| `130_bitwise_complement` | 66 | 60 | 94 | 75 | +28 | +15 |
| `131_long_long_spill_across_call` | 140 | 159 | 158 | 138 | +18 | -21 |
| `132_long_long_multiply` | 262 | 193 | 368 | 310 | +106 | +117 |
| `133_long_long_shift` | 526 | 333 | 689 | 515 | +163 | +182 |
| `134_long_long_divide` | 355 | 245 | 358 | 311 | +3 | +66 |
| `135_long_long_divide_signed` | 396 | 286 | 449 | 391 | +53 | +105 |
| `136_struct_copy_in_call` | 73 | 66 | 132 | 106 | +59 | +40 |
| `137_long_long_divide_wide` | 254 | 192 | 268 | 228 | +14 | +36 |
| `138_long_long_divide_by_zero` | 119 | 110 | 111 | 107 | -8 | -3 |
| `139_long_long_zero_in_call` | 70 | 53 | 84 | 66 | +14 | +13 |
| `140_float_param_return` | 46 | 39 | 44 | 36 | -2 | -3 |
| `141_float_arith` | 163 | 160 | 160 | 159 | -3 | -1 |
| `142_double_const_init` | 181 | 121 | 192 | 122 | +11 | +1 |
| `143_fixed_q16_16` | 76 | 71 | 165 | 150 | +89 | +79 |
| `144_fixed_mulfx` | 68 | 57 | 92 | 80 | +24 | +23 |
| `145_fixed_mulfx_unsigned` | 15 | 6 | 40 | 25 | +25 | +19 |
| `146_fixed_divfx` | 145 | 144 | 207 | 200 | +62 | +56 |
| `147_fixed_divfx_by_zero` | 58 | 57 | 129 | 119 | +71 | +62 |
| `148_fixed_divfx_operands` | 82 | 81 | 165 | 150 | +83 | +69 |
| `149_float_bits` | 490 | 424 | 471 | 434 | -19 | +10 |
| `150_float_compare` | 837 | 595 | 775 | 596 | -62 | +1 |
| `151_float_convert` | 2306 | 1609 | 1467 | 1062 | -839 | -547 |
| `152_double_arith` | 1935 | 1306 | 1968 | 1420 | +33 | +114 |
| `153_float_special` | 1760 | 1288 | 1700 | 1333 | -60 | +45 |
| `154_float_abi` | 1658 | 1198 | 1726 | 1309 | +68 | +111 |
| `155_char_struct_copy` | 34 | 27 | 49 | 39 | +15 | +12 |
| `156_char_struct_arg` | 90 | 84 | 120 | 112 | +30 | +28 |
| `157_short_struct_copy_arg` | 74 | 68 | 134 | 124 | +60 | +56 |
| `158_memcpy_helper_copy` | 96 | 88 | 127 | 104 | +31 | +16 |
| `159_memcpy_helper_arg` | 89 | 85 | 146 | 138 | +57 | +53 |
| `160_cast_narrow` | 78 | 62 | 90 | 73 | +12 | +11 |
| `161_softfloat_vectors` | 3952 | 2943 | 4326 | 3287 | +374 | +344 |
| `162_const64` | 233 | 156 | 356 | 226 | +123 | +70 |
| `163_switch64` | 193 | 177 | 173 | 161 | -20 | -16 |
| `164_mul_wide` | 101 | 80 | 165 | 119 | +64 | +39 |
| `165_leaf_more_variables_than_registers` | 93 | 72 | 149 | 83 | +56 | +11 |
| `166_volatile_declared_to_mini_opt` | 38 | 30 | 56 | 40 | +18 | +10 |
| `167_const_declared_to_mini_opt` | 36 | 32 | 55 | 44 | +19 | +12 |
| `168_softfloat_call_args` | 435 | 433 | 498 | 477 | +63 | +44 |
| `169_float_unary_minus` | 205 | 186 | 241 | 216 | +36 | +30 |
| `170_long_long_sum_of_products` | 406 | 314 | 633 | 549 | +227 | +235 |
| `171_mini_ext_intrinsics` | 87 | 63 | 127 | 111 | +40 | +48 |
| `172_mini_rop_intrinsics` | 43 | 34 | 80 | 76 | +37 | +42 |
| `173_mini_pragma_leaf_intrinsics` | 51 | 35 | 89 | 86 | +38 | +51 |
| `174_c99_for_decl_mixed_inline` | 60 | 43 | 95 | 80 | +35 | +37 |
| `175_c11_anonymous_union_struct` | 38 | 33 | 40 | 40 | +2 | +7 |
| `176_double_div_int_expr_spill` | 1339 | 945 | 1338 | 954 | -1 | +9 |
| `177_pragma_pack` | 221 | 190 | 225 | 211 | +4 | +21 |
| `178_double_zero_vs_denormal` | 249 | 170 | 256 | 178 | +7 | +8 |
| `179_pointer_signedness` | 67 | 57 | 92 | 81 | +25 | +24 |
| `180_narrow_from_64` | 190 | 169 | 195 | 191 | +5 | +22 |
| `181_local_aggregate_nonconst_init` | 1111 | 814 | 1124 | 825 | +13 | +11 |
| `182_pointer_to_const_array` | 64 | 52 | 94 | 74 | +30 | +22 |
| `183_pragma_pack_8` | 1228 | 980 | 1244 | 976 | +16 | -4 |
| `184_designated_init` | 157 | 157 | 200 | 150 | +43 | -7 |
| `185_compound_literal` | 197 | 176 | 240 | 224 | +43 | +48 |
| **Total** | 26333 | 19722 | 28888 | 22279 | +2555 | +2557 |

## Instrucciones ejecutadas en sim-cpu

El contador va desde el arranque real de cada imagen hasta la parada o el error esperado, según `sim-cpu`. Incluye el arranque, las llamadas al runtime y todas las iteraciones ejecutadas. LCC usa el arranque que emite su backend y TinyCC usa `crt0.s`. Las pasadas internas de TinyCC están desactivadas. Las cuatro pasadas verificaron las expectativas de los 185 casos, sin fallos ni omisiones. Los valores son instrucciones, no ciclos ni tiempo de pared.

### Totales dinámicos por bloque

| Caso | LCC | LCC + mini-opt | TinyCC | TinyCC + mini-opt | Δ bruto | Δ optimizado |
|---|---:|---:|---:|---:|---:|---:|
| 01–100 | 2613 | 1938 | 5182 | 3789 | +2569 | +1851 |
| 101–139 | 12896 | 11170 | 12983 | 10828 | +87 | -342 |
| 140–185 | 235768 | 142796 | 252057 | 161551 | +16289 | +18755 |
| **Total** | 251277 | 155904 | 270222 | 176168 | +18945 | +20264 |

Los totales son sumas de ejecuciones individuales, por lo que un caso con muchas iteraciones tiene más peso. El delta es TinyCC menos LCC.

### Experimento con la segunda pasada en el caso 161

El caso `161_softfloat_vectors` pasa en todas las variantes. Las dos primeras filas usan el compilador anterior a la reutilización de la dirección de la fila. Las tres últimas son pruebas sobre el ensamblado emitido y solo afectan al bucle de comparaciones de `double`.

| Variante | Tamaño bruto | Tamaño con mini-opt | Ejecutadas en bruto | Ejecutadas con mini-opt |
|---|---:|---:|---:|---:|
| Una pasada | 4413 | 3334 | 213755 | 133068 |
| Segunda pasada existente (`-fmini-postopt`) | 4379 | 3334 | 201422 | 133068 |
| Segunda pasada y operandos en registros preservados | 4387 | 3342 | 201430 | 133076 |
| Segunda pasada y una dirección por fila al inicializar | 4348 | 3316 | 199862 | 132348 |
| Segunda pasada, una dirección por fila y operandos en registros | 4352 | 3320 | 199710 | 132196 |

La segunda pasada existente optimiza funciones hoja. En este caso `mini-opt` ya recupera su ahorro. En el bucle, cada comparación sigue necesitando sus cuatro palabras en `R1–R4`. La promoción aislada cambia las recargas por copias y añade ocho instrucciones de guardado y restauración. Reutilizar la dirección de la fila en la inicialización de los operandos e integrar la reinterpretación de `dd()` ahorra 720 instrucciones ejecutadas tras `mini-opt`. Desde esa variante, cargar directamente en registros preservados aporta otras 152 a cambio de cuatro instrucciones estáticas.

### Reproducción del recuento dinámico

```powershell
.\.venv\Scripts\python.exe t.tests/run-mini-lcc-tests.py --backend sim-cpu --instructions
.\.venv\Scripts\python.exe t.tests/run-mini-lcc-tests.py --backend sim-cpu --instructions --optimize
.\.venv\Scripts\python.exe t.tests/run-mini-tcc-smoke.py u.tcc/mini-tcc.exe --instructions
.\.venv\Scripts\python.exe t.tests/run-mini-tcc-smoke.py u.tcc/mini-tcc.exe --instructions --mini-opt
```

### Tabla dinámica por caso

| Caso | LCC | LCC + mini-opt | TinyCC | TinyCC + mini-opt | Δ bruto | Δ optimizado |
|---|---:|---:|---:|---:|---:|---:|
| `01_return_const` | 5 | 3 | 17 | 17 | +12 | +14 |
| `02_add_args` | 16 | 7 | 34 | 19 | +18 | +12 |
| `03_local_var` | 6 | 3 | 22 | 17 | +16 | +14 |
| `04_if` | 16 | 7 | 35 | 22 | +19 | +15 |
| `05_while` | 33 | 27 | 74 | 46 | +41 | +19 |
| `06_cmp_expr` | 23 | 8 | 34 | 19 | +11 | +11 |
| `07_big_const` | 6 | 4 | 18 | 18 | +12 | +14 |
| `08_char_load` | 18 | 12 | 35 | 25 | +17 | +13 |
| `09_global_int` | 7 | 5 | 20 | 19 | +13 | +14 |
| `10_ptr_index` | 24 | 17 | 42 | 31 | +18 | +14 |
| `11_for_loop` | 33 | 23 | 91 | 56 | +58 | +33 |
| `12_unsigned_cmp` | 15 | 4 | 25 | 18 | +10 | +14 |
| `13_logical_and_or` | 20 | 4 | 30 | 17 | +10 | +13 |
| `14_short_load` | 19 | 13 | 35 | 25 | +16 | +12 |
| `15_global_array` | 12 | 8 | 27 | 22 | +15 | +14 |
| `16_struct_field` | 13 | 3 | 25 | 18 | +12 | +15 |
| `17_ternary` | 22 | 9 | 36 | 20 | +14 | +11 |
| `18_switch` | 19 | 16 | 37 | 29 | +18 | +13 |
| `19_struct_ptr` | 20 | 14 | 39 | 28 | +19 | +14 |
| `20_local_array` | 17 | 3 | 29 | 18 | +12 | +15 |
| `21_five_args` | 26 | 21 | 58 | 47 | +32 | +26 |
| `22_mul_div_mod` | 16 | 10 | 29 | 25 | +13 | +15 |
| `23_bitwise` | 15 | 3 | 29 | 18 | +14 | +15 |
| `24_shifts` | 9 | 3 | 23 | 17 | +14 | +14 |
| `25_signed_shift` | 6 | 3 | 22 | 17 | +16 | +14 |
| `26_signed_char` | 6 | 4 | 19 | 18 | +13 | +14 |
| `27_unsigned_char_global` | 6 | 4 | 19 | 18 | +13 | +14 |
| `28_string_literal` | 7 | 5 | 21 | 20 | +14 | +15 |
| `29_global_struct` | 9 | 6 | 23 | 20 | +14 | +14 |
| `30_struct_assign` | 19 | 18 | 31 | 30 | +12 | +12 |
| `31_multi_array` | 12 | 8 | 27 | 22 | +15 | +14 |
| `32_char_ptr_arith` | 8 | 6 | 28 | 25 | +20 | +19 |
| `33_do_while` | 25 | 17 | 53 | 32 | +28 | +15 |
| `34_break_continue` | 64 | 40 | 141 | 95 | +77 | +55 |
| `35_enum` | 6 | 3 | 21 | 17 | +15 | +14 |
| `36_static_local` | 23 | 13 | 47 | 26 | +24 | +13 |
| `37_function_pointer` | 17 | 13 | 38 | 32 | +21 | +19 |
| `38_struct_arg_value` | 23 | 14 | 43 | 31 | +20 | +17 |
| `39_struct_return` | 27 | 25 | 60 | 60 | +33 | +35 |
| `40_factorial` | 79 | 73 | 107 | 104 | +28 | +31 |
| `41_fibonacci` | 64 | 51 | 158 | 92 | +94 | +41 |
| `42_strlen` | 44 | 37 | 86 | 67 | +42 | +30 |
| `43_sum_bytes` | 51 | 41 | 120 | 81 | +69 | +40 |
| `44_bubble_sort` | 318 | 270 | 683 | 433 | +365 | +163 |
| `45_memset_mini` | 86 | 64 | 182 | 119 | +96 | +55 |
| `46_memcpy_mini` | 76 | 64 | 165 | 109 | +89 | +45 |
| `47_struct_big_assign` | 49 | 47 | 61 | 59 | +12 | +12 |
| `48_array_mutation` | 60 | 48 | 136 | 86 | +76 | +38 |
| `49_struct_big_arg` | 47 | 38 | 77 | 66 | +30 | +28 |
| `50_long_long_size` | 5 | 3 | 17 | 17 | +12 | +14 |
| `51_pointer_to_pointer` | 29 | 20 | 54 | 34 | +25 | +14 |
| `52_global_large_array` | 21 | 16 | 39 | 28 | +18 | +12 |
| `53_deep_calls` | 64 | 36 | 91 | 78 | +27 | +42 |
| `54_struct_mixed_fields` | 28 | 22 | 51 | 45 | +23 | +23 |
| `55_struct_array` | 32 | 25 | 55 | 48 | +23 | +23 |
| `56_union_basic` | 16 | 16 | 28 | 28 | +12 | +12 |
| `57_union_store` | 15 | 15 | 27 | 27 | +12 | +12 |
| `58_pointer_casts` | 24 | 19 | 45 | 41 | +21 | +22 |
| `59_void_pointer_roundtrip` | 11 | 10 | 26 | 24 | +15 | +14 |
| `60_void_pointer_arg` | 17 | 10 | 35 | 23 | +18 | +13 |
| `61_cast_short_int_pointer` | 12 | 12 | 26 | 25 | +14 | +13 |
| `62_cast_struct_int_pointer` | 16 | 14 | 30 | 28 | +14 | +14 |
| `63_bitfield_read` | 33 | 23 | 45 | 35 | +12 | +12 |
| `64_bitfield_update` | 47 | 34 | 77 | 58 | +30 | +24 |
| `65_bitfield_mixed_width` | 41 | 29 | 57 | 44 | +16 | +15 |
| `66_global_array_init` | 18 | 14 | 35 | 26 | +17 | +12 |
| `67_global_struct_init` | 12 | 8 | 27 | 22 | +15 | +14 |
| `68_global_pointer_init` | 7 | 5 | 20 | 19 | +13 | +14 |
| `69_numeric_casts_sign` | 15 | 14 | 28 | 27 | +13 | +13 |
| `70_numeric_casts_unsigned` | 14 | 14 | 25 | 25 | +11 | +11 |
| `71_numeric_truncation` | 17 | 13 | 28 | 26 | +11 | +13 |
| `72_goto_labels` | 54 | 32 | 103 | 61 | +49 | +29 |
| `73_compound_inc_comma` | 21 | 3 | 48 | 18 | +27 | +15 |
| `74_pointer_int_roundtrip` | 13 | 10 | 26 | 24 | +13 | +14 |
| `75_pointer_unsigned_roundtrip` | 12 | 10 | 26 | 24 | +14 | +14 |
| `76_cast_byte_arith_to_int` | 18 | 18 | 34 | 32 | +16 | +14 |
| `77_void_pointer_return` | 26 | 16 | 44 | 31 | +18 | +15 |
| `78_function_pointer_cast` | 19 | 13 | 40 | 34 | +21 | +21 |
| `79_chained_numeric_cast` | 13 | 9 | 26 | 26 | +13 | +17 |
| `80_global_nested_struct_init` | 15 | 12 | 31 | 24 | +16 | +12 |
| `81_global_struct_array_init` | 21 | 16 | 39 | 28 | +18 | +12 |
| `82_global_pointer_to_array_element` | 11 | 9 | 32 | 27 | +21 | +18 |
| `83_global_pointer_table` | 15 | 13 | 30 | 25 | +15 | +12 |
| `84_global_char_array_init` | 15 | 12 | 31 | 24 | +16 | +12 |
| `85_local_array_init` | 23 | 12 | 37 | 18 | +14 | +6 |
| `86_local_struct_init` | 15 | 15 | 27 | 18 | +12 | +3 |
| `87_local_nested_struct_init` | 23 | 12 | 37 | 18 | +14 | +6 |
| `88_local_struct_array_init` | 23 | 12 | 37 | 18 | +14 | +6 |
| `89_local_char_array_string_init` | 23 | 23 | 33 | 33 | +10 | +10 |
| `90_local_union_init` | 11 | 11 | 23 | 18 | +12 | +7 |
| `91_typedef_struct_pointer` | 20 | 14 | 39 | 28 | +19 | +14 |
| `92_typedef_function_pointer` | 29 | 23 | 53 | 47 | +24 | +24 |
| `93_enum_expressions` | 6 | 3 | 21 | 17 | +15 | +14 |
| `94_sizeof_types` | 7 | 7 | 19 | 19 | +12 | +12 |
| `95_static_local_aggregate` | 57 | 45 | 93 | 57 | +36 | +12 |
| `96_const_char_pointer` | 13 | 13 | 38 | 31 | +25 | +18 |
| `97_global_designated_struct_init` | 13 | 9 | 28 | 23 | +15 | +14 |
| `98_global_designated_array_init` | 16 | 13 | 32 | 25 | +16 | +12 |
| `99_partial_nested_init` | 16 | 13 | 32 | 25 | +16 | +12 |
| `100_local_multi_array` | 29 | 29 | 45 | 18 | +16 | -11 |
| `101_multi_array_parameter` | 59 | 49 | 110 | 85 | +51 | +36 |
| `102_global_multi_array_parameter` | 21 | 14 | 47 | 37 | +26 | +23 |
| `103_local_partial_array_init` | 30 | 30 | 39 | 18 | +9 | -12 |
| `104_local_partial_struct_init` | 22 | 22 | 31 | 18 | +9 | -4 |
| `105_global_byte_buffer_dump` | 68 | 51 | 144 | 116 | +76 | +65 |
| `106_global_int_array_dump` | 61 | 49 | 133 | 87 | +72 | +38 |
| `107_struct_array_memory_dump` | 78 | 58 | 164 | 93 | +86 | +35 |
| `108_big_struct_copy_dump` | 30 | 26 | 95 | 88 | +65 | +62 |
| `109_sort_bytes_memory_dump` | 430 | 407 | 931 | 840 | +501 | +433 |
| `110_multi_array_memory_dump` | 107 | 74 | 249 | 129 | +142 | +55 |
| `111_strlen_cases` | 111 | 95 | 197 | 158 | +86 | +63 |
| `112_strcmp_cases` | 174 | 151 | 315 | 203 | +141 | +52 |
| `113_memmove_overlap` | 105 | 85 | 212 | 137 | +107 | +52 |
| `114_atoi_decimal` | 192 | 163 | 334 | 210 | +142 | +47 |
| `115_find_in_table` | 115 | 85 | 205 | 142 | +90 | +57 |
| `116_tiny_tokenizer` | 288 | 135 | 508 | 359 | +220 | +224 |
| `117_long_long_return_low_high` | 23 | 7 | 34 | 26 | +11 | +19 |
| `118_long_long_arg_low_high` | 22 | 7 | 36 | 20 | +14 | +13 |
| `119_long_long_add_carry` | 27 | 3 | 37 | 18 | +10 | +15 |
| `120_long_long_memory_words` | 18 | 8 | 33 | 27 | +15 | +19 |
| `121_long_long_compare_unsigned` | 26 | 4 | 33 | 18 | +7 | +14 |
| `122_long_long_runtime_add` | 29 | 11 | 41 | 31 | +12 | +20 |
| `123_long_long_arg_runtime` | 34 | 11 | 50 | 25 | +16 | +14 |
| `124_long_long_memory_runtime` | 35 | 14 | 53 | 36 | +18 | +22 |
| `125_varargs_sum` | 88 | 67 | 172 | 162 | +84 | +95 |
| `126_long_long_sub_borrow` | 58 | 23 | 68 | 51 | +10 | +28 |
| `127_long_long_bitwise` | 154 | 75 | 234 | 125 | +80 | +50 |
| `128_long_long_negate` | 130 | 56 | 161 | 131 | +31 | +75 |
| `129_long_long_compare_signed` | 203 | 77 | 318 | 193 | +115 | +116 |
| `130_bitwise_complement` | 61 | 55 | 79 | 66 | +18 | +11 |
| `131_long_long_spill_across_call` | 309 | 132 | 375 | 265 | +66 | +133 |
| `132_long_long_multiply` | 343 | 178 | 466 | 280 | +123 | +102 |
| `133_long_long_shift` | 433 | 261 | 814 | 553 | +381 | +292 |
| `134_long_long_divide` | 636 | 526 | 567 | 529 | -69 | +3 |
| `135_long_long_divide_signed` | 827 | 717 | 751 | 704 | -76 | -13 |
| `136_struct_copy_in_call` | 73 | 66 | 155 | 129 | +82 | +63 |
| `137_long_long_divide_wide` | 7377 | 7315 | 4664 | 4629 | -2713 | -2686 |
| `138_long_long_divide_by_zero` | 26 | 17 | 30 | 26 | +4 | +9 |
| `139_long_long_zero_in_call` | 73 | 46 | 98 | 64 | +25 | +18 |
| `140_float_param_return` | 43 | 36 | 55 | 46 | +12 | +10 |
| `141_float_arith` | 84 | 82 | 95 | 94 | +11 | +12 |
| `142_double_const_init` | 150 | 89 | 175 | 103 | +25 | +14 |
| `143_fixed_q16_16` | 175 | 168 | 509 | 494 | +334 | +326 |
| `144_fixed_mulfx` | 83 | 46 | 269 | 188 | +186 | +142 |
| `145_fixed_mulfx_unsigned` | 18 | 7 | 55 | 40 | +37 | +33 |
| `146_fixed_divfx` | 1333 | 1332 | 3732 | 3689 | +2399 | +2357 |
| `147_fixed_divfx_by_zero` | 20 | 20 | 46 | 37 | +26 | +17 |
| `148_fixed_divfx_operands` | 456 | 455 | 1365 | 1335 | +909 | +880 |
| `149_float_bits` | 798 | 569 | 791 | 591 | -7 | +22 |
| `150_float_compare` | 2593 | 1543 | 2543 | 1556 | -50 | +13 |
| `151_float_convert` | 5100 | 3121 | 2528 | 1637 | -2572 | -1484 |
| `152_double_arith` | 4688 | 2689 | 4735 | 2815 | +47 | +126 |
| `153_float_special` | 3112 | 2016 | 3069 | 2120 | -43 | +104 |
| `154_float_abi` | 5124 | 3339 | 5212 | 3462 | +88 | +123 |
| `155_char_struct_copy` | 79 | 60 | 163 | 134 | +84 | +74 |
| `156_char_struct_arg` | 135 | 117 | 234 | 207 | +99 | +90 |
| `157_short_struct_copy_arg` | 97 | 83 | 190 | 173 | +93 | +90 |
| `158_memcpy_helper_copy` | 1315 | 1227 | 2612 | 1964 | +1297 | +737 |
| `159_memcpy_helper_arg` | 475 | 467 | 832 | 780 | +357 | +313 |
| `160_cast_narrow` | 84 | 64 | 110 | 87 | +26 | +23 |
| `161_softfloat_vectors` | 200112 | 118475 | 210800 | 131533 | +10688 | +13058 |
| `162_const64` | 447 | 142 | 497 | 194 | +50 | +52 |
| `163_switch64` | 359 | 305 | 334 | 251 | -25 | -54 |
| `164_mul_wide` | 548 | 397 | 1011 | 630 | +463 | +233 |
| `165_leaf_more_variables_than_registers` | 218 | 176 | 535 | 280 | +317 | +104 |
| `166_volatile_declared_to_mini_opt` | 39 | 31 | 69 | 53 | +30 | +22 |
| `167_const_declared_to_mini_opt` | 459 | 275 | 733 | 497 | +274 | +222 |
| `168_softfloat_call_args` | 339 | 337 | 405 | 384 | +66 | +47 |
| `169_float_unary_minus` | 226 | 179 | 262 | 208 | +36 | +29 |
| `170_long_long_sum_of_products` | 701 | 338 | 920 | 618 | +219 | +280 |
| `171_mini_ext_intrinsics` | 89 | 65 | 134 | 118 | +45 | +53 |
| `172_mini_rop_intrinsics` | 84 | 54 | 165 | 161 | +81 | +107 |
| `173_mini_pragma_leaf_intrinsics` | 53 | 15 | 90 | 87 | +37 | +72 |
| `174_c99_for_decl_mixed_inline` | 116 | 77 | 246 | 191 | +130 | +114 |
| `175_c11_anonymous_union_struct` | 41 | 36 | 55 | 55 | +14 | +19 |
| `176_double_div_int_expr_spill` | 1572 | 963 | 1584 | 984 | +12 | +21 |
| `177_pragma_pack` | 219 | 193 | 240 | 226 | +21 | +33 |
| `178_double_zero_vs_denormal` | 350 | 202 | 373 | 225 | +23 | +23 |
| `179_pointer_signedness` | 81 | 71 | 144 | 118 | +63 | +47 |
| `180_narrow_from_64` | 893 | 867 | 925 | 921 | +32 | +54 |
| `181_local_aggregate_nonconst_init` | 1023 | 672 | 1056 | 695 | +33 | +23 |
| `182_pointer_to_const_array` | 170 | 116 | 334 | 205 | +164 | +89 |
| `183_pragma_pack_8` | 1267 | 913 | 1296 | 918 | +29 | +5 |
| `184_designated_init` | 160 | 160 | 215 | 159 | +55 | -1 |
| `185_compound_literal` | 240 | 207 | 314 | 288 | +74 | +81 |
| **Total** | 251277 | 155904 | 270222 | 176168 | +18945 | +20264 |
