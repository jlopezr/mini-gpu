`timescale 1ns / 1ps
`default_nettype none

/*
 * Registros de sistema (CSR) de la CPU del 48.
 * Diseno: 1.isa/excepciones-interrupciones.md (§3 y §4).
 *
 * Los lee y escribe cpu.v con CSRR/CSRW/CSRRW, y los actualizan la entrada de
 * excepcion y ERET. Los tres eventos llegan de WB, uno por instruccion, asi que
 * no coinciden; si lo hicieran, gana la entrada de excepcion y luego ERET.
 *
 *   0x000 STATUS    [0] IE  [1] PIE  [2] EE  [3] IN_EXC
 *   0x001 EPC       PC de retorno (escribible)
 *   0x002 CAUSE     bit 31 = interrupcion; si no, codigo de excepcion
 *   0x003 TVEC      manejador, alineado a palabra
 *   0x004 BADADDR   direccion del ultimo fallo de memoria
 *   0x005 IRQ_MASK  mascara de lineas IRQ (la usa la fase de interrupciones)
 *   0x006 SCRATCH   libre para el manejador
 *
 * Un numero de CSR que no existe se avisa en `rd_valid`; cpu.v lo convierte en
 * ERROR_INVALID_ENCODING al ejecutar la instruccion.
 */
module cpu_csr (
    input  wire        clk,
    input  wire        reset,

    // Lectura combinacional por numero de CSR (cpu.v la usa desde MEM).
    input  wire [11:0] rd_addr,
    output reg  [31:0] rd_data,
    output reg         rd_valid,

    // Escritura de CSRW/CSRRW, al retirar.
    input  wire        wr_en,
    input  wire [11:0] wr_addr,
    input  wire [31:0] wr_data,

    // Entrada de excepcion sincrona, desde WB.
    input  wire        exc_take,
    input  wire [31:0] exc_epc,
    input  wire [31:0] exc_cause,
    input  wire [31:0] exc_badaddr,
    input  wire        exc_badaddr_valid,

    // ERET, al retirar.
    input  wire        eret_take,

    output wire        ie,
    output wire        ee,
    output wire        in_exc,
    output wire [31:0] tvec,
    output wire [31:0] epc,
    output wire [31:0] irq_mask
);

  localparam [11:0] CSR_STATUS   = 12'h000;
  localparam [11:0] CSR_EPC      = 12'h001;
  localparam [11:0] CSR_CAUSE    = 12'h002;
  localparam [11:0] CSR_TVEC     = 12'h003;
  localparam [11:0] CSR_BADADDR  = 12'h004;
  localparam [11:0] CSR_IRQ_MASK = 12'h005;
  localparam [11:0] CSR_SCRATCH  = 12'h006;

  reg status_ie;
  reg status_pie;
  reg status_ee;
  reg status_in_exc;
  reg [31:0] epc_r;
  reg [31:0] cause_r;
  reg [31:0] tvec_r;
  reg [31:0] badaddr_r;
  reg [31:0] irq_mask_r;
  reg [31:0] scratch_r;

  assign ie = status_ie;
  assign ee = status_ee;
  assign in_exc = status_in_exc;
  assign tvec = tvec_r;
  assign epc = epc_r;
  assign irq_mask = irq_mask_r;

  always @* begin
    rd_valid = 1'b1;
    case (rd_addr)
      CSR_STATUS:   rd_data = {28'd0, status_in_exc, status_ee, status_pie, status_ie};
      CSR_EPC:      rd_data = epc_r;
      CSR_CAUSE:    rd_data = cause_r;
      CSR_TVEC:     rd_data = tvec_r;
      CSR_BADADDR:  rd_data = badaddr_r;
      CSR_IRQ_MASK: rd_data = irq_mask_r;
      CSR_SCRATCH:  rd_data = scratch_r;
      default: begin
        rd_data = 32'd0;
        rd_valid = 1'b0;
      end
    endcase
  end

  always @(posedge clk) begin
    if (reset) begin
      status_ie <= 1'b0;
      status_pie <= 1'b0;
      status_ee <= 1'b0;
      status_in_exc <= 1'b0;
      epc_r <= 32'd0;
      cause_r <= 32'd0;
      tvec_r <= 32'd0;
      badaddr_r <= 32'd0;
      irq_mask_r <= 32'd0;
      scratch_r <= 32'd0;
    end else if (exc_take) begin
      epc_r <= {exc_epc[31:2], 2'b00};
      cause_r <= exc_cause;
      if (exc_badaddr_valid) badaddr_r <= exc_badaddr;
      status_pie <= status_ie;
      status_ie <= 1'b0;
      status_in_exc <= 1'b1;
    end else if (eret_take) begin
      status_ie <= status_pie;
      status_in_exc <= 1'b0;
    end else if (wr_en) begin
      case (wr_addr)
        CSR_STATUS: begin
          status_ie <= wr_data[0];
          status_pie <= wr_data[1];
          status_ee <= wr_data[2];
          status_in_exc <= wr_data[3];
        end
        CSR_EPC:      epc_r <= {wr_data[31:2], 2'b00};
        CSR_CAUSE:    cause_r <= wr_data;
        CSR_TVEC:     tvec_r <= {wr_data[31:2], 2'b00};
        CSR_BADADDR:  badaddr_r <= wr_data;
        CSR_IRQ_MASK: irq_mask_r <= wr_data;
        CSR_SCRATCH:  scratch_r <= wr_data;
        default: ;
      endcase
    end
  end

endmodule

`default_nettype wire
