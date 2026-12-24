`timescale 1ns / 1ps
`default_nettype none

// Banco de cpu_csr.v: reset, lectura y escritura de cada CSR, entrada de
// excepcion, ERET y numeros inexistentes. Diseno: 1.isa/excepciones-interrupciones.md.
module cpu_csr_tb;

  reg clk = 1'b0;
  reg reset = 1'b1;
  reg [11:0] rd_addr = 12'd0;
  wire [31:0] rd_data;
  wire rd_valid;
  reg wr_en = 1'b0;
  reg [11:0] wr_addr = 12'd0;
  reg [31:0] wr_data = 32'd0;
  reg exc_take = 1'b0;
  reg [31:0] exc_epc = 32'd0;
  reg [31:0] exc_cause = 32'd0;
  reg [31:0] exc_badaddr = 32'd0;
  reg exc_badaddr_valid = 1'b0;
  reg eret_take = 1'b0;
  wire ie, ee, in_exc;
  wire [31:0] tvec, epc, irq_mask;

  always #5 clk = ~clk;

  cpu_csr dut (
      .clk(clk), .reset(reset),
      .rd_addr(rd_addr), .rd_data(rd_data), .rd_valid(rd_valid),
      .wr_en(wr_en), .wr_addr(wr_addr), .wr_data(wr_data),
      .exc_take(exc_take), .exc_epc(exc_epc), .exc_cause(exc_cause),
      .exc_badaddr(exc_badaddr), .exc_badaddr_valid(exc_badaddr_valid),
      .eret_take(eret_take),
      .ie(ie), .ee(ee), .in_exc(in_exc), .tvec(tvec), .epc(epc), .irq_mask(irq_mask)
  );

  task write_csr(input [11:0] addr, input [31:0] value);
    begin
      @(negedge clk);
      wr_en = 1'b1; wr_addr = addr; wr_data = value;
      @(negedge clk);
      wr_en = 1'b0;
    end
  endtask

  task expect_csr(input [11:0] addr, input [31:0] expected);
    begin
      rd_addr = addr;
      #1;
      if (!rd_valid) $fatal(1, "CSR %03x deberia existir", addr);
      if (rd_data !== expected)
        $fatal(1, "CSR %03x: esperado %08x, leido %08x", addr, expected, rd_data);
    end
  endtask

  initial begin
    $dumpvars(0, cpu_csr_tb);
    repeat (3) @(negedge clk);
    reset = 1'b0;

    // Tras el reset todo vale cero y las excepciones estan desactivadas.
    expect_csr(12'h000, 32'd0);
    expect_csr(12'h001, 32'd0);
    expect_csr(12'h002, 32'd0);
    expect_csr(12'h003, 32'd0);
    expect_csr(12'h004, 32'd0);
    expect_csr(12'h005, 32'd0);
    expect_csr(12'h006, 32'd0);
    if (ie || ee || in_exc) $fatal(1, "estado tras reset");

    // Lectura y escritura. TVEC y EPC quedan alineados a palabra.
    write_csr(12'h006, 32'hCAFE_F00D);
    expect_csr(12'h006, 32'hCAFE_F00D);
    write_csr(12'h003, 32'h0000_0043);
    expect_csr(12'h003, 32'h0000_0040);
    write_csr(12'h001, 32'h0000_1237);
    expect_csr(12'h001, 32'h0000_1234);
    write_csr(12'h005, 32'h0000_0001);
    expect_csr(12'h005, 32'h0000_0001);
    write_csr(12'h004, 32'hDEAD_BEEF);
    expect_csr(12'h004, 32'hDEAD_BEEF);
    write_csr(12'h002, 32'h8000_0003);
    expect_csr(12'h002, 32'h8000_0003);

    // STATUS: los bits reservados se leen cero.
    write_csr(12'h000, 32'hFFFF_FFFF);
    expect_csr(12'h000, 32'h0000_000F);
    if (!ie || !ee || !in_exc) $fatal(1, "bits de STATUS");
    write_csr(12'h000, 32'h0000_0005);   // IE y EE
    expect_csr(12'h000, 32'h0000_0005);

    // Entrada de excepcion: guarda IE en PIE, desactiva IE y marca IN_EXC.
    @(negedge clk);
    exc_take = 1'b1; exc_epc = 32'h0000_0102; exc_cause = 32'd2;
    exc_badaddr = 32'h0000_0D79; exc_badaddr_valid = 1'b1;
    @(negedge clk);
    exc_take = 1'b0;
    expect_csr(12'h001, 32'h0000_0100);
    expect_csr(12'h002, 32'd2);
    expect_csr(12'h004, 32'h0000_0D79);
    expect_csr(12'h000, 32'h0000_000E);   // EE, PIE, IN_EXC; IE a cero
    if (ie || !ee || !in_exc) $fatal(1, "estado tras la entrada");

    // Sin direccion valida, BADADDR se conserva.
    @(negedge clk);
    exc_take = 1'b1; exc_epc = 32'h0000_0200; exc_cause = 32'd1;
    exc_badaddr = 32'h1111_1111; exc_badaddr_valid = 1'b0;
    @(negedge clk);
    exc_take = 1'b0;
    expect_csr(12'h004, 32'h0000_0D79);
    expect_csr(12'h001, 32'h0000_0200);

    // ERET restaura IE desde PIE y borra IN_EXC.
    write_csr(12'h000, 32'h0000_000E);
    @(negedge clk);
    eret_take = 1'b1;
    @(negedge clk);
    eret_take = 1'b0;
    expect_csr(12'h000, 32'h0000_0007);   // IE, PIE, EE
    if (!ie || in_exc) $fatal(1, "estado tras ERET");

    // Numeros que no existen.
    rd_addr = 12'h007; #1;
    if (rd_valid) $fatal(1, "0x007 no deberia existir");
    rd_addr = 12'hFFF; #1;
    if (rd_valid) $fatal(1, "0xFFF no deberia existir");
    // Y escribir en uno que no existe no cambia nada.
    write_csr(12'h007, 32'h1234_5678);
    expect_csr(12'h006, 32'hCAFE_F00D);

    // El reset lo deja todo a cero.
    @(negedge clk);
    reset = 1'b1;
    @(negedge clk);
    reset = 1'b0;
    expect_csr(12'h000, 32'd0);
    expect_csr(12'h006, 32'd0);

    $display("PASS: cpu_csr");
    $finish;
  end

endmodule

`default_nettype wire
