`timescale 1ns / 1ps
`default_nettype none

// Interrupciones en la CPU (1.isa/excepciones-interrupciones.md §6.1): se
// aceptan entre dos instrucciones, con STATUS.IE, IRQ_MASK[0] y !IN_EXC. La
// linea `irq` la mueve el banco; el controlador de verdad esta en intc_mmio.v.
// Codificacion como en cpu_exception_tb.v (CSR: 0 STATUS, 1 EPC, 2 CAUSE,
// 3 TVEC, 5 IRQ_MASK; STATUS = {IN_EXC, EE, PIE, IE}).
module cpu_interrupt_tb;

  reg clk = 1'b0;
  reg reset = 1'b1;
  reg run_request = 1'b0;
  reg [4:0] debug_register_address = 5'd0;
  reg [31:0] imem_read_data = 32'h0000_0000;
  reg imem_rvalid = 1'b0;
  reg irq = 1'b0;

  wire halted, error, instruction_retired, imem_valid;
  wire [7:0] error_code;
  wire [31:0] imem_address, debug_register_data, debug_pc;

  reg [31:0] instruction_memory[0:63];
  integer k;

  localparam [31:0] HALT = 32'hfc00_0000;
  localparam [31:0] ERET = 32'hf800_2000;

  always #5 clk = ~clk;

  cpu dut (
      .clk(clk), .reset(reset), .soft_reset(1'b0),
      .run_request(run_request), .halt_request(1'b0), .step_request(1'b0),
      .irq(irq),
      .halted(halted), .error(error), .error_code(error_code),
      .instruction_retired(instruction_retired),
      .imem_valid(imem_valid), .imem_address(imem_address),
      .imem_read_data(imem_read_data), .imem_ready(1'b1), .imem_rvalid(imem_rvalid),
      .dmem_valid(), .dmem_address(), .dmem_write_data(), .dmem_write_enable(),
      .dmem_read_data(32'h0), .dmem_ready(1'b0), .dmem_rvalid(1'b0), .dmem_error(1'b0),
      .debug_register_address(debug_register_address),
      .debug_register_data(debug_register_data), .debug_pc(debug_pc),
      .dcache_lookup_address(), .dcache_hit(1'b0), .dcache_read_data(32'd0),
      .dcache_mem_advance(), .dcache_ex_load(), .dcache_ex_store(),
      .dcache_ex_write_data(), .dcache_ex_write_enable()
  );

  always @(posedge clk) begin
    imem_rvalid <= imem_valid;
    if (imem_valid) imem_read_data <= instruction_memory[imem_address[7:2]];
  end

  // Modelo del controlador: la linea cae cuando el manejador ha entrado
  // `irq_limit` veces (el manejador de verdad leeria CLAIM y borraria la causa).
  integer entries;
  integer irq_limit;
  reg in_exc_q;
  always @(posedge clk) begin
    in_exc_q <= dut.csr_in_exc;
    if (reset) entries <= 0;
    else if (dut.csr_in_exc && !in_exc_q) begin
      entries <= entries + 1;
      if (entries + 1 >= irq_limit) irq <= 1'b0;
    end
  end

  task clear_memory;
    begin
      for (k = 0; k < 64; k = k + 1) instruction_memory[k] = HALT;
    end
  endtask

  task run_to_halt(input start_irq, input integer limit);
    begin
      irq = 1'b0;
      irq_limit = limit;
      @(negedge clk);
      reset = 1'b1;
      repeat (2) @(negedge clk);
      reset = 1'b0;
      @(negedge clk);
      irq = start_irq;
      run_request = 1'b1;
      @(negedge clk);
      run_request = 1'b0;
      wait (!halted);
      wait (halted);
      @(posedge clk);
      #1;
    end
  endtask

  task expect_register(input [4:0] address, input [31:0] expected);
    begin
      debug_register_address = address;
      repeat (2) @(posedge clk);
      #1;
      if (debug_register_data !== expected)
        $fatal(1, "R%0d mismatch: expected %08x, got %08x", address, expected,
               debug_register_data);
    end
  endtask

  // TVEC = 0x40, IRQ_MASK = m, STATUS = s; R10 = 1.
  task prologue(input [15:0] mask, input [15:0] status);
    begin
      instruction_memory[0] = 32'h4020_0040;           // MOVI R1, 0x40
      instruction_memory[1] = 32'hf801_4003;           // CSRW TVEC, R1
      instruction_memory[2] = 32'h4040_0000 | mask;    // MOVI R2, mask
      instruction_memory[3] = 32'hf802_4005;           // CSRW IRQ_MASK, R2
      instruction_memory[4] = 32'h4060_0000 | status;  // MOVI R3, status
      instruction_memory[5] = 32'hf803_4000;           // CSRW STATUS, R3
      instruction_memory[6] = 32'h4140_0001;           // MOVI R10, 1
    end
  endtask

  initial begin
    $dumpvars(0, cpu_interrupt_tb);

    // Sin IE, o con la mascara a cero, la linea no hace nada.
    clear_memory();
    prologue(16'd1, 16'd0);
    instruction_memory[7] = 32'h4180_00aa;             // MOVI R12, 0xAA
    instruction_memory[8] = HALT;
    run_to_halt(1'b1, 1);
    if (error) $fatal(1, "error %0d", error_code);
    if (entries !== 0) $fatal(1, "irq tomada con IE=0");
    expect_register(5'd12, 32'hAA);

    clear_memory();
    prologue(16'd0, 16'd1);
    instruction_memory[7] = 32'h4180_00aa;
    instruction_memory[8] = HALT;
    run_to_halt(1'b1, 1);
    if (entries !== 0) $fatal(1, "irq tomada con IRQ_MASK=0");
    expect_register(5'd12, 32'hAA);

    // Con IE e IRQ_MASK: se toma entre dos instrucciones, con la causa de
    // interrupcion, y ERET devuelve a la siguiente sin perder ninguna.
    clear_memory();
    prologue(16'd1, 16'd1);
    instruction_memory[7] = 32'h4180_00aa;             // MOVI R12, 0xAA
    instruction_memory[8] = 32'h41a0_00bb;             // MOVI R13, 0xBB
    instruction_memory[9] = HALT;
    instruction_memory[16] = 32'hf900_3002;            // CSRR R8, CAUSE
    instruction_memory[17] = 32'hf920_3001;            // CSRR R9, EPC
    instruction_memory[18] = 32'hf9c0_3000;            // CSRR R14, STATUS
    instruction_memory[19] = ERET;
    run_to_halt(1'b1, 1);
    if (error) $fatal(1, "error %0d", error_code);
    if (entries !== 1) $fatal(1, "entradas: %0d", entries);
    expect_register(5'd8, 32'h8000_0000);
    expect_register(5'd12, 32'hAA);
    expect_register(5'd13, 32'hBB);
    // EPC es una instruccion sin ejecutar: ninguna se pierde ni se repite, y
    // el manejador la ve con IN_EXC y sin IE (PIE conserva el IE de antes).
    debug_register_address = 5'd9;
    repeat (2) @(posedge clk);
    #1;
    if (debug_register_data < 32'h1c || debug_register_data > 32'h24)
      $fatal(1, "EPC fuera de rango: %08x", debug_register_data);
    expect_register(5'd14, 32'h0000_000a);  // IN_EXC | PIE

    // Con la linea fija, el manejador no se anida: tres entradas, una por
    // instruccion que avanza, y la cuenta sale exacta.
    clear_memory();
    prologue(16'd1, 16'd1);
    for (k = 7; k < 17; k = k + 1) instruction_memory[k] = 32'h0463_5000;  // ADD R3,R3,R10
    // R3 ya valia 1 (STATUS): la suma de diez da 11.
    instruction_memory[17] = HALT;
    instruction_memory[32] = 32'h05ef_5000;            // ADD R15, R15, R10
    instruction_memory[33] = ERET;
    // TVEC = 0x80 en este caso: otra direccion de manejador.
    instruction_memory[0] = 32'h4020_0080;
    run_to_halt(1'b1, 3);
    if (error) $fatal(1, "error %0d", error_code);
    if (entries !== 3) $fatal(1, "entradas: %0d", entries);
    expect_register(5'd15, 32'd3);
    expect_register(5'd3, 32'd11);

    $display("PASS: cpu interrupts");
    $finish;
  end

  initial begin
    #2000000;
    $fatal(1, "timeout");
  end

endmodule

`default_nettype wire
