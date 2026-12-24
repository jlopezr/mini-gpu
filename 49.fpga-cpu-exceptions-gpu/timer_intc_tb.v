`timescale 1ns / 1ps
`default_nettype none

// timer_mmio.v e intc_mmio.v, con el contrato de bloque MMIO: `select` de un
// ciclo, y `read_data`/`mmio_error` validos en ese ciclo.
module timer_intc_tb;

  reg clk = 1'b0;
  reg reset = 1'b1;
  always #5 clk = ~clk;

  // Timer.
  reg t_select = 0, t_write = 0;
  reg [15:0] t_addr = 0;
  reg [31:0] t_wdata = 0;
  wire [31:0] t_rdata;
  wire t_err, t_event;

  timer_mmio #(.CLK_HZ(32'd50_000_000)) timer (
      .clk(clk), .reset(reset), .select(t_select), .write(t_write),
      .write_mask(4'b1111), .address(t_addr), .write_data(t_wdata),
      .read_data(t_rdata), .mmio_error(t_err), .event_pulse(t_event));

  // Controlador.
  reg i_select = 0, i_write = 0;
  reg [15:0] i_addr = 0;
  reg [31:0] i_wdata = 0;
  wire [31:0] i_rdata;
  wire i_err, irq;
  reg ev_timer = 0, ev_vblank = 0;
  reg [2:0] master_error = 0;
  reg lvl_serial = 0, lvl_input = 0, lvl_audio = 0;

  intc_mmio intc (
      .clk(clk), .reset(reset), .select(i_select), .write(i_write),
      .write_mask(4'b1111), .address(i_addr), .write_data(i_wdata),
      .read_data(i_rdata), .mmio_error(i_err),
      .ev_timer(ev_timer), .ev_vblank(ev_vblank), .master_error(master_error),
      .lvl_serial_rx(lvl_serial), .lvl_input(lvl_input), .lvl_audio_low(lvl_audio),
      .irq(irq));

  reg [31:0] got;
  reg got_err;
  integer events;

  // Un acceso: select un ciclo; se muestrea en ese mismo ciclo.
  task t_access(input w, input [15:0] a, input [31:0] d);
    begin
      @(negedge clk);
      t_select = 1; t_write = w; t_addr = a; t_wdata = d;
      #1; got = t_rdata; got_err = t_err;
      @(negedge clk);
      t_select = 0; t_write = 0;
    end
  endtask

  task i_access(input w, input [15:0] a, input [31:0] d);
    begin
      @(negedge clk);
      i_select = 1; i_write = w; i_addr = a; i_wdata = d;
      #1; got = i_rdata; got_err = i_err;
      @(negedge clk);
      i_select = 0; i_write = 0;
    end
  endtask

  task check(input [255:0] what, input [31:0] value, input [31:0] expected);
    begin
      if (value !== expected) $fatal(1, "%0s: expected %08x, got %08x", what, expected, value);
    end
  endtask

  always @(posedge clk) if (t_event) events <= events + 1;

  // Un pulso de un ciclo en una entrada del controlador.
  task pulse_timer;
    begin @(negedge clk); ev_timer = 1; @(negedge clk); ev_timer = 0; end
  endtask

  initial begin
    $dumpvars(0, timer_intc_tb);
    events = 0;
    repeat (3) @(negedge clk);
    reset = 0;

    // ---------------- timer ----------------
    t_access(0, 16'h18, 0);  check("HZ", got, 32'd50_000_000);
    if (got_err) $fatal(1, "HZ error");
    t_access(1, 16'h18, 1);  if (!got_err) $fatal(1, "write HZ accepted");
    t_access(1, 16'h00, 1);  if (!got_err) $fatal(1, "write TIME_LO accepted");
    t_access(0, 16'h1c, 0);  if (!got_err) $fatal(1, "offset 0x1c accepted");
    t_access(1, 16'h10, 32'h4);  if (!got_err) $fatal(1, "reserved CTRL bits accepted");

    // El contador cuenta, y TIME_HI es el de la lectura de TIME_LO.
    t_access(0, 16'h00, 0);
    begin : count
      reg [31:0] a, b;
      a = got;
      repeat (10) @(negedge clk);
      t_access(0, 16'h00, 0);
      b = got;
      if (b <= a) $fatal(1, "TIME no avanza: %0d -> %0d", a, b);
      t_access(0, 16'h04, 0);
      check("TIME_HI", got, 32'd0);
    end

    // Un disparo: COMPARE = ahora + 30, ENABLE.
    events = 0;
    t_access(0, 16'h00, 0);
    t_access(1, 16'h08, got + 32'd30);
    t_access(1, 16'h0c, 0);
    t_access(1, 16'h10, 32'h1);
    repeat (60) @(negedge clk);
    check("one-shot events", events, 1);
    t_access(0, 16'h10, 0);
    check("CTRL desarmado", got, 32'd0);

    // Periodico cada 20 ciclos: unos 5 disparos en 110.
    events = 0;
    t_access(1, 16'h14, 32'd20);
    t_access(0, 16'h00, 0);
    t_access(1, 16'h08, got + 32'd10);
    t_access(1, 16'h10, 32'h3);
    repeat (110) @(negedge clk);
    t_access(1, 16'h10, 32'h0);
    if (events < 4 || events > 6) $fatal(1, "periodico: %0d disparos", events);

    // Un COMPARE ya pasado dispara enseguida.
    events = 0;
    t_access(1, 16'h08, 32'd1);
    t_access(1, 16'h0c, 0);
    t_access(1, 16'h10, 32'h1);
    repeat (5) @(negedge clk);
    check("compare pasado", events, 1);

    // ---------------- controlador ----------------
    // Un evento se captura aunque este deshabilitado, y no levanta irq.
    pulse_timer();
    i_access(0, 16'h00, 0);  check("PENDING", got, 32'h1);
    @(negedge clk);
    if (irq) $fatal(1, "irq sin ENABLE");
    i_access(0, 16'h0c, 0);  check("CLAIM sin activas", got, 32'hffff_ffff);

    // Habilitado, sube (con un ciclo de latencia) y CLAIM da la fuente.
    i_access(1, 16'h04, 32'h1);
    repeat (2) @(negedge clk);
    if (!irq) $fatal(1, "irq no sube");
    i_access(0, 16'h08, 0);  check("ACTIVE", got, 32'h1);
    i_access(0, 16'h0c, 0);  check("CLAIM", got, 32'd0);

    // W1C lo borra; ACTIVE y CLAIM no se escriben.
    i_access(1, 16'h00, 32'h1);
    repeat (2) @(negedge clk);
    if (irq) $fatal(1, "irq no baja tras W1C");
    i_access(0, 16'h00, 0);  check("PENDING borrado", got, 32'h0);
    i_access(1, 16'h08, 1);  if (!got_err) $fatal(1, "write ACTIVE accepted");
    i_access(1, 16'h0c, 1);  if (!got_err) $fatal(1, "write CLAIM accepted");
    i_access(0, 16'h14, 0);  if (!got_err) $fatal(1, "offset 0x14 accepted");

    // Si llega un evento en el ciclo en que se borra el bit, gana la captura.
    @(negedge clk);
    i_select = 1; i_write = 1; i_addr = 16'h00; i_wdata = 32'h1;
    ev_timer = 1;
    @(negedge clk);
    i_select = 0; i_write = 0; ev_timer = 0;
    i_access(0, 16'h00, 0);  check("captura gana", got, 32'h1);
    i_access(1, 16'h00, 32'h1);

    // Prioridad: la de menor indice. VBLANK (1) y un nivel (4).
    i_access(1, 16'h04, 32'h1f);
    @(negedge clk); ev_vblank = 1; @(negedge clk); ev_vblank = 0;
    lvl_input = 1;
    repeat (2) @(negedge clk);
    i_access(0, 16'h0c, 0);  check("CLAIM vblank", got, 32'd1);
    i_access(1, 16'h00, 32'h2);
    repeat (2) @(negedge clk);
    i_access(0, 16'h0c, 0);  check("CLAIM nivel", got, 32'd4);
    // Escribir 1 en un nivel no hace nada: sigue hasta que el periferico cede.
    i_access(1, 16'h00, 32'h10);
    repeat (2) @(negedge clk);
    i_access(0, 16'h00, 0);  check("nivel sigue", got, 32'h10);
    lvl_input = 0;
    repeat (2) @(negedge clk);
    i_access(0, 16'h00, 0);  check("nivel cede", got, 32'h0);
    if (irq) $fatal(1, "irq con todo limpio");

    // MASTER_ERR: un bit por maestro, W1C, y levanta MASTER_ERROR.
    i_access(1, 16'h04, 32'h4);
    @(negedge clk); master_error = 3'b010; @(negedge clk); master_error = 0;
    i_access(0, 16'h10, 0);  check("MASTER_ERR", got, 32'h2);
    i_access(0, 16'h00, 0);  check("MASTER_ERROR pendiente", got, 32'h4);
    repeat (2) @(negedge clk);
    if (!irq) $fatal(1, "irq de MASTER_ERROR");
    i_access(1, 16'h10, 32'h2);
    i_access(0, 16'h10, 0);  check("MASTER_ERR borrado", got, 32'h0);
    // Borrar MASTER_ERR no borra la fuente: eso es otro W1C.
    i_access(0, 16'h00, 0);  check("fuente sigue", got, 32'h4);
    i_access(1, 16'h00, 32'h4);

    $display("PASS: timer_intc");
    $finish;
  end

  initial begin
    #500000;
    $fatal(1, "timeout");
  end

endmodule

`default_nettype wire
