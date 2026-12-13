`default_nettype none

/*
 * Minimal UART monitor protocol.
 *
 * Requests and responses:
 *   01             (PING)        -> 81
 *   02             (GET_VERSION) -> 82 MAJOR MINOR
 *   10 A3 A2 A1 A0 DD          (WRITE_BYTE)  -> 90 (or ff)
 *   11 A3 A2 A1 A0             (READ_BYTE)   -> 91 DD (or ff)
 *   12 A3 A2 A1 A0             (READ_WORD)   -> 92 D0 D1 D2 D3 (or ff)
 *   13 A3 A2 A1 A0 D0 D1 D2 D3 (WRITE_WORD)  -> 93 (or ff)
 *   20 A3 A2 A1 A0 LL LL DD... (WRITE_BLOCK) -> a0 (or ff)
 *   21 A3 A2 A1 A0 LL LL       (READ_BLOCK)  -> a1 DD... (or ff)
 *   30             (RUN)         -> b0 (or ff)
 *   31             (HALT)        -> b1
 *   32             (STEP)        -> b2 (or ff)
 *   33             (GET_STATUS)  -> b3 FLAGS ERROR PC3 PC2 PC1 PC0
 *   34 RR          (READ_REG)    -> b4 D3 D2 D1 D0 (or ff)
 *   35             (RESET_CPU)   -> b5
 *   38 LL DD...    (SEND_BYTES)  -> b8 NN     NN aceptados, puede ser < LL
 *   39 MM          (RECV_BYTES)  -> b9 NN DD... NN <= MM, puede ser 0
 *   3b NN W0..     (INPUT_EVENTS)   -> bb FF     NN palabras de 4 bytes (LE)
 *   3c PP          (INPUT_PRESENCE) -> bc FF     PP: bit0 teclado, bit1 raton *   any other command            -> ff
 *
 * SEND_BYTES y RECV_BYTES son el puerto serie de la CPU, y SOLO existen con
 * HAS_SERIAL = 1. Funcionan con la CPU EN MARCHA, porque no tocan la SDRAM.
 * `NN` es el control de flujo: el que devuelve SEND_BYTES dice cuantos cupieron
 * en la cola, y el resto se reenvia.
 *
 * INPUT_EVENTS e INPUT_PRESENCE alimentan el bloque INPUT (teclado y raton,
 * mmio.md §25) con eventos ya formados por el PC, y SOLO existen con
 * HAS_INPUT = 1. Tampoco tocan la SDRAM. Cada palabra de evento son 4 bytes en
 * little-endian, como los datos de WRITE_WORD. `FF` es en las dos respuestas el
 * numero de huecos libres de la FIFO DESPUES de aplicar el comando: el control
 * de flujo del PC. Como SEND_BYTES, INPUT_EVENTS consume SIEMPRE las N palabras
 * aunque la FIFO se llene --las que no caben se pierden con OVERFLOW, que es lo
 * que manda el contrato--: si se cortara a medias, los bytes que quedan en el
 * cable se leerian como comandos y el enlace se desincronizaria. N = 0 es legal
 * y sirve de sondeo de los huecos libres.
 *
 * ---------------------------------------------------------------------------
 * FICHERO UNICO. Este monitor es COPIA IDENTICA en las doce carpetas que hablan
 * el protocolo: 6, 10, 12, 14, 16, 17, 18, 19, 21, 22, 29 y 30. Todo lo que
 * distingue a un prototipo de otro --version, tamano de RAM, ventanas MMIO, si
 * tiene puerto serie o INPUT-- entra por parametro desde su `top.v`, que es
 * donde vive el razonamiento de ese prototipo. Antes habia diez ficheros
 * parecidos, y "parecidos" es justo lo que hace que un arreglo se aplique en
 * nueve.
 *
 * Lo comprueba `t.tests/test_monitor_port.py`: si dos copias dejan de ser
 * identicas, falla.
 *
 * TRES JUEGOS DE COMANDOS, y el mayor de la version dice cual: 3 es el juego
 * base (13 comandos), 4 es base + serie (15) y 5 es base + serie + INPUT (17).
 * El menor es el numero de carpeta. Los puertos y los estados de lo que una
 * carpeta no tiene (HAS_SERIAL / HAS_INPUT = 0) los elimina la sintesis, y esos
 * comandos contestan `ff` como cualquier desconocido: por eso anadir INPUT no
 * cambia el protocolo de las carpetas que no lo tienen, y su mayor no sube.
 * ---------------------------------------------------------------------------
 *
 * Addresses and lengths are transferred most-significant byte first. READ_BLOCK
 * lengths must be between 1 and 256 bytes (its response lives in a BRAM).
 * Desde protocolo 6 WRITE_BLOCK acepta 1..65535 bytes: sus datos entran y se
 * escriben en streaming, sin reservar ese tamaño en FPGA. The memory reports
 * invalid ranges.
 * The host must wait for the complete response before sending another command.
 *
 * READ_WORD devuelve los cuatro bytes en little-endian y EXIGE la direccion
 * alineada a 4. Existe porque un registro MMIO de 32 bits leido con cuatro
 * READ_BYTE puede salir PARTIDO: entre el primero y el cuarto pasa cerca de un
 * milisegundo de serie, y hay registros que siguen vivos con el nucleo parado
 * --frame_count avanza con el scanout. Una transaccion de bus ya produce la
 * palabra entera, asi que READ_WORD es atomico POR CONSTRUCCION.
 * Ver docs/unificacion-mmio.md fase 3.4.
 *
 * WRITE_WORD es su simetrico y llegó despues, con los mismos cuatro bytes en
 * little-endian y la misma exigencia de alineamiento. El desgarro que evita no
 * es hipotetico:
 *
 *   - FB_FRONT lo lee el scanout, que cuelga de `reset` y no de `core_reset`,
 *     asi que sigue vivo con el nucleo parado. Escrito con cuatro WRITE_BYTE,
 *     durante casi un milisegundo el puntero es mitad viejo y mitad nuevo, y
 *     el frame sale de una direccion que nadie pidio.
 *   - HALT_AT es peor: en video_registers.v CUALQUIER escritura reinicia
 *     swap_count y rearma la alarma con el valor ya mezclado. Byte a byte eso
 *     pasa cuatro veces y con valores intermedios, asi que un intercambio que
 *     caiga entre dos bytes puede parar la CPU en una cuenta que no se pidio.
 *
 * Lo que WRITE_WORD NO arregla es la velocidad de WRITE_BLOCK. Medido en placa:
 * una ida y vuelta cuesta 16 ms fijos por el latency timer del FTDI --un PING
 * de dos bytes tarda lo mismo que un bloque de 256-- y WRITE_BLOCK ya manda sus
 * 256 bytes en UN viaje. Lo que si baja es escribir un registro suelto: de
 * cuatro viajes a uno.
 */
module monitor #(
    // Version que contesta GET_VERSION. MAYOR = juego de comandos, MENOR =
    // numero de carpeta. El porque de cada valor se explica donde se instancia:
    // es razonamiento de cada prototipo, no de este fichero.
    //
    // Los defaults son CENTINELAS, no valores plausibles: menor 0 no es ninguna
    // carpeta, asi que una placa que conteste `x.0` esta diciendo que su `top`
    // se olvido del parametro. Un default plausible convertiria ese olvido en
    // una placa que miente sobre quien es.
    parameter [7:0] VERSION_MAJOR = 8'd1,
    parameter [7:0] VERSION_MINOR = 8'd0,

    // 1 si este prototipo tiene puerto serie de CPU (SEND_BYTES/RECV_BYTES).
    // Con 0 los dos comandos contestan `ff` como cualquier otro desconocido, y
    // la sintesis se lleva por delante sus estados y sus puertos.
    parameter HAS_SERIAL = 0,

    // 1 si este prototipo tiene el bloque INPUT (INPUT_EVENTS/INPUT_PRESENCE).
    // Con 0 los dos comandos contestan `ff` y la sintesis se lleva por delante
    // sus estados y sus puertos, igual que con HAS_SERIAL.
    parameter HAS_INPUT = 0,

    // Primer byte que ya NO es RAM. 32 KiB en la 6, 128 KiB de BRAM en la 12,
    // 32 MiB de SDRAM en las demas.
    //
    // El default es CERO --ninguna RAM-- por la misma razon que el de la
    // version: un `top` que se olvide del parametro rechaza todos los bloques
    // en el primer comando, en vez de aceptar callado un mapa que no es el suyo.
    parameter [32:0] RAM_END = 33'h0_0000_0000

) (
    input clk,
    input reset,
    input [7:0] rx_data,
    input rx_strobe,
    // El adaptador UART solo avanza su FIFO cuando la FSM puede consumir el
    // byte. Sin este ready, un byte recibido mientras se espera a SDRAM se
    // perderia y desincronizaria un WRITE_BLOCK largo.
    output wire rx_ready,
    output reg [7:0] tx_data,
    output reg tx_strobe,
    input tx_ready,
    output reg [31:0] mem_address,
    output reg [7:0] mem_write_data,
    output reg mem_write_enable,
    // La escritura de 32 bits, al LADO de la de byte y no en su lugar, por la
    // misma razon que `mem_read_word`: ensanchar `mem_write_data` truncaria en
    // silencio en los bancos que lo declaran de 8 bits. `mem_write_word_enable`
    // es un pulso de un ciclo como los otros dos enables, y nunca coincide con
    // ellos.
    output reg [31:0] mem_write_word,
    output reg mem_write_word_enable,
    output reg [127:0] mem_write_line,
    output reg mem_write_line_enable,
    output reg mem_read_enable,
    input [7:0] mem_read_data,
    // La MISMA lectura sin trocear, para READ_WORD. Va al lado y no en lugar de
    // mem_read_data: ensanchar el puerto de byte truncaria en silencio en los
    // bancos que lo declaran de 8 bits.
    input [31:0] mem_read_word,
    input mem_ready,
    input mem_error,

    output reg cpu_run_request,
    output reg cpu_halt_request,
    output reg cpu_step_request,
    output reg cpu_reset_request,
    input cpu_halted,
    input cpu_error,
    input [7:0] cpu_error_code,
    input [31:0] cpu_pc,
    output reg [4:0] cpu_debug_register_address,
    input [31:0] cpu_debug_register_data,

    // Puerto serie de la CPU. El monitor solo desencapsula: mete en la cola de
    // entrada lo que trae SEND_BYTES y saca de la de salida lo que pide
    // RECV_BYTES. Ni un pin ni un baudio propio; ver serial_port.v.
    //
    // Los puertos existen SIEMPRE, tambien con HAS_SERIAL = 0. Ponerlos dentro
    // de un `generate` haria que la lista de puertos dependiera de un
    // parametro, y entonces el fichero ya no seria uno: cada `top` tendria que
    // saber cual de las dos formas esta instanciando. Un `top` sin serie ata
    // las entradas a cero y deja las salidas al aire, y la sintesis se lo lleva
    // todo por delante.
    output reg serial_push,
    output reg [7:0] serial_push_data,
    input [7:0] serial_rx_free,
    output reg serial_pop,
    input [7:0] serial_tx_data,
    input [7:0] serial_tx_count,

    // INPUT (teclado y raton). Existen SIEMPRE, como los del serie, y un `top`
    // sin INPUT puede dejarlos sin conectar: con HAS_INPUT = 0 nada los lee.
    // Los eventos salen de uno en uno, ya completos, hacia input_registers.
    output reg input_event_valid,
    output reg [31:0] input_event_word,
    output reg input_presence_write,
    output reg input_presence_keyboard,
    output reg input_presence_mouse,
    input [4:0] input_free_slots,

    output reg [7:0] last_command,
    output busy
);

  localparam [7:0] CMD_PING = 8'h01;
  localparam [7:0] CMD_GET_VERSION = 8'h02;
  localparam [7:0] CMD_WRITE_BYTE = 8'h10;
  localparam [7:0] CMD_READ_BYTE = 8'h11;
  localparam [7:0] CMD_READ_WORD = 8'h12;
  localparam [7:0] CMD_WRITE_WORD = 8'h13;
  localparam [7:0] CMD_WRITE_BLOCK = 8'h20;
  localparam [7:0] CMD_READ_BLOCK = 8'h21;
  localparam [7:0] CMD_RUN = 8'h30;
  localparam [7:0] CMD_HALT = 8'h31;
  localparam [7:0] CMD_STEP = 8'h32;
  localparam [7:0] CMD_GET_STATUS = 8'h33;
  localparam [7:0] CMD_READ_REGISTER = 8'h34;
  localparam [7:0] CMD_RESET_CPU = 8'h35;
  localparam [7:0] CMD_SEND_BYTES = 8'h38;
  localparam [7:0] CMD_RECV_BYTES = 8'h39;
  localparam [7:0] CMD_INPUT_EVENTS = 8'h3b;
  localparam [7:0] CMD_INPUT_PRESENCE = 8'h3c;
  localparam [7:0] RSP_PONG = 8'h81;
  localparam [7:0] RSP_VERSION = 8'h82;
  localparam [7:0] RSP_WRITE_BYTE = 8'h90;
  localparam [7:0] RSP_READ_BYTE = 8'h91;
  localparam [7:0] RSP_READ_WORD = 8'h92;
  localparam [7:0] RSP_WRITE_WORD = 8'h93;
  localparam [7:0] RSP_WRITE_BLOCK = 8'ha0;
  localparam [7:0] RSP_READ_BLOCK = 8'ha1;
  localparam [7:0] RSP_RUN = 8'hb0;
  localparam [7:0] RSP_HALT = 8'hb1;
  localparam [7:0] RSP_STEP = 8'hb2;
  localparam [7:0] RSP_STATUS = 8'hb3;
  localparam [7:0] RSP_READ_REGISTER = 8'hb4;
  localparam [7:0] RSP_RESET_CPU = 8'hb5;
  localparam [7:0] RSP_SEND_BYTES = 8'hb8;
  localparam [7:0] RSP_RECV_BYTES = 8'hb9;
  localparam [7:0] RSP_INPUT_EVENTS = 8'hbb;
  localparam [7:0] RSP_INPUT_PRESENCE = 8'hbc;
  localparam [7:0] RSP_ERROR = 8'hff;

  localparam [5:0] STATE_IDLE = 6'd0;
  localparam [5:0] STATE_WRITE_ADDRESS_HIGH = 6'd1;
  localparam [5:0] STATE_WRITE_ADDRESS_LOW = 6'd2;
  localparam [5:0] STATE_WRITE_DATA = 6'd3;
  localparam [5:0] STATE_WAIT_WRITE = 6'd4;
  localparam [5:0] STATE_READ_ADDRESS_HIGH = 6'd5;
  localparam [5:0] STATE_READ_ADDRESS_LOW = 6'd6;
  localparam [5:0] STATE_WAIT_READ = 6'd7;
  localparam [5:0] STATE_RESPOND = 6'd8;
  localparam [5:0] STATE_WAIT_TX_ACCEPT = 6'd9;
  localparam [5:0] STATE_BLOCK_ADDRESS_HIGH = 6'd10;
  localparam [5:0] STATE_BLOCK_ADDRESS_LOW = 6'd11;
  localparam [5:0] STATE_BLOCK_LENGTH_HIGH = 6'd12;
  localparam [5:0] STATE_BLOCK_LENGTH_LOW = 6'd13;
  localparam [5:0] STATE_BLOCK_WRITE_DATA = 6'd14;
  localparam [5:0] STATE_BLOCK_WAIT_WRITE = 6'd15;
  localparam [5:0] STATE_BLOCK_READ_REQUEST = 6'd16;
  localparam [5:0] STATE_BLOCK_WAIT_READ = 6'd17;
  localparam [5:0] STATE_PREPARE_READ = 6'd18;
  localparam [5:0] STATE_BLOCK_PREPARE_READ = 6'd19;
  localparam [5:0] STATE_WRITE_ADDRESS_2 = 6'd20;
  localparam [5:0] STATE_WRITE_ADDRESS_1 = 6'd21;
  localparam [5:0] STATE_READ_ADDRESS_2 = 6'd22;
  localparam [5:0] STATE_READ_ADDRESS_1 = 6'd23;
  localparam [5:0] STATE_BLOCK_ADDRESS_2 = 6'd24;
  localparam [5:0] STATE_BLOCK_ADDRESS_1 = 6'd25;
  localparam [5:0] STATE_READ_REGISTER_ADDRESS = 6'd26;
  localparam [5:0] STATE_PREPARE_REGISTER = 6'd27;
  localparam [5:0] STATE_WAIT_REGISTER_1 = 6'd28;
  localparam [5:0] STATE_WAIT_REGISTER_2 = 6'd29;
  localparam [5:0] STATE_DECODE_COMMAND = 6'd30;
  // Block range checking is pipelined to keep rx_data off the wide adder path.
  localparam [5:0] STATE_VALIDATE_BLOCK = 6'd31;
  localparam [5:0] STATE_CALCULATE_BLOCK_END = 6'd32;
  // Puerto serie. SEND_BYTES consume SIEMPRE los LL bytes del paquete aunque la
  // cola se llene: si se cortara a medias, los que quedan en el cable se leerian
  // como comandos y el enlace se desincroniza. Lo que se devuelve es cuantos
  // entraron, y con eso el PC reenvia el resto.
  localparam [5:0] STATE_SERIAL_SEND_LENGTH = 6'd33;
  localparam [5:0] STATE_SERIAL_SEND_DATA = 6'd34;
  localparam [5:0] STATE_SERIAL_RECV_MAX = 6'd35;
  localparam [5:0] STATE_SERIAL_RECV_COUNT = 6'd36;
  localparam [5:0] STATE_SERIAL_RECV_DATA = 6'd37;

  localparam [5:0] STATE_BLOCK_SEND_DATA = 6'd38;
  localparam [5:0] STATE_BLOCK_DISCARD = 6'd39;
  // WRITE_WORD comparte los cuatro estados de direccion con WRITE_BYTE --lo
  // unico que los separa es `word_access`, igual que en el lado de lectura-- y
  // solo necesita propios los cuatro bytes de dato. El de ISSUE existe porque
  // las asignaciones son no bloqueantes: en el ciclo en que entra el cuarto
  // byte, `mem_write_word` todavia no lo tiene, asi que levantar ahi el enable
  // escribiria una palabra con el byte alto sin actualizar.
  localparam [5:0] STATE_WRITE_WORD_DATA = 6'd40;
  localparam [5:0] STATE_WRITE_WORD_ISSUE = 6'd41;
  // INPUT. Como SEND_BYTES, INPUT_EVENTS consume siempre las N palabras. Cada
  // palabra se ensambla en `input_event_word` (desplazando, LE) y se emite con un
  // pulso de `input_event_valid`; el ISSUE existe por lo mismo que el de
  // WRITE_WORD: con asignaciones no bloqueantes, en el ciclo del cuarto byte la
  // palabra aun no esta completa. Despues de cada evento hacen falta DOS ciclos
  // antes de mirar `input_free_slots`: uno con `valid` alto y otro para que la
  // cuenta de la FIFO ya refleje el push (SETTLE1 y SETTLE2).
  localparam [5:0] STATE_INPUT_EVENTS_COUNT = 6'd42;
  localparam [5:0] STATE_INPUT_EVENTS_DATA = 6'd43;
  localparam [5:0] STATE_INPUT_EVENT_ISSUE = 6'd44;
  localparam [5:0] STATE_INPUT_SETTLE1 = 6'd45;
  localparam [5:0] STATE_INPUT_SETTLE2 = 6'd46;
  localparam [5:0] STATE_INPUT_PRESENCE_FLAGS = 6'd47;
  // Veredicto del bloque registrado antes de actuar (ver STATE_CHECK_BLOCK).
  localparam [5:0] STATE_CHECK_BLOCK = 6'd48;
  localparam [5:0] STATE_BLOCK_WRITE_SELECT = 6'd49;
  localparam [5:0] STATE_BLOCK_WRITE_LINE_DATA = 6'd50;
  localparam [5:0] STATE_BLOCK_WRITE_LINE_ISSUE = 6'd51;
  localparam [5:0] STATE_BLOCK_WAIT_LINE_WRITE = 6'd52;
  // No se emite a1 hasta saber que TODOS los bytes son validos: ff dentro
  // del payload es un dato legitimo, no un marcador de error. Sin reset del
  // array para permitir inferir RAM; solo se leen los bytes ya capturados.
  reg [7:0] block_read_buffer [0:255];
  // La salida de esa BRAM NO entra en el mux de `response_byte_0`.
  //
  // `response_byte_0` lo escriben una veintena de sitios del FSM, asi que su
  // entrada D es un mux de cuatro niveles de LUT. Colgar ahi la BRAM sumaba
  // sus 5,8 ns de clk-to-q a esos cuatro niveles y salia EL camino critico de
  // las diez carpetas: 9,05 ns en la 6 y 9,69 en la 10. Con un registro propio
  // --que yosys absorbe en el registro de salida de la BRAM-- el byte de
  // bloque se elige en el mux de `tx_data`, que es registro a registro y poco
  // profundo. No cambia ni un ciclo del protocolo, y sale con MENOS LUTs y
  // menos FFs que antes. Medido en la 10: mediana de 8 semillas 99,41 -> 106,49.
  reg [7:0] block_read_byte;
  // 1 mientras se emiten los bytes de un READ_BLOCK. Se pone a cero al empezar
  // CUALQUIER comando (STATE_DECODE_COMMAND es el paso obligado de todos), asi
  // que no hace falta apagarlo en las veinte ramas que responden.
  reg response_from_block;
  reg [7:0] block_index;

  reg [5:0] state;
  reg [5:0] state_after_tx;
  reg [5:0] response_done_state;
  reg block_is_write;
  reg [15:0] block_length;
  reg [15:0] block_remaining;
  reg [127:0] block_write_line;
  reg [3:0] block_write_line_index;
  // block_remaining == 1, REGISTRADO. Se calcula un ciclo antes, al cargar o decrementar el
  // contador, para que la comparacion de 16 bits no caiga delante de los enables de state,
  // de response_* y del incremento de mem_address: en Diamond ese era el camino critico de
  // la 16 (17 niveles de LUT, 65 % de rutado). No anade ningun ciclo al protocolo.
  reg        block_last;
  reg [32:0] block_end_address;
  // 1 si longitud y rango del bloque son validos (se calcula en CHECK_BLOCK).
  reg block_ok;
  reg [7:0] mem_read_data_latched;
  reg [31:0] mem_read_word_latched;
  // READ_WORD y WRITE_WORD comparten los estados de direccion y de espera con
  // READ_BYTE y WRITE_BYTE; esto es lo unico que los distingue.
  reg word_access;
  // Byte que toca de los cuatro de WRITE_WORD.
  reg [1:0] word_byte_index;
  reg mem_error_latched;
  reg [2:0] response_index;
  reg [2:0] response_length;
  reg [7:0] response_byte_0;
  reg [7:0] response_byte_1;
  reg [7:0] response_byte_2;
  reg [7:0] response_byte_3;
  reg [7:0] response_byte_4;
  reg [7:0] response_byte_5;
  reg [7:0] response_byte_6;
  (* keep = "true" *) reg [17:0] command_decoded;

  // Palabras que faltan del INPUT_EVENTS en curso, byte de la palabra que toca y
  // si la respuesta es la de INPUT_PRESENCE (bc) en vez de la de eventos (bb).
  reg [7:0] input_words_left;
  reg [1:0] input_byte_index;
  reg input_is_presence;
  // Bytes que faltan del paquete serie en curso, y cuantos entraron en la cola.
  reg [7:0] serial_remaining;
  reg [7:0] serial_accepted;

  /*
   * Valida el intervalo COMPLETO de un bloque, antes de tocar nada. Solo dos cosas, las que el
   * bus no puede saber a tiempo:
   *
   *   - Un bloque que EMPIEZA en RAM tiene que acabar en RAM: se rechaza entero en vez de
   *     escribirse a medias, y no se sale de RAM_END hacia lo que haya despues.
   *   - Un bloque que empieza FUERA de la RAM solo vale si cae en la mitad alta del mapa, que es
   *     el MMIO en todos los prototipos (direccion con el bit 31 a 1); el hueco entre RAM_END y
   *     0x8000_0000 se rechaza entero. Y no puede dar la vuelta al espacio de 32 bits:
   *     mem_address tiene 32 bits y se enrollaria sobre la direccion 0.
   *
   * Dentro del MMIO se le pasa todo al bus, igual que hacen WRITE_BYTE, READ_BYTE y las de palabra: que
   * registro existe y cual no lo dice el decodificador, que es el unico que lo sabe, y
   * contesta error a todo hueco. Antes habia hasta seis ventanas gemelas de las del
   * decodificador y de MONITOR_REGIONS en monitor.py; anadir un registro sin anadirlo en las
   * tres produjo un NACK que parecia un bitstream viejo.
   *
   * Coste: un bloque que empieza en un registro valido y se sale del mapa se escribe hasta
   * donde llegue y luego da error, en vez de rechazarse entero. Solo pasa si el host pide
   * mas bytes de los que tiene la region.
   *
   * La funcion es combinacional, pero sus entradas estan REGISTRADAS: mem_address y
   * lock_end_address llevan un ciclo puestas cuando se evalua (ver STATE_CALCULATE_BLOCK_END).
   * Eso mantiene el sumador ancho fuera del camino del byte de UART.
   */
  function block_range_valid;
    input [32:0] start_address;
    input [32:0] end_address;
    begin
      block_range_valid = (start_address < RAM_END) ? (end_address <= RAM_END)
                                                    : (start_address[31] && end_address <= 33'h1_0000_0000);
    end
  endfunction
  assign busy = (state != STATE_IDLE);
  // Estados que consumen exactamente un byte de la cola RX. Mantenerlo junto
  // a la FSM hace que el adaptador de top.v no tenga que adivinar cuando un
  // `rx_strobe` se atiende y cuando la maquina esta esperando a SDRAM/UART.
  assign rx_ready =
      state == STATE_IDLE ||
      state == STATE_READ_REGISTER_ADDRESS ||
      state == STATE_WRITE_ADDRESS_HIGH ||
      state == STATE_WRITE_ADDRESS_2 ||
      state == STATE_WRITE_ADDRESS_1 ||
      state == STATE_WRITE_ADDRESS_LOW ||
      state == STATE_WRITE_DATA ||
      state == STATE_WRITE_WORD_DATA ||
      state == STATE_READ_ADDRESS_HIGH ||
      state == STATE_READ_ADDRESS_2 ||
      state == STATE_READ_ADDRESS_1 ||
      state == STATE_READ_ADDRESS_LOW ||
      state == STATE_BLOCK_ADDRESS_HIGH ||
      state == STATE_BLOCK_ADDRESS_2 ||
      state == STATE_BLOCK_ADDRESS_1 ||
      state == STATE_BLOCK_ADDRESS_LOW ||
      state == STATE_BLOCK_LENGTH_HIGH ||
      state == STATE_BLOCK_LENGTH_LOW ||
      state == STATE_BLOCK_DISCARD ||
      state == STATE_BLOCK_WRITE_DATA ||
      state == STATE_BLOCK_WRITE_LINE_DATA ||
      state == STATE_SERIAL_SEND_LENGTH ||
      state == STATE_SERIAL_SEND_DATA ||
      state == STATE_SERIAL_RECV_MAX ||
      state == STATE_INPUT_EVENTS_COUNT ||
      state == STATE_INPUT_EVENTS_DATA ||
      state == STATE_INPUT_PRESENCE_FLAGS;

  always @(posedge clk) begin
    tx_strobe <= 1'b0;
    mem_write_enable <= 1'b0;
    mem_write_word_enable <= 1'b0;
    mem_write_line_enable <= 1'b0;
    mem_read_enable <= 1'b0;
    cpu_run_request <= 1'b0;
    cpu_halt_request <= 1'b0;
    cpu_step_request <= 1'b0;
    cpu_reset_request <= 1'b0;
    // Pulsos de un ciclo hacia serial_port, igual que tx_strobe.
    serial_push <= 1'b0;
    serial_pop <= 1'b0;
    // Pulsos de un ciclo hacia input_registers.
    input_event_valid <= 1'b0;
    input_presence_write <= 1'b0;

    if (reset) begin
      tx_data <= 8'h00;
      tx_strobe <= 1'b0;
      mem_address <= 32'h0000_0000;
      mem_write_data <= 8'h00;
      mem_write_enable <= 1'b0;
      mem_write_word <= 32'h0000_0000;
      mem_write_word_enable <= 1'b0;
      mem_write_line <= 128'd0;
      mem_write_line_enable <= 1'b0;
      mem_read_enable <= 1'b0;
      cpu_run_request <= 1'b0;
      cpu_halt_request <= 1'b0;
      cpu_step_request <= 1'b0;
      cpu_reset_request <= 1'b0;
      cpu_debug_register_address <= 5'd0;
      last_command <= 8'h00;
      state <= STATE_IDLE;
      state_after_tx <= STATE_IDLE;
      response_done_state <= STATE_IDLE;
      block_is_write <= 1'b0;
      block_index <= 8'd0;
      block_length <= 16'd0;
      block_remaining <= 16'd0;
      block_write_line <= 128'd0;
      block_write_line_index <= 4'd0;
      block_last <= 1'b0;
      block_end_address <= 33'h000000000;
      block_ok <= 1'b0;
      mem_read_data_latched <= 8'h00;
      mem_read_word_latched <= 32'h0000_0000;
      word_access <= 1'b0;
      word_byte_index <= 2'd0;
      mem_error_latched <= 1'b0;
      response_index <= 3'd0;
      response_length <= 3'd0;
      response_byte_0 <= 8'h00;
      response_byte_1 <= 8'h00;
      response_byte_2 <= 8'h00;
      response_byte_3 <= 8'h00;
      response_byte_4 <= 8'h00;
      response_byte_5 <= 8'h00;
      response_byte_6 <= 8'h00;
      block_read_byte <= 8'h00;
      response_from_block <= 1'b0;
      command_decoded <= 18'h0;
      input_event_valid <= 1'b0;
      input_event_word <= 32'h0000_0000;
      input_presence_write <= 1'b0;
      input_presence_keyboard <= 1'b0;
      input_presence_mouse <= 1'b0;
      input_words_left <= 8'd0;
      input_byte_index <= 2'd0;
      input_is_presence <= 1'b0;
      serial_push <= 1'b0;
      serial_push_data <= 8'h00;
      serial_pop <= 1'b0;
      serial_remaining <= 8'd0;
      serial_accepted <= 8'd0;
    end else begin
      case (state)
        STATE_IDLE: begin
          if (rx_strobe) begin
            last_command <= rx_data;
            response_index <= 3'd0;
            command_decoded <= {
              (HAS_INPUT != 0) && (rx_data == CMD_INPUT_PRESENCE),
              (HAS_INPUT != 0) && (rx_data == CMD_INPUT_EVENTS),
              rx_data == CMD_WRITE_WORD,
              rx_data == CMD_READ_WORD,
              rx_data == CMD_RECV_BYTES, rx_data == CMD_SEND_BYTES,
              rx_data == CMD_RESET_CPU, rx_data == CMD_READ_REGISTER,
              rx_data == CMD_GET_STATUS, rx_data == CMD_STEP,
              rx_data == CMD_HALT, rx_data == CMD_RUN,
              rx_data == CMD_READ_BLOCK, rx_data == CMD_WRITE_BLOCK,
              rx_data == CMD_READ_BYTE, rx_data == CMD_WRITE_BYTE,
              rx_data == CMD_GET_VERSION, rx_data == CMD_PING
            };
            state <= STATE_DECODE_COMMAND;
          end
        end

        // Decode registered one-hot flags instead of putting the UART byte,
        // twelve comparisons and the complete command FSM in one 120 MHz path.
        STATE_DECODE_COMMAND: begin
            response_from_block <= 1'b0;
            case (1'b1)
              command_decoded[0]: begin
                response_byte_0 <= RSP_PONG;
                response_length <= 3'd1;
                response_done_state <= STATE_IDLE;
                state <= STATE_RESPOND;
              end
              command_decoded[1]: begin
                response_byte_0 <= RSP_VERSION;
                response_byte_1 <= VERSION_MAJOR;
                response_byte_2 <= VERSION_MINOR;
                response_length <= 3'd3;
                response_done_state <= STATE_IDLE;
                state <= STATE_RESPOND;
              end
              command_decoded[2]: begin
                word_access <= 1'b0;
                state <= STATE_WRITE_ADDRESS_HIGH;
              end
              command_decoded[15]: begin
                word_access <= 1'b1;
                word_byte_index <= 2'd0;
                state <= STATE_WRITE_ADDRESS_HIGH;
              end
              command_decoded[3]: begin
                word_access <= 1'b0;
                state <= STATE_READ_ADDRESS_HIGH;
              end
              command_decoded[14]: begin
                word_access <= 1'b1;
                state <= STATE_READ_ADDRESS_HIGH;
              end
              command_decoded[4]: begin
                block_is_write <= 1'b1;
                state <= STATE_BLOCK_ADDRESS_HIGH;
              end
              command_decoded[5]: begin
                block_is_write <= 1'b0;
      block_index <= 8'd0;
                state <= STATE_BLOCK_ADDRESS_HIGH;
              end
              // RUN y STEP exigen parado Y SIN ERROR. La familia GPU ya lo
              // hacia asi y la CPU no: arrancar sobre un error latcheado
              // contestaba `b0` y volvia a parar en el acto, asi que el host
              // veia un arranque que no arranco. Con `ff` el host sabe que
              // tiene que resetear primero, que es lo unico que lo despeja.
              command_decoded[6]: begin
                response_byte_0 <= (cpu_halted && !cpu_error) ? RSP_RUN : RSP_ERROR;
                response_length <= 3'd1;
                response_done_state <= STATE_IDLE;
                if (cpu_halted && !cpu_error) cpu_run_request <= 1'b1;
                state <= STATE_RESPOND;
              end
              command_decoded[7]: begin
                response_byte_0 <= RSP_HALT;
                response_length <= 3'd1;
                response_done_state <= STATE_IDLE;
                cpu_halt_request <= 1'b1;
                state <= STATE_RESPOND;
              end
              command_decoded[8]: begin
                response_byte_0 <= (cpu_halted && !cpu_error) ? RSP_STEP : RSP_ERROR;
                response_length <= 3'd1;
                response_done_state <= STATE_IDLE;
                if (cpu_halted && !cpu_error) cpu_step_request <= 1'b1;
                state <= STATE_RESPOND;
              end
              command_decoded[9]: begin
                response_byte_0 <= RSP_STATUS;
                response_byte_1 <= {6'b000000, cpu_error, cpu_halted};
                response_byte_2 <= cpu_error_code;
                response_byte_3 <= cpu_pc[31:24];
                response_byte_4 <= cpu_pc[23:16];
                response_byte_5 <= cpu_pc[15:8];
                response_byte_6 <= cpu_pc[7:0];
                response_length <= 3'd7;
                response_done_state <= STATE_IDLE;
                state <= STATE_RESPOND;
              end
              command_decoded[10]: state <= STATE_READ_REGISTER_ADDRESS;
              command_decoded[11]: begin
                response_byte_0 <= RSP_RESET_CPU;
                response_length <= 3'd1;
                response_done_state <= STATE_IDLE;
                cpu_reset_request <= 1'b1;
                state <= STATE_RESPOND;
              end
              // Los dos del puerto serie. Con HAS_SERIAL = 0 la condicion es
              // constante-falsa, cae al `default` --contesta `ff`, como
              // cualquier comando desconocido-- y la sintesis se lleva por
              // delante los cinco estados de abajo.
              (HAS_SERIAL != 0) && command_decoded[12]:
                  state <= STATE_SERIAL_SEND_LENGTH;
              (HAS_SERIAL != 0) && command_decoded[13]:
                  state <= STATE_SERIAL_RECV_MAX;
              // Igual con HAS_INPUT = 0: `command_decoded[16]` y `[17]` valen
              // cero constante y caen al `default`.
              command_decoded[16]: state <= STATE_INPUT_EVENTS_COUNT;
              command_decoded[17]: state <= STATE_INPUT_PRESENCE_FLAGS;
              default: begin
                response_byte_0 <= RSP_ERROR;
                response_length <= 3'd1;
                response_done_state <= STATE_IDLE;
                state <= STATE_RESPOND;
              end
            endcase
        end

        STATE_READ_REGISTER_ADDRESS: begin
          if (rx_strobe) begin
            if (rx_data[7:5] != 3'b000 || !cpu_halted) begin
              response_byte_0 <= RSP_ERROR;
              response_length <= 3'd1;
              response_index <= 3'd0;
              response_done_state <= STATE_IDLE;
              state <= STATE_RESPOND;
            end else begin
              cpu_debug_register_address <= rx_data[4:0];
              state <= STATE_WAIT_REGISTER_1;
            end
          end
        end

        STATE_WAIT_REGISTER_1: state <= STATE_WAIT_REGISTER_2;
        STATE_WAIT_REGISTER_2: state <= STATE_PREPARE_REGISTER;

        STATE_PREPARE_REGISTER: begin
          response_byte_0 <= RSP_READ_REGISTER;
          response_byte_1 <= cpu_debug_register_data[31:24];
          response_byte_2 <= cpu_debug_register_data[23:16];
          response_byte_3 <= cpu_debug_register_data[15:8];
          response_byte_4 <= cpu_debug_register_data[7:0];
          response_length <= 3'd5;
          response_index <= 3'd0;
          response_done_state <= STATE_IDLE;
          state <= STATE_RESPOND;
        end

        STATE_WRITE_ADDRESS_HIGH: begin
          if (rx_strobe) begin
            mem_address[31:24] <= rx_data;
            state <= STATE_WRITE_ADDRESS_2;
          end
        end
        STATE_WRITE_ADDRESS_2: begin
          if (rx_strobe) begin
            mem_address[23:16] <= rx_data;
            state <= STATE_WRITE_ADDRESS_1;
          end
        end
        STATE_WRITE_ADDRESS_1: begin
          if (rx_strobe) begin
            mem_address[15:8] <= rx_data;
            state <= STATE_WRITE_ADDRESS_LOW;
          end
        end
        STATE_WRITE_ADDRESS_LOW: begin
          if (rx_strobe) begin
            mem_address[7:0] <= rx_data;
            // Mismo criterio que READ_WORD: la memoria escribe la palabra que
            // CONTIENE la direccion, asi que una no alineada tocaria bytes que
            // no son los pedidos. Se rechaza ANTES de consumir los cuatro
            // bytes de dato, asi que el host tiene que resincronizar; es lo
            // mismo que hace la rama de lectura y lo que evita que un `ff`
            // tardio se confunda con un dato.
            if (word_access && rx_data[1:0] != 2'b00) begin
              response_byte_0 <= RSP_ERROR;
              response_length <= 3'd1;
              response_index <= 3'd0;
              response_done_state <= STATE_IDLE;
              state <= STATE_RESPOND;
            end else begin
              state <= word_access ? STATE_WRITE_WORD_DATA : STATE_WRITE_DATA;
            end
          end
        end
        STATE_WRITE_DATA: begin
          if (rx_strobe) begin
            mem_write_data <= rx_data;
            mem_write_enable <= 1'b1;
            state <= STATE_WAIT_WRITE;
          end
        end
        // Little-endian, igual que lo que devuelve READ_WORD: el primer byte
        // del cable es el menos significativo. Entra por arriba y el registro
        // desplaza, asi que tras los cuatro la palabra esta derecha sin
        // necesidad de un mux por indice.
        STATE_WRITE_WORD_DATA: begin
          if (rx_strobe) begin
            mem_write_word <= {rx_data, mem_write_word[31:8]};
            word_byte_index <= word_byte_index + 2'd1;
            if (word_byte_index == 2'd3) state <= STATE_WRITE_WORD_ISSUE;
          end
        end
        STATE_WRITE_WORD_ISSUE: begin
          mem_write_word_enable <= 1'b1;
          state <= STATE_WAIT_WRITE;
        end
        STATE_WAIT_WRITE: begin
          if (mem_ready) begin
            response_byte_0 <= mem_error ? RSP_ERROR
                             : (word_access ? RSP_WRITE_WORD : RSP_WRITE_BYTE);
            response_length <= 3'd1;
            response_index <= 3'd0;
            response_done_state <= STATE_IDLE;
            state <= STATE_RESPOND;
          end
        end

        STATE_READ_ADDRESS_HIGH: begin
          if (rx_strobe) begin
            mem_address[31:24] <= rx_data;
            state <= STATE_READ_ADDRESS_2;
          end
        end
        STATE_READ_ADDRESS_2: begin
          if (rx_strobe) begin
            mem_address[23:16] <= rx_data;
            state <= STATE_READ_ADDRESS_1;
          end
        end
        STATE_READ_ADDRESS_1: begin
          if (rx_strobe) begin
            mem_address[15:8] <= rx_data;
            state <= STATE_READ_ADDRESS_LOW;
          end
        end
        STATE_READ_ADDRESS_LOW: begin
          if (rx_strobe) begin
            mem_address[7:0] <= rx_data;
            // READ_WORD exige alineamiento a 4: la memoria entrega la palabra
            // que CONTIENE la direccion, asi que una no alineada devolveria una
            // palabra distinta de la pedida. Mejor rechazarla que mentir.
            if (word_access && rx_data[1:0] != 2'b00) begin
              response_byte_0 <= RSP_ERROR;
              response_length <= 3'd1;
              response_index <= 3'd0;
              response_done_state <= STATE_IDLE;
              state <= STATE_RESPOND;
            end else begin
              mem_read_enable <= 1'b1;
              state <= STATE_WAIT_READ;
            end
          end
        end
        STATE_WAIT_READ: begin
          if (mem_ready) begin
            // Deliberate pipeline stage: register the RAM output before using it
            // to build the UART response. Without this extra cycle, the path from
            // block RAM through the response-selection logic failed timing at
            // 120 MHz. Review STATE_PREPARE_READ to understand this boundary.
            mem_read_data_latched <= mem_read_data;
            mem_read_word_latched <= mem_read_word;
            mem_error_latched <= mem_error;
            state <= STATE_PREPARE_READ;
          end
        end
        STATE_PREPARE_READ: begin
          if (mem_error_latched) begin
            response_byte_0 <= RSP_ERROR;
            response_length <= 3'd1;
          end else if (word_access) begin
            // Little-endian, el mismo orden que la memoria. Los cuatro bytes
            // salen de UNA transaccion de bus: eso es lo que la hace atomica.
            response_byte_0 <= RSP_READ_WORD;
            response_byte_1 <= mem_read_word_latched[7:0];
            response_byte_2 <= mem_read_word_latched[15:8];
            response_byte_3 <= mem_read_word_latched[23:16];
            response_byte_4 <= mem_read_word_latched[31:24];
            response_length <= 3'd5;
          end else begin
            response_byte_0 <= RSP_READ_BYTE;
            response_byte_1 <= mem_read_data_latched;
            response_length <= 3'd2;
          end
          response_index <= 3'd0;
          response_done_state <= STATE_IDLE;
          state <= STATE_RESPOND;
        end

        STATE_BLOCK_ADDRESS_HIGH: begin
          if (rx_strobe) begin
            mem_address[31:24] <= rx_data;
            state <= STATE_BLOCK_ADDRESS_2;
          end
        end
        STATE_BLOCK_ADDRESS_2: begin
          if (rx_strobe) begin
            mem_address[23:16] <= rx_data;
            state <= STATE_BLOCK_ADDRESS_1;
          end
        end
        STATE_BLOCK_ADDRESS_1: begin
          if (rx_strobe) begin
            mem_address[15:8] <= rx_data;
            state <= STATE_BLOCK_ADDRESS_LOW;
          end
        end
        STATE_BLOCK_ADDRESS_LOW: begin
          if (rx_strobe) begin
            mem_address[7:0] <= rx_data;
            state <= STATE_BLOCK_LENGTH_HIGH;
          end
        end
        STATE_BLOCK_LENGTH_HIGH: begin
          if (rx_strobe) begin
            block_length[15:8] <= rx_data;
            state <= STATE_BLOCK_LENGTH_LOW;
          end
        end
        STATE_BLOCK_LENGTH_LOW: begin
          if (rx_strobe) begin
            block_length[7:0] <= rx_data;
            block_remaining <= {block_length[15:8], rx_data};
            block_last <= ({block_length[15:8], rx_data} == 16'd1);
            state <= STATE_CALCULATE_BLOCK_END;
          end
        end

        // Keep the wide address addition in its own registered stage.
        STATE_CALCULATE_BLOCK_END: begin
          block_end_address <=
              {1'b0, mem_address} + {17'd0, block_length};
          state <= STATE_CHECK_BLOCK;
        end

        // Judge the block in its own stage and register the verdict. Doing it
        // in STATE_VALIDATE_BLOCK put the length test and the six range
        // comparators (eleven 33-bit comparisons) in front of the enables of
        // response_byte_0, response_length, response_index,
        // response_done_state and state: a 14-LUT path that limited the CPU
        // clock of prototype 36 to 69,7 MHz (TODO 17). One extra 80 MHz cycle
        // per block command; the protocol does not change.
        // The end address is exclusive, so a one-byte transfer at 0x01ffffff
        // is valid and ends exactly at 0x02000000.
        STATE_CHECK_BLOCK: begin
          block_ok <= !(block_length == 0 || (!block_is_write && block_length > 16'd256) ||
                        !block_range_valid({1'b0, mem_address}, block_end_address));
          state <= STATE_VALIDATE_BLOCK;
        end

        // Act on the registered verdict.
        STATE_VALIDATE_BLOCK: begin
            block_index <= 8'd0;
            if (!block_ok) begin
              response_byte_0 <= RSP_ERROR;
              response_length <= 3'd1;
              response_index <= 3'd0;
              response_done_state <= STATE_IDLE;
              // WRITE_BLOCK incluye el payload aunque el rango no sea valido.
              state <= (block_is_write && block_length != 0)
                  ? STATE_BLOCK_DISCARD : STATE_RESPOND;
            end else if (block_is_write) begin
              state <= STATE_BLOCK_WRITE_SELECT;
            end else begin
              state <= STATE_BLOCK_READ_REQUEST;
            end
        end
        STATE_BLOCK_DISCARD: begin
          if (rx_strobe) begin
            block_remaining <= block_remaining - 1'b1;
            block_last <= (block_remaining == 16'd2);
            if (block_last) state <= STATE_RESPOND;
          end
        end
        // El prefijo/sufijo desalineado se escribe por bytes; el tramo central
        // se empaqueta en lineas de 16 B para activar el bus SDRAM completo.
        STATE_BLOCK_WRITE_SELECT: begin
          if (mem_address[3:0] == 4'd0 && block_remaining >= 16'd16) begin
            block_write_line_index <= 4'd0;
            state <= STATE_BLOCK_WRITE_LINE_DATA;
          end else begin
            state <= STATE_BLOCK_WRITE_DATA;
          end
        end
        STATE_BLOCK_WRITE_DATA: begin
          if (rx_strobe) begin
            mem_write_data <= rx_data;
            mem_write_enable <= 1'b1;
            state <= STATE_BLOCK_WAIT_WRITE;
          end
        end
        STATE_BLOCK_WRITE_LINE_DATA: begin
          if (rx_strobe) begin
            block_write_line[block_write_line_index * 8 +: 8] <= rx_data;
            if (block_write_line_index == 4'd15)
              state <= STATE_BLOCK_WRITE_LINE_ISSUE;
            else
              block_write_line_index <= block_write_line_index + 1'b1;
          end
        end
        // Se emite despues del byte 15 para que la asignacion no bloqueante de
        // la linea ya sea visible, igual que WRITE_WORD.
        STATE_BLOCK_WRITE_LINE_ISSUE: begin
          mem_write_line <= block_write_line;
          mem_write_line_enable <= 1'b1;
          state <= STATE_BLOCK_WAIT_LINE_WRITE;
        end
        STATE_BLOCK_WAIT_LINE_WRITE: begin
          if (mem_ready) begin
            if (mem_error) begin
              response_byte_0 <= RSP_ERROR;
              response_length <= 3'd1;
              response_index <= 3'd0;
              response_done_state <= STATE_IDLE;
              state <= STATE_RESPOND;
            end else if (block_remaining == 16'd16) begin
              response_byte_0 <= RSP_WRITE_BLOCK;
              response_length <= 3'd1;
              response_index <= 3'd0;
              response_done_state <= STATE_IDLE;
              state <= STATE_RESPOND;
            end else begin
              mem_address <= mem_address + 16'd16;
              block_remaining <= block_remaining - 16'd16;
              block_last <= ((block_remaining - 16'd16) == 16'd1);
              state <= STATE_BLOCK_WRITE_SELECT;
            end
          end
        end
        STATE_BLOCK_WAIT_WRITE: begin
          if (mem_ready) begin
            if (mem_error) begin
              response_byte_0 <= RSP_ERROR;
              response_length <= 3'd1;
              response_index <= 3'd0;
              response_done_state <= STATE_IDLE;
              block_remaining <= block_remaining - 1'b1;
            block_last <= (block_remaining == 16'd2);
              state <= block_last ? STATE_RESPOND : STATE_BLOCK_DISCARD;
            end else if (block_last) begin
              response_byte_0 <= RSP_WRITE_BLOCK;
              response_length <= 3'd1;
              response_index <= 3'd0;
              response_done_state <= STATE_IDLE;
              state <= STATE_RESPOND;
            end else begin
              mem_address <= mem_address + 1'b1;
              block_remaining <= block_remaining - 1'b1;
            block_last <= (block_remaining == 16'd2);
              state <= STATE_BLOCK_WRITE_SELECT;
            end
          end
        end
        STATE_BLOCK_READ_REQUEST: begin
          mem_read_enable <= 1'b1;
          state <= STATE_BLOCK_WAIT_READ;
        end
        STATE_BLOCK_WAIT_READ: begin
          if (mem_ready) begin
            // The block-read path uses the same intentional RAM-output register.
            // Review STATE_BLOCK_PREPARE_READ when studying the read pipeline.
            mem_read_data_latched <= mem_read_data;
            mem_error_latched <= mem_error;
            state <= STATE_BLOCK_PREPARE_READ;
          end
        end
        STATE_BLOCK_PREPARE_READ: begin
          response_length <= 3'd1;
          response_index <= 3'd0;
          if (mem_error_latched) begin
            response_byte_0 <= RSP_ERROR;
            response_done_state <= STATE_IDLE;
            state <= STATE_RESPOND;
          end else begin
            block_read_buffer[block_index] <= mem_read_data_latched;
            if (block_last) begin
              response_byte_0 <= RSP_READ_BLOCK;
              response_done_state <= STATE_BLOCK_SEND_DATA;
              block_index <= 8'd0;
              block_remaining <= block_length;
              block_last <= (block_length == 16'd1);
              state <= STATE_RESPOND;
            end else begin
              block_index <= block_index + 1'b1;
              mem_address <= mem_address + 1'b1;
              block_remaining <= block_remaining - 1'b1;
            block_last <= (block_remaining == 16'd2);
              state <= STATE_BLOCK_READ_REQUEST;
            end
          end
        end
        STATE_BLOCK_SEND_DATA: begin
          block_read_byte <= block_read_buffer[block_index];
          response_from_block <= 1'b1;
          response_length <= 3'd1;
          response_index <= 3'd0;
          response_done_state <= block_last ? STATE_IDLE : STATE_BLOCK_SEND_DATA;
          block_index <= block_index + 1'b1;
          block_remaining <= block_remaining - 1'b1;
            block_last <= (block_remaining == 16'd2);
          state <= STATE_RESPOND;
        end

        STATE_RESPOND: begin
          if (tx_ready) begin
            case (response_index)
              3'd0: tx_data <= response_from_block ? block_read_byte
                                                  : response_byte_0;
              3'd1: tx_data <= response_byte_1;
              3'd2: tx_data <= response_byte_2;
              3'd3: tx_data <= response_byte_3;
              3'd4: tx_data <= response_byte_4;
              3'd5: tx_data <= response_byte_5;
              default: tx_data <= response_byte_6;
            endcase

            tx_strobe <= 1'b1;
            if (response_index + 1 >= response_length) begin
              state_after_tx <= response_done_state;
            end else begin
              response_index <= response_index + 1'b1;
              state_after_tx <= STATE_RESPOND;
            end
            state <= STATE_WAIT_TX_ACCEPT;
          end
        end
        STATE_WAIT_TX_ACCEPT: begin
          if (!tx_ready) begin
            state <= state_after_tx;
          end
        end

        // -------------------------------------------------------------------
        // SEND_BYTES: 38 LL <LL bytes> -> b8 NN
        //
        // NN puede ser menor que LL, y eso NO es un error: es el control de
        // flujo. Si la cola tiene veinte huecos y llegan sesenta, entran veinte
        // y el PC reenvia el resto. La alternativa --rechazar el paquete entero
        // o tragarselo y perder lo que no cabe-- deja al usuario perdiendo
        // pulsaciones solo cuando escribe rapido, que es el fallo mas caro de
        // diagnosticar que existe.
        // -------------------------------------------------------------------
        STATE_SERIAL_SEND_LENGTH: begin
          if (rx_strobe) begin
            serial_remaining <= rx_data;
            serial_accepted <= 8'd0;
            if (rx_data == 8'd0) begin
              // Longitud cero es legal y util: sirve de sondeo sin escribir.
              response_byte_0 <= RSP_SEND_BYTES;
              response_byte_1 <= 8'd0;
              response_length <= 3'd2;
              response_index <= 3'd0;
              response_done_state <= STATE_IDLE;
              state <= STATE_RESPOND;
            end else begin
              state <= STATE_SERIAL_SEND_DATA;
            end
          end
        end

        STATE_SERIAL_SEND_DATA: begin
          if (rx_strobe) begin
            // Se consume el byte pase lo que pase; solo se mete si cabe.
            if (serial_rx_free != 8'd0) begin
              serial_push <= 1'b1;
              serial_push_data <= rx_data;
              serial_accepted <= serial_accepted + 1'b1;
            end
            serial_remaining <= serial_remaining - 1'b1;
            if (serial_remaining == 8'd1) begin
              response_byte_0 <= RSP_SEND_BYTES;
              // `serial_accepted` todavia no se ha actualizado en este ciclo.
              response_byte_1 <= (serial_rx_free != 8'd0) ?
                                 serial_accepted + 8'd1 : serial_accepted;
              response_length <= 3'd2;
              response_index <= 3'd0;
              response_done_state <= STATE_IDLE;
              state <= STATE_RESPOND;
            end
          end
        end

        // -------------------------------------------------------------------
        // RECV_BYTES: 39 MM -> b9 NN <NN bytes>
        //
        // NN = min(MM, bytes en la cola de salida), y puede ser cero: sondear
        // una cola vacia es lo normal en un terminal.
        // -------------------------------------------------------------------
        STATE_SERIAL_RECV_MAX: begin
          if (rx_strobe) begin
            serial_remaining <= (rx_data < serial_tx_count) ? rx_data
                                                            : serial_tx_count;
            response_byte_0 <= RSP_RECV_BYTES;
            response_length <= 3'd1;
            response_index <= 3'd0;
            response_done_state <= STATE_SERIAL_RECV_COUNT;
            state <= STATE_RESPOND;
          end
        end

        STATE_SERIAL_RECV_COUNT: begin
          response_byte_0 <= serial_remaining;
          response_length <= 3'd1;
          response_index <= 3'd0;
          response_done_state <= (serial_remaining == 8'd0) ?
                                 STATE_IDLE : STATE_SERIAL_RECV_DATA;
          state <= STATE_RESPOND;
        end

        // -------------------------------------------------------------------
        // INPUT_EVENTS: 3b NN <NN palabras de 4 bytes, LE> -> bb FF
        // INPUT_PRESENCE: 3c PP -> bc FF
        //
        // FF = huecos libres de la FIFO de INPUT tras aplicar el comando.
        // -------------------------------------------------------------------
        STATE_INPUT_EVENTS_COUNT: begin
          if (rx_strobe) begin
            input_words_left <= rx_data;
            input_byte_index <= 2'd0;
            input_is_presence <= 1'b0;
            // NN = 0: sondeo, se responde sin esperar palabras.
            state <= (rx_data == 8'd0) ? STATE_INPUT_SETTLE2
                                       : STATE_INPUT_EVENTS_DATA;
          end
        end

        STATE_INPUT_EVENTS_DATA: begin
          if (rx_strobe) begin
            // Primer byte = el menos significativo: tras cuatro desplazamientos
            // cae en [7:0].
            input_event_word <= {rx_data, input_event_word[31:8]};
            input_byte_index <= input_byte_index + 1'b1;
            if (input_byte_index == 2'd3) state <= STATE_INPUT_EVENT_ISSUE;
          end
        end

        STATE_INPUT_EVENT_ISSUE: begin
          input_event_valid <= 1'b1;
          input_words_left <= input_words_left - 1'b1;
          state <= STATE_INPUT_SETTLE1;
        end

        STATE_INPUT_SETTLE1: state <= STATE_INPUT_SETTLE2;

        STATE_INPUT_SETTLE2: begin
          if (input_words_left != 8'd0) begin
            state <= STATE_INPUT_EVENTS_DATA;
          end else begin
            response_byte_0 <= input_is_presence ? RSP_INPUT_PRESENCE
                                                 : RSP_INPUT_EVENTS;
            response_byte_1 <= {3'b000, input_free_slots};
            response_length <= 3'd2;
            response_index <= 3'd0;
            response_done_state <= STATE_IDLE;
            state <= STATE_RESPOND;
          end
        end

        STATE_INPUT_PRESENCE_FLAGS: begin
          if (rx_strobe) begin
            input_presence_keyboard <= rx_data[0];
            input_presence_mouse <= rx_data[1];
            input_presence_write <= 1'b1;
            input_words_left <= 8'd0;
            input_is_presence <= 1'b1;
            state <= STATE_INPUT_SETTLE1;
          end
        end
        STATE_SERIAL_RECV_DATA: begin
          // La cabeza de la cola es combinacional, asi que ya esta aqui; sacar
          // y transmitir van juntos.
          response_byte_0 <= serial_tx_data;
          response_length <= 3'd1;
          response_index <= 3'd0;
          serial_pop <= 1'b1;
          serial_remaining <= serial_remaining - 1'b1;
          response_done_state <= (serial_remaining == 8'd1) ?
                                 STATE_IDLE : STATE_SERIAL_RECV_DATA;
          state <= STATE_RESPOND;
        end

        default: state <= STATE_IDLE;
      endcase
    end
  end
endmodule

`default_nettype wire
