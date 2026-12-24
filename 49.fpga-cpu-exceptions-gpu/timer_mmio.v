`default_nettype none

/*
 * Temporizador: el reloj de pared de 1.isa/mmio.md §10, en 0x8030_0000.
 * Diseno en 1.isa/excepciones-interrupciones.md §6.3.
 *
 *   +0x00 TIME_LO     R    contador de 64 bits, parte baja. Leerlo congela
 *                          TIME_HI en el valor de ese instante.
 *   +0x04 TIME_HI     R    parte alta de la ultima lectura de TIME_LO
 *   +0x08 COMPARE_LO  R/W
 *   +0x0C COMPARE_HI  R/W
 *   +0x10 CTRL        R/W  bit 0 ENABLE, bit 1 PERIODIC
 *   +0x14 PERIOD      R/W  intervalo de recarga en modo periodico
 *   +0x18 HZ          R    frecuencia del contador
 *
 * El contador cuenta ciclos de `clk` siempre, corran o no los nucleos. El
 * evento sale como un pulso de un ciclo cuando TIME >= COMPARE con ENABLE. Con
 * PERIODIC se suma PERIOD a COMPARE al disparar; sin PERIODIC (o con PERIOD
 * = 0, que no daria avance) el temporizador se desarma, y un COMPARE nuevo con
 * ENABLE lo vuelve a armar. Un COMPARE ya pasado dispara al ciclo siguiente.
 *
 * Como los demas bloques, `read_data` y `mmio_error` solo valen en el ciclo en
 * que llega `select` (mmio_decoder los captura entonces).
 */
module timer_mmio #(
    parameter [31:0] CLK_HZ = 32'd50_000_000
) (
    input  wire        clk,
    input  wire        reset,

    input  wire        select,
    input  wire        write,
    input  wire [3:0]  write_mask,
    input  wire [15:0] address,
    input  wire [31:0] write_data,
    output reg  [31:0] read_data,
    output reg         mmio_error,

    output reg         event_pulse
);

  localparam [5:0] W_TIME_LO = 6'd0, W_TIME_HI = 6'd1, W_CMP_LO = 6'd2,
                   W_CMP_HI = 6'd3, W_CTRL = 6'd4, W_PERIOD = 6'd5, W_HZ = 6'd6;

  reg [63:0] time_count;
  reg [31:0] time_hi_latch;
  reg [63:0] compare;
  reg [31:0] period;
  reg enable, periodic;

  wire [5:0] word = address[7:2];
  wire [31:0] merged_cmp_lo = merge(compare[31:0], write_data, write_mask);
  wire [31:0] merged_cmp_hi = merge(compare[63:32], write_data, write_mask);
  wire [31:0] merged_period = merge(period, write_data, write_mask);

  function [31:0] merge(input [31:0] old, input [31:0] data, input [3:0] mask);
    begin
      merge = {mask[3] ? data[31:24] : old[31:24], mask[2] ? data[23:16] : old[23:16],
               mask[1] ? data[15:8] : old[15:8], mask[0] ? data[7:0] : old[7:0]};
    end
  endfunction

  always @* begin
    read_data = 32'd0;
    mmio_error = 1'b0;
    case (word)
      W_TIME_LO: begin read_data = time_count[31:0]; mmio_error = write; end
      W_TIME_HI: begin read_data = time_hi_latch;    mmio_error = write; end
      W_CMP_LO:  read_data = compare[31:0];
      W_CMP_HI:  read_data = compare[63:32];
      W_CTRL:    read_data = {30'd0, periodic, enable};
      W_PERIOD:  read_data = period;
      W_HZ: begin read_data = CLK_HZ; mmio_error = write; end
      default:   mmio_error = 1'b1;
    endcase
    // Bits reservados de CTRL: error, como en los demas bloques.
    if (write && word == W_CTRL && (write_data[31:2] != 30'd0)) mmio_error = 1'b1;
  end

  wire due = enable && time_count >= compare;

  always @(posedge clk) begin
    event_pulse <= 1'b0;
    if (reset) begin
      time_count <= 64'd0;
      time_hi_latch <= 32'd0;
      compare <= 64'd0;
      period <= 32'd0;
      enable <= 1'b0;
      periodic <= 1'b0;
    end else begin
      time_count <= time_count + 64'd1;

      if (due) begin
        event_pulse <= 1'b1;
        if (periodic && period != 32'd0) compare <= compare + {32'd0, period};
        else enable <= 1'b0;
      end

      if (select) begin
        if (!write && word == W_TIME_LO) time_hi_latch <= time_count[63:32];
        if (write && !mmio_error) begin
          case (word)
            // Un COMPARE nuevo manda sobre el avance de este mismo ciclo.
            W_CMP_LO: compare[31:0] <= merged_cmp_lo;
            W_CMP_HI: compare[63:32] <= merged_cmp_hi;
            W_CTRL: begin
              enable <= write_data[0];
              periodic <= write_data[1];
            end
            W_PERIOD: period <= merged_period;
            default: ;
          endcase
        end
      end
    end
  end

endmodule

`default_nettype wire
