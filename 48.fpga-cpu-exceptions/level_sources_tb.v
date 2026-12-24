`timescale 1ns / 1ps
`default_nettype none

// Las tres fuentes de nivel del controlador de interrupciones: SERIAL_RX
// (serial_port.v), INPUT (input_registers.v) y AUDIO_LOW (audio_mmio.v, con su
// registro LOW_WATER). Diseno en 1.isa/excepciones-interrupciones.md §6.2.
module level_sources_tb;

  reg clk = 1'b0;
  reg reset = 1'b1;
  always #5 clk = ~clk;

  // ---- serial_port ----
  reg s_select = 0, s_write = 0, host_push = 0;
  reg [7:0] s_addr = 0, host_push_data = 0;
  wire [31:0] s_rdata;
  wire [7:0] host_rx_free, host_tx_data, host_tx_count;
  wire rx_nonempty;

  serial_port serial (
      .clk(clk), .reset(reset), .select(s_select), .write(s_write),
      .write_mask(4'b1111), .address(s_addr), .write_data(32'd0),
      .read_data(s_rdata), .host_push(host_push), .host_push_data(host_push_data),
      .host_rx_free(host_rx_free), .host_pop(1'b0), .host_tx_data(host_tx_data),
      .host_tx_count(host_tx_count), .rx_nonempty(rx_nonempty));

  // ---- input_registers ----
  reg i_select = 0, i_write = 0, event_valid = 0;
  reg [7:0] i_addr = 0;
  reg [31:0] event_word = 0;
  wire [31:0] i_rdata;
  wire i_err, input_nonempty;
  wire [4:0] free_slots;

  input_registers inreg (
      .clk(clk), .reset(reset), .select(i_select), .write(i_write),
      .write_mask(4'b1111), .address(i_addr), .write_data(32'd0),
      .read_data(i_rdata), .input_error(i_err),
      .event_valid(event_valid), .event_word(event_word),
      .presence_write(1'b0), .presence_keyboard(1'b0), .presence_mouse(1'b0),
      .free_slots(free_slots), .input_nonempty(input_nonempty));

  // ---- audio_mmio ----
  reg a_select = 0, a_write = 0;
  reg [3:0] a_mask = 4'b1111;
  reg [15:0] a_addr = 0;
  reg [31:0] a_wdata = 0;
  wire [31:0] a_rdata;
  wire a_err, enabled, clear_underruns, audio_low;
  wire [31:0] ring_base, write_cursor;
  wire [4:0] ring_log2_frames;
  reg [31:0] read_cursor = 0;

  audio_mmio audio (
      .clk(clk), .reset(reset), .select(a_select), .write(a_write),
      .write_mask(a_mask), .address(a_addr), .write_data(a_wdata),
      .read_data(a_rdata), .mmio_error(a_err), .enabled(enabled),
      .ring_base(ring_base), .ring_log2_frames(ring_log2_frames),
      .write_cursor(write_cursor), .read_cursor(read_cursor),
      .fifo_level(16'd0), .fifo_empty(1'b1), .underruns(32'd0),
      .sample_ticks(32'd0), .asp_packets(32'd0), .asp_overruns(32'd0),
      .acr_n(20'd0), .acr_cts(20'd0), .acr_header(24'd0), .acr_sub_0(56'd0),
      .clear_underruns(clear_underruns), .audio_low(audio_low));

  reg [31:0] got;
  reg got_err;

  task check(input [255:0] what, input [31:0] value, input [31:0] expected);
    begin
      if (value !== expected) $fatal(1, "%0s: expected %08x, got %08x", what, expected, value);
    end
  endtask

  task a_access(input w, input [15:0] a, input [31:0] d);
    begin
      @(negedge clk);
      a_select = 1; a_write = w; a_addr = a; a_wdata = d;
      #1; got = a_rdata; got_err = a_err;
      @(negedge clk);
      a_select = 0; a_write = 0; a_mask = 4'b1111;
    end
  endtask

  // Un byte desde el monitor hacia la cola de entrada serie.
  task serial_push(input [7:0] b);
    begin
      @(negedge clk); host_push = 1; host_push_data = b;
      @(negedge clk); host_push = 0;
    end
  endtask

  // Leer DATA saca un byte; la cola lo ve un ciclo despues.
  task serial_read;
    begin
      @(negedge clk); s_select = 1; s_write = 0; s_addr = 8'h00;
      @(negedge clk); s_select = 0;
      @(negedge clk);
    end
  endtask

  task input_event(input [31:0] w);
    begin
      @(negedge clk); event_valid = 1; event_word = w;
      @(negedge clk); event_valid = 0;
    end
  endtask

  task input_read_event;
    begin
      @(negedge clk); i_select = 1; i_write = 0; i_addr = 8'h00;
      @(negedge clk); i_select = 0;
      @(negedge clk);
    end
  endtask

  initial begin
    $dumpvars(0, level_sources_tb);
    repeat (4) @(negedge clk);
    reset = 0;
    repeat (2) @(negedge clk);

    // ---- SERIAL_RX: sigue al contenido de la cola ----
    check("serial vacio", rx_nonempty, 0);
    serial_push(8'h41);
    @(negedge clk);
    check("serial con un byte", rx_nonempty, 1);
    serial_push(8'h42);
    serial_read;
    check("serial: queda un byte", rx_nonempty, 1);
    serial_read;
    check("serial vaciado", rx_nonempty, 0);

    // ---- INPUT: sigue a la FIFO de eventos ----
    check("input vacio", input_nonempty, 0);
    input_event(32'h0000_0401);
    @(negedge clk);
    check("input con un evento", input_nonempty, 1);
    input_event(32'h0000_0402);
    input_read_event;
    check("input: queda un evento", input_nonempty, 1);
    input_read_event;
    check("input vaciado", input_nonempty, 0);

    // ---- AUDIO_LOW ----
    check("audio_low con audio apagado", audio_low, 0);
    a_access(1, 16'h08, 32'h1);                      // ENABLE
    a_access(0, 16'h44, 0);   check("LOW_WATER de reset", got, 0);
    check("LOW_WATER=0 desactiva", audio_low, 0);

    a_access(1, 16'h14, 32'd100);                    // WRITE_CURSOR = 100
    a_access(1, 16'h44, 32'd64);                     // LOW_WATER = 64
    a_access(0, 16'h44, 0);   check("LOW_WATER leido", got, 64);
    check("error en LOW_WATER", got_err, 0);
    read_cursor = 32'd0;                             // 100 frames por consumir
    #1; check("anillo lleno, no bajo", audio_low, 0);
    read_cursor = 32'd36;                            // 64: justo en el umbral
    #1; check("en el umbral, no bajo", audio_low, 0);
    read_cursor = 32'd37;                            // 63 < 64
    #1; check("bajo el umbral", audio_low, 1);
    read_cursor = 32'd100;                           // anillo vacio
    #1; check("anillo vacio, bajo", audio_low, 1);

    // El manejador rellena el anillo: la fuente baja sola.
    a_access(1, 16'h14, 32'd200);
    #1; check("relleno, ya no bajo", audio_low, 0);

    // Lector por delante del escritor (resta negativa): no es "bajo".
    a_access(1, 16'h14, 32'd10);
    read_cursor = 32'd20;
    #1; check("lector adelantado", audio_low, 0);
    read_cursor = 32'd100;
    a_access(1, 16'h14, 32'd100);

    // Apagar el audio o LOW_WATER=0 la desactivan.
    #1; check("vuelve a estar bajo", audio_low, 1);
    a_access(1, 16'h08, 32'h0);
    #1; check("audio apagado", audio_low, 0);
    a_access(1, 16'h08, 32'h1);
    #1; check("audio encendido", audio_low, 1);
    a_access(1, 16'h44, 32'd0);
    #1; check("LOW_WATER=0", audio_low, 0);

    // Una escritura parcial es error y no cambia nada.
    a_mask = 4'b0011;
    a_access(1, 16'h44, 32'd999);
    check("escritura parcial", got_err, 1);
    a_access(0, 16'h44, 0);   check("LOW_WATER intacto", got, 0);

    // El reset lo borra.
    a_access(1, 16'h44, 32'd64);
    @(negedge clk); reset = 1; @(negedge clk); reset = 0;
    a_access(0, 16'h44, 0);   check("LOW_WATER tras reset", got, 0);

    $display("PASS: level_sources");
    $finish;
  end

  initial begin
    #500000;
    $fatal(1, "timeout");
  end

endmodule

`default_nettype wire
