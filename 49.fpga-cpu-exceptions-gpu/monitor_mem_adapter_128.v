`default_nettype none

/*
 * Puerto del monitor UART sobre el bus de 128 bits.
 *
 * Parte del monitor_mem_adapter.v de pruebas/sdram, que traduce accesos byte a
 * byte a peticiones de 16 bytes con mascara. Aquel dice explicitamente que los
 * MMIO «deben seguir siendo decodificados fuera de este modulo» y no sabe nada
 * de la CPU; aqui van las dos cosas que faltaban, porque las dos son reglas del
 * sistema y no del bus:
 *
 *   - la ventana de registros de video en 0x80000000, que el monitor usa para
 *     mover el framebuffer y pedir swaps desde el PC sin escribir un programa;
 *   - la memoria la comparten el monitor y la CPU. Hasta la 42 el monitor solo
 *     tocaba la SDRAM con la CPU parada; aqui tambien con la CPU en marcha, para
 *     que /pc escriba bloques directamente donde el programa los pide. La
 *     coherencia pasa a ser cosa del protocolo:
 *       . lo que el PC lee tiene que estar en SDRAM: cualquier acceso MMIO de
 *         la CPU (p.ej. mandar la peticion por SERIAL) vacia su bufer de
 *         escrituras y espera la confirmacion;
 *       . lo que el PC escribe puede seguir viejo en la D-cache: el programa
 *         la invalida (ROPWAIT INV) antes de leerlo, y no escribe en el bloque
 *         mientras tanto.
 *
 * EL PULSO. El monitor pide memoria con un pulso de UN ciclo, no con un nivel
 * mantenido hasta `ready` como la CPU y el video. Esto ya costo una vez que la
 * placa se quedara muda, con el sintoma desconcertante de que `ping` funcionaba
 * y cualquier lectura de memoria colgaba. Aqui no se pierde porque este
 * adaptador es suyo y solo suyo: en ST_IDLE esta siempre mirando, y el monitor
 * no puede emitir otra peticion hasta recibir respuesta. Lo que NO vale es
 * colgar el monitor directamente del arbitro, que solo concede cuando le toca.
 */
module monitor_mem_adapter_128 #(
    parameter [31:0] SDRAM_SIZE_BYTES = 32'h0200_0000
) (
    input  wire        clk,
    input  wire        reset,
    input  wire        init_done,
    input  wire        cpu_halted,
    // Alto mientras el bufer de combinacion de escrituras del camino de datos
    // tenga algo sin volcar. Con la CPU parada hay que esperarlo: el PC lee
    // inmediatamente y sin esto veria la memoria de antes del ultimo frame. Con
    // la CPU en marcha NO se espera: podria no bajar nunca.
    input  wire        wb_dirty,

    // Lado monitor: identico al que ya usaba monitor.v.
    input  wire [31:0] mem_address,
    input  wire [7:0]  mem_write_data,
    input  wire        mem_write_enable,
    // WRITE_WORD: la palabra entera en UNA transaccion de bus, que es lo que
    // la hace atomica igual que `mem_read_word` hace atomica la lectura. Va al
    // lado del dato de byte y no en su lugar, porque el puerto de byte lo
    // siguen usando WRITE_BYTE y WRITE_BLOCK.
    input  wire [31:0] mem_write_word,
    input  wire        mem_write_word_enable,
    input  wire [127:0] mem_write_line,
    input  wire         mem_write_line_enable,
    input  wire        mem_read_enable,
    output reg  [7:0]  mem_read_data,
    // La MISMA lectura sin trocear, para READ_WORD del monitor. En MMIO es
    // la palabra tal cual; en SDRAM, las cuatro bytes alineadas de la linea
    // de 128 bits que ya se trajo. En los dos casos sale de UNA transaccion,
    // que es lo que hace atomica la lectura.
    output reg  [31:0] mem_read_word,
    output reg         mem_ready,
    output reg         mem_error,

    // Ventana de registros de video.
    output reg         mmio_req,
    input  wire        mmio_ack,
    output reg         mmio_write,
    output reg  [3:0]  mmio_write_mask,
    output reg  [31:0] mmio_address,
    output reg  [31:0] mmio_write_data,
    input  wire [31:0] mmio_read_data,
    input wire mmio_error,

    // Puerto de 128 bits hacia el arbitro.
    output wire         req_valid,
    input  wire         req_ready,
    output reg          req_write,
    output reg  [31:0]  req_addr,
    output reg  [127:0] req_wdata,
    output reg  [15:0]  req_wmask,

    input  wire         rsp_valid,
    output wire         rsp_ready,
    input  wire [127:0] rsp_rdata,
    input  wire         rsp_error
);
  localparam [2:0] ST_IDLE = 3'd0, ST_ISSUE = 3'd1, ST_WAIT = 3'd2,
                   ST_MMIO = 3'd3, ST_WAIT_FLUSH = 3'd4;

  reg [2:0] state;
  reg [3:0] byte_offset;
  reg [1:0] mmio_byte;
  reg saved_write;

  assign req_valid = (state == ST_ISSUE);
  assign rsp_ready = (state == ST_WAIT);

  // Bits altos en vez de comparador de magnitud, por lo mismo que en los otros
  // adaptadores: el rango es potencia de dos y la resta de 32 bits sale cara.
  localparam [31:0] ADDR_RANGE_MASK = ~(SDRAM_SIZE_BYTES - 32'd1);
  wire address_in_sdram = ((mem_address & ADDR_RANGE_MASK) == 32'd0);

  wire strobe = mem_write_enable || mem_write_word_enable || mem_write_line_enable
              || mem_read_enable;
  wire any_write = mem_write_enable || mem_write_word_enable || mem_write_line_enable;
  // Los accesos de byte no exigen alineamiento; WRITE_WORD si, y eso ya lo
  // comprueba el monitor antes de emitir el pulso.
  wire is_mmio = mem_address[31];   // mmio.md v2 §21.4

  always @(posedge clk) begin
    mem_ready <= 1'b0;
    mem_error <= 1'b0;

    if (reset) begin
      state <= ST_IDLE;
      mem_read_data <= 8'h00;
      mem_read_word <= 32'h0000_0000;
      req_write <= 1'b0;
      req_addr <= 32'h0000_0000;
      req_wdata <= 128'd0;
      req_wmask <= 16'd0;
      byte_offset <= 4'd0;
      mmio_byte <= 2'd0;
      saved_write <= 1'b0;
      mmio_req <= 1'b0;
      mmio_write <= 1'b0;
      mmio_write_mask <= 4'b0000;
      mmio_address <= 32'h0000_0000;
      mmio_write_data <= 32'h0000_0000;
    end else begin
      case (state)
        ST_IDLE: begin
          if (strobe) begin
            saved_write <= any_write;
            if (any_write && mem_read_enable) begin
              // Peticion contradictoria: se rechaza, como antes.
              mem_ready <= 1'b1;
              mem_error <= 1'b1;
            end else if (is_mmio && mem_write_line_enable) begin
              // Las lineas son solo para SDRAM: no hay semantica sensata para
              // escribir dieciseis bytes de registros MMIO en un pulso.
              mem_ready <= 1'b1;
              mem_error <= 1'b1;
            end else if (is_mmio) begin
              mmio_byte <= mem_address[1:0];
              mmio_req <= 1'b1;
              mmio_write <= any_write;
              // Los cuatro carriles a la vez en WRITE_WORD. El dispositivo ya
              // sabe mezclar por mascara (`merge` en video_registers.v), asi
              // que la palabra entra de una y el registro nunca pasa por un
              // valor intermedio: eso es toda la atomicidad que hacia falta.
              mmio_write_mask <= mem_write_word_enable
                               ? 4'b1111 : (4'b0001 << mem_address[1:0]);
              mmio_address <= mem_address;
              mmio_write_data <= mem_write_word_enable
                               ? mem_write_word : {4{mem_write_data}};
              state <= ST_MMIO;
            end else if (!init_done || !address_in_sdram) begin
              mem_ready <= 1'b1;
              mem_error <= 1'b1;
            end else begin
              byte_offset <= mem_address[3:0];
              req_addr <= {mem_address[31:4], 4'b0000};
              req_write <= any_write;
              // Un byte en su carril, y la mascara deja intactos los otros
              // quince. Sin esto habria que leer la linea antes de escribir.
              // Con WRITE_WORD son cuatro carriles contiguos, y el alineamiento
              // que exige el monitor garantiza que no cruzan la linea de 16 B.
              req_wdata <= mem_write_line_enable ? mem_write_line
                         : mem_write_word_enable
                           ? ({96'd0, mem_write_word} << {mem_address[3:0], 3'b000})
                           : ({120'd0, mem_write_data} << {mem_address[3:0], 3'b000});
              req_wmask <= mem_write_line_enable ? 16'hFFFF
                         : mem_write_word_enable ? (16'h000F << mem_address[3:0])
                         : (16'h0001 << mem_address[3:0]);
              // La peticion ya esta capturada; si el bufer de escrituras
              // todavia tiene algo, se espera a que lo vuelque antes de tocar
              // la SDRAM.
              state <= (cpu_halted && wb_dirty) ? ST_WAIT_FLUSH : ST_ISSUE;
            end
          end
        end

        ST_WAIT_FLUSH:
          if (!wb_dirty || !cpu_halted) state <= ST_ISSUE;

        ST_ISSUE:
          if (req_ready) state <= ST_WAIT;

        ST_WAIT:
          if (rsp_valid) begin
            if (!saved_write && !rsp_error) begin
              mem_read_data <= rsp_rdata[{byte_offset, 3'b000} +: 8];
              mem_read_word <= rsp_rdata[{byte_offset[3:2], 5'b00000} +: 32];
            end
            mem_ready <= 1'b1;
            mem_error <= rsp_error;
            state <= ST_IDLE;
          end

        ST_MMIO:
          if (mmio_ack) begin
            mem_error <= mmio_error;
            mmio_req <= 1'b0;
            if (!saved_write) begin
              mem_read_data <= mmio_read_data[{mmio_byte, 3'b000} +: 8];
              mem_read_word <= mmio_read_data;
            end
            mem_ready <= 1'b1;
            state <= ST_IDLE;
          end

        default: state <= ST_IDLE;
      endcase
    end
  end
endmodule

`default_nettype wire
