`default_nettype none

/*
 * Controlador de interrupciones: 32 fuentes y una salida hacia la CPU, en
 * 0x8040_0000. Diseno en 1.isa/excepciones-interrupciones.md §6.2.
 *
 *   +0x00 PENDING     R / W1C  eventos pendientes, un bit por fuente
 *   +0x04 ENABLE      R/W      habilitacion individual
 *   +0x08 ACTIVE      R        PENDING & ENABLE
 *   +0x0C CLAIM       R        fuente activa de menor indice, o 0xFFFFFFFF
 *   +0x10 MASTER_ERR  R / W1C  error de un maestro de la malla (§5.5):
 *                              bit 0 video, bit 1 audio, bit 2 ROP
 *
 * Fuentes de EVENTO (0 TIMER, 1 VBLANK, 2 MASTER_ERROR): se capturan aunque
 * esten deshabilitadas y se borran escribiendo un 1. Si llega un evento en el
 * mismo ciclo en que se borra su bit, gana la captura. Fuentes de NIVEL
 * (3 SERIAL_RX, 4 INPUT, 5 AUDIO_LOW): su bit refleja la senal del periferico
 * y escribir un 1 no hace nada; el manejador quita la causa en el periferico.
 *
 * `irq` sale registrada: un ciclo de latencia a cambio de no meter la cola de
 * prioridad en el camino de control de la CPU.
 *
 * Como los demas bloques, `read_data` y `mmio_error` solo valen en el ciclo de
 * `select` (mmio_decoder los captura entonces).
 */
module intc_mmio (
    input  wire        clk,
    input  wire        reset,

    input  wire        select,
    input  wire        write,
    input  wire [3:0]  write_mask,
    input  wire [15:0] address,
    input  wire [31:0] write_data,
    output reg  [31:0] read_data,
    output reg         mmio_error,

    // Eventos: pulsos de un ciclo.
    input  wire        ev_timer,
    input  wire        ev_vblank,
    // Errores de maestro: pulsos de un ciclo (video, audio, ROP).
    input  wire [2:0]  master_error,
    // Niveles.
    input  wire        lvl_serial_rx,
    input  wire        lvl_input,
    input  wire        lvl_audio_low,

    output reg         irq
);

  localparam [5:0] W_PENDING = 6'd0, W_ENABLE = 6'd1, W_ACTIVE = 6'd2,
                   W_CLAIM = 6'd3, W_MASTER_ERR = 6'd4;

  reg [2:0] pending_ev;
  reg [2:0] master_err;
  reg [31:0] enable;

  wire [31:0] pending = {26'd0, lvl_audio_low, lvl_input, lvl_serial_rx, pending_ev};
  wire [31:0] active = pending & enable;
  wire [5:0] word = address[7:2];

  reg [31:0] claim;
  always @* begin
    if (active[0])      claim = 32'd0;
    else if (active[1]) claim = 32'd1;
    else if (active[2]) claim = 32'd2;
    else if (active[3]) claim = 32'd3;
    else if (active[4]) claim = 32'd4;
    else if (active[5]) claim = 32'd5;
    else                claim = 32'hffff_ffff;
  end

  always @* begin
    read_data = 32'd0;
    mmio_error = 1'b0;
    case (word)
      W_PENDING:    read_data = pending;
      W_ENABLE:     read_data = enable;
      W_ACTIVE:     begin read_data = active; mmio_error = write; end
      W_CLAIM:      begin read_data = claim;  mmio_error = write; end
      W_MASTER_ERR: read_data = {29'd0, master_err};
      default:      mmio_error = 1'b1;
    endcase
  end

  wire do_write = select && write && !mmio_error;
  wire [2:0] clear_pending = (do_write && word == W_PENDING && write_mask[0]) ?
                             write_data[2:0] : 3'b000;
  wire [2:0] clear_master = (do_write && word == W_MASTER_ERR && write_mask[0]) ?
                            write_data[2:0] : 3'b000;

  // MASTER_ERROR (fuente 2) salta con cada error nuevo, no mientras quede
  // alguno sin borrar.
  wire [2:0] new_events = {|master_error, ev_vblank, ev_timer};

  always @(posedge clk) begin
    if (reset) begin
      pending_ev <= 3'd0;
      master_err <= 3'd0;
      enable <= 32'd0;
      irq <= 1'b0;
    end else begin
      pending_ev <= (pending_ev & ~clear_pending) | new_events;
      master_err <= (master_err & ~clear_master) | master_error;
      if (do_write && word == W_ENABLE) begin
        if (write_mask[0]) enable[7:0] <= write_data[7:0];
        if (write_mask[1]) enable[15:8] <= write_data[15:8];
        if (write_mask[2]) enable[23:16] <= write_data[23:16];
        if (write_mask[3]) enable[31:24] <= write_data[31:24];
      end
      irq <= |active;
    end
  end

endmodule

`default_nettype wire
