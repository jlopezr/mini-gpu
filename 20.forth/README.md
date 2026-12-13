# MiniForth: un Forth sobre la consola serie

Un Forth que corre en la MiniCPU y se usa por la consola del monitor, con
intérprete y compilador. Es el primer programa del repositorio que **hace algo
distinto según lo que escribas** y el primero que **aprende palabras nuevas**;
existe porque la [19](../19.fpga-cpu-hdmi-ls) le dio a la CPU dos cosas que
hacían falta: un puerto serie y las llamadas indirectas.

```text
MiniForth
ok> 2 3 + .
5
ok> : cuad dup * ;
ok> : cuarta cuad cuad ;
ok> 3 cuarta .
81
ok> words
CUARTA CUAD BYE RECURSE EXIT ." DECIMAL ... OVER SWAP DROP DUP / * - +
ok> bye
adios
```

## Las dos mitades

Un Forth son un intérprete de texto y un compilador, y aquí están las dos. Lo
interesante es que **son el mismo bucle**: la única diferencia es una variable,
`STATE`, que dice si la palabra encontrada se ejecuta o se anota.

```asm
found:
    LOAD  R14, R11, 12          ; flags
    ANDI  R15, R14, 1           ; ¿inmediata?
    BNE   R15, R0, execute_it
    BEQ   R2, R0, execute_it    ; STATE = 0: ejecutar
    STORE R11, R16, 0           ; compilar: anotar la entrada
```

Esas cinco instrucciones son todo el compilador. El resto —`:`, `;`, `LIT`— son
tres palabras cortas.

**Y sigue siendo un intérprete.** Lo que `:` produce no es código máquina: es
una lista de punteros a entradas del diccionario, y hace falta un segundo
intérprete —el *interno*, en `run_colon`— para recorrerla. Por eso Forth se
llama interpretado aunque tenga compilador, y por eso «compilar» aquí significa
algo mucho más modesto que en C: la palabra estándar es literalmente
`COMPILE,`, y lo único que hace es añadir una referencia.

**El control de flujo sale del mismo mecanismo**, y eso es lo bonito: `IF`,
`THEN`, `BEGIN`… no son sintaxis. Son palabras inmediatas que, al ejecutarse en
modo compilación, emiten saltos. El intérprete no sabe que existen.

Un salto hacia adelante no conoce su destino cuando se emite, así que `IF` deja
un **hueco** y apunta su dirección; `THEN` lo rellena con donde hemos llegado.
Las direcciones pendientes se guardan en la **pila de datos**, como en Forth de
verdad — por eso dejar basura en la pila dentro de una definición descuadra el
control de flujo, que es un clásico del lenguaje.

```text
ok> : signo dup 0 < if drop -1 else 0 > if 1 else 0 then then . ;
ok> -7 signo
-1
ok> : fact 1 1052672 ! begin dup 1 > while dup 1052672 @ * 1052672 ! 1 - repeat drop 1052672 @ . ;
ok> 10 fact
3628800
```

| Palabra                    | Efecto                                               |
|----------------------------|------------------------------------------------------|
| `:` `;`                    | Definen una palabra nueva                            |
| `IF` `ELSE` `THEN`         | Condicional                                          |
| `BEGIN` `UNTIL`            | Bucle que sale cuando la condición es cierta         |
| `BEGIN` `WHILE` `REPEAT`   | Bucle con salida por el medio                        |
| `BEGIN` `AGAIN`            | Bucle sin salida                                     |
| `CREATE` `DOES>`           | Definen palabras que definen palabras                |
| `,` `ALLOT` `CELLS`        | Reservan y rellenan la zona de datos                 |
| `WORDS`                    | Lista el diccionario, de lo más nuevo a lo más viejo |
| `+` `-` `*` `/`            | Aritmética sobre los dos de arriba                   |
| `DUP` `DROP` `SWAP` `OVER` | Manipulación de pila                                 |
| `NEGATE`                   | Cambia el signo del de arriba                        |
| `ROT` `NIP` `TUCK` `PICK`  | Alcanzan más abajo en la pila                        |
| `2DUP` `2DROP` `DEPTH`     | De dos en dos, y cuántos hay                         |
| `MOD` `ABS` `MIN` `MAX`    | Más aritmética; también `1+` y `1-`                  |
| `AND` `OR` `XOR` `INVERT`  | Lógica bit a bit; también `0=` y `0<`                |
| `EMIT` `SPACE` `."`        | Escriben caracteres y texto                          |
| `HEX` `DECIMAL`            | Cambian la base                                      |
| `EXIT` `RECURSE`           | Salir antes; llamarse a sí misma                     |
| `.`                        | Saca el de arriba y lo imprime                       |
| `.S`                       | Enseña la pila entera sin tocarla                    |
| `=` `<` `>`                | Comparan y dejan −1 (cierto) o 0 (falso)             |
| `@` `!`                    | `dir @` lee memoria; `valor dir !` escribe           |
| `CR`                       | Salto de línea                                       |
| `(` ... `)` y `\`          | Comentarios, dentro de una línea                     |
| `BYE`                      | Para la CPU                                          |

Mayúsculas y minúsculas dan igual: `dup` y `DUP` son la misma palabra.

## Las tres decisiones que dan forma al programa

**Los nombres se guardan enteros, como en los Forth clásicos.** Cada entrada del
diccionario es el nombre, el enlace a la anterior, las flags y el código:

```text
"CUARTA\0" + relleno | enlace | flags | código | cuerpo...
                     ^ la entrada apunta aquí
```

El nombre va delante para que el código y el cuerpo queden a distancia fija sea
cual sea su longitud, que se guarda en las flags. Buscar compara primero la
longitud, y solo si coincide las letras una a una.

**Una palabra no se puede encontrar mientras se define.** `:` le pone el bit
`SMUDGE` y `;` se lo quita. Por eso `: dup dup * ;` usa el `DUP` anterior en vez
de llamarse sin fin, y para la recursión está `RECURSE`.
**`JALR` es lo que hace posible el programa.** El intérprete no puede saber a
qué código saltar hasta que ha buscado la palabra: el destino sale de una tabla
en memoria. Sin salto indirecto habría que poner una cadena de comparaciones,
una por palabra, y el diccionario dejaría de ser datos para convertirse en
código. Es el primer programa del repositorio que *necesita*
[las llamadas de la 19](../19.fpga-cpu-hdmi-ls/docs/llamadas.md).

**La división por cero se comprueba antes de dividir.** En esta CPU `DIV` con
divisor cero es un error terminal: para la máquina con código `0x04`. Un
intérprete que lo permitiera se mataría a sí mismo con un `1 0 /`, y la sesión
se acabaría ahí. Lo mismo con la pila: cada palabra comprueba que hay bastante
antes de tocar nada, porque un `+` con la pila vacía leería memoria de cualquier
sitio y el error aparecería mucho más tarde y en otro lado.

## Las dos pilas

**La de datos** es la de Forth: la que `DUP` duplica y `+` consume. Vive en
`0x00100000`.

**La de retorno** vive en `0x00103000` y guarda punteros del intérprete interno.
Hace falta exactamente en un sitio —`inner_call`— y por una razón concreta: una
definición llama a otras que llaman a otras, y **la profundidad depende de lo
que escriba el usuario**, no de lo que escribiera quien programó el intérprete.
Con `: b a a ;` y `: c b b ;` ya no se puede repartir un registro por nivel.

Las rutinas nativas, en cambio, siguen devolviendo por registros de enlace
repartidos a mano, y llegan a cuatro niveles:

```text
main (R31) -> palabra (R28) -> print_num (R29) -> emit (R30)
```

Eso funciona porque esa profundidad sí se conoce al escribir el programa. Pero
obliga a que quien llama conozca los registros que usa el llamado, y ya costó un
fallo: `.S` llevaba su cursor en R11, que es un temporal de `print_num`, así que
la primera cifra impresa lo destruía y el bucle se quedaba recorriendo memoria
para siempre. Ver
[`docs/llamadas.md`](../19.fpga-cpu-hdmi-ls/docs/llamadas.md) de la 19.

### `R0` es el cero, y `R3` es `BASE`

Era al revés: `R0` guardaba `BASE` y había que reservar `R3` y un `MOVI` para
tener un cero con el que comparar, porque en la MiniISA v0.1 `R0` es un registro
general. Desde que
[`21.fpga-cpu-hdmi-alu`](../21.fpga-cpu-hdmi-alu) lo cablea a cero, el cero sale
gratis y los dos registros se intercambian. Son 58 usos de `R0` como cero y 8 de
`R3` como `BASE`, y el `MOVI` sobra.

**El programa sigue corriendo en la 19**, que es donde está el bitstream con
puerto serie. No depende de que las escrituras a `R0` se descarten: depende de
no escribirlo nunca, y eso vale en cualquier versión, porque el reset deja el
banco a cero. Es la diferencia entre una disciplina compatible hacia atrás y una
dependencia de la ISA nueva.

## Qué pasa cuando algo falla dentro de un `:`

Se deshace la definición a medias: `HERE` vuelve al principio de la cabecera y
`HEAD` al enlace anterior. Sin eso quedaría en la lista una entrada cuyo cuerpo
**no termina en cero**, y la próxima vez que alguien la invocara el intérprete
interno se iría a recorrer memoria. Es el `SMUDGE` de los Forth de verdad, en
versión pobre.

## Qué errores atrapa

Ninguno de estos para la CPU: sale un mensaje, se descarta la línea, se vacía la
pila de datos y, si había una definición a medias, se deshace.

| Mensaje                         | Cuándo                                                     |
|---------------------------------|------------------------------------------------------------|
| `pila vacia`                    | Faltan valores, o `PICK` con un número negativo            |
| `pila llena`                    | Más de 1022 valores                                        |
| `pila de retorno llena`         | Más de 1023 llamadas anidadas: una recursión sin fin     |
| `control de flujo descuadrado`  | `IF` sin `THEN`, `BEGIN` sin cerrar, `IF` ... `UNTIL`      |
| `solo dentro de :`              | `;`, `DOES>`, `IF`... tecleados sueltos                    |
| `does> sin create`              | La última palabra no la hizo `CREATE`                      |
| `direccion sin alinear`         | `@` o `!` sobre una dirección que no es múltiplo de 4       |
| `direccion fuera de memoria`    | `@` o `!` más allá de los 32 MiB                              |
| `registro mmio inexistente`     | `@` o `!` sobre un registro que la 19 no tiene             |
| `valor no valido para video`    | Base de framebuffer sin alinear a 16, o modo 3             |
| `memoria protegida`             | `!` sobre el programa, la pila de retorno o el diccionario |
| `diccionario lleno`             | `HERE` llegaría a los 2 MiB, o `ALLOT` negativo de más      |
| `interrumpido`                  | Se pulsó ESC mientras algo corría                         |

El control de flujo se comprueba porque cada dirección pendiente va a la pila con
una etiqueta que dice si es un hueco o el destino de un bucle, y porque `;` exige
la misma altura de pila que había en `:`.

**Qué se puede escribir del diccionario**: la zona de datos de las palabras hechas
con `CREATE`, con lo que variables y arrays funcionan. Las cabeceras y los
cuerpos de las definiciones, no.

**ESC corta un bucle o una recursión.** Se mira la cola de entrada en cada salto y
en cada llamada, sin sacar lo que haya. Por eso solo funciona si el ESC es lo
primero que espera: si antes se ha tecleado otra cosa, no se ve y hay que
reiniciar.

## Palabras que definen palabras

`CREATE` hace una cabecera con el nombre que viene detrás; la palabra resultante
apila la dirección de su zona de datos, que empieza justo detrás. Con `,` se
meten valores ahí y con `ALLOT` se reserva sitio.

`DOES>` es lo que lo convierte en un mecanismo. Va dentro de una definición y la
parte en dos:

```forth
: CONSTANT  CREATE , DOES> @ ;
\           ^^^^^^^^        lo que pasa al DEFINIR
\                      ^^   lo que hace la palabra DEFINIDA
```

**Y eso significa que `CONSTANT` y `VARIABLE` no son parte de este programa: se
escriben en Forth, desde la consola.**

```text
ok> : constant create , does> @ ;
ok> 5 constant cinco
ok> cinco cinco + .
10
ok> : variable create 0 , ;
ok> variable v
ok> 7 v ! v @ .
7
ok> : array create cells allot does> swap cells + ;
ok> 5 array v
ok> 11 0 v !  22 1 v !
ok> 0 v @ . 1 v @ .
11
22
```

En casi cualquier otro lenguaje, `def`, `const` o `class` son palabras que el
compilador conoce y tú no puedes añadir. Aquí el mecanismo de definir está
abierto.

La implementación tiene un detalle bonito: **`DOES>` no es inmediata**, se
compila como una palabra normal. Cuando `CONSTANT` se ejecuta y llega a ella, el
puntero del intérprete interno apunta ya a lo que la sigue —el `@`—, así que
basta con guardarlo en el campo de código de la palabra recién creada y terminar
la definición ahí. Cuatro instrucciones.

## Qué le falta para ser un Forth de verdad

**`>R` `R@` `R>`** y, sobre ellos, **`DO` `LOOP` `I`.** La pila de retorno la usa
el intérprete interno para sus punteros, y mezclarlas requiere cuidado.

**Entrada y texto.** `KEY`, `CHAR`, `S"`, `TYPE`.

**`VARIABLE` y `CONSTANT` de fábrica**, `/MOD`, `*/`, `ROLL`, `BASE`.

**Y lo estructural**: `'`, `EXECUTE`, `POSTPONE`, `[` `]` `LITERAL`, `IMMEDIATE`,
`FORGET`/`MARKER`, `CATCH`/`THROW` y `EVALUATE`.
## Mapa de memoria

| Dirección | Qué |
|---|---|
| `0x00000000` | El programa, con el diccionario y los mensajes dentro |
| `0x00100000` | Pila de datos, hacia arriba |
| `0x00101000` | Buffer de la línea de entrada, 128 bytes |
| `0x00102000` | Memoria libre, para jugar con `@` y `!` |
| `0x00103000` | Pila de retorno del intérprete interno |
| `0x00104000` | Diccionario en RAM: aquí añade `:` |
| `0x80100000` | Puerto serie: `+0` DATA, `+4` STATUS |

Como `@` y `!` alcanzan los 32 MiB enteros, desde el propio Forth se puede leer
y escribir el framebuffer. `0x01000000` es el buffer frontal.

## Ejecutar

Necesita el bitstream de la [19](../19.fpga-cpu-hdmi-ls), que es el único con
puerto serie:

```powershell
tools\run-board.ps1 --prototype 19 --program forth.asm --interactive
```

(`run-board` resuelve el prototipo y busca `forth.asm` en todo el repo, así que
funciona desde cualquier directorio.)

ESC corta lo que se esté ejecutando y Ctrl+] sale de la consola. Sin terminal, desde un script:

```powershell
..\.venv\Scripts\python.exe monitor.py send "2 3 + .`n" --port COM3
```

## Verificación

```powershell
..\.venv\Scripts\python.exe -m unittest test_forth -v
```

Ciento veintitrés pruebas que ejecutan el intérprete **de verdad** sobre el simulador
funcional, metiéndole líneas por la cola de entrada y comprobando lo que
contesta. No hay placa de por medio: `SerialDevice` de
[`2.cpu-sim-func`](../2.cpu-sim-func) es el mismo dispositivo que
`serial_port.v`, así que lo que se prueba es el programa.

Las pruebas cubren lo que se rompe de verdad: el orden de los operandos
(`10 3 -` es 7, no −7), el cero —que no pasa por el bucle de dígitos y tiene su
propio camino—, que `.S` no toca la pila, que la línea se abandona entera tras
un error, y que una división por cero no mata la sesión.

También cubren `CREATE`/`DOES>`, el control de flujo, el compilador —una
definición no se ejecuta al definirla, los números van con `LIT`, redefinir no
cambia las palabras que ya usaban la anterior y un error dentro de `:` la
deshace— y los nombres largos.
**Tres de las pruebas empezaron mal escritas**, y merece la pena saberlo: daba
por hecho que `1 2 swap drop` deja 1 —deja 2—, que un `-` suelto sería «palabra
desconocida» —es la resta, con la pila vacía— y que el error imprimiría el
nombre en mayúscula. Las tres eran expectativas equivocadas mías, no fallos del
intérprete; las otras tres sí eran bugs.
