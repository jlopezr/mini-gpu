`default_nettype none

/*
 * Tarjeta microSD en modo SPI. Fase 1: un byte cada vez, por sondeo.
 *
 * Bloque 0x8080_0000. Interfaz EXPERIMENTAL (sin congelar en mmio.md).
 *
 *   +0x00  ID      R    "SDS1"
 *   +0x04  CAPS    R    bit 0 SPI, bit 1 DMA (0), bit 2 SD nativo (0)
 *   +0x08  CTRL    R/W  bit 0 CS (1 = tarjeta seleccionada, el pin baja)
 *                       bits 5:4 MODE (solo 0, SPI)
 *                       bits 15:8 DIV:  f_sck = f_clk / (2*(DIV+1))
 *   +0x0C  STATUS  R    bit 0 BUSY, bit 1 DONE
 *   +0x10  DATA    R/W  escribir envia un byte; leer da el ultimo recibido
 *   +0x20 en adelante, reservado para el DMA; +0x40 para el modo nativo.
 *
 * Escribir CTRL o DATA con BUSY, escribir un registro de solo lectura, poner
 * un bit reservado o usar una mascara parcial da error y no tiene efecto.
 *
 * `read_data` y `mmio_error` solo valen en el ciclo de `select`: el error
 * depende de BUSY, que la propia escritura cambia. El decodificador los captura.
 *
 * SPI modo 0: SCK en reposo a 0, MOSI cambia en el flanco de bajada y la
 * tarjeta lo muestrea en el de subida. MOSI en reposo vale 1, que es lo que
 * piden los 74 pulsos de arranque.
 *
 * MISO se muestrea en el flanco de `clk` que BAJA SCK: en ese instante la
 * tarjeta todavia no ha visto la bajada, asi que el dato ha tenido un periodo
 * de SCK entero para llegar (40 ns con DIV=0).
 */
module sd_spi (
    input  wire        clk,
    input  wire        reset,

    input  wire        select,
    input  wire        write,
    input  wire [3:0]  write_mask,
    input  wire [15:0] address,
    input  wire [31:0] write_data,
    output reg  [31:0] read_data,
    output reg         mmio_error,

    output reg         sd_sck,
    output reg         sd_mosi,
    output wire        sd_csn,
    input  wire        sd_miso
);
  localparam [31:0] ID_VALUE   = 32'h5344_5331;   // "SDS1"
  localparam [31:0] CAPS_VALUE = 32'h0000_0001;   // solo SPI

  localparam [5:0] REG_ID     = 6'd0;
  localparam [5:0] REG_CAPS   = 6'd1;
  localparam [5:0] REG_CTRL   = 6'd2;
  localparam [5:0] REG_STATUS = 6'd3;
  localparam [5:0] REG_DATA   = 6'd4;

  reg       cs;
  reg [7:0] div;
  reg       busy, done;
  reg [7:0] count;       // ciclos que quedan del semiperiodo
  reg [2:0] bits_left;
  reg [7:0] tx_shift, rx_shift, rx_data;

  assign sd_csn = !cs;

  wire [5:0] word = address[7:2];

  always @* begin
    read_data = 32'd0;
    mmio_error = 1'b0;
    if (select) begin
      if (|address[15:8] || |address[1:0] || (write && write_mask != 4'b1111))
        mmio_error = 1'b1;
      else begin
        case (word)
          REG_ID:     begin read_data = ID_VALUE;   mmio_error = write; end
          REG_CAPS:   begin read_data = CAPS_VALUE; mmio_error = write; end
          REG_CTRL: begin
            read_data = {16'd0, div, 7'd0, cs};
            // Solo CS y DIV: MODE distinto de 0 y los reservados son error.
            mmio_error = write && (busy || |(write_data & 32'hFFFF_00FE));
          end
          REG_STATUS: begin read_data = {30'd0, done, busy}; mmio_error = write; end
          REG_DATA: begin
            read_data = {24'd0, rx_data};
            mmio_error = write && (busy || |write_data[31:8]);
          end
          default:    mmio_error = 1'b1;
        endcase
      end
    end
  end

  wire accept = select && write && !mmio_error;

  always @(posedge clk) begin
    if (reset) begin
      cs <= 1'b0;
      div <= 8'hFF;          // lento hasta que el software diga otra cosa
      busy <= 1'b0;
      done <= 1'b0;
      count <= 8'd0;
      bits_left <= 3'd0;
      tx_shift <= 8'hFF;
      rx_shift <= 8'h00;
      rx_data <= 8'h00;
      sd_sck <= 1'b0;
      sd_mosi <= 1'b1;
    end else if (busy) begin
      if (count != 8'd0) begin
        count <= count - 8'd1;
      end else begin
        count <= div;
        if (!sd_sck) begin
          sd_sck <= 1'b1;
        end else begin
          sd_sck <= 1'b0;
          rx_shift <= {rx_shift[6:0], sd_miso};
          if (bits_left == 3'd0) begin
            busy <= 1'b0;
            done <= 1'b1;
            rx_data <= {rx_shift[6:0], sd_miso};
            sd_mosi <= 1'b1;
          end else begin
            bits_left <= bits_left - 3'd1;
            tx_shift <= {tx_shift[6:0], 1'b1};
            sd_mosi <= tx_shift[6];
          end
        end
      end
    end else if (accept && word == REG_CTRL) begin
      cs <= write_data[0];
      div <= write_data[15:8];
    end else if (accept && word == REG_DATA) begin
      busy <= 1'b1;
      done <= 1'b0;
      count <= div;
      bits_left <= 3'd7;
      tx_shift <= write_data[7:0];
      sd_mosi <= write_data[7];
    end
  end
endmodule

`default_nettype wire
