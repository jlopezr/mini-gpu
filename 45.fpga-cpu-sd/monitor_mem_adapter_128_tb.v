`timescale 1ns/1ps
`default_nettype none

// El monitor accede a SDRAM con la CPU parada Y en marcha. Parada, espera a que
// el bufer de escrituras de la CPU se vacie; en marcha, no (podria no vaciarse).
module monitor_mem_adapter_128_tb;
  reg clk = 0;
  always #5 clk = !clk;

  reg reset = 1, init_done = 1, cpu_halted = 1, wb_dirty = 0;
  reg [31:0] address = 0;
  reg [7:0] byte_data = 0;
  reg [127:0] line_data = 0;
  reg write_byte = 0, write_line = 0, read = 0;
  wire [7:0] read_data;
  wire [31:0] read_word;
  wire ready, error;
  wire req_valid, req_write, rsp_ready, mmio_req, mmio_write;
  wire [31:0] req_addr, mmio_address, mmio_write_data;
  wire [127:0] req_wdata;
  wire [15:0] req_wmask;
  wire [3:0] mmio_write_mask;
  reg rsp_valid = 0;

  // Una SDRAM de 16 lineas que contesta al ciclo siguiente.
  reg [127:0] store [0:15];
  reg [127:0] rsp_rdata = 0;
  integer i, b, requests = 0;
  always @(posedge clk) begin
    if (rsp_valid && rsp_ready) rsp_valid <= 0;
    if (req_valid) begin
      requests = requests + 1;
      if (req_write)
        for (b = 0; b < 16; b = b + 1)
          if (req_wmask[b]) store[req_addr[7:4]][8*b +: 8] <= req_wdata[8*b +: 8];
      rsp_rdata <= store[req_addr[7:4]];
      rsp_valid <= 1;
    end
  end

  monitor_mem_adapter_128 dut(
      .clk(clk), .reset(reset), .init_done(init_done),
      .cpu_halted(cpu_halted), .wb_dirty(wb_dirty),
      .mem_address(address), .mem_write_data(byte_data),
      .mem_write_enable(write_byte), .mem_write_word(32'd0),
      .mem_write_word_enable(1'b0), .mem_write_line(line_data),
      .mem_write_line_enable(write_line), .mem_read_enable(read),
      .mem_read_data(read_data), .mem_read_word(read_word),
      .mem_ready(ready), .mem_error(error),
      .mmio_req(mmio_req), .mmio_ack(1'b0), .mmio_write(mmio_write),
      .mmio_write_mask(mmio_write_mask), .mmio_address(mmio_address),
      .mmio_write_data(mmio_write_data), .mmio_read_data(32'd0),
      .mmio_error(1'b0),
      .req_valid(req_valid), .req_ready(1'b1), .req_write(req_write),
      .req_addr(req_addr), .req_wdata(req_wdata), .req_wmask(req_wmask),
      .rsp_valid(rsp_valid), .rsp_ready(rsp_ready),
      .rsp_rdata(rsp_rdata), .rsp_error(1'b0));

  task check(input condition, input [511:0] message);
    if (!condition) begin
      $display("FAIL: %0s", message);
      $fatal;
    end
  endtask

  // Un pulso de peticion; espera la respuesta como mucho `limit` ciclos.
  task access(input [31:0] at, input do_byte, input do_line, input do_read,
              input integer limit, output done);
    integer waited;
    begin
      @(negedge clk);
      address = at; write_byte = do_byte; write_line = do_line; read = do_read;
      @(negedge clk);
      write_byte = 0; write_line = 0; read = 0;
      done = ready;
      for (waited = 0; waited < limit && !done; waited = waited + 1) begin
        @(negedge clk);
        done = ready;
      end
    end
  endtask

  reg done;
  integer previous;

  initial begin
    for (i = 0; i < 16; i = i + 1) store[i] = 128'd0;
    repeat (3) @(negedge clk);
    reset = 0;

    // Parada: como siempre.
    byte_data = 8'hA5;
    access(32'h13, 1, 0, 0, 20, done);
    check(done && !error, "byte con la CPU parada");
    access(32'h13, 0, 0, 1, 20, done);
    check(done && !error && read_data == 8'hA5, "lectura con la CPU parada");

    // Parada y con el bufer sucio: espera, y sigue cuando baja.
    wb_dirty = 1;
    previous = requests;
    access(32'h13, 0, 0, 1, 20, done);
    check(!done && requests == previous, "parada: debia esperar a wb_dirty");
    wb_dirty = 0;
    for (i = 0; i < 10 && !done; i = i + 1) begin @(negedge clk); done = ready; end
    check(done && !error, "parada: debia seguir al bajar wb_dirty");

    // En marcha: byte, linea y lectura, aunque el bufer este sucio.
    cpu_halted = 0;
    wb_dirty = 1;
    byte_data = 8'h5A;
    access(32'h21, 1, 0, 0, 20, done);
    check(done && !error, "byte con la CPU en marcha");
    line_data = 128'h0F0E0D0C_0B0A0908_07060504_03020100;
    access(32'h40, 0, 1, 0, 20, done);
    check(done && !error && store[4] == line_data, "linea con la CPU en marcha");
    access(32'h21, 0, 0, 1, 20, done);
    check(done && !error && read_data == 8'h5A, "lectura con la CPU en marcha");

    // Fuera de la SDRAM sigue siendo error, parada o no.
    previous = requests;
    access(32'h0200_0000, 0, 0, 1, 20, done);
    check(done && error && requests == previous, "fuera de rango");

    $display("PASS: monitor_mem_adapter_128");
    $finish;
  end
endmodule

`default_nettype wire
