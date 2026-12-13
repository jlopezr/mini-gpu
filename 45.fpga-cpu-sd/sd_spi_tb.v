`timescale 1ns/1ns
`default_nettype none

/*
 * Banco de `sd_spi` a traves del camino MMIO real: mmio_mux + mmio_decoder +
 * sd_spi. Se mira el dato y el error en el ciclo del `ack`, que es lo que ve
 * la CPU. Al otro lado, un esclavo SPI modo 0 que contesta como una SD a CMD0.
 */
module sd_spi_tb;
  reg clk = 1'b0;
  always #10 clk = !clk;           // 50 MHz

  reg reset = 1'b1;

  reg         req = 1'b0, req_write = 1'b0;
  reg  [3:0]  req_mask = 4'hF;
  reg  [31:0] req_address = 32'd0, req_wdata = 32'd0;
  wire        ack;

  wire        select, write;
  wire [3:0]  write_mask;
  wire [31:0] address, write_data, read_data;
  wire        error;

  mmio_mux mux_i(
      .clk(clk), .reset(reset),
      .a_req(1'b0), .a_ack(), .a_write(1'b0), .a_write_mask(4'h0),
      .a_address(32'd0), .a_write_data(32'd0),
      .b_req(req), .b_ack(ack), .b_write(req_write), .b_write_mask(req_mask),
      .b_address(req_address), .b_write_data(req_wdata),
      .select(select), .write(write), .write_mask(write_mask),
      .address(address), .write_data(write_data));

  wire        sd_select, sd_error;
  wire [31:0] sd_read_data;

  mmio_decoder #(.HAS_SD(1)) decoder_i(
      .clk(clk), .select(select), .write(write), .write_mask(write_mask),
      .address(address),
      .video_select(), .video_read_data(32'd0), .video_error(1'b0),
      .serial_select(), .serial_read_data(32'd0),
      .input_select(), .input_read_data(32'd0), .input_error(1'b0),
      .audio_select(), .audio_read_data(32'd0), .audio_error(1'b0),
      .sd_select(sd_select), .sd_read_data(sd_read_data), .sd_error(sd_error),
      .perf_select(), .perf_read_data(32'd0),
      .phase_select(), .phase_read_data(32'd0), .phase_error(1'b0),
      .read_data(read_data), .error(error));

  wire sck, mosi, csn;
  reg  miso = 1'b1;

  sd_spi dut(
      .clk(clk), .reset(reset), .select(sd_select), .write(write),
      .write_mask(write_mask), .address(address[15:0]),
      .write_data(write_data), .read_data(sd_read_data), .mmio_error(sd_error),
      .sd_sck(sck), .sd_mosi(mosi), .sd_csn(csn), .sd_miso(miso));

  // ---- Tarjeta --------------------------------------------------------------
  reg [47:0] command = {48{1'b1}};
  reg [7:0]  reply = 8'hFF;
  integer    reply_bits = 0, reply_wait = 0, idle_clocks = 0;

  always @(posedge sck) begin
    if (csn) begin
      if (mosi) idle_clocks = idle_clocks + 1;
      command = {48{1'b1}};
    end else begin
      command = {command[46:0], mosi};
      if (command == 48'h40_00000000_95) begin
        reply = 8'h01;
        reply_wait = 9;          // un byte de hueco: R1 empieza alineado a byte
        reply_bits = 8;
        command = {48{1'b1}};
      end
    end
  end

  // La tarjeta cambia MISO en el flanco de bajada, con 14 ns de retardo, que es
  // el maximo de una SD en velocidad normal.
  always @(negedge sck) begin
    if (csn) miso <= #14 1'b1;
    else if (reply_wait > 1) reply_wait = reply_wait - 1;
    else if (reply_bits > 0) begin
      reply_wait = 0;
      miso <= #14 reply[reply_bits - 1];
      reply_bits = reply_bits - 1;
    end else miso <= #14 1'b1;
  end

  // ---- Accesos --------------------------------------------------------------
  localparam [31:0] BASE = 32'h8080_0000;
  integer failures = 0;
  reg [31:0] value;
  reg        fault;

  task access(input is_write, input [31:0] addr, input [31:0] wdata,
              input [3:0] mask);
    begin
      @(negedge clk);
      req = 1'b1; req_write = is_write; req_address = addr;
      req_wdata = wdata; req_mask = mask;
      @(posedge ack);
      @(negedge clk);
      value = read_data;
      fault = error;
      req = 1'b0;
    end
  endtask

  task check(input [255:0] what, input [31:0] got, input [31:0] expected);
    if (got !== expected) begin
      $display("FAIL %0s: %h, esperado %h", what, got, expected);
      failures = failures + 1;
    end
  endtask

  task load(input [31:0] offset, input [31:0] expected, input [255:0] what);
    begin
      access(1'b0, BASE + offset, 32'd0, 4'hF);
      check(what, {31'd0, fault}, 32'd0);
      check(what, value, expected);
    end
  endtask

  task store(input [31:0] offset, input [31:0] wdata, input expected_fault,
             input [255:0] what);
    begin
      access(1'b1, BASE + offset, wdata, 4'hF);
      check(what, {31'd0, fault}, {31'd0, expected_fault});
    end
  endtask

  task xfer(input [7:0] out, output [7:0] in);
    integer guard;
    begin
      store(32'h10, {24'd0, out}, 1'b0, "envio");
      guard = 0;
      access(1'b0, BASE + 32'h0C, 32'd0, 4'hF);
      while (value[0] && guard < 10000) begin
        access(1'b0, BASE + 32'h0C, 32'd0, 4'hF);
        guard = guard + 1;
      end
      check("DONE", value, 32'h2);
      access(1'b0, BASE + 32'h10, 32'd0, 4'hF);
      in = value[7:0];
    end
  endtask

  // Periodo de SCK medido, para comprobar el divisor.
  time last_rise = 0, period = 0;
  always @(posedge sck) begin
    period = $time - last_rise;
    last_rise = $time;
  end

  reg [7:0] r;
  integer i, tries, divider;
  reg [47:0] cmd0;

  initial begin
    repeat (4) @(posedge clk);
    reset = 1'b0;

    load(32'h00, 32'h5344_5331, "ID");
    load(32'h04, 32'h0000_0001, "CAPS");
    load(32'h08, 32'h0000_FF00, "CTRL tras reset");
    load(32'h0C, 32'h0000_0000, "STATUS tras reset");
    check("CS en reposo", {31'd0, csn}, 32'd1);
    check("SCK en reposo", {31'd0, sck}, 32'd0);
    check("MOSI en reposo", {31'd0, mosi}, 32'd1);

    // Errores que no deben tener efecto.
    store(32'h00, 32'd0, 1'b1, "escribir ID");
    store(32'h04, 32'd0, 1'b1, "escribir CAPS");
    store(32'h0C, 32'd0, 1'b1, "escribir STATUS");
    store(32'h08, 32'h0000_0010, 1'b1, "MODE reservado");
    store(32'h08, 32'h0001_0000, 1'b1, "bit reservado");
    store(32'h10, 32'h0000_0100, 1'b1, "DATA de 9 bits");
    store(32'h14, 32'd0, 1'b1, "hueco");
    store(32'h20, 32'd0, 1'b1, "DMA sin implementar");
    access(1'b1, BASE + 32'h08, 32'h1, 4'h1);
    check("mascara parcial", {31'd0, fault}, 32'd1);
    access(1'b0, BASE + 32'h02, 32'd0, 4'hF);
    check("desalineado", {31'd0, fault}, 32'd1);
    load(32'h08, 32'h0000_FF00, "CTRL intacto");
    load(32'h0C, 32'h0000_0000, "nada en marcha");

    // Ocupado: ni otro byte ni cambiar CTRL.
    store(32'h08, 32'h0000_1F00, 1'b0, "DIV=31");
    store(32'h10, 32'h0000_00A5, 1'b0, "primer byte");
    store(32'h10, 32'h0000_005A, 1'b1, "DATA con BUSY");
    store(32'h08, 32'h0000_0001, 1'b1, "CTRL con BUSY");
    load(32'h0C, 32'h0000_0001, "BUSY");
    repeat (600) @(posedge clk);
    load(32'h0C, 32'h0000_0002, "DONE");

    // CMD0 a tres velocidades, con la tarjeta contestando.
    for (i = 0; i < 3; i = i + 1) begin
      divider = (i == 0) ? 62 : (i == 1) ? 1 : 0;
      store(32'h08, divider << 8, 1'b0, "CS alto");
      idle_clocks = 0;
      repeat (10) xfer(8'hFF, r);
      check("pulsos de arranque", idle_clocks, 32'd80);
      check("periodo SCK", period[31:0], 40 * (divider + 1));

      store(32'h08, (divider << 8) | 1, 1'b0, "CS bajo");
      check("CS activo", {31'd0, csn}, 32'd0);
      cmd0 = 48'h40_00000000_95;
      for (tries = 5; tries >= 0; tries = tries - 1)
        xfer(cmd0[tries * 8 +: 8], r);
      r = 8'hFF;
      for (tries = 0; tries < 8 && r[7]; tries = tries + 1) xfer(8'hFF, r);
      check("R1 de CMD0", {24'd0, r}, 32'h01);
      store(32'h08, divider << 8, 1'b0, "soltar CS");
    end

    if (failures != 0) $fatal(1, "sd_spi_tb: %0d fallos", failures);
    $display("PASS sd_spi_tb");
    $finish;
  end

  initial begin
    #5_000_000;
    $fatal(1, "sd_spi_tb: tiempo agotado");
  end
endmodule

`default_nettype wire
