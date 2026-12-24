`timescale 1ns / 1ps
`default_nettype none

// Excepciones precisas, ERET y las instrucciones CSR de la familia 0x3E
// (1.isa/excepciones-interrupciones.md). Las instrucciones van codificadas a
// mano: opcode 0x3E = 0xF800_0000, tipo en [15:12] (1 BREAK, 2 ERET, 3 CSRR,
// 4 CSRW, 5 CSRRW), numero de CSR en [11:0]. CSR: 0 STATUS, 1 EPC, 2 CAUSE,
// 3 TVEC, 4 BADADDR, 6 SCRATCH. STATUS = {IN_EXC, EE, PIE, IE}.
module cpu_exception_tb;

  reg clk = 1'b0;
  reg reset = 1'b1;
  reg run_request = 1'b0;
  reg halt_request = 1'b0;
  reg step_request = 1'b0;
  reg [4:0] debug_register_address = 5'd0;
  reg [31:0] imem_read_data = 32'h0000_0000;
  reg imem_rvalid = 1'b0;

  wire halted;
  wire error;
  wire [7:0] error_code;
  wire instruction_retired;
  wire imem_valid;
  wire [31:0] imem_address;
  wire [31:0] debug_register_data;
  wire [31:0] debug_pc;

  reg [31:0] instruction_memory[0:63];
  integer retired_count = 0;
  integer k;

  localparam [31:0] HALT = 32'hfc00_0000;
  localparam [31:0] BAD_OPCODE = 32'hd800_0000;  // invalid opcode (code 1)
  localparam [31:0] TRAP = 32'hf800_0000;        // legacy TRAP (code 3)
  localparam [31:0] BREAK = 32'hf800_1000;       // BREAK (code 8)
  localparam [31:0] ERET = 32'hf800_2000;

  always #5 clk = ~clk;

  cpu dut (
      .irq(1'b0), .clk(clk),
      .reset(reset),
      .soft_reset(1'b0),
      .run_request(run_request),
      .halt_request(halt_request),
      .step_request(step_request),
      .halted(halted),
      .error(error),
      .error_code(error_code),
      .instruction_retired(instruction_retired),
      .imem_valid(imem_valid),
      .imem_address(imem_address),
      .imem_read_data(imem_read_data),
      .imem_ready(1'b1),
      .imem_rvalid(imem_rvalid),
      .dmem_valid(),
      .dmem_address(),
      .dmem_write_data(),
      .dmem_write_enable(),
      .dmem_read_data(32'h0000_0000),
      .dmem_ready(1'b0),
      .dmem_rvalid(1'b0),
      .dmem_error(1'b0),
      .debug_register_address(debug_register_address),
      .debug_register_data(debug_register_data),
      .debug_pc(debug_pc),
      .dcache_lookup_address(), .dcache_hit(1'b0), .dcache_read_data(32'd0),
      .dcache_mem_advance(), .dcache_ex_load(), .dcache_ex_store(),
      .dcache_ex_write_data(), .dcache_ex_write_enable()
  );

  always @(posedge clk) begin
    imem_rvalid <= imem_valid;
    if (imem_valid) imem_read_data <= instruction_memory[imem_address[7:2]];
    if (reset) retired_count <= 0;
    else if (instruction_retired) retired_count <= retired_count + 1;
  end

  task clear_memory;
    begin
      for (k = 0; k < 64; k = k + 1) instruction_memory[k] = HALT;
    end
  endtask

  task reset_cpu;
    begin
      @(negedge clk);
      reset = 1'b1;
      repeat (2) @(negedge clk);
      reset = 1'b0;
      @(negedge clk);
    end
  endtask

  task run_to_halt;
    begin
      reset_cpu();
      run_request = 1'b1;
      @(negedge clk);
      run_request = 1'b0;
      wait (!halted);
      wait (halted);
      @(posedge clk);
      #1;
    end
  endtask

  task expect_register;
    input [4:0] address;
    input [31:0] expected;
    begin
      debug_register_address = address;
      repeat (2) @(posedge clk);
      #1;
      if (debug_register_data !== expected)
        $fatal(1, "R%0d mismatch: expected %08x, got %08x", address, expected,
               debug_register_data);
    end
  endtask

  task expect_error;
    input [7:0] code;
    begin
      if (!error) $fatal(1, "expected error %0d, none", code);
      if (error_code !== code) $fatal(1, "error code: expected %0d, got %0d", code, error_code);
    end
  endtask

  task expect_no_error;
    begin
      if (error) $fatal(1, "unexpected error %0d", error_code);
    end
  endtask

  // Principio comun: TVEC = 0x40, EE = 1, R6 = 7; despues, en la palabra 5, lo
  // que provoca la excepcion (se pone aparte). Palabras 6 en adelante: lo que
  // sigue a la instruccion que falla.
  task prologue;
    begin
      instruction_memory[0] = 32'h4020_0040;  // MOVI R1, 0x40
      instruction_memory[1] = 32'hf801_4003;  // CSRW TVEC, R1
      instruction_memory[2] = 32'h4040_0004;  // MOVI R2, 4 (EE)
      instruction_memory[3] = 32'hf802_4000;  // CSRW STATUS, R2
      instruction_memory[4] = 32'h40c0_0007;  // MOVI R6, 7
    end
  endtask

  initial begin
    $dumpvars(0, cpu_exception_tb);

    // --- Sin manejador (EE = 0) todo sigue como en el 45: para con error.
    clear_memory();
    instruction_memory[0] = TRAP;
    run_to_halt();
    expect_error(8'd3);
    if (debug_pc !== 32'h0) $fatal(1, "TRAP: PC %08x", debug_pc);

    clear_memory();
    instruction_memory[0] = BREAK;
    run_to_halt();
    expect_error(8'd8);

    clear_memory();
    instruction_memory[0] = BAD_OPCODE;
    run_to_halt();
    expect_error(8'd1);

    // --- Instrucciones CSR: lectura, escritura e intercambio.
    clear_memory();
    instruction_memory[0] = 32'h4020_0100;  // MOVI R1, 0x100
    instruction_memory[1] = 32'hf801_4006;  // CSRW SCRATCH, R1
    instruction_memory[2] = 32'hf840_3006;  // CSRR R2, SCRATCH
    instruction_memory[3] = 32'h4080_0055;  // MOVI R4, 0x55
    instruction_memory[4] = 32'hf864_5006;  // CSRRW R3, SCRATCH, R4
    instruction_memory[5] = 32'hf8a0_3006;  // CSRR R5, SCRATCH
    instruction_memory[6] = HALT;
    run_to_halt();
    expect_no_error();
    expect_register(5'd2, 32'h0000_0100);
    expect_register(5'd3, 32'h0000_0100);
    expect_register(5'd5, 32'h0000_0055);

    // Un CSR que no existe, y un tipo sin asignar: codificacion invalida.
    clear_memory();
    instruction_memory[0] = 32'hf840_3007;  // CSRR R2, 0x007
    run_to_halt();
    expect_error(8'd5);

    clear_memory();
    instruction_memory[0] = 32'hf800_6000;  // tipo 6
    run_to_halt();
    expect_error(8'd5);

    // --- Una excepcion va al manejador; nada posterior llega a retirarse.
    clear_memory();
    prologue();
    instruction_memory[5] = BAD_OPCODE;
    instruction_memory[6] = 32'h4180_00aa;  // MOVI R12, 0xAA (no debe ejecutarse)
    instruction_memory[16] = 32'hf900_3002;  // CSRR R8, CAUSE
    instruction_memory[17] = 32'hf920_3001;  // CSRR R9, EPC
    instruction_memory[18] = 32'hf960_3000;  // CSRR R11, STATUS
    instruction_memory[19] = HALT;
    run_to_halt();
    expect_no_error();
    expect_register(5'd6, 32'd7);
    expect_register(5'd12, 32'd0);
    expect_register(5'd8, 32'd1);
    expect_register(5'd9, 32'h0000_0014);
    expect_register(5'd11, 32'h0000_000c);  // IN_EXC | EE
    if (debug_pc !== 32'h0000_0050) $fatal(1, "handler PC %08x", debug_pc);

    // --- ERET: el manejador salta la instruccion y vuelve.
    clear_memory();
    prologue();
    instruction_memory[5] = BAD_OPCODE;
    instruction_memory[6] = 32'h4180_00aa;  // MOVI R12, 0xAA
    instruction_memory[7] = 32'hf9a0_3000;  // CSRR R13, STATUS
    instruction_memory[8] = HALT;
    instruction_memory[16] = 32'hf900_3002;  // CSRR R8, CAUSE
    instruction_memory[17] = 32'hf920_3001;  // CSRR R9, EPC
    instruction_memory[18] = 32'h4140_0004;  // MOVI R10, 4
    instruction_memory[19] = 32'h0529_5000;  // ADD R9, R9, R10
    instruction_memory[20] = 32'hf809_4001;  // CSRW EPC, R9
    instruction_memory[21] = 32'hf960_3000;  // CSRR R11, STATUS
    instruction_memory[22] = ERET;
    run_to_halt();
    expect_no_error();
    expect_register(5'd8, 32'd1);
    expect_register(5'd11, 32'h0000_000c);
    expect_register(5'd12, 32'h0000_00aa);
    expect_register(5'd13, 32'h0000_0004);  // IN_EXC fuera, EE sigue
    expect_register(5'd6, 32'd7);

    // --- BREAK y el TRAP de siempre son excepciones con su causa.
    clear_memory();
    prologue();
    instruction_memory[5] = BREAK;
    instruction_memory[16] = 32'hf900_3002;  // CSRR R8, CAUSE
    instruction_memory[17] = 32'hf920_3001;  // CSRR R9, EPC
    instruction_memory[18] = HALT;
    run_to_halt();
    expect_no_error();
    expect_register(5'd8, 32'd8);
    expect_register(5'd9, 32'h0000_0014);

    clear_memory();
    prologue();
    instruction_memory[5] = TRAP;
    instruction_memory[16] = 32'hf900_3002;
    instruction_memory[17] = HALT;
    run_to_halt();
    expect_no_error();
    expect_register(5'd8, 32'd3);

    // --- Un acceso desalineado deja su direccion en BADADDR.
    clear_memory();
    prologue();
    instruction_memory[5] = 32'h4020_0002;  // MOVI R1, 2
    instruction_memory[6] = 32'h5461_0000;  // LOAD R3, [R1]: desalineado
    instruction_memory[16] = 32'hf900_3002;  // CSRR R8, CAUSE
    instruction_memory[17] = 32'hf9c0_3004;  // CSRR R14, BADADDR
    instruction_memory[18] = HALT;
    run_to_halt();
    expect_no_error();
    expect_register(5'd8, 32'd2);
    expect_register(5'd14, 32'd2);

    // --- Un segundo fallo dentro del manejador para la maquina con el error;
    // EPC y CAUSE conservan los del primero.
    clear_memory();
    prologue();
    instruction_memory[5] = BAD_OPCODE;
    instruction_memory[16] = BREAK;
    run_to_halt();
    expect_error(8'd8);
    if (dut.csr_epc !== 32'h0000_0014) $fatal(1, "EPC cambiado: %08x", dut.csr_epc);

    // --- Un CSR inexistente dentro de un programa con EE=1 tambien se toma.
    clear_memory();
    prologue();
    instruction_memory[5] = 32'hf840_3007;  // CSRR R2, 0x007
    instruction_memory[16] = 32'hf900_3002;
    instruction_memory[17] = HALT;
    run_to_halt();
    expect_no_error();
    expect_register(5'd8, 32'd5);

    $display("PASS: cpu exceptions");
    $finish;
  end

  initial begin
    #2000000;
    $fatal(1, "timeout");
  end

endmodule

`default_nettype wire
