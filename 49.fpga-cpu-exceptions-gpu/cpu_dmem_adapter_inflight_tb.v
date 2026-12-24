`timescale 1ns / 1ps
// Regresion del cuelgue del racer con billboards (diciembre de 2026): los contadores
// de cpu_dmem_adapter eran de 4 bits y con 16 o mas peticiones en vuelo un LOAD
// recibia el acuse de una escritura (y el rdata de una escritura es la ultima rafaga
// leida por cualquier maestro, aqui la del video). Adaptador -> puente -> fabric ->
// controlador -> SDRAM, con un lector de video en el puerto 2. N STORE seguidos a
// lineas distintas y un LOAD de un testigo, cuyo valor es distinto de lo que el
// video lee. Se comprueba el testigo tras cada N.
module cpu_dmem_adapter_inflight_tb;
  reg clk = 1'b0, clk_mem = 1'b0;
  always #10 clk = ~clk;      // 50 MHz
  always #5 clk_mem = ~clk_mem;
  reg reset = 1'b1, reset_mem = 1'b1;

  reg d_valid = 0;
  reg [31:0] d_addr = 0, d_wdata = 0;
  reg [3:0] d_wen = 0;
  wire d_ready, d_rvalid, d_error, wb_dirty;
  wire [31:0] d_rdata;
  wire p_valid, p_ready, p_write, p_rsp_valid, p_rsp_ready, p_rsp_error;
  wire [31:0] p_addr;
  wire [127:0] p_wdata, p_rsp_rdata;
  wire [15:0] p_wmask;
  wire init_done_mem;
  reg s1 = 0, init_done = 0;
  always @(posedge clk) begin s1 <= init_done_mem; init_done <= s1; end

  cpu_dmem_adapter adapter_i(
      .clk(clk), .reset(reset), .init_done(init_done), .cpu_halted(1'b0), .flush_request(1'b0),
      .dmem_valid(d_valid), .dmem_address(d_addr), .dmem_write_data(d_wdata),
      .dmem_write_enable(d_wen), .dmem_ready(d_ready), .dmem_read_data(d_rdata),
      .dmem_read_line(), .dmem_rvalid(d_rvalid), .dmem_error(d_error), .wb_dirty(wb_dirty),
      .mmio_req(), .mmio_ack(1'b0), .mmio_write(), .mmio_write_mask(),
      .mmio_address(), .mmio_write_data(), .mmio_read_data(32'd0), .mmio_error(1'b0),
      .req_valid(p_valid), .req_ready(p_ready), .req_write(p_write),
      .req_addr(p_addr), .req_wdata(p_wdata), .req_wmask(p_wmask),
      .rsp_valid(p_rsp_valid), .rsp_ready(p_rsp_ready), .rsp_rdata(p_rsp_rdata),
      .rsp_error(p_rsp_error), .merge_count(), .flush_count());

  wire e0, re0, rv0, f0, we0;
  wire [177:0] rq0;
  wire [128:0] rs0;
  fabric_fifo_bridge #(.FIFO_ADDR_WIDTH(2)) bridge0(
      .master_clk(clk), .master_reset(reset),
      .req_valid(p_valid), .req_ready(p_ready), .req_urgent(1'b0),
      .req_write(p_write), .req_addr(p_addr), .req_wdata(p_wdata), .req_wmask(p_wmask),
      .rsp_valid(p_rsp_valid), .rsp_ready(p_rsp_ready), .rsp_rdata(p_rsp_rdata),
      .rsp_error(p_rsp_error), .mem_clk(clk_mem), .mem_reset(reset_mem),
      .mem_req_empty(e0), .mem_req_rd_en(re0), .mem_req_rd_valid(rv0), .mem_req_data(rq0),
      .mem_rsp_full(f0), .mem_rsp_wr_en(we0), .mem_rsp_data(rs0), .dbg_req_ptrs());

  // "Video": lee sin parar la zona 0x10000, llena de 0x8D7B.
  reg video_on = 0;
  reg [31:0] v_addr = 32'h0001_0000;
  wire v_ready, v_rsp_valid, e2, re2, rv2, f2, we2;
  wire [177:0] rq2;
  wire [128:0] rs2;
  always @(posedge clk)
    if (video_on && v_ready) v_addr <= 32'h0001_0000 | ((v_addr + 16) & 32'h0000_0FFF);
  fabric_fifo_bridge #(.FIFO_ADDR_WIDTH(2)) bridge2(
      .master_clk(clk), .master_reset(reset),
      .req_valid(video_on), .req_ready(v_ready), .req_urgent(1'b0),
      .req_write(1'b0), .req_addr(v_addr), .req_wdata(128'd0), .req_wmask(16'd0),
      .rsp_valid(v_rsp_valid), .rsp_ready(1'b1), .rsp_rdata(), .rsp_error(),
      .mem_clk(clk_mem), .mem_reset(reset_mem),
      .mem_req_empty(e2), .mem_req_rd_en(re2), .mem_req_rd_valid(rv2), .mem_req_data(rq2),
      .mem_rsp_full(f2), .mem_rsp_wr_en(we2), .mem_rsp_data(rs2), .dbg_req_ptrs());

  wire rq_v, rq_r, rq_w, done, busy;
  wire [23:0] rq_a;
  wire [127:0] rq_d, rdata;
  wire [15:0] rq_m;
  memory_fabric_fifo_6 fabric_i(
      .clk(clk_mem), .reset(reset_mem),
      .p0_req_empty(e0), .p0_req_rd_en(re0), .p0_req_rd_valid(rv0), .p0_req_data(rq0),
      .p0_rsp_full(f0), .p0_rsp_wr_en(we0), .p0_rsp_data(rs0),
      .p1_req_empty(1'b1), .p1_req_rd_en(), .p1_req_rd_valid(1'b0), .p1_req_data(178'd0),
      .p1_rsp_full(1'b0), .p1_rsp_wr_en(), .p1_rsp_data(),
      .p2_req_empty(e2), .p2_req_rd_en(re2), .p2_req_rd_valid(rv2), .p2_req_data(rq2),
      .p2_rsp_full(f2), .p2_rsp_wr_en(we2), .p2_rsp_data(rs2),
      .p3_req_empty(1'b1), .p3_req_rd_en(), .p3_req_rd_valid(1'b0), .p3_req_data(178'd0),
      .p3_rsp_full(1'b0), .p3_rsp_wr_en(), .p3_rsp_data(),
      .p4_req_empty(1'b1), .p4_req_rd_en(), .p4_req_rd_valid(1'b0), .p4_req_data(178'd0),
      .p4_rsp_full(1'b0), .p4_rsp_wr_en(), .p4_rsp_data(),
      .p5_req_empty(1'b1), .p5_req_rd_en(), .p5_req_rd_valid(1'b0), .p5_req_data(178'd0),
      .p5_rsp_full(1'b0), .p5_rsp_wr_en(), .p5_rsp_data(),
      .sdram_req_valid(rq_v), .sdram_req_ready(rq_r), .sdram_req_write(rq_w),
      .sdram_req_addr(rq_a), .sdram_req_wdata(rq_d), .sdram_req_wmask(rq_m),
      .sdram_done(done), .sdram_rdata(rdata), .busy(busy), .dbg_trace_idx(5'd0));

  wire cke, csn, rasn, casn, wen;
  wire [12:0] sa;
  wire [1:0] sba, dqm;
  wire [15:0] dq;
  sdram_controller_128 #(.CLK_FREQ_HZ(100_000_000), .POWERUP_DELAY_US(2),
                         .READ_DELAY_CYCLES(2)) controller_i(
      .clk(clk_mem), .reset(reset_mem), .req_valid(rq_v), .req_write(rq_w), .req_addr(rq_a),
      .req_wdata(rq_d), .req_wmask(rq_m), .req_ready(rq_r), .done(done), .rdata(rdata),
      .init_done(init_done_mem), .busy(), .sdram_clk(), .sdram_cke(cke), .sdram_csn(csn),
      .sdram_rasn(rasn), .sdram_casn(casn), .sdram_wen(wen), .sdram_a(sa), .sdram_ba(sba),
      .sdram_dqm(dqm), .sdram_d(dq));
  sdram_model #(.POWERUP_DELAY_NS(2000), .READ_DELAY_CYCLES(0)) sdram_i(
      .clk(clk_mem), .cke(cke), .csn(csn), .rasn(rasn), .casn(casn),
      .wen(wen), .a(sa), .ba(sba), .dqm(dqm), .dq(dq));

  // Peticiones del puerto 0 sin contestar, contadas sin limite.
  integer real_out = 0, peak = 0, at_read = 0;
  always @(posedge clk) if (p_valid && p_ready && !p_write) at_read = real_out;
  always @(posedge clk) if (!reset) begin
    real_out = real_out + ((p_valid && p_ready) ? 1 : 0) - (p_rsp_valid ? 1 : 0);
    if (real_out > peak) peak = real_out;
  end

  // Un acceso, como la CPU: se mantiene hasta que se acepta. Las senales
  // cambian en el flanco de bajada.
  task access(input [31:0] a, input [31:0] w, input [3:0] be);
    begin
      @(negedge clk);
      d_valid = 1; d_addr = a; d_wdata = w; d_wen = be;
      while (!d_ready) @(negedge clk);
      @(posedge clk);
      #1 d_valid = 0;
    end
  endtask
  reg [31:0] got;
  task load(input [31:0] a);
    begin
      access(a, 0, 4'h0);
      while (!d_rvalid) begin @(posedge clk); #1; end
      got = d_rdata;
    end
  endtask

  integer n, i, bad, first_bad, total_bad;
  initial begin
    repeat (10) @(posedge clk);
    reset = 0; reset_mem = 0;
    wait (init_done);
    // zona de "video" y la palabra testigo
    for (i = 0; i < 1024; i = i + 1) access(32'h0001_0000 + i * 4, 32'h8D7B8D7B, 4'hF);
    access(32'h0000_8004, 32'd77, 4'hF);
    load(32'h0000_8004);
    repeat (50) @(posedge clk);
    video_on = 0;
    total_bad = 0; first_bad = 0;
    for (n = 1; n <= 200; n = n + 1) begin
      load(32'h0001_0000);  // lo ultimo leido: cielo
      peak = 0;
      for (i = 0; i < n; i = i + 1) access(32'h0000_1000 + i * 16, i, 4'hF);
      load(32'h0000_8004);
      if (got !== 32'd77) begin
        total_bad = total_bad + 1;
        if (!first_bad) first_bad = n;
        $display("N=%0d pico=%0d  LOAD devuelve %h  <-- MAL (en vuelo al pedir %0d)", n, peak, got, at_read);
      end else if (n % 8 == 0)
        $display("N=%0d pico=%0d  LOAD devuelve %h", n, peak, got);
      repeat (400) @(posedge clk);
    end
    $display("fallos %0d de 200; primer N que falla %0d", total_bad, first_bad);
    if (total_bad == 0) $display("PASS: cpu_dmem_adapter_inflight_tb");
    else $display("FAIL: cpu_dmem_adapter_inflight_tb");
    $finish;
  end
  initial begin #80_000_000; $display("TIMEOUT"); $finish; end
endmodule
