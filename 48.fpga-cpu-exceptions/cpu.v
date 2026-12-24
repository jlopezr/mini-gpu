`default_nettype none

/*
 * Experimental pipelined MiniCPU.
 *
 * This prototype keeps the monitor-facing contract of the multicycle CPU:
 * reset starts halted, RUN starts free-running execution, STEP retires exactly
 * one instruction, and errors leave the architectural PC on the faulting
 * instruction.
 *
 * IF -> ID -> EX -> MEM -> WB. ID decodes, reads the register file (with a
 * bypass from WB) and computes load/store addresses; EX has the ALU, the
 * branch decision and MUL/DIV; MEM the data-memory access (section 04c).
 *
 * Forwarding map (grep the tags):
 *   FWD-MEM-EX MEM -> EX operand mux (ex_a, ex_b): the result of the
 *              instruction right before, for the ALU, branch compare,
 *              JALR/JR target, store data and MUL/DIV operands.
 *   FWD-WB-EX  WB -> EX, the same for the instruction two before. Both
 *              selected by ex_forward_mem/wb_a/b, decided in ID and
 *              registered.
 *   FWD-WB-ID  register-file bypass (id_op_a, id_op_b): the value WB writes
 *              this cycle, which the asynchronous read does not see yet.
 *   FWD-MEM-ID MEM -> ID, only into the address adder (id_address_base):
 *              the base of a load/store written by the instruction two
 *              before, from mem_result (not a MUL: section 04b).
 *   FWD-HOLD   an instruction held in EX (MUL/DIV, or a memory access in
 *              MEM ahead) latches its forwarded operands, since the
 *              producers move on.
 * Waits in ID (raw_hazard):
 *   MUL-use    the instruction in EX is a MUL: its product is summed in
 *              MEM and exists from WB on (FWD-WB-EX), one cycle later.
 *   load-use   the instruction in EX is a load: its data exists when it
 *              leaves MEM, and then comes from WB (FWD-WB-EX).
 *   AGI        a load/store whose base register is written by the
 *              instruction in EX (or by a MUL in MEM): the address is
 *              computed in ID, and forwarding from EX would put the ALU in
 *              front of the address adder in the same cycle. One cycle, and
 *              then the base comes from MEM (FWD-MEM-ID).
 *   Branches are decided in EX, not in ID with forwarded operands, for the
 *   same reason; prediction is what will recover their bubbles.
 *
 * Two resets. reset is the system one: the memories are reset with it, so
 * nothing is in flight afterwards. soft_reset is the monitor's RESET, which
 * restarts only the CPU while the I-cache and the D-cache may still owe it
 * responses (a program was running): it resets everything but the in-flight
 * bookkeeping (if_req_*, if_inflight, if_discard, mem_drop), and what is
 * in flight becomes dropped, as when the CPU stops.
 *
 * DIV/DIVU/REM/REMU run in EX, which holds them for several cycles
 * (section 04b); MEM goes on meanwhile, with bubbles. MUL/MULHI/MULFX are
 * pipelined: partial products in EX, their sum in MEM (section 04b).
 */
module cpu #(
    // REM/REMU right after their DIV/DIVU reuse its remainder instead of
    // dividing again. Invisible to the architecture: zero only changes cycles.
    parameter ALU_FAST_PATH = 1'b1,
    // Static branch prediction at the head of the IF queue, with a return
    // address stack (section 02b). Zero: every taken branch redirects from EX.
    parameter BRANCH_PREDICT = 1'b1,
    // Branch target buffer looked up with each fetch request (section 02c).
    // Needs BRANCH_PREDICT.
    parameter BTB = 1'b1,
    // 2^BTB_BITS entries, direct-mapped by pc[BTB_BITS+1:2], with a partial
    // tag of BTB_TAG_BITS bits above the index. Small values only make sense
    // in a testbench, to force aliasing.
    // 256 entries: 64 aliased enough to cost ~3 % (docs/analisis-rendimiento.md).
    parameter integer BTB_BITS = 8,
    parameter integer BTB_TAG_BITS = 10,
    // Familia ROP (opcode 0x37, 1.isa/isa.md §7.5) hacia rop_frontend. Con 0,
    // 0x37 es un opcode invalido, como antes, y los puertos rop_* no se usan.
    parameter ROP = 1'b0
) (
    input clk,
    input reset,
    input soft_reset,

    input run_request,
    input halt_request,
    input step_request,
    // Linea de interrupcion del controlador (intc_mmio.v). Se acepta en la
    // frontera de retirada si STATUS.IE, IRQ_MASK[0] y !IN_EXC.
    input irq,

    (* pipeline_stage = "_CTL" *) output reg halted,
    (* pipeline_stage = "WB" *) output reg error,
    (* pipeline_stage = "WB" *) output reg [7:0] error_code,
    (* pipeline_stage = "WB" *) output reg instruction_retired,

    // imem: peticion (valid/ready, aceptada cuando los dos estan altos) y
    // respuesta (rvalid + read_data, una por peticion y en orden).
    output imem_valid,
    (* pipeline_stage = "IF" *) output reg [31:0] imem_address,
    input imem_ready,
    input [31:0] imem_read_data,
    input imem_rvalid,

    // dmem, como imem: peticion (valid/ready, aceptada cuando los dos estan
    // altos) y respuesta (rvalid + read_data + error, una por peticion y en
    // orden). La peticion sale de los registros de MEM en su primer ciclo.
    output dmem_valid,
    output [31:0] dmem_address,
    output [31:0] dmem_write_data,
    output [3:0] dmem_write_enable,
    input dmem_ready,
    input [31:0] dmem_read_data,
    input dmem_rvalid,
    input dmem_error,
    // Hay un acceso a datos en MEM sin terminar: para STALL_MEM/STALL_MMIO.
    output dmem_waiting,
    // Consulta a la D-cache (dcache.v): la direccion del acceso que estara en
    // EX el ciclo siguiente; en EX, si acierta y la palabra; y lo que EX pasa
    // a MEM, para que la cache mezcle el STORE y cuente aciertos.
    output [31:0] dcache_lookup_address,
    input dcache_hit,
    input [31:0] dcache_read_data,
    output dcache_mem_advance,
    output dcache_ex_load,
    output dcache_ex_store,
    output [31:0] dcache_ex_write_data,
    output [3:0] dcache_ex_write_enable,

    input [4:0] debug_register_address,
    output [31:0] debug_register_data,
    output [31:0] debug_pc,

    // Why the ID -> EX transfer did not happen this cycle, one-hot and
    // registered (cpu_perf_counters, PIPELINE = 1): [0] MEM busy with a memory
    // access, [1] RAW hazard, [2] taken branch (the wrong-path instruction
    // that becomes a bubble, and ID empty until the target), [3] ID empty
    // for any other reason, [4] EX busy with MUL/DIV or FP32 (MULDIV = 1). All
    // zero: an instruction moved on, or the CPU is halted or stopping (STEP,
    // HALT, error).
    (* pipeline_stage = "_PERF" *) output reg [4:0] perf_stall,
    // One pulse per retired MUL/MULHI/MULFX/DIV/DIVU/REM/REMU or FP32, registered and
    // in the same cycle as instruction_retired.
    (* pipeline_stage = "WB" *) output reg perf_muldiv_retired,

    // ROP (§7.5): la microoperacion sale de MEM y se sostiene hasta rop_ready.
    // rop_rdata y los errores son del mismo ciclo (rop_frontend).
    output rop_valid,
    output [1:0] rop_uop,
    output [3:0] rop_ia,
    output [3:0] rop_ib,
    output [31:0] rop_da,
    output [31:0] rop_db,
    output [2:0] rop_op,
    output rop_clear,
    input rop_ready,
    input [31:0] rop_rdata,
    input rop_bad_value,
    input rop_error,
    // ROPSUBMIT.F: mientras espera, pide que se vacie el bufer de escrituras
    // (rop_fence) y espera a que no quede ninguna sin confirmar (mem_quiet).
    output rop_fence,
    input mem_quiet,
    // ROPWAIT INV: un pulso que invalida la D-cache.
    output rop_dcache_invalidate
);

  // Everything but the in-flight bookkeeping (header): reset or soft_reset.
  wire core_reset = reset || soft_reset;

  localparam [5:0] OPCODE_NOP = 6'h00;
  localparam [5:0] OPCODE_ADD = 6'h01;
  localparam [5:0] OPCODE_SUB = 6'h02;
  localparam [5:0] OPCODE_MULFX = 6'h03;
  localparam [5:0] OPCODE_AND = 6'h04;
  localparam [5:0] OPCODE_OR = 6'h05;
  localparam [5:0] OPCODE_XOR = 6'h06;
  localparam [5:0] OPCODE_SHL = 6'h07;
  localparam [5:0] OPCODE_SHR = 6'h08;
  localparam [5:0] OPCODE_SAR = 6'h09;
  localparam [5:0] OPCODE_MUL = 6'h0a;
  localparam [5:0] OPCODE_MULHI = 6'h0b;
  localparam [5:0] OPCODE_DIV = 6'h0c;
  localparam [5:0] OPCODE_DIVU = 6'h0d;
  localparam [5:0] OPCODE_REM = 6'h0e;
  localparam [5:0] OPCODE_REMU = 6'h0f;
  localparam [5:0] OPCODE_MOVI = 6'h10;
  localparam [5:0] OPCODE_ADDI = 6'h11;
  localparam [5:0] OPCODE_ANDI = 6'h12;
  localparam [5:0] OPCODE_ORI = 6'h13;
  localparam [5:0] OPCODE_XORI = 6'h14;
  localparam [5:0] OPCODE_LOAD = 6'h15;
  localparam [5:0] OPCODE_STORE = 6'h16;
  localparam [5:0] OPCODE_MOVHI = 6'h17;
  localparam [5:0] OPCODE_LOADB = 6'h18;
  localparam [5:0] OPCODE_LOADUB = 6'h19;
  localparam [5:0] OPCODE_STOREB = 6'h1a;
  localparam [5:0] OPCODE_LOADH = 6'h1b;
  localparam [5:0] OPCODE_LOADUH = 6'h1c;
  localparam [5:0] OPCODE_STOREH = 6'h1d;
  localparam [5:0] OPCODE_BEQ = 6'h20;
  localparam [5:0] OPCODE_BNE = 6'h21;
  localparam [5:0] OPCODE_BLT = 6'h22;
  localparam [5:0] OPCODE_BGE = 6'h23;
  localparam [5:0] OPCODE_BLTU = 6'h24;
  localparam [5:0] OPCODE_BGEU = 6'h25;
  localparam [5:0] OPCODE_SLT = 6'h26;
  localparam [5:0] OPCODE_SLTU = 6'h27;
  localparam [5:0] OPCODE_JAL = 6'h2c;
  localparam [5:0] OPCODE_JALR = 6'h2d;
  localparam [5:0] OPCODE_JR = 6'h2e;
  localparam [5:0] OPCODE_BRA = 6'h2f;
  localparam [5:0] OPCODE_GETTID = 6'h30;
  localparam [5:0] OPCODE_SSY = 6'h31;
  localparam [5:0] OPCODE_BAR = 6'h32;
  localparam [5:0] OPCODE_FADD = 6'h38;
  localparam [5:0] OPCODE_FSUB = 6'h39;
  localparam [5:0] OPCODE_FMUL = 6'h3a;
  localparam [5:0] OPCODE_FDIV = 6'h3b;
  localparam [5:0] OPCODE_FCMP = 6'h3c;  // FEQ/FLT/FLE: extra[1:0]
  localparam [5:0] OPCODE_FCVT = 6'h3d;  // FTOI/ITOF: extra[6:5], fbits extra[4:0]
  localparam [5:0] OPCODE_EXT = 6'h1e;   // func6 = instruction[5:0]
  localparam [5:0] EXT_MIN = 6'h00;
  localparam [5:0] EXT_MAX = 6'h01;
  localparam [5:0] EXT_MINU = 6'h02;
  localparam [5:0] EXT_MAXU = 6'h03;
  localparam [5:0] EXT_CLZ = 6'h09;
  localparam [5:0] OPCODE_TRAP = 6'h3e;
  localparam [5:0] OPCODE_HALT = 6'h3f;

  localparam [7:0] ERROR_NONE = 8'h00;
  localparam [7:0] ERROR_INVALID_OPCODE = 8'h01;
  localparam [7:0] ERROR_MEMORY_ACCESS = 8'h02;
  localparam [7:0] ERROR_EXPLICIT_TRAP = 8'h03;
  localparam [7:0] ERROR_DIVISION_BY_ZERO = 8'h04;
  localparam [7:0] ERROR_INVALID_ENCODING = 8'h05;
  localparam [7:0] ERROR_ROP = 8'h07;
  // BREAK (family 0x3E, type 1): an exception the handler can take; with the
  // exceptions off it stops the machine like TRAP, with this code.
  localparam [7:0] ERROR_BREAK = 8'h08;
  localparam [5:0] OPCODE_ROP = 6'h37;

  // The 0x3E family (1.isa/excepciones-interrupciones.md, Appendix A): the type
  // is instruction[15:12]. 0 is the TRAP of always, 1 BREAK. The others are
  // "system" operations that EX passes through and WB (or MEM) carries out.
  localparam [2:0] SYS_NONE = 3'd0;
  localparam [2:0] SYS_ERET = 3'd2;
  localparam [2:0] SYS_CSRR = 3'd3;
  localparam [2:0] SYS_CSRW = 3'd4;
  localparam [2:0] SYS_CSRRW = 3'd5;

  localparam [2:0] OPCLASS_NORMAL = 3'd0;
  localparam [2:0] OPCLASS_LOAD = 3'd1;
  localparam [2:0] OPCLASS_STORE = 3'd2;
  localparam [2:0] OPCLASS_BRANCH = 3'd3;
  localparam [2:0] OPCLASS_ERROR = 3'd4;
  // Stays in EX until the multiplier or divider is done, then becomes
  // OPCLASS_NORMAL with its result in ex_result.
  localparam [2:0] OPCLASS_MULDIV = 3'd5;
  localparam [2:0] OPCLASS_FP32 = 3'd6;
  // ROPSET/ROPSUBMIT/ROPWAIT/ROPSTATUS: MEM las entrega a rop_frontend.
  localparam [2:0] OPCLASS_ROP = 3'd7;

  // EX's ALU operation (ex_alu_op). b is the immediate when ex_alu_imm.
  localparam [4:0] ALU_ADD = 5'd0;
  localparam [4:0] ALU_SUB = 5'd1;
  localparam [4:0] ALU_AND = 5'd2;
  localparam [4:0] ALU_OR = 5'd3;
  localparam [4:0] ALU_XOR = 5'd4;
  localparam [4:0] ALU_SHL = 5'd5;
  localparam [4:0] ALU_SHR = 5'd6;
  localparam [4:0] ALU_SAR = 5'd7;
  localparam [4:0] ALU_SLT = 5'd8;
  localparam [4:0] ALU_SLTU = 5'd9;
  // FEQ/FLT/FLE: binary32 compares on the integer subtractor (no DAZ, NaN -> 0).
  localparam [4:0] ALU_FEQ = 5'd10;
  localparam [4:0] ALU_FLT = 5'd11;
  localparam [4:0] ALU_FLE = 5'd12;
  localparam [4:0] ALU_MIN = 5'd13;
  localparam [4:0] ALU_MAX = 5'd14;
  localparam [4:0] ALU_MINU = 5'd15;
  localparam [4:0] ALU_MAXU = 5'd16;
  localparam [4:0] ALU_CLZ = 5'd17;

  // Branch condition in EX (ex_branch_cond), comparing a with b.
  localparam [2:0] BRANCH_EQ = 3'd0;
  localparam [2:0] BRANCH_NE = 3'd1;
  localparam [2:0] BRANCH_LT = 3'd2;
  localparam [2:0] BRANCH_GE = 3'd3;
  localparam [2:0] BRANCH_LTU = 3'd4;
  localparam [2:0] BRANCH_GEU = 3'd5;
  localparam [2:0] BRANCH_ALWAYS = 3'd6;

  // Return address stack: entries, and bits to index them.
  localparam integer RAS_DEPTH = 8;
  localparam integer RAS_BITS = 3;

  localparam integer BTB_ENTRIES = 1 << BTB_BITS;

  // ======================================================================
  // DECLARATIONS (all before use, for Icarus elaboration)
  // ======================================================================

  /*
   * Pipeline stage of each register, for `tools/timing-wall --stages`.
   *
   * A register belongs to the stage whose logic reads it, i.e. where the
   * instruction is while it uses that register; the logic of stage X is then
   * the cone from the X registers to the X+1 registers. Registers named
   * `if_*`, `id_*`, `ex_*` and `wb_*` get their stage from the prefix and need
   * no attribute, and `ctl_*` goes to `_CTL`, the global run/halt/step
   * control; only the rest are tagged. Values starting with `_` are groups
   * that are not pipeline stages. Yosys keeps these attributes in hardware.json; it drops them on
   * memories, so the register file array is not tagged.
   */

  // Control
  reg ctl_step_active;
  reg ctl_start_pending;
  reg ctl_start_step_pending;
  wire wb_stops_machine;
  wire ctl_start;
  wire ctl_abort;
  wire ctl_fault;
  wire ctl_exc;               // a fault that goes to the handler (EE=1)
  wire ctl_fault_halt;        // a fault that stops the machine, as always
  wire ctl_eret;              // an ERET retires
  wire ctl_irq_ok;            // an interrupt would be accepted now
  wire ctl_irq;               // ... and is taken as this instruction retires
  wire ctl_wb_redirect;       // WB sends the fetch to the handler or back
  wire [31:0] ctl_wb_target;
  wire ctl_fetch_flush;       // the IF queue is emptied and restarted
  wire csr_ie, csr_ee, csr_in_exc;
  wire [31:0] csr_tvec, csr_epc, csr_irq_mask, csr_rd_data;
  wire csr_rd_valid;
  wire ctl_retire;
  wire ctl_retire_stop;
  wire ctl_flush;
  wire ctl_run;
  wire ctl_mem_advance;
  wire ctl_advance;
  wire ctl_memory;
  wire ctl_muldiv;
  (* pipeline_stage = "_PERF" *) reg perf_after_redirect;
  (* pipeline_stage = "_PERF" *) reg perf_after_predict;

  // Register file
  wire [31:0] register_a;
  wire [31:0] register_b;
  wire register_file_busy;
  wire register_write_enable;
  wire [4:0] register_write_address;
  wire [31:0] register_write_data;

  // IF: fetch queue. Entry 0 (if_valid/if_pc/if_instruction) is the head
  // that ID takes; entries 1 to 3 are behind it.
  reg if_valid, if_valid1, if_valid2, if_valid3;
  reg [31:0] if_pc, if_pc1, if_pc2, if_pc3;
  reg [31:0] if_instruction, if_instruction1, if_instruction2, if_instruction3;
  // Requests in flight, in order (section 02c): the PC of each, and whether
  // the BTB sent the next request to a target. A response takes its entry.
  reg [31:0] if_req_pc [0:3];
  reg if_req_btb [0:3];
  reg [31:0] if_req_target [0:3];
  // Fetched after a BTB hit, before the redirect: the fall-through slot.
  reg if_req_drop [0:3];
  reg [1:0] if_req_write;
  reg [1:0] if_req_read;
  wire [31:0] if_response_pc;
  wire if_response_btb;
  wire [31:0] if_response_target;
  wire if_response_drop;
  // Up to four: entries + in flight never pass four (imem_valid), but after
  // a redirect the queue is empty and all four can be in flight.
  reg [2:0] if_inflight;
  reg [2:0] if_discard;
  wire [2:0] if_used;
  wire if_accept;
  wire if_keep;
  wire if_pop;
  wire [2:0] if_inflight_next;
  reg if_valid_n, if_valid1_n, if_valid2_n, if_valid3_n;
  reg [31:0] if_pc_n, if_pc1_n, if_pc2_n, if_pc3_n;
  reg [31:0] if_instruction_n, if_instruction1_n, if_instruction2_n, if_instruction3_n;
  // Per entry: the BTB predicted it taken when it was fetched, and where.
  reg if_btb, if_btb1, if_btb2, if_btb3;
  reg [31:0] if_btb_target, if_btb_target1, if_btb_target2, if_btb_target3;
  reg if_btb_n, if_btb1_n, if_btb2_n, if_btb3_n;
  reg [31:0] if_btb_target_n, if_btb_target1_n, if_btb_target2_n, if_btb_target3_n;
  // A taken branch, registered: IF redirects the cycle after EX decides.
  reg if_redirect;
  reg [31:0] if_redirect_pc;
  // Predecode of the queue head, for ID's source registers (section 02).
  wire [5:0] if_opcode;
  wire if_compare_branch;
  wire if_store;
  wire if_memory;
  wire [4:0] if_src_a;
  wire [4:0] if_src_b;
  // Static prediction of the queue head (section 02b).
  wire if_call;
  wire if_return;
  wire if_static_taken;
  wire [31:0] if_static_target;
  wire if_predict_taken;
  wire [31:0] if_predict_target;
  wire if_take;
  wire if_predict_pop;
  reg [31:0] if_ras [0:RAS_DEPTH-1];
  reg [RAS_BITS-1:0] if_ras_top;
  reg [RAS_BITS:0] if_ras_count;
  // Branch target buffer (section 02c). Distributed RAM (LUTs), read in the
  // same cycle as imem_address: with 256 entries Yosys put the tags in EBR,
  // whose synchronous read pulled the next-fetch logic (ctl_advance) into its
  // address and left the CPU at 47.7 MHz; forced to LUTs it closes (52.2).
  reg [BTB_ENTRIES-1:0] if_btb_valid;
  (* ram_style = "distributed" *)
  reg [BTB_TAG_BITS-1:0] if_btb_tag [0:BTB_ENTRIES-1];
  (* ram_style = "distributed" *)
  reg [29:0] if_btb_dest [0:BTB_ENTRIES-1];
  (* ram_style = "distributed" *)
  reg [1:0] if_btb_counter [0:BTB_ENTRIES-1];
  (* ram_style = "distributed" *)
  reg if_btb_return [0:BTB_ENTRIES-1];
  wire [BTB_BITS-1:0] if_lookup_index;
  wire if_lookup_hit;
  wire if_lookup_taken;
  wire [31:0] if_lookup_target;
  // The lookup of the request accepted last cycle predicted taken: fetch
  // goes to its target now (registered, section 02c).
  reg if_btb_lookup_taken;
  reg [31:0] if_btb_redirect_pc;
  // The queue was emptied in the cycle of that lookup: its request is stale.
  reg if_btb_stale;
  wire if_btb_redirect;

  // ID
  reg id_valid;
  // ID holds an instruction that will run: not the wrong-path one that came
  // in behind a taken branch (it sits in ID during the if_redirect cycle).
  wire id_live;
  reg [31:0] id_pc;
  reg [31:0] id_instruction;
  wire [5:0] id_opcode;
  wire [4:0] id_rd;
  wire [4:0] id_ra;
  wire [4:0] id_rb;
  // Register-file sources and whether it is a load/store, from IF's
  // predecode (section 02), loaded with id_instruction (section 03).
  reg [4:0] id_src_a;
  reg [4:0] id_src_b;
  reg id_memory;
  // IF predicted it taken, and where it sent the fetch (section 02b).
  reg id_predicted;
  reg [31:0] id_predict_target;
  // JR R31, mini-cc's return: the BTB marks its entries as returns.
  wire id_return;
  // A predicted PC-relative target that is not this branch's (a BTB entry
  // that belongs to another branch, or to an old program).
  wire id_target_wrong;
  wire [31:0] id_imm_signed;
  wire [31:0] id_imm_unsigned;
  wire [31:0] id_jump_offset;
  wire [31:0] id_bra_offset;
  wire id_shift_immediate;
  // Operands: the register file, or WB's result if WB is about to write it.
  wire id_bypass_a;
  wire id_bypass_b;
  wire [31:0] id_op_a;
  wire [31:0] id_op_b;
  // EX takes the operand next cycle from MEM (the instruction in EX writes
  // it) or from WB (the instruction in MEM writes it).
  wire id_forward_mem_a;
  wire id_forward_mem_b;
  wire id_forward_wb_a;
  wire id_forward_wb_b;
  reg [1:0] id_access_size;
  reg id_access_signed;
  wire [31:0] id_effective_address;
  wire id_base_from_mem;
  wire [31:0] id_address_base;
  wire id_address_misaligned;
  reg [3:0] id_store_mask;
  reg id_encoding_valid;
  wire raw_hazard;
  reg [31:0] id_result;
  reg id_use_alu;
  reg [4:0] id_alu_op;
  reg id_alu_imm;
  reg [31:0] id_imm;
  reg [2:0] id_branch_cond;
  reg id_branch_register;
  reg [31:0] id_branch_target;
  reg id_reg_write;
  reg id_halt_after_retire;
  reg id_mul;                 // MUL/MULHI/MULFX: pipelined, section 04b
  reg [2:0] id_class;
  reg [7:0] id_error_code;
  reg [2:0] id_sys;           // SYS_*: ERET and the CSR operations

  // EX
  reg ex_valid;
  reg [31:0] ex_pc;
  reg [31:0] ex_next_pc;
  reg [4:0] ex_rd;
  // Computed in ID: the load/store address, a constant result (MOVI, JAL's
  // return address...), and the MUL/DIV result once it is done.
  reg [31:0] ex_result;
  // Operands as ID read them, and whether to take MEM's or WB's result
  // instead (forwarding). While EX holds an instruction they keep the
  // forwarded value: the producer moves on.
  reg [31:0] ex_op_a;
  reg [31:0] ex_op_b;
  reg ex_forward_mem_a;
  reg ex_forward_mem_b;
  reg ex_forward_wb_a;
  reg ex_forward_wb_b;
  wire [31:0] ex_a;
  wire [31:0] ex_b;
  // ALU and branch, decoded in ID.
  reg ex_use_alu;
  reg [4:0] ex_alu_op;
  reg ex_alu_imm;
  reg [31:0] ex_imm;
  reg [2:0] ex_branch_cond;
  reg ex_branch_register;
  reg [31:0] ex_branch_target;
  wire [31:0] ex_alu_b;
  wire [31:0] ex_sum;
  wire [32:0] ex_difference;
  wire ex_signed_less;
  reg [31:0] ex_alu_result;
  reg ex_taken;
  wire ex_redirects;
  wire [31:0] ex_target;
  reg ex_predicted;
  reg [31:0] ex_predict_target;
  reg ex_return;
  reg ex_target_wrong;
  wire ex_is_branch;
  wire ex_branch_taken;
  // BTB update when a branch leaves EX (section 02c).
  wire [BTB_BITS-1:0] ex_btb_index;
  wire [BTB_TAG_BITS-1:0] ex_btb_tag;
  wire ex_btb_hit;
  wire [1:0] ex_btb_counter;
  wire ex_btb_update;
  // The update, registered: written into the BTB one cycle later, so that
  // ctl_advance and ex_target do not reach the table.
  reg if_btb_write;
  reg if_btb_write_taken;
  reg if_btb_write_hit;
  reg [BTB_BITS-1:0] if_btb_write_index;
  reg [BTB_TAG_BITS-1:0] if_btb_write_tag;
  reg [29:0] if_btb_write_dest;
  reg if_btb_write_return;
  reg [1:0] if_btb_write_counter;
  reg if_btb_write_kill;
  wire ex_wrong_return;
  wire [31:0] ex_redirect_pc;
  reg [31:0] ex_store_data;
  reg [3:0] ex_store_mask;
  reg [1:0] ex_load_size;
  reg ex_load_signed;
  reg ex_reg_write;
  reg ex_halt_after_retire;
  reg [2:0] ex_class;
  reg [15:0] ex_rop_bits;     // instruction[15:0] of a ROP instruction
  reg [7:0] ex_error_code;
  reg [2:0] ex_sys;
  wire [31:0] ex_mem_result;    // what goes to MEM: ALU, constant or load data
  wire [31:0] ex_mem_next_pc;
  // A load's data in EX, from the D-cache (valid when it hits).
  reg [31:0] ex_load_value;
  reg [7:0] ex_load_byte;
  reg [15:0] ex_load_half;

  // EX: integer MUL/DIV and FP32, using forwarded operands ex_a/ex_b.
  wire ex_is_fp32 = ex_valid && ex_class == OPCLASS_FP32;
  reg ex_fp_sent;
  wire fp_ready, fp_valid;
  wire [31:0] fp_result;
  wire ex_is_muldiv;
  wire ex_md_run;
  reg [5:0] ex_md_op;          // opcode
  reg [4:0] ex_md_ra;
  reg [4:0] ex_md_rb;
  reg ex_md_fast;              // REM/REMU that reuses the previous remainder
  reg ex_md_counted;           // a MUL/DIV, for perf_muldiv_retired (ex_class
                               // turns NORMAL when it is done)
  reg ex_mul;                  // MUL/MULHI/MULFX (OPCLASS_NORMAL, 04b)
  reg wb_md_counted;
  reg [5:0] ex_md_step;
  wire ex_md_is_div;
  wire ex_md_signed_div;
  // The partial products are loaded as a MUL leaves EX and read by MEM; the
  // divider's registers are EX's, read while the DIV waits there.
  (* pipeline_stage = "MEM" *) reg [31:0] md_ll, md_lh, md_hl, md_hh;
  (* pipeline_stage = "MEM" *) reg [31:0] md_correction;
  wire [63:0] md_product;
  wire [31:0] md_high_signed;
  reg [31:0] md_mul_result;
  (* pipeline_stage = "EX" *) reg [31:0] md_dividend;
  (* pipeline_stage = "EX" *) reg [31:0] md_divisor;
  (* pipeline_stage = "EX" *) reg [31:0] md_quotient;
  (* pipeline_stage = "EX" *) reg [31:0] md_remainder;
  (* pipeline_stage = "EX" *) reg [5:0] md_skip;   // quotient bits known to be 0
  (* pipeline_stage = "EX" *) reg md_quotient_negative;
  (* pipeline_stage = "EX" *) reg md_remainder_negative;
  wire [31:0] md_shifted;
  wire md_subtract;
  reg [31:0] md_div_result;
  // Last completed DIV/DIVU, for the REM/REMU fast path.
  (* pipeline_stage = "EX" *) reg md_tag_valid;
  (* pipeline_stage = "EX" *) reg md_tag_unsigned;
  (* pipeline_stage = "EX" *) reg [4:0] md_tag_ra;
  (* pipeline_stage = "EX" *) reg [4:0] md_tag_rb;
  wire id_md_fast;

  // MEM: the data-memory access (section 04c).
  reg mem_valid;
  reg [31:0] mem_pc;
  reg [31:0] mem_next_pc;
  reg [4:0] mem_rd;
  // The result for WB and for forwarding: for a load, its data (from the
  // D-cache in EX, or from the response of a miss).
  reg [31:0] mem_result;
  reg [31:0] mem_address;     // a load/store's address
  reg mem_hit;                // a load that hit in EX: nothing to do here
  reg mem_loaded;             // a load whose response came: leaves next cycle
  reg mem_load_error;
  reg [31:0] mem_store_data;
  reg [3:0] mem_store_mask;
  reg [1:0] mem_load_size;
  reg mem_load_signed;
  reg mem_reg_write;
  reg mem_halt_after_retire;
  reg [2:0] mem_class;
  reg [7:0] mem_error_code;
  reg [2:0] mem_sys;
  reg mem_csr_done;          // CSR read done: its value is in mem_result
  reg mem_csr_bad;           // no such CSR
  reg mem_md_counted;
  reg mem_mul;               // a MUL whose product is summed here (04b)
  reg [5:0] mem_mul_op;
  reg [15:0] mem_rop_bits;
  reg mem_rop_fired;         // ROPSTATUS accepted, its value in mem_result
  reg mem_request_sent;      // accepted, waiting for its response
  reg [1:0] mem_drop;        // responses still to come that nobody waits for
  wire mem_posted;
  wire mem_done;
  wire mem_is_memory;
  wire mem_hold;
  wire mem_is_load;
  reg [31:0] mem_load_extended;
  reg [7:0] mem_load_byte;
  reg [15:0] mem_load_half;

  // WB
  reg wb_valid;
  reg [31:0] wb_pc;
  reg [31:0] wb_next_pc;
  reg [4:0] wb_rd;
  reg [31:0] wb_result;
  reg wb_reg_write;
  reg wb_halt_after_retire;
  reg wb_error;
  reg [7:0] wb_error_code;
  reg [2:0] wb_sys;
  reg [11:0] wb_csr;
  // The faulting access's address (BADADDR), or the value a CSR write takes.
  reg [31:0] wb_aux;
  (* pipeline_stage = "WB" *) reg [31:0] architectural_pc;

  // ======================================================================
  // 00. CONTROL — RUN/HALT/STEP AND PIPELINE FLOW
  // ======================================================================

  // Shared combinational control. Every register has a single sequential
  // owner: the control FSM below, or the always block of its stage.

  // Events seen by the stages (raw_hazard itself is computed in ID).
  // An ERET stops what is behind it like HALT or an error: nothing younger
  // may reach memory before the fetch goes back to EPC.
  //
  // The same goes for an interrupt that would be accepted: nothing younger may
  // touch memory (or MMIO) before the handler runs, so a store behind the
  // boundary is never done twice or lost.
  assign wb_stops_machine = wb_valid &&
      (wb_error || wb_halt_after_retire || ctl_step_active || wb_sys == SYS_ERET ||
       ctl_irq_ok);
  assign id_live = id_valid && !if_redirect;

  // Per-cycle decisions.
  assign ctl_start = halted &&
      (ctl_start_pending || run_request || step_request) && !register_file_busy;
  assign ctl_abort = !halted && halt_request;
  wire fp_issue = !halted && !ctl_flush && ex_is_fp32 && !ex_fp_sent &&
      !((ex_forward_mem_a || ex_forward_mem_b) && mem_hold);
  // Flush also cancels the unit: a stopped or restarted CPU cannot consume
  // a stale result. Operands use the same forwarding/hold paths as MUL/DIV.
  fp32_alu fp32_unit (
      .clk(clk), .rst(core_reset || halted || ctl_flush),
      .in_valid(fp_issue), .in_ready(fp_ready),
      .in_op(ex_md_op == OPCODE_FCVT ? {2'b10, ex_imm[5]} : {1'b0, ex_md_op[1:0]}),
      .in_fbits(ex_imm[4:0]),
      .in_a(ex_a), .in_b(ex_b), .out_valid(fp_valid),
      .out_ready(1'b1), .out_data(fp_result)
  );

  assign ctl_fault = !halted && !halt_request && wb_valid && wb_error;
  assign ctl_retire = !halted && !halt_request && wb_valid && !wb_error;
  assign ctl_retire_stop = ctl_retire &&
      (wb_halt_after_retire || ctl_step_active);

  // Exceptions (1.isa/excepciones-interrupciones.md). With EE=0, as after a
  // reset, nothing changes: a fault stops the machine with its error. With
  // EE=1 a fault is taken (precisely: it is in WB, in program order, and
  // nothing younger has written anything) and the fetch goes to TVEC. A
  // second fault in the handler (IN_EXC) and an ROP error (sticky, with no
  // single instruction to retry) still stop the machine.
  assign ctl_exc = ctl_fault && csr_ee && !csr_in_exc && wb_error_code != ERROR_ROP;
  assign ctl_fault_halt = ctl_fault && !ctl_exc;
  assign ctl_eret = ctl_retire && wb_sys == SYS_ERET;

  // Interrupts: taken between two instructions, when the one in WB retires
  // (its effects stay; EPC is the next one). Not on an ERET or a CSR write
  // (they change IE/IN_EXC/EPC in this very cycle: the interrupt waits one
  // instruction), nor on a HALT or a STEP (the stop wins).
  assign ctl_irq_ok = csr_ie && irq && csr_irq_mask[0] && !csr_in_exc;
  assign ctl_irq = ctl_retire && ctl_irq_ok && !ctl_retire_stop &&
                   wb_sys != SYS_ERET && wb_sys != SYS_CSRW && wb_sys != SYS_CSRRW;

  assign ctl_wb_redirect = ctl_exc || ctl_irq || ctl_eret;
  assign ctl_wb_target = (ctl_exc || ctl_irq) ? csr_tvec : csr_epc;
  assign ctl_fetch_flush = ctl_abort || ctl_fault || ctl_retire_stop || ctl_eret || ctl_irq;
  assign ctl_flush = ctl_fetch_flush;

  // CSRW and CSRRW write when they retire; Ra travels in wb_aux.
  wire csr_wr_en = ctl_retire && (wb_sys == SYS_CSRW || wb_sys == SYS_CSRRW);
  cpu_csr csr_unit (
      .clk(clk), .reset(core_reset),
      .rd_addr(mem_rop_bits[11:0]), .rd_data(csr_rd_data), .rd_valid(csr_rd_valid),
      .wr_en(csr_wr_en), .wr_addr(wb_csr), .wr_data(wb_aux),
      .exc_take(ctl_exc || ctl_irq),
      .exc_epc(ctl_irq ? wb_next_pc : wb_pc),
      .exc_cause(ctl_irq ? 32'h8000_0000 : {24'd0, wb_error_code}),
      .exc_badaddr(wb_aux),
      .exc_badaddr_valid(!ctl_irq && wb_error_code == ERROR_MEMORY_ACCESS),
      .eret_take(ctl_eret),
      .ie(csr_ie), .ee(csr_ee), .in_exc(csr_in_exc),
      .tvec(csr_tvec), .epc(csr_epc), .irq_mask(csr_irq_mask)
  );
  // The machine runs this cycle: nothing in WB stops it. A younger access in
  // MEM does not start while WB holds an instruction that stops the machine
  // (STEP, HALT, error), so nothing after it reaches memory.
  assign ctl_run = !halted && !halt_request && !wb_stops_machine;
  // Each stage moves on unless a later one holds: MEM waits for its access
  // (it moves in the cycle the access ends, mem_done: dmem_ready and
  // dmem_rvalid come from registers in dcache.v and cpu_dmem_adapter.v); EX
  // also waits for a DIV or FP32 operation, and then MEM takes a bubble.
  assign ctl_mem_advance = ctl_run && !mem_hold;
  assign ctl_advance = ctl_mem_advance && !ex_is_muldiv && !ex_is_fp32;
  assign ctl_memory = ctl_run && mem_is_memory;
  assign ctl_muldiv = ctl_run && (ex_is_muldiv || ex_is_fp32);

  // Performance accounting at the ID -> EX transfer: every running cycle is
  // either an instruction moving on or exactly one reason it did not, so the
  // reasons add up to CYCLES - RETIRED (minus STEP/HALT/error cycles). Taken
  // here and registered, so raw_hazard only feeds one LUT and one FF next to
  // ID instead of a wire across the chip. When EX redirects, what moves from
  // ID is on the wrong path and becomes a bubble: it counts as a branch.
  always @(posedge clk) begin
    if (core_reset || halted) begin
      perf_stall <= 5'b00000;
      perf_after_redirect <= 1'b0;
      perf_after_predict <= 1'b0;
    end else begin
      perf_stall <= 5'b00000;
      if (ctl_memory && !mem_done)
        perf_stall[0] <= 1'b1;
      else if (ctl_muldiv)
        perf_stall[4] <= 1'b1;
      else if (ctl_advance && ex_redirects)
        perf_stall[2] <= 1'b1;
      else if (ctl_advance && id_live && raw_hazard)
        perf_stall[1] <= 1'b1;
      else if (ctl_advance && !id_live)
        perf_stall[(perf_after_redirect || perf_after_predict) ? 2 : 3] <= 1'b1;

      // Set by a taken branch; cleared once ID holds the first instruction of
      // the new path.
      if (ctl_advance && ex_redirects)
        perf_after_redirect <= 1'b1;
      else if (id_live)
        perf_after_redirect <= 1'b0;
      // A predicted-taken branch leaves ID empty until its target arrives;
      // those cycles are the branch's too. Cleared when the target is popped.
      if (if_predict_pop)
        perf_after_predict <= 1'b1;
      else if (if_take)
        perf_after_predict <= 1'b0;
    end
  end

  // Control FSM: only this process owns ctl_* and halted.
  always @(posedge clk) begin
    if (core_reset) begin
      ctl_step_active <= 1'b0;
      ctl_start_pending <= 1'b0;
      ctl_start_step_pending <= 1'b0;
      halted <= 1'b1;
    end else if (halted) begin
      if (run_request || step_request) begin
        ctl_start_pending <= 1'b1;
        ctl_start_step_pending <= step_request;
      end
      if (ctl_start) begin
        halted <= 1'b0;
        ctl_step_active <= ctl_start_pending ? ctl_start_step_pending : step_request;
        ctl_start_pending <= 1'b0;
        ctl_start_step_pending <= 1'b0;
      end
    end else if (ctl_abort) begin
      halted <= 1'b1;
      ctl_step_active <= 1'b0;
      ctl_start_pending <= 1'b0;
      ctl_start_step_pending <= 1'b0;
    end else if (ctl_fault_halt) begin
      halted <= 1'b1;
    end else if (ctl_exc && ctl_step_active) begin
      // STEP onto a fault that is taken: stop at the handler's first instruction.
      halted <= 1'b1;
      ctl_step_active <= 1'b0;
    end else if (ctl_retire_stop) begin
      halted <= 1'b1;
      ctl_step_active <= 1'b0;
    end
  end

  // ======================================================================
  // 01. REGISTER FILE (WB WRITE PORT, ID READ PORT)
  // ======================================================================

  // WB drives the synchronous register-file write port directly (there is
  // no _WR write buffer any more). ID reads asynchronously with its own
  // source fields; the value WB writes at the end of this cycle reaches ID
  // through id_bypass_a/b (section 03).

  // ctl_retire is exactly the cycle WB retires. A write during reset is
  // harmless: reset restarts the clearing sweep, which overwrites it.
  assign register_write_enable = ctl_retire && wb_reg_write;
  assign register_write_address = wb_rd;
  assign register_write_data = wb_result;

  register_file register_file_i (
      .clk(clk),
      .reset(core_reset),
      .read_address_a(id_src_a),
      .read_data_a(register_a),
      .read_address_b(id_src_b),
      .read_data_b(register_b),
      .write_enable(register_write_enable),
      .write_address(register_write_address),
      .write_data(register_write_data),
      .debug_address(debug_register_address),
      .debug_data(debug_register_data),
      .busy(register_file_busy)
  );

  // ======================================================================
  // 02. IF — FETCH STATE
  // ======================================================================

  /*
   * Fetch with request and response split (see instruction_buffer.v).
   *
   * imem_address is the address of the next request. A request goes out
   * whenever its response is sure to fit: the four queue entries count both
   * the instructions already there and the requests still in flight. The
   * count does not look at whether ID takes the head this cycle, so the
   * pipeline's decisions (raw_hazard, ex_redirects) stay out of imem_valid. A
   * hit answers two cycles after the request (the I-cache registers its
   * response), so four entries are exactly enough for one instruction per
   * cycle: two requests in flight, the response, and ID taking it.
   *
   * A redirect (taken branch) or a stop (abort, fault, STEP/HALT retire)
   * empties the queue, and the responses still in flight belong to the old
   * path: if_discard counts them and they are dropped as they arrive. They
   * arrive in order, so a count is enough.
   *
   * The redirect is registered (if_redirect, if_redirect_pc): in the cycle
   * EX decides a taken branch, IF and ID carry on as if it were not taken,
   * the branch moves to WB and the instruction behind it enters EX as a
   * bubble (ex_valid, one LUT after the compare); the next cycle IF empties
   * the queue and fetches the target, and ID drops the wrong-path
   * instruction it took (id_live). So the 33-bit compare ends in a few
   * registers instead of steering the queue, if_pop and ID's load in the
   * same cycle. A taken branch costs six bubbles, which branch prediction
   * can win back. cpu_redirect_tb checks the wrong-path slots.
   */
  assign if_used = {2'b00, if_valid} + {2'b00, if_valid1} + {2'b00, if_valid2} +
                   {2'b00, if_valid3} + if_inflight;
  assign imem_valid = !halted && (if_used < 3'd4);
  assign if_accept = imem_valid && imem_ready;
  assign if_keep = imem_rvalid && (if_discard == 3'd0) && !if_response_drop;
  assign if_inflight_next = if_inflight + {2'b00, if_accept} - {2'b00, imem_rvalid};
  assign if_pop = ctl_advance && !raw_hazard && if_valid;

  // Next queue contents without a flush: pop the head if ID takes it, then
  // put a kept response in the first free entry.
  always @* begin
    if_valid_n = if_valid;    if_pc_n = if_pc;    if_instruction_n = if_instruction;
    if_valid1_n = if_valid1;  if_pc1_n = if_pc1;  if_instruction1_n = if_instruction1;
    if_valid2_n = if_valid2;  if_pc2_n = if_pc2;  if_instruction2_n = if_instruction2;
    if_valid3_n = if_valid3;  if_pc3_n = if_pc3;  if_instruction3_n = if_instruction3;
    if_btb_n = if_btb;    if_btb_target_n = if_btb_target;
    if_btb1_n = if_btb1;  if_btb_target1_n = if_btb_target1;
    if_btb2_n = if_btb2;  if_btb_target2_n = if_btb_target2;
    if_btb3_n = if_btb3;  if_btb_target3_n = if_btb_target3;
    if (if_pop) begin
      if_valid_n = if_valid1;  if_pc_n = if_pc1;  if_instruction_n = if_instruction1;
      if_valid1_n = if_valid2; if_pc1_n = if_pc2; if_instruction1_n = if_instruction2;
      if_valid2_n = if_valid3; if_pc2_n = if_pc3; if_instruction2_n = if_instruction3;
      if_valid3_n = 1'b0;
      if_btb_n = if_btb1;   if_btb_target_n = if_btb_target1;
      if_btb1_n = if_btb2;  if_btb_target1_n = if_btb_target2;
      if_btb2_n = if_btb3;  if_btb_target2_n = if_btb_target3;
    end
    if (if_keep) begin
      if (!if_valid_n) begin
        if_valid_n = 1'b1;  if_pc_n = if_response_pc;  if_instruction_n = imem_read_data;
        if_btb_n = if_response_btb;  if_btb_target_n = if_response_target;
      end else if (!if_valid1_n) begin
        if_valid1_n = 1'b1; if_pc1_n = if_response_pc; if_instruction1_n = imem_read_data;
        if_btb1_n = if_response_btb; if_btb_target1_n = if_response_target;
      end else if (!if_valid2_n) begin
        if_valid2_n = 1'b1; if_pc2_n = if_response_pc; if_instruction2_n = imem_read_data;
        if_btb2_n = if_response_btb; if_btb_target2_n = if_response_target;
      end else begin
        if_valid3_n = 1'b1; if_pc3_n = if_response_pc; if_instruction3_n = imem_read_data;
        if_btb3_n = if_response_btb; if_btb_target3_n = if_response_target;
      end
    end
  end

  assign if_response_pc = if_req_pc[if_req_read];
  assign if_response_btb = if_req_btb[if_req_read];
  assign if_response_target = if_req_target[if_req_read];
  assign if_response_drop = if_req_drop[if_req_read];
  assign if_btb_redirect = if_btb_lookup_taken && !if_btb_stale;

  // Every accepted request gets one response, in order, kept or dropped.
  always @(posedge clk) begin
    if (reset) begin
      if_req_write <= 2'd0;
      if_req_read <= 2'd0;
    end else begin
      if (if_accept) begin
        if_req_pc[if_req_write] <= imem_address;
        if_req_btb[if_req_write] <= if_lookup_taken;
        if_req_target[if_req_write] <= if_lookup_target;
        if_req_drop[if_req_write] <= if_btb_redirect;
        if_req_write <= if_req_write + 2'd1;
      end
      if (imem_rvalid) if_req_read <= if_req_read + 2'd1;
    end
  end

  always @(posedge clk) begin
    if (core_reset) begin
      imem_address <= 32'd0;
      // soft_reset: the I-cache still answers what it accepted; drop it.
      if_inflight <= reset ? 3'd0 : if_inflight_next;
      if_discard <= reset ? 3'd0 : if_inflight_next;
      if_valid <= 1'b0;
      if_valid1 <= 1'b0;
      if_valid2 <= 1'b0;
      if_valid3 <= 1'b0;
      if_pc <= 32'd0;
      if_pc1 <= 32'd0;
      if_pc2 <= 32'd0;
      if_pc3 <= 32'd0;
      if_instruction <= 32'd0;
      if_instruction1 <= 32'd0;
      if_instruction2 <= 32'd0;
      if_instruction3 <= 32'd0;
      if_btb <= 1'b0;
      if_btb1 <= 1'b0;
      if_btb2 <= 1'b0;
      if_btb3 <= 1'b0;
      if_btb_target <= 32'd0;
      if_btb_target1 <= 32'd0;
      if_btb_target2 <= 32'd0;
      if_btb_target3 <= 32'd0;
      if_redirect <= 1'b0;
      if_redirect_pc <= 32'd0;
      if_btb_lookup_taken <= 1'b0;
      if_btb_redirect_pc <= 32'd0;
      if_btb_stale <= 1'b0;
    end else begin
      // Not from a request that is itself the dropped fall-through slot. One
      // accepted in a cycle that empties the queue is stale: that is kept in
      // its own register (if_btb_stale) so that ctl_advance -> if_pop does
      // not reach this one.
      if_btb_lookup_taken <= if_accept && if_lookup_taken && !if_btb_redirect;
      if_btb_redirect_pc <= if_lookup_target;
      if_btb_stale <= halted || ctl_fetch_flush ||
                      if_redirect || if_predict_pop;
      // ctl_advance is low in any cycle that stops the machine, so a stop
      // never leaves a redirect behind.
      if_redirect <= ctl_advance && ex_redirects;
      if_redirect_pc <= ex_redirect_pc;
      if_inflight <= if_inflight_next;
      if (if_accept) imem_address <= imem_address + 32'd4;

      if (halted || ctl_fetch_flush || if_redirect) begin
        // Empty the queue; whatever is still in flight is stale.
        if_valid <= 1'b0;
        if_valid1 <= 1'b0;
        if_valid2 <= 1'b0;
        if_valid3 <= 1'b0;
        if_discard <= if_inflight_next;
        if (halted) begin
          if (ctl_start) imem_address <= architectural_pc;
        end else if (ctl_wb_redirect) begin
          // An exception goes to TVEC, an ERET back to EPC.
          imem_address <= ctl_wb_target;
        end else if (!ctl_fetch_flush) begin
          imem_address <= if_redirect_pc;
        end
      end else if (if_predict_pop) begin
        // The head goes to ID and is predicted taken: what is behind it in
        // the queue, and in flight, is the fall-through path. ID keeps it.
        if_valid <= 1'b0;
        if_valid1 <= 1'b0;
        if_valid2 <= 1'b0;
        if_valid3 <= 1'b0;
        if_discard <= if_inflight_next;
        imem_address <= if_static_target;
      end else begin
        if_valid <= if_valid_n;    if_pc <= if_pc_n;    if_instruction <= if_instruction_n;
        if_valid1 <= if_valid1_n;  if_pc1 <= if_pc1_n;  if_instruction1 <= if_instruction1_n;
        if_valid2 <= if_valid2_n;  if_pc2 <= if_pc2_n;  if_instruction2 <= if_instruction2_n;
        if_valid3 <= if_valid3_n;  if_pc3 <= if_pc3_n;  if_instruction3 <= if_instruction3_n;
        if_btb <= if_btb_n;    if_btb_target <= if_btb_target_n;
        if_btb1 <= if_btb1_n;  if_btb_target1 <= if_btb_target1_n;
        if_btb2 <= if_btb2_n;  if_btb_target2 <= if_btb_target2_n;
        if_btb3 <= if_btb3_n;  if_btb_target3 <= if_btb_target3_n;
        if (imem_rvalid && if_discard != 3'd0) if_discard <= if_discard - 3'd1;
        if (if_btb_redirect) imem_address <= if_btb_redirect_pc;
      end
    end
  end

  /*
   * Predecode. Which fields name the register-file sources, and whether the
   * instruction is a load/store, depends only on the opcode, so it is worked
   * out here, from the head of the IF queue (if_instruction, a register with
   * time to spare), and stored next to id_instruction at the IF -> ID
   * boundary (section 03). At the head and not where the I-cache response
   * enters the queue, so as not to lengthen the EBR path.
   *
   * ID then reads the register file, and compares against ex_rd/wb_rd for
   * forwarding, straight from registers: the opcode decode (a range compare
   * that Yosys builds as a carry chain) is not at the head of ID's critical
   * path.
   *   - conditional branches compare rd with ra;
   *   - stores write the data in rd;
   *   - everything else reads ra and rb.
   * An instruction that does not read a source may still get it forwarded:
   * it never looks at it.
   */
  assign if_opcode = if_instruction[31:26];
  assign if_compare_branch = if_opcode >= OPCODE_BEQ && if_opcode <= OPCODE_BGEU;
  assign if_store = if_opcode == OPCODE_STORE || if_opcode == OPCODE_STOREB ||
                    if_opcode == OPCODE_STOREH;
  assign if_memory = if_store || if_opcode == OPCODE_LOAD ||
                     if_opcode == OPCODE_LOADB || if_opcode == OPCODE_LOADUB ||
                     if_opcode == OPCODE_LOADH || if_opcode == OPCODE_LOADUH;
  assign if_src_a = if_compare_branch ? if_instruction[25:21] : if_instruction[20:16];
  // A ROP instruction reads X (Ra) and Y (Rb), the same fields as a store.
  assign if_src_b = if_compare_branch ? if_instruction[20:16] :
                    ((if_store || if_opcode == OPCODE_ROP) ? if_instruction[25:21] :
                     if_instruction[15:11]);

  // ======================================================================
  // 02b. IF — STATIC BRANCH PREDICTION AND RETURN ADDRESS STACK
  // ======================================================================

  /*
   * When ID takes the queue head (if_pop), IF predicts it from its opcode:
   *   - BRA and JAL: always taken (they cannot fail);
   *   - conditional branches backwards (negative offset): taken, the end of
   *     a loop; forwards: not taken (backward-taken, forward-not-taken);
   *   - JR R31 (mini-cc's return): taken, to the top of the return address
   *     stack, if it is not empty. Calls (JAL/JALR with rd = R31) push pc+4.
   * Predicted taken: the rest of the queue and whatever is in flight are
   * the fall-through path, so they are dropped like after a redirect, and
   * fetch goes on at the target. ID keeps the branch, with id_predicted and
   * the target it predicted.
   *
   * EX checks (ex_redirects): it redirects only if the prediction was wrong
   * -- taken and not predicted, predicted and not taken (back to pc+4), or a
   * return to another address --, with the same cost as an unpredicted
   * branch today. A correct one costs the fetch of its target: about three
   * bubbles instead of six.
   *
   * The stack is updated here, so the wrong path after a misprediction can
   * leave it off; that only costs a later misprediction, since EX checks.
   * The target adders read the head registers, which have time to spare.
   */
  assign if_call = (if_opcode == OPCODE_JAL || if_opcode == OPCODE_JALR) &&
                   if_instruction[25:21] == 5'd31;
  assign if_return = if_opcode == OPCODE_JR && if_instruction[20:16] == 5'd31;
  // Only for what the BTB did not predict at fetch: if it did, the queue
  // behind the head is already the target path.
  assign if_static_taken = BRANCH_PREDICT && !if_btb && (
      if_opcode == OPCODE_BRA || if_opcode == OPCODE_JAL ||
      (if_compare_branch && if_instruction[15]) ||
      (if_return && if_ras_count != 0));
  assign if_static_target =
      if_return ? if_ras[if_ras_top] :
      (if_opcode == OPCODE_BRA) ? (if_pc + 32'd4) + {{4{if_instruction[25]}}, if_instruction[25:0], 2'b00} :
                                  (if_pc + 32'd4) + {{14{if_instruction[15]}}, if_instruction[15:0], 2'b00};
  // ID really takes the head: not in the cycle a redirect empties everything.
  assign if_take = if_pop && !if_redirect;
  assign if_predict_pop = if_take && if_static_taken;
  // What ID gets: the BTB's prediction, or the static one.
  assign if_predict_taken = if_btb || if_static_taken;
  assign if_predict_target = if_btb ? if_btb_target : if_static_target;

  always @(posedge clk) begin
    if (core_reset) begin
      if_ras_top <= {RAS_BITS{1'b0}};
      if_ras_count <= {(RAS_BITS+1){1'b0}};
    end else if (BRANCH_PREDICT && if_take) begin
      if (if_call) begin
        if_ras[if_ras_top + 1'b1] <= if_pc + 32'd4;
        if_ras_top <= if_ras_top + 1'b1;
        if (if_ras_count != RAS_DEPTH) if_ras_count <= if_ras_count + 1'b1;
      end else if (if_return && if_ras_count != 0) begin
        if_ras_top <= if_ras_top - 1'b1;
        if_ras_count <= if_ras_count - 1'b1;
      end
    end
  end

  // ======================================================================
  // 02c. IF — BRANCH TARGET BUFFER
  // ======================================================================

  /*
   * Looked up with every fetch request (imem_address), and the answer
   * registered (if_btb_redirect): a hit that predicts taken sends fetch to
   * the target in the next cycle, and the request accepted in between, the
   * fall-through, is marked to be dropped (if_req_drop). A correctly
   * predicted branch costs one bubble. Sending the very next request to the
   * target would cost none, but puts the table, its tag compare and the
   * target mux inside the imem_address loop: the CPU fell from ~70 to an
   * estimated 45 MHz and nextpnr did not finish routing. Entries: partial tag,
   * target, a 2-bit counter (taken if >= 2) and a return bit; a return
   * takes the top of the return address stack (02b) instead of the target.
   * Requests are no longer sequential, so each request in flight keeps its
   * PC and prediction (if_req_*), and each queue entry carries them on to ID
   * (if_btb*). The static prediction of 02b only acts on what the BTB did not
   * predict.
   *
   * Written when a branch leaves EX (ex_btb_update): taken branches allocate
   * (counter 2, weakly taken) or count up; not taken ones count down if they
   * are there. Only branches whose target is fixed (PC-relative) and returns
   * go in; other register jumps (JALR, JR to a table) do not. Emptied (valid
   * bits) on reset and while halted: the monitor may load another program.
   * A stale or aliased entry only costs a misprediction: EX checks the
   * direction, ID the PC-relative target and EX the return address, and an
   * instruction predicted taken that is not a branch redirects to pc+4.
   */
  assign if_lookup_index = imem_address[BTB_BITS+1:2];
  assign if_lookup_hit = BTB && BRANCH_PREDICT && if_btb_valid[if_lookup_index] &&
      if_btb_tag[if_lookup_index] == imem_address[BTB_BITS+BTB_TAG_BITS+1:BTB_BITS+2];
  assign if_lookup_taken = if_lookup_hit &&
      (if_btb_return[if_lookup_index] ? (if_ras_count != 0) : if_btb_counter[if_lookup_index][1]);
  assign if_lookup_target = if_btb_return[if_lookup_index] ? if_ras[if_ras_top] :
                            {if_btb_dest[if_lookup_index], 2'b00};

  assign ex_btb_index = ex_pc[BTB_BITS+1:2];
  assign ex_btb_tag = ex_pc[BTB_BITS+BTB_TAG_BITS+1:BTB_BITS+2];
  assign ex_btb_hit = if_btb_valid[ex_btb_index] && if_btb_tag[ex_btb_index] == ex_btb_tag;
  assign ex_btb_counter = if_btb_counter[ex_btb_index];
  assign ex_btb_update = BTB && BRANCH_PREDICT && ctl_advance && ex_is_branch &&
                         (!ex_branch_register || ex_return);

  always @(posedge clk) begin
    if_btb_write <= !core_reset && !halted && ex_btb_update;
    // Predicted taken but not a branch: the entry is someone else's.
    if_btb_write_kill <= !core_reset && !halted && BTB && ctl_advance && ex_valid &&
                      !ex_is_branch && ex_predicted && ex_btb_hit;
    if_btb_write_taken <= ex_taken;
    if_btb_write_hit <= ex_btb_hit;
    if_btb_write_index <= ex_btb_index;
    if_btb_write_tag <= ex_btb_tag;
    if_btb_write_dest <= ex_target[31:2];
    if_btb_write_return <= ex_return;
    if_btb_write_counter <= ex_btb_counter;
  end

  always @(posedge clk) begin
    if (core_reset || halted) begin
      if_btb_valid <= {BTB_ENTRIES{1'b0}};
    end else if (if_btb_write) begin
      if (if_btb_write_taken) begin
        if_btb_valid[if_btb_write_index] <= 1'b1;
        if_btb_tag[if_btb_write_index] <= if_btb_write_tag;
        if_btb_dest[if_btb_write_index] <= if_btb_write_dest;
        if_btb_return[if_btb_write_index] <= if_btb_write_return;
        if_btb_counter[if_btb_write_index] <= !if_btb_write_hit ? 2'd2 :
            (if_btb_write_counter == 2'd3) ? 2'd3 : if_btb_write_counter + 2'd1;
      end else if (if_btb_write_hit) begin
        if_btb_counter[if_btb_write_index] <= (if_btb_write_counter == 2'd0) ? 2'd0 :
                                           if_btb_write_counter - 2'd1;
      end
    end else if (if_btb_write_kill) begin
      if_btb_valid[if_btb_write_index] <= 1'b0;
    end
  end

  // ======================================================================
  // 03. ID — DECODE, OPERANDS AND ADDRESSES
  // ======================================================================

  /*
   * ID decodes for EX and reads the operands; the ALU and the branch decision
   * are in EX (section 04). What ID still computes from register values is
   * the load/store address (base + offset), so that the data request leaves
   * from EX registers (dmem_address = ex_result) and the D-cache path does
   * not grow by a forwarding mux and an adder.
   *
   * Operands. The register file holds everything retired. The instruction in
   * WB writes at the end of this cycle, so ID takes WB's result directly
   * (id_bypass_*). The instruction in EX goes to WB at the same time this one
   * goes to EX, so EX will take it from WB then (id_forward_* ->
   * ex_forward_*, a register: EX's forwarding mux selects from a FF).
   *
   * The one hazard left: a load/store whose base is written by the
   * instruction in EX. Its address is needed here, so it waits one cycle and
   * then takes the value through the bypass. A load's consumer does not wait:
   * it stays in ID while the access runs, and enters EX when the load moves
   * to WB with its data.
   */

  assign id_opcode = id_instruction[31:26];
  assign id_rd = id_instruction[25:21];
  assign id_ra = id_instruction[20:16];
  assign id_rb = id_instruction[15:11];

  assign id_imm_signed = {{16{id_instruction[15]}}, id_instruction[15:0]};
  assign id_imm_unsigned = {16'h0000, id_instruction[15:0]};
  assign id_jump_offset = {{14{id_instruction[15]}}, id_instruction[15:0], 2'b00};
  assign id_bra_offset = {{4{id_instruction[25]}}, id_instruction[25:0], 2'b00};
  assign id_shift_immediate = id_instruction[10];

  // FWD-WB-ID: register-file bypass.
  assign id_bypass_a = wb_valid && wb_reg_write && wb_rd != 5'd0 && wb_rd == id_src_a;
  assign id_bypass_b = wb_valid && wb_reg_write && wb_rd != 5'd0 && wb_rd == id_src_b;
  assign id_op_a = id_bypass_a ? wb_result : register_a;
  assign id_op_b = id_bypass_b ? wb_result : register_b;
  // FWD-MEM-EX and FWD-WB-EX, decided here: as this instruction goes to EX,
  // the one in EX goes to MEM and the one in MEM to WB, so EX will take the
  // operand from there (ex_forward_mem/wb_a/b). The nearer producer wins.
  assign id_forward_mem_a = ex_valid && ex_reg_write && ex_rd != 5'd0 && ex_rd == id_src_a;
  assign id_forward_mem_b = ex_valid && ex_reg_write && ex_rd != 5'd0 && ex_rd == id_src_b;
  assign id_forward_wb_a = mem_valid && mem_reg_write && mem_rd != 5'd0 && mem_rd == id_src_a;
  assign id_forward_wb_b = mem_valid && mem_reg_write && mem_rd != 5'd0 && mem_rd == id_src_b;
  // FWD-MEM-ID: the base of a load/store address may come from the
  // instruction in MEM, whose result sits in mem_result (a register: the ALU
  // result, a load's data once it has it, a finished DIV/FP32). Not from a
  // MUL there: its product is still being summed in MEM (04b). Only the
  // address adder takes it, not id_op_a: the other operands get it in EX.
  assign id_base_from_mem = id_forward_wb_a && !mem_mul;
  assign id_address_base = id_base_from_mem ? mem_result : id_op_a;
  // The one RAW stall, AGI: the address needs the base now, and the
  // instruction in EX has not computed it yet (or the MUL in MEM has not);
  // it waits until it can take it from MEM (FWD-MEM-ID) or WB (the bypass
  // above). A base written by the instruction right before costs one cycle;
  // two before, none. Not forwarded from EX: the ALU would sit in front of
  // the address adder, which also feeds the D-cache.
  // A load's consumer does not wait: the load's data reaches MEM with it.
  // The second one, MUL-use: a MUL's product is summed in MEM and exists
  // from WB on, so the instruction right after it waits one cycle and then
  // takes it from WB (FWD-WB-EX); the one after that does not wait (04b).
  assign raw_hazard = id_live && (
      (id_memory && (id_forward_mem_a || (id_forward_wb_a && mem_mul))) ||
      (ex_mul && (id_forward_mem_a || id_forward_mem_b)));

  assign id_return = id_opcode == OPCODE_JR && id_ra == 5'd31;
  assign id_target_wrong = id_predicted && !id_branch_register &&
                           id_predict_target[31:2] != id_branch_target[31:2];

  assign id_effective_address = id_address_base + id_imm_signed;
  assign id_address_misaligned = (id_access_size == 2'd2) ? (id_effective_address[1:0] != 2'b00) :
      (id_access_size == 2'd1) ? (id_effective_address[0] != 1'b0) : 1'b0;

  always @* begin
    case (id_opcode)
      OPCODE_LOADB:  begin id_access_size = 2'd0; id_access_signed = 1'b1; end
      OPCODE_LOADUB: begin id_access_size = 2'd0; id_access_signed = 1'b0; end
      OPCODE_STOREB: begin id_access_size = 2'd0; id_access_signed = 1'b0; end
      OPCODE_LOADH:  begin id_access_size = 2'd1; id_access_signed = 1'b1; end
      OPCODE_LOADUH: begin id_access_size = 2'd1; id_access_signed = 1'b0; end
      OPCODE_STOREH: begin id_access_size = 2'd1; id_access_signed = 1'b0; end
      default:       begin id_access_size = 2'd2; id_access_signed = 1'b0; end
    endcase
  end

  always @* begin
    case (id_access_size)
      2'd0: id_store_mask = 4'b0001 << id_effective_address[1:0];
      2'd1: id_store_mask = id_effective_address[1] ? 4'b1100 : 4'b0011;
      default: id_store_mask = 4'b1111;
    endcase
  end

  // ROP (§7.5): sub = [15:12]. Indices pA/pB: 0-9 P0-P9, 10 PMODE, 15
  // ninguno (y entonces su registro debe ser R0); 11-14 y pA = pB invalidos.
  wire [3:0] id_rop_sub = id_instruction[15:12];
  wire [3:0] id_rop_ia = (id_rop_sub == 4'd0) ? id_instruction[11:8] : id_instruction[7:4];
  wire [3:0] id_rop_ib = (id_rop_sub == 4'd0) ? id_instruction[7:4] : id_instruction[3:0];
  wire id_rop_indices_ok =
      (id_rop_ia <= 4'd10 || id_rop_ia == 4'd15) &&
      (id_rop_ib <= 4'd10 || id_rop_ib == 4'd15) &&
      !(id_rop_ia == id_rop_ib && id_rop_ia != 4'd15) &&
      (id_rop_ia != 4'd15 || id_instruction[25:21] == 5'd0) &&
      (id_rop_ib != 4'd15 || id_instruction[20:16] == 5'd0);
  wire [2:0] id_rop_op = id_instruction[11:9];
  reg id_rop_encoding_valid;
  always @* begin
    case (id_rop_sub)
      4'd0: id_rop_encoding_valid = id_rop_indices_ok && id_instruction[3:0] == 0;
      // FRAGMENT (4) es de emisores SIMT; 6 y 7 no existen.
      4'd1: id_rop_encoding_valid = id_rop_indices_ok &&
                                    id_rop_op != 3'd4 && id_rop_op < 3'd6;
      4'd2: id_rop_encoding_valid = id_instruction[25:16] == 0 && id_instruction[11:1] == 0;
      4'd3: id_rop_encoding_valid = id_instruction[20:16] == 0 && id_instruction[11:1] == 0;
      default: id_rop_encoding_valid = 1'b1;   // sub sin asignar: opcode invalido
    endcase
  end

  always @* begin
    id_encoding_valid = 1'b1;
    case (id_opcode)
      OPCODE_NOP, OPCODE_HALT, OPCODE_BAR:
        id_encoding_valid = id_instruction[25:0] == 0;
      // The 0x3E family: type in [15:12], CSR number in [11:0].
      OPCODE_TRAP:
        case (id_instruction[15:12])
          4'd0: id_encoding_valid = id_instruction[25:0] == 0;
          4'd1, 4'd2: id_encoding_valid = id_instruction[25:16] == 0 &&
                                          id_instruction[11:0] == 0;
          4'd3: id_encoding_valid = id_instruction[20:16] == 0;   // CSRR Rd,csr
          4'd4: id_encoding_valid = id_instruction[25:21] == 0;   // CSRW csr,Ra
          4'd5: id_encoding_valid = 1'b1;                         // CSRRW Rd,csr,Ra
          default: id_encoding_valid = 1'b0;
        endcase
      OPCODE_ADD, OPCODE_SUB, OPCODE_MULFX, OPCODE_AND, OPCODE_OR, OPCODE_XOR,
      OPCODE_MUL, OPCODE_MULHI, OPCODE_DIV, OPCODE_DIVU, OPCODE_REM,
      OPCODE_REMU, OPCODE_SLT, OPCODE_SLTU,
      OPCODE_FADD, OPCODE_FSUB, OPCODE_FMUL, OPCODE_FDIV:
        id_encoding_valid = id_instruction[10:0] == 0;
      OPCODE_FCMP:
        id_encoding_valid = id_instruction[10:2] == 0;
      OPCODE_FCVT:  // Rb = 0 and extra[10:7] = 0
        id_encoding_valid = id_instruction[15:7] == 0;
      OPCODE_EXT:   // Rc = 0; CLZ also Rb = 0. Other functions: invalid opcode.
        id_encoding_valid = id_instruction[5:0] <= EXT_MAXU ? id_instruction[10:6] == 0 :
                            id_instruction[5:0] == EXT_CLZ ? id_instruction[15:6] == 0 : 1'b1;
      OPCODE_SHL, OPCODE_SHR, OPCODE_SAR:
        id_encoding_valid = id_instruction[9:0] == 0;
      OPCODE_MOVI, OPCODE_MOVHI:
        id_encoding_valid = id_instruction[20:16] == 0;
      OPCODE_GETTID:
        id_encoding_valid = id_instruction[20:0] == 0;
      OPCODE_JAL:
        id_encoding_valid = id_instruction[20:16] == 0;
      OPCODE_JR:
        id_encoding_valid = id_instruction[25:21] == 0 &&
                            id_instruction[15:0] == 0;
      OPCODE_ROP:
        id_encoding_valid = !ROP || id_rop_encoding_valid;
      default: id_encoding_valid = 1'b1;
    endcase
  end

  // What EX does with the instruction. id_result is a value known here (it
  // goes to WB unless id_use_alu); EX's ALU computes a OP b, b being
  // id_imm when id_alu_imm. A branch is taken when id_branch_cond holds for
  // a and b; its target is id_branch_target, or a + id_imm (word-aligned)
  // when id_branch_register (JALR, JR: the ALU's adder).
  always @* begin
    id_result = 32'h0000_0000;
    id_use_alu = 1'b0;
    id_alu_op = ALU_ADD;
    id_alu_imm = 1'b0;
    id_imm = id_imm_signed;
    id_branch_cond = BRANCH_ALWAYS;
    id_branch_register = 1'b0;
    id_branch_target = (id_pc + 32'd4) + id_jump_offset;
    id_reg_write = 1'b0;
    id_halt_after_retire = 1'b0;
    id_mul = 1'b0;
    id_class = OPCLASS_NORMAL;
    id_error_code = ERROR_NONE;
    id_sys = SYS_NONE;

    if (!id_encoding_valid) begin
      id_class = OPCLASS_ERROR;
      id_error_code = ERROR_INVALID_ENCODING;
    end else begin
      case (id_opcode)
        OPCODE_NOP, OPCODE_SSY, OPCODE_BAR: begin
        end

        OPCODE_MOVI: begin
          id_result = id_imm_signed;
          id_reg_write = 1'b1;
        end

        OPCODE_MOVHI: begin
          id_result = {id_instruction[15:0], 16'h0000};
          id_reg_write = 1'b1;
        end

        OPCODE_GETTID: begin
          id_result = 32'h0000_0000;
          id_reg_write = 1'b1;
        end

        OPCODE_ADD:  begin id_use_alu = 1'b1; id_alu_op = ALU_ADD; id_reg_write = 1'b1; end
        OPCODE_SUB:  begin id_use_alu = 1'b1; id_alu_op = ALU_SUB; id_reg_write = 1'b1; end
        OPCODE_AND:  begin id_use_alu = 1'b1; id_alu_op = ALU_AND; id_reg_write = 1'b1; end
        OPCODE_OR:   begin id_use_alu = 1'b1; id_alu_op = ALU_OR;  id_reg_write = 1'b1; end
        OPCODE_XOR:  begin id_use_alu = 1'b1; id_alu_op = ALU_XOR; id_reg_write = 1'b1; end
        OPCODE_SLT:  begin id_use_alu = 1'b1; id_alu_op = ALU_SLT; id_reg_write = 1'b1; end
        OPCODE_SLTU: begin id_use_alu = 1'b1; id_alu_op = ALU_SLTU; id_reg_write = 1'b1; end
        OPCODE_ADDI: begin
          id_use_alu = 1'b1; id_alu_op = ALU_ADD; id_alu_imm = 1'b1;
          id_reg_write = 1'b1;
        end
        OPCODE_ANDI: begin
          id_use_alu = 1'b1; id_alu_op = ALU_AND; id_alu_imm = 1'b1;
          id_imm = id_imm_unsigned; id_reg_write = 1'b1;
        end
        OPCODE_ORI: begin
          id_use_alu = 1'b1; id_alu_op = ALU_OR; id_alu_imm = 1'b1;
          id_imm = id_imm_unsigned; id_reg_write = 1'b1;
        end
        OPCODE_XORI: begin
          id_use_alu = 1'b1; id_alu_op = ALU_XOR; id_alu_imm = 1'b1;
          id_imm = id_imm_unsigned; id_reg_write = 1'b1;
        end

        // The shift amount is rb's field (immediate) or rb's value [4:0].
        OPCODE_SHL, OPCODE_SHR, OPCODE_SAR: begin
          id_use_alu = 1'b1;
          id_alu_op = (id_opcode == OPCODE_SHL) ? ALU_SHL :
                      (id_opcode == OPCODE_SHR) ? ALU_SHR : ALU_SAR;
          id_alu_imm = id_shift_immediate;
          id_imm = {27'd0, id_rb};
          id_reg_write = 1'b1;
        end

        OPCODE_FADD, OPCODE_FSUB, OPCODE_FMUL, OPCODE_FDIV: begin
          id_class = OPCLASS_FP32;
          id_reg_write = 1'b1;
        end

        // The unit takes the conversion and fbits from ex_imm[6:0].
        OPCODE_FCVT: begin
          if (id_instruction[6]) begin
            id_class = OPCLASS_ERROR;
            id_error_code = ERROR_INVALID_OPCODE;
          end else begin
            id_class = OPCLASS_FP32;
            id_imm = {25'd0, id_instruction[6:0]};
            id_reg_write = 1'b1;
          end
        end

        OPCODE_FCMP: begin
          if (id_instruction[1:0] == 2'd3) begin
            id_class = OPCLASS_ERROR;
            id_error_code = ERROR_INVALID_OPCODE;
          end else begin
            id_use_alu = 1'b1;
            id_alu_op = id_instruction[1:0] == 2'd0 ? ALU_FEQ :
                        id_instruction[1:0] == 2'd1 ? ALU_FLT : ALU_FLE;
            id_reg_write = 1'b1;
          end
        end

        OPCODE_EXT: begin
          case (id_instruction[5:0])
            EXT_MIN, EXT_MAX, EXT_MINU, EXT_MAXU: begin
              id_use_alu = 1'b1;
              id_alu_op = ALU_MIN + {3'd0, id_instruction[1:0]};
              id_reg_write = 1'b1;
            end
            EXT_CLZ: begin
              id_use_alu = 1'b1;
              id_alu_op = ALU_CLZ;
              id_reg_write = 1'b1;
            end
            default: begin
              id_class = OPCLASS_ERROR;
              id_error_code = ERROR_INVALID_OPCODE;
            end
          endcase
        end

        // MUL goes through EX like an instruction with a result known in ID
        // (id_use_alu low); MEM puts the product in its place (04b).
        OPCODE_MUL, OPCODE_MULHI, OPCODE_MULFX: begin
          id_mul = 1'b1;
          id_reg_write = 1'b1;
        end

        OPCODE_DIV, OPCODE_DIVU, OPCODE_REM, OPCODE_REMU: begin
          id_class = OPCLASS_MULDIV;
          id_reg_write = 1'b1;
        end

        OPCODE_LOAD, OPCODE_LOADB, OPCODE_LOADUB, OPCODE_LOADH, OPCODE_LOADUH: begin
          if (id_address_misaligned) begin
            id_class = OPCLASS_ERROR;
            id_error_code = ERROR_MEMORY_ACCESS;
            id_result = id_effective_address;   // BADADDR
          end else begin
            id_result = id_effective_address;
            id_class = OPCLASS_LOAD;
            id_reg_write = 1'b1;
          end
        end

        OPCODE_STORE, OPCODE_STOREB, OPCODE_STOREH: begin
          if (id_address_misaligned) begin
            id_class = OPCLASS_ERROR;
            id_error_code = ERROR_MEMORY_ACCESS;
            id_result = id_effective_address;   // BADADDR
          end else begin
            id_result = id_effective_address;
            id_class = OPCLASS_STORE;
          end
        end

        OPCODE_BEQ:  begin id_branch_cond = BRANCH_EQ;  id_class = OPCLASS_BRANCH; end
        OPCODE_BNE:  begin id_branch_cond = BRANCH_NE;  id_class = OPCLASS_BRANCH; end
        OPCODE_BLT:  begin id_branch_cond = BRANCH_LT;  id_class = OPCLASS_BRANCH; end
        OPCODE_BGE:  begin id_branch_cond = BRANCH_GE;  id_class = OPCLASS_BRANCH; end
        OPCODE_BLTU: begin id_branch_cond = BRANCH_LTU; id_class = OPCLASS_BRANCH; end
        OPCODE_BGEU: begin id_branch_cond = BRANCH_GEU; id_class = OPCLASS_BRANCH; end
        OPCODE_BRA: begin
          id_branch_target = (id_pc + 32'd4) + id_bra_offset;
          id_class = OPCLASS_BRANCH;
        end
        OPCODE_JAL: begin
          id_result = id_pc + 32'd4;
          id_reg_write = 1'b1;
          id_class = OPCLASS_BRANCH;
        end
        OPCODE_JALR: begin
          id_branch_register = 1'b1;
          id_alu_imm = 1'b1;
          id_imm = id_jump_offset;
          id_result = id_pc + 32'd4;
          id_reg_write = 1'b1;
          id_class = OPCLASS_BRANCH;
        end
        OPCODE_JR: begin
          id_branch_register = 1'b1;
          id_alu_imm = 1'b1;
          id_imm = 32'd0;
          id_class = OPCLASS_BRANCH;
        end

        // ROP: the ALU passes Rb (operand a, field Y) to mem_result; Ra
        // (field X) travels as the store data. ROPSTATUS writes X.
        OPCODE_ROP: begin
          if (!ROP || id_rop_sub > 4'd3) begin
            id_class = OPCLASS_ERROR;
            id_error_code = ERROR_INVALID_OPCODE;
          end else begin
            id_class = OPCLASS_ROP;
            id_use_alu = 1'b1;
            id_alu_op = ALU_ADD;
            id_alu_imm = 1'b1;
            id_imm = 32'd0;
            id_reg_write = id_rop_sub == 4'd3;
          end
        end

        OPCODE_HALT: begin
          id_halt_after_retire = 1'b1;
        end
        OPCODE_TRAP: begin
          case (id_instruction[15:12])
            4'd0: begin
              id_class = OPCLASS_ERROR;
              id_error_code = ERROR_EXPLICIT_TRAP;
            end
            4'd1: begin
              id_class = OPCLASS_ERROR;
              id_error_code = ERROR_BREAK;
            end
            4'd2: id_sys = SYS_ERET;
            default: begin
              // CSRR/CSRW/CSRRW: the ALU passes Ra (field Y) to mem_result;
              // MEM swaps in the CSR value, WB writes the CSR.
              // The SYS_* values are the type: 3 CSRR, 4 CSRW, 5 CSRRW.
              id_sys = id_instruction[14:12];
              id_use_alu = 1'b1;
              id_alu_op = ALU_ADD;
              id_alu_imm = 1'b1;
              id_imm = 32'd0;
              id_reg_write = id_instruction[15:12] != 4'd4;
            end
          endcase
        end

        default: begin
          id_class = OPCLASS_ERROR;
          id_error_code = ERROR_INVALID_OPCODE;
        end
      endcase
    end
  end

  // IF -> ID boundary registers.
  always @(posedge clk) begin
    if (core_reset) begin
      id_valid <= 1'b0;
      id_pc <= 32'd0;
      id_instruction <= 32'd0;
      id_src_a <= 5'd0;
      id_src_b <= 5'd0;
      id_memory <= 1'b0;
      id_predicted <= 1'b0;
      id_predict_target <= 32'd0;
    end else if (halted || ctl_flush) begin
      id_valid <= 1'b0;
    end else if (if_redirect) begin
      // The instruction that came in behind the taken branch is dropped, and
      // so is the queue head: IF is emptying the queue this same cycle.
      id_valid <= 1'b0;
    end else if (ctl_advance && !raw_hazard) begin
      id_valid <= if_valid;
      id_pc <= if_pc;
      id_instruction <= if_instruction;
      id_src_a <= if_src_a;
      id_src_b <= if_src_b;
      id_memory <= if_memory;
      id_predicted <= if_predict_taken;
      id_predict_target <= if_predict_target;
    end
  end

  // ======================================================================
  // 04. EX — ALU, BRANCHES AND MEMORY
  // ======================================================================

  /*
   * FWD-MEM-EX and FWD-WB-EX. ex_forward_* was decided in ID (an instruction
   * ahead of this one writes the operand), so the mux selects from registers:
   * FF -> mux -> ALU, no compare in front. MEM holds the result of the
   * instruction right before (never a load's: load-use waits in ID), WB the
   * one before that, and anything older is already in the register file or
   * came through ID's bypass.
   */
  assign ex_a = ex_forward_mem_a ? mem_result : ex_forward_wb_a ? wb_result : ex_op_a;
  assign ex_b = ex_forward_mem_b ? mem_result : ex_forward_wb_b ? wb_result : ex_op_b;

  assign ex_alu_b = ex_alu_imm ? ex_imm : ex_b;
  assign ex_sum = ex_a + ex_alu_b;
  assign ex_difference = {1'b0, ex_a} - {1'b0, ex_alu_b};
  assign ex_signed_less = (ex_a[31] != ex_alu_b[31]) ? ex_a[31] : ex_difference[31];

  // FEQ/FLT/FLE on the same subtractor: as sign-magnitude, with -0 == +0, and
  // false when either operand is NaN. Subnormals compare exactly (no DAZ).
  wire ex_f_nan = (&ex_a[30:23] && |ex_a[22:0]) || (&ex_b[30:23] && |ex_b[22:0]);
  wire ex_f_zeros = (ex_a[30:0] | ex_b[30:0]) == 31'd0;
  wire ex_f_equal = ex_f_zeros || ex_difference[31:0] == 32'd0;
  wire ex_f_less = !ex_f_zeros && (ex_a[31] != ex_b[31] ? ex_a[31] :
                   ex_a[31] ? !ex_difference[32] && ex_difference[31:0] != 32'd0 :
                   ex_difference[32]);
  reg [5:0] ex_clz;
  integer ex_clz_bit;
  always @* begin
    ex_clz = 6'd32;
    for (ex_clz_bit = 0; ex_clz_bit < 32; ex_clz_bit = ex_clz_bit + 1)
      if (ex_a[ex_clz_bit]) ex_clz = 6'd31 - ex_clz_bit[5:0];
  end

  always @* begin
    case (ex_alu_op)
      ALU_ADD:  ex_alu_result = ex_sum;
      ALU_SUB:  ex_alu_result = ex_difference[31:0];
      ALU_AND:  ex_alu_result = ex_a & ex_alu_b;
      ALU_OR:   ex_alu_result = ex_a | ex_alu_b;
      ALU_XOR:  ex_alu_result = ex_a ^ ex_alu_b;
      ALU_SHL:  ex_alu_result = ex_a << ex_alu_b[4:0];
      ALU_SHR:  ex_alu_result = ex_a >> ex_alu_b[4:0];
      ALU_SAR:  ex_alu_result = $signed(ex_a) >>> ex_alu_b[4:0];
      ALU_SLT:  ex_alu_result = {31'd0, ex_signed_less};
      ALU_FEQ:  ex_alu_result = {31'd0, !ex_f_nan && ex_f_equal};
      ALU_FLT:  ex_alu_result = {31'd0, !ex_f_nan && ex_f_less};
      ALU_FLE:  ex_alu_result = {31'd0, !ex_f_nan && (ex_f_less || ex_f_equal)};
      ALU_MIN:  ex_alu_result = ex_signed_less ? ex_a : ex_b;
      ALU_MAX:  ex_alu_result = ex_signed_less ? ex_b : ex_a;
      ALU_MINU: ex_alu_result = ex_difference[32] ? ex_a : ex_b;
      ALU_MAXU: ex_alu_result = ex_difference[32] ? ex_b : ex_a;
      ALU_CLZ:  ex_alu_result = {26'd0, ex_clz};
      default:  ex_alu_result = {31'd0, ex_difference[32]};  // SLTU
    endcase
    case (ex_branch_cond)
      BRANCH_EQ:  ex_taken = ex_difference[31:0] == 32'd0;
      BRANCH_NE:  ex_taken = ex_difference[31:0] != 32'd0;
      BRANCH_LT:  ex_taken = ex_signed_less;
      BRANCH_GE:  ex_taken = !ex_signed_less;
      BRANCH_LTU: ex_taken = ex_difference[32];
      BRANCH_GEU: ex_taken = !ex_difference[32];
      default:    ex_taken = 1'b1;
    endcase
  end

  // A branch is never held in EX (it is not memory or MUL/DIV), so it
  // redirects in the cycle it leaves, if it leaves (ctl_advance).
  assign ex_target = ex_branch_register ? (ex_sum & ~32'd3) : ex_branch_target;
  // Section 02b: only a misprediction redirects. A predicted PC-relative
  // target is the same sum as ex_branch_target; a predicted register jump
  // (JR R31, offset 0) is checked against the register itself.
  assign ex_wrong_return = ex_predicted && ex_branch_register &&
                           ex_a[31:2] != ex_predict_target[31:2];
  assign ex_is_branch = ex_valid && (ex_class == OPCLASS_BRANCH);
  assign ex_branch_taken = ex_is_branch && ex_taken;
  // Section 02c adds two ways to be wrong: a PC-relative target that is not
  // this branch's (checked in ID, ex_target_wrong), and a prediction on an
  // instruction that is not a branch (back to pc+4).
  assign ex_redirects = ex_is_branch ?
      ((ex_taken != ex_predicted) || (ex_taken && ex_target_wrong) || ex_wrong_return) :
      (ex_valid && ex_predicted);
  assign ex_redirect_pc = ex_branch_taken ? ex_target : ex_next_pc;

  // Store data: the low byte or half replicated, as the mask expects.
  always @* begin
    case (ex_load_size)
      2'd0: ex_store_data = {4{ex_b[7:0]}};
      2'd1: ex_store_data = {2{ex_b[15:0]}};
      default: ex_store_data = ex_b;
    endcase
  end

  // The D-cache reads, at every edge, the line of the access that will be in
  // EX: the one coming from ID, or the one that stays (dcache.v).
  assign dcache_lookup_address = ctl_advance ? id_effective_address : ex_result;
  assign dcache_mem_advance = ctl_mem_advance;
  assign dcache_ex_load = ctl_advance && ex_valid && ex_class == OPCLASS_LOAD;
  assign dcache_ex_store = ctl_advance && ex_valid && ex_class == OPCLASS_STORE;
  assign dcache_ex_write_data = ex_store_data;
  assign dcache_ex_write_enable = ex_store_mask;

  always @* begin
    case (ex_result[1:0])
      2'd0: ex_load_byte = dcache_read_data[7:0];
      2'd1: ex_load_byte = dcache_read_data[15:8];
      2'd2: ex_load_byte = dcache_read_data[23:16];
      default: ex_load_byte = dcache_read_data[31:24];
    endcase
    ex_load_half = ex_result[1] ? dcache_read_data[31:16] : dcache_read_data[15:0];
    case (ex_load_size)
      2'd0: ex_load_value = ex_load_signed ? {{24{ex_load_byte[7]}}, ex_load_byte} :
                                             {24'd0, ex_load_byte};
      2'd1: ex_load_value = ex_load_signed ? {{16{ex_load_half[15]}}, ex_load_half} :
                                             {16'd0, ex_load_half};
      default: ex_load_value = dcache_read_data;
    endcase
  end

  // To MEM: the ALU result, the value known in ID (a constant, a finished
  // MUL/DIV), or a load's data; and where the program goes next.
  assign ex_mem_result = (ex_class == OPCLASS_LOAD) ? ex_load_value :
                         ex_use_alu ? ex_alu_result : ex_result;
  assign ex_mem_next_pc = (ex_class == OPCLASS_BRANCH && ex_taken) ? ex_target : ex_next_pc;

  // ======================================================================
  // 04b. EX — MULTIPLIER AND DIVIDER
  // ======================================================================

  /*
   * A DIV/REM (OPCLASS_MULDIV) stays in EX (ctl_advance low) while
   * ex_md_step counts. When it is done, the EX block writes the result into
   * ex_result and turns ex_class into OPCLASS_NORMAL (or OPCLASS_ERROR for a
   * division by zero), and from then on it leaves EX like an instruction
   * with a result known in ID (ex_use_alu low). Its consumer waits in ID
   * meanwhile and takes the result from WB, forwarded, like any other.
   * The operands are ex_a and ex_b, which EX keeps once forwarded.
   *
   * Multiplier, pipelined: a MUL spends one cycle in EX like an ADD, and
   * the next instruction can follow it. MUL, MULHI and MULFX are all slices
   * of the same signed 64-bit product, built from the unsigned one
   * (1.isa/isa.md):
   *
   *     signed[63:32] = unsigned[63:32] - (a[31] ? b : 0) - (b[31] ? a : 0)
   *
   * MUL is signed[31:0], MULHI signed[63:32], and MULFX (Q16.16, arithmetic
   * shift by 16) signed[47:16].
   *   EX -> MEM: four 16x16 products (one ECP5 DSP each, its output register
   *              with the clock enable) and the correction, from ex_a/ex_b.
   *   MEM:       md_product (the unsigned sum), the correction and the slice
   *              (md_mul_result), into wb_result instead of mem_result.
   * The product exists from WB on: the instruction right after a MUL that
   * reads it waits one cycle in ID (raw_hazard, MUL-use), the one two
   * after does not wait. The registers are written only when a MUL leaves
   * EX, and a MUL never stays in MEM (it is not a memory access), so the
   * next one cannot overwrite them before they are used. Before, the MUL
   * held EX three more cycles, the whole pipeline behind it.
   *
   * Divider: restoring, one bit per cycle over the magnitudes; the sign goes
   * on at the end (quotient truncated towards zero, remainder with the sign
   * of the dividend). -2^31 / -1 wraps to 0x80000000 with remainder 0 by
   * itself.
   *
   * Early exit: only the quotient bits that can be 1 are computed. With n
   * and d the magnitudes, the first md_skip = 31 - bits(n) + bits(d) steps
   * (at most 32) shift in a prefix of n that is still below d: quotient bit
   * 0 and remainder = that prefix. So step 2 puts the remainder and the
   * dividend where those steps would have left them and jumps the step
   * count. The rasterizer's divisions (a span length in pixels) need about
   * 10 steps instead of 32; a full 32-bit quotient costs 2 cycles more than
   * without the skip. Counting and shifting are two steps, not to lengthen
   * the cycle.
   *   step 0: division by zero -> error; fast REM/REMU -> sign; else setup.
   *   step 1: md_skip from the leading zeros of both magnitudes (fast
   *           REM/REMU: writes instead).
   *   step 2: skip md_skip steps; the count jumps to 3 + md_skip.
   *   steps 3-34: one quotient bit each.
   *   step 35: md_div_result -> ex_result.
   *
   * Fast path, as in the 35: a REM/REMU whose immediately preceding
   * instruction was a DIV/DIVU with the same source registers takes the
   * remainder that DIV left in md_remainder. Comparing register numbers is
   * enough because nothing ran in between, provided the DIV did not
   * overwrite one of its own sources (rd == ra or rd == rb arms no tag).
   * The tag is armed when a DIV/DIVU completes and cleared when any other
   * valid instruction enters EX, and on halt; the match (id_md_fast) is
   * taken from ID's instruction fields, off the register-file path.
   */
  assign ex_is_muldiv = ex_valid && (ex_class == OPCLASS_MULDIV);
  // The cycles in which the instruction in EX works: the same condition that
  // the EX block below uses to keep it (not halted, not flushed).
  // Not while an operand comes from a load still waiting in MEM (a miss): its
  // data is not in mem_result yet. The other instructions only use their
  // operands as they leave EX, which waits for MEM anyway; a MUL/DIV starts
  // working in EX.
  assign ex_md_run = !halted && !ctl_flush && ex_is_muldiv &&
      !((ex_forward_mem_a || ex_forward_mem_b) && mem_hold);
  assign ex_md_is_div = ex_md_op[3:2] == 2'b11;  // 0x0c-0x0f
  assign ex_md_signed_div = (ex_md_op == OPCODE_DIV) || (ex_md_op == OPCODE_REM);
  assign id_md_fast = ALU_FAST_PATH && md_tag_valid &&
      md_tag_ra == id_ra && md_tag_rb == id_rb &&
      ((id_opcode == OPCODE_REM && !md_tag_unsigned) ||
       (id_opcode == OPCODE_REMU && md_tag_unsigned));

  // Loaded only as the MUL moves to MEM (the clock enable of the DSPs): MEM
  // may keep it while EX already holds the next instruction.
  always @(posedge clk) begin
    if (ctl_advance && ex_valid && ex_mul) begin
      md_ll <= ex_a[15:0] * ex_b[15:0];
      md_lh <= ex_a[15:0] * ex_b[31:16];
      md_hl <= ex_a[31:16] * ex_b[15:0];
      md_hh <= ex_a[31:16] * ex_b[31:16];
      md_correction <= (ex_a[31] ? ex_b : 32'd0) + (ex_b[31] ? ex_a : 32'd0);
    end
  end

  assign md_product = {md_hh, md_ll} + ({31'd0, {1'b0, md_lh} + {1'b0, md_hl}} << 16);
  assign md_high_signed = md_product[63:32] - md_correction;

  always @* begin
    case (mem_mul_op)
      OPCODE_MUL: md_mul_result = md_product[31:0];
      OPCODE_MULHI: md_mul_result = md_high_signed;
      default: md_mul_result = {md_high_signed[15:0], md_product[31:16]};  // MULFX
    endcase
    case (ex_md_op)
      OPCODE_DIV: md_div_result = md_quotient_negative ? -md_quotient : md_quotient;
      OPCODE_DIVU: md_div_result = md_quotient;
      OPCODE_REM: md_div_result = md_remainder_negative ? -md_remainder : md_remainder;
      default: md_div_result = md_remainder;  // REMU
    endcase
  end

  assign md_shifted = {md_remainder[30:0], md_dividend[31]};
  assign md_subtract = md_shifted >= md_divisor;

  // Significant bits of a value: 32 - leading zeros, 0 for zero.
  function [5:0] md_bits(input [31:0] value);
    integer k;
    begin
      md_bits = 6'd0;
      for (k = 0; k < 32; k = k + 1)
        if (value[k]) md_bits = k + 1;
    end
  endfunction
  // 31 - bits(n) + bits(d), at most 32; d != 0, so it is never negative.
  wire [6:0] md_skip_raw = 7'd31 - {1'b0, md_bits(md_dividend)} + {1'b0, md_bits(md_divisor)};
  wire [5:0] md_skip_next = (md_skip_raw > 7'd32) ? 6'd32 : md_skip_raw[5:0];

  always @(posedge clk) begin
    if (ex_md_run && ex_md_is_div) begin
      if (ex_md_step == 6'd0) begin
        if (ex_md_fast) begin
          // md_remainder is the DIV's; only the sign is this instruction's.
          md_remainder_negative <= ex_md_signed_div && ex_a[31];
        end else begin
          md_dividend <= (ex_md_signed_div && ex_a[31]) ? -ex_a : ex_a;
          md_divisor <= (ex_md_signed_div && ex_b[31]) ? -ex_b : ex_b;
          md_quotient_negative <= ex_md_signed_div && (ex_a[31] ^ ex_b[31]);
          md_remainder_negative <= ex_md_signed_div && ex_a[31];
          md_quotient <= 32'd0;
          md_remainder <= 32'd0;
        end
      end else if (ex_md_fast) begin
        // Step 1 writes the result; nothing to compute.
      end else if (ex_md_step == 6'd1) begin
        md_skip <= md_skip_next;
      end else if (ex_md_step == 6'd2) begin
        // What md_skip steps would have left: remainder = the top md_skip
        // bits of n, dividend = the rest, at the top; quotient still 0.
        md_remainder <= md_dividend >> (6'd32 - md_skip);
        md_dividend <= md_dividend << md_skip;
      end else if (ex_md_step <= 6'd34) begin
        md_dividend <= {md_dividend[30:0], 1'b0};
        md_remainder <= md_subtract ? md_shifted - md_divisor : md_shifted;
        md_quotient <= {md_quotient[30:0], md_subtract};
      end
    end
  end

  // ID -> EX boundary.
  always @(posedge clk) begin
    if (core_reset) begin
      ex_valid <= 1'b0;
      ex_pc <= 32'd0;
      ex_next_pc <= 32'd0;
      ex_rd <= 5'd0;
      ex_result <= 32'd0;
      ex_op_a <= 32'd0;
      ex_op_b <= 32'd0;
      ex_forward_mem_a <= 1'b0;
      ex_forward_mem_b <= 1'b0;
      ex_forward_wb_a <= 1'b0;
      ex_forward_wb_b <= 1'b0;
      ex_use_alu <= 1'b0;
      ex_alu_op <= ALU_ADD;
      ex_alu_imm <= 1'b0;
      ex_imm <= 32'd0;
      ex_branch_cond <= BRANCH_ALWAYS;
      ex_branch_register <= 1'b0;
      ex_branch_target <= 32'd0;
      ex_predicted <= 1'b0;
      ex_predict_target <= 32'd0;
      ex_return <= 1'b0;
      ex_target_wrong <= 1'b0;
      ex_store_mask <= 4'b0000;
      ex_load_size <= 2'd2;
      ex_load_signed <= 1'b0;
      ex_reg_write <= 1'b0;
      ex_halt_after_retire <= 1'b0;
      ex_class <= OPCLASS_NORMAL;
      ex_rop_bits <= 16'd0;
      ex_error_code <= ERROR_NONE;
      ex_sys <= SYS_NONE;
      ex_fp_sent <= 1'b0;
      ex_md_op <= OPCODE_NOP;
      ex_md_ra <= 5'd0;
      ex_md_rb <= 5'd0;
      ex_md_fast <= 1'b0;
      ex_md_counted <= 1'b0;
      ex_mul <= 1'b0;
      ex_md_step <= 6'd0;
      md_tag_valid <= 1'b0;
      md_tag_unsigned <= 1'b0;
      md_tag_ra <= 5'd0;
      md_tag_rb <= 5'd0;
    end else if (halted || ctl_flush) begin
      ex_fp_sent <= 1'b0;
      ex_valid <= 1'b0;
      // After a stop the monitor may run anything before RUN: no fast path.
      md_tag_valid <= 1'b0;
    end else begin
      // FWD-HOLD: an instruction that stays in EX follows its producers. One
      // in WB leaves at the end of this cycle: keep its value. One in MEM
      // stays there (a load whose data has not come yet) or moves to WB.
      if (ex_forward_wb_a) ex_op_a <= wb_result;
      if (ex_forward_wb_b) ex_op_b <= wb_result;
      ex_forward_wb_a <= ex_forward_mem_a && ctl_mem_advance;
      ex_forward_wb_b <= ex_forward_mem_b && ctl_mem_advance;
      ex_forward_mem_a <= ex_forward_mem_a && !ctl_mem_advance;
      ex_forward_mem_b <= ex_forward_mem_b && !ctl_mem_advance;
      if (ctl_advance) begin
        if (!raw_hazard) begin
          // Behind a taken branch, a bubble (the wrong path).
          ex_valid <= id_live && !ex_redirects;
          ex_pc <= id_pc;
          ex_next_pc <= id_pc + 32'd4;
          ex_rd <= id_rd;
          ex_result <= id_result;
          ex_op_a <= id_op_a;
          ex_op_b <= id_op_b;
          ex_forward_mem_a <= id_forward_mem_a;
          ex_forward_mem_b <= id_forward_mem_b;
          ex_forward_wb_a <= id_forward_wb_a && !id_forward_mem_a;
          ex_forward_wb_b <= id_forward_wb_b && !id_forward_mem_b;
          ex_use_alu <= id_use_alu;
          ex_alu_op <= id_alu_op;
          ex_alu_imm <= id_alu_imm;
          ex_imm <= id_imm;
          ex_branch_cond <= id_branch_cond;
          ex_branch_register <= id_branch_register;
          ex_branch_target <= id_branch_target;
          ex_predicted <= id_predicted;
          ex_predict_target <= id_predict_target;
          ex_return <= id_return;
          ex_target_wrong <= id_target_wrong;
          ex_store_mask <= id_store_mask;
          ex_load_size <= id_access_size;
          ex_load_signed <= id_access_signed;
          ex_reg_write <= id_reg_write;
          ex_halt_after_retire <= id_halt_after_retire;
          ex_class <= id_class;
          ex_rop_bits <= id_instruction[15:0];
          ex_error_code <= id_error_code;
          ex_sys <= id_sys;
          ex_fp_sent <= 1'b0;
          ex_md_op <= id_opcode;
          ex_md_ra <= id_ra;
          ex_md_rb <= id_rb;
          ex_md_fast <= id_md_fast;
          ex_md_counted <= id_class == OPCLASS_MULDIV || id_class == OPCLASS_FP32 || id_mul;
          ex_mul <= id_mul;
          ex_md_step <= 6'd0;
          // Any other instruction between a DIV and its REM ends the tag.
          if (id_live) md_tag_valid <= 1'b0;
        end else begin
          ex_valid <= 1'b0;
        end
      end
      if (fp_issue && fp_ready) ex_fp_sent <= 1'b1;
      if (ex_is_fp32 && ex_fp_sent && fp_valid) begin
        ex_result <= fp_result;
        ex_class <= OPCLASS_NORMAL;
      end
      if (ex_md_run) begin
        ex_md_step <= (ex_md_is_div && !ex_md_fast && ex_md_step == 6'd2) ?
                      6'd3 + md_skip : ex_md_step + 6'd1;
        if (ex_md_step == 6'd0 && ex_b == 32'd0) begin
          ex_class <= OPCLASS_ERROR;
          ex_error_code <= ERROR_DIVISION_BY_ZERO;
        end else if ((ex_md_fast && ex_md_step == 6'd1) || ex_md_step == 6'd35) begin
          // The fast path ends at step 1: step 0 put the sign in place.
          ex_result <= md_div_result;
          ex_class <= OPCLASS_NORMAL;
          if (ex_md_op == OPCODE_DIV || ex_md_op == OPCODE_DIVU) begin
            md_tag_valid <= ALU_FAST_PATH && ex_rd != ex_md_ra && ex_rd != ex_md_rb;
            md_tag_unsigned <= ex_md_op == OPCODE_DIVU;
            md_tag_ra <= ex_md_ra;
            md_tag_rb <= ex_md_rb;
          end
        end
      end
    end
  end

  // ======================================================================
  // 04c. MEM — DATA MEMORY
  // ======================================================================

  /*
   * Every instruction goes through MEM; only loads and stores do something
   * here, and MEM holds them until the access ends (mem_hold), with EX, ID
   * and IF behind. The address was computed in ID and the store data in EX.
   *
   * The request comes straight from the MEM registers in the first cycle of
   * the access, and stays until accepted. The access ends with its response,
   * except a STORE to SDRAM, which ends as soon as it is accepted ("posted"):
   * cpu_dmem_adapter puts it in its write-combining buffer and can no longer
   * fail it, so nobody needs the answer. Its response still comes, in order,
   * and mem_drop skips it. MMIO stores and every LOAD wait: an MMIO store
   * can fail, and the error has to carry the PC of that STORE.
   * SDRAM is the low 32 MiB (cpu_dmem_adapter SDRAM_SIZE_BYTES), the same
   * seven NORs the adapter uses.
   */
  assign mem_is_memory = mem_valid &&
      (mem_class == OPCLASS_LOAD || mem_class == OPCLASS_STORE);
  assign mem_is_load = mem_class == OPCLASS_LOAD;
  // A load that hit, or whose response came, has its data: no request.
  assign dmem_valid = ctl_memory && !mem_request_sent && !(mem_is_load && (mem_hit || mem_loaded));
  assign dmem_address = mem_address;
  assign dmem_write_data = mem_store_data;
  assign dmem_write_enable = (mem_class == OPCLASS_STORE) ? mem_store_mask : 4'b0000;
  assign mem_posted = dmem_valid && dmem_ready &&
                      (mem_class == OPCLASS_STORE) && (mem_result[31:25] == 7'd0);
  // A load ends with its data in mem_result: at once if it hit, or the cycle
  // after its response, which goes into mem_result first, so that a consumer
  // waiting in EX (FWD-MEM-EX) sees it. A store ends when posted or with its
  // response.
  wire mem_response = ctl_memory && mem_request_sent && dmem_rvalid && mem_drop == 2'd0;
  // Its response is still to come: sent, and not a load that already has it.
  wire mem_owed = mem_request_sent && !mem_loaded;
  assign mem_done = mem_is_load ? (mem_hit || mem_loaded) : (mem_posted || mem_response);
  // ROP (§7.5). The micro-op leaves MEM and is held until rop_ready. SET,
  // SUBMIT and WAIT end in that cycle; STATUS, like a load, puts its value in
  // mem_result first (mem_rop_fired) and ends the cycle after, so that a
  // consumer waiting in EX (FWD-MEM-EX) takes the value and not Rb.
  // ROPSUBMIT.F waits for the CPU's stores to be confirmed (mem_quiet), and
  // meanwhile asks for the write-combining buffer to be flushed.
  wire mem_is_rop = mem_valid && mem_class == OPCLASS_ROP;
  wire [3:0] mem_rop_sub = mem_rop_bits[15:12];
  wire mem_rop_status = mem_rop_sub == 4'd3;
  wire mem_rop_fence_wait = mem_rop_sub == 4'd1 && mem_rop_bits[8] && !mem_quiet;
  assign rop_valid = ROP && ctl_run && mem_is_rop && !mem_rop_fired && !mem_rop_fence_wait;
  assign rop_uop = mem_rop_sub[1:0];
  assign rop_ia = (mem_rop_sub == 4'd0) ? mem_rop_bits[11:8] : mem_rop_bits[7:4];
  assign rop_ib = (mem_rop_sub == 4'd0) ? mem_rop_bits[7:4] : mem_rop_bits[3:0];
  assign rop_da = mem_store_data;
  assign rop_db = mem_result;
  assign rop_op = mem_rop_bits[11:9];
  assign rop_clear = mem_rop_bits[0];
  assign rop_fence = ROP && ctl_run && mem_is_rop && mem_rop_fence_wait;
  wire rop_fire = rop_valid && rop_ready;
  assign rop_dcache_invalidate = rop_fire && mem_rop_sub == 4'd2 && mem_rop_bits[0];
  wire mem_rop_done = mem_rop_fired || (rop_fire && !mem_rop_status);
  // Errors of the cycle the micro-op is accepted (SET/SUBMIT/WAIT leave MEM
  // in that same cycle): a PMODE with [31:16] != 0, or the sticky error at a
  // WAIT.
  wire mem_rop_bad = rop_fire && mem_rop_sub != 4'd2 && rop_bad_value;
  wire mem_rop_err = rop_fire && mem_rop_sub == 4'd2 && rop_error;
  // CSR operations (1.isa/excepciones-interrupciones.md): serialized. The read
  // is made in MEM once WB is empty, so every older instruction has retired
  // and the CSRs hold their final value; the CSR is written when the
  // instruction retires (WB), so a flushed one never writes. As with ROPSTATUS
  // the value goes into mem_result first (mem_csr_done) and the instruction
  // moves on the cycle after; Ra goes to mem_address on the way, for WB.
  wire mem_is_csr = mem_valid &&
      (mem_sys == SYS_CSRR || mem_sys == SYS_CSRW || mem_sys == SYS_CSRRW);
  wire csr_fire = ctl_run && mem_is_csr && !mem_csr_done && !wb_valid;
  assign mem_hold = (mem_is_memory && !mem_done) || (mem_is_rop && !mem_rop_done) ||
                    (mem_is_csr && !mem_csr_done);
  assign dmem_waiting = ctl_memory && !mem_done;

  always @* begin
    case (dmem_address[1:0])
      2'd0: mem_load_byte = dmem_read_data[7:0];
      2'd1: mem_load_byte = dmem_read_data[15:8];
      2'd2: mem_load_byte = dmem_read_data[23:16];
      default: mem_load_byte = dmem_read_data[31:24];
    endcase
    mem_load_half = dmem_address[1] ? dmem_read_data[31:16] : dmem_read_data[15:0];
    case (mem_load_size)
      2'd0:
        mem_load_extended =
            mem_load_signed ? {{24{mem_load_byte[7]}}, mem_load_byte} : {24'd0, mem_load_byte};
      2'd1:
        mem_load_extended =
            mem_load_signed ? {{16{mem_load_half[15]}}, mem_load_half} : {16'd0, mem_load_half};
      default: mem_load_extended = dmem_read_data;
    endcase
  end

  // EX -> MEM boundary and data-memory transaction state.
  always @(posedge clk) begin
    if (core_reset) begin
      mem_valid <= 1'b0;
      mem_pc <= 32'd0;
      mem_next_pc <= 32'd0;
      mem_rd <= 5'd0;
      mem_result <= 32'd0;
      mem_address <= 32'd0;
      mem_hit <= 1'b0;
      mem_loaded <= 1'b0;
      mem_load_error <= 1'b0;
      mem_store_data <= 32'd0;
      mem_store_mask <= 4'b0000;
      mem_load_size <= 2'd2;
      mem_load_signed <= 1'b0;
      mem_reg_write <= 1'b0;
      mem_halt_after_retire <= 1'b0;
      mem_class <= OPCLASS_NORMAL;
      mem_error_code <= ERROR_NONE;
      mem_sys <= SYS_NONE;
      mem_csr_done <= 1'b0;
      mem_csr_bad <= 1'b0;
      mem_md_counted <= 1'b0;
      mem_mul <= 1'b0;
      mem_mul_op <= OPCODE_NOP;
      mem_rop_bits <= 16'd0;
      mem_rop_fired <= 1'b0;
      mem_request_sent <= 1'b0;
      // soft_reset: the access in flight, or accepted this cycle, still gets
      // its response from the D-cache; drop it.
      mem_drop <= reset ? 2'd0 : mem_drop
                  + {1'b0, (mem_owed && !(dmem_rvalid && mem_drop == 2'd0)) ||
                           (dmem_valid && dmem_ready)}
                  - {1'b0, dmem_rvalid && mem_drop != 2'd0};
    end else if (halted || ctl_flush) begin
      mem_valid <= 1'b0;
      mem_request_sent <= 1'b0;
      mem_rop_fired <= 1'b0;
      mem_csr_done <= 1'b0;
      mem_csr_bad <= 1'b0;
      // An access already accepted still gets its response: drop it too.
      mem_drop <= mem_drop
                  + {1'b0, mem_owed && !(dmem_rvalid && mem_drop == 2'd0)}
                  - {1'b0, dmem_rvalid && mem_drop != 2'd0};
    end else begin
      mem_drop <= mem_drop + {1'b0, mem_posted}
                  - {1'b0, dmem_rvalid && mem_drop != 2'd0};
      if (ctl_mem_advance) begin
        // A MUL/DIV still working in EX leaves a bubble.
        mem_valid <= ctl_advance && ex_valid;
        mem_pc <= ex_pc;
        mem_next_pc <= ex_mem_next_pc;
        mem_rd <= ex_rd;
        mem_result <= ex_mem_result;
        mem_address <= ex_result;
        mem_hit <= dcache_hit;
        mem_loaded <= 1'b0;
        mem_load_error <= 1'b0;
        mem_store_data <= ex_store_data;
        mem_store_mask <= ex_store_mask;
        mem_load_size <= ex_load_size;
        mem_load_signed <= ex_load_signed;
        mem_reg_write <= ex_reg_write;
        mem_halt_after_retire <= ex_halt_after_retire;
        mem_class <= ex_class;
        mem_error_code <= ex_error_code;
        mem_sys <= ex_sys;
        mem_csr_done <= 1'b0;
        mem_csr_bad <= 1'b0;
        mem_md_counted <= ex_md_counted;
        mem_mul <= ex_mul;
        mem_mul_op <= ex_md_op;
        mem_rop_bits <= ex_rop_bits;
        mem_rop_fired <= 1'b0;
        mem_request_sent <= 1'b0;
      end else begin
        if (csr_fire) begin
          mem_address <= mem_result;      // Ra, for the write at WB
          mem_result <= csr_rd_data;      // the old value, for Rd
          mem_csr_done <= 1'b1;
          mem_csr_bad <= !csr_rd_valid;
        end
        if (ctl_memory && dmem_valid && dmem_ready) mem_request_sent <= 1'b1;
        if (rop_fire && mem_rop_status) begin
          mem_result <= rop_rdata;
          mem_rop_fired <= 1'b1;
        end
        if (mem_response && mem_is_load) begin
          mem_result <= mem_load_extended;
          mem_load_error <= dmem_error;
          mem_loaded <= 1'b1;
        end
      end
    end
  end

  // ======================================================================
  // 05. WB — RETIRE STATE
  // ======================================================================

  assign debug_pc = architectural_pc;

  // EX -> WB boundary, architectural retirement and error reporting.
  always @(posedge clk) begin
    instruction_retired <= 1'b0;
    perf_muldiv_retired <= 1'b0;
    if (core_reset) begin
      wb_md_counted <= 1'b0;
      wb_valid <= 1'b0;
      wb_pc <= 32'd0;
      wb_next_pc <= 32'd0;
      wb_rd <= 5'd0;
      wb_result <= 32'd0;
      wb_reg_write <= 1'b0;
      wb_halt_after_retire <= 1'b0;
      wb_error <= 1'b0;
      wb_error_code <= ERROR_NONE;
      wb_sys <= SYS_NONE;
      wb_csr <= 12'd0;
      wb_aux <= 32'd0;
      error <= 1'b0;
      error_code <= ERROR_NONE;
      architectural_pc <= 32'd0;
    end else if (halted || ctl_abort) begin
      wb_valid <= 1'b0;
    end else if (ctl_exc) begin
      // Taken: no error is reported, the program goes on at TVEC. EPC, CAUSE
      // and BADADDR are written by cpu_csr in this same cycle.
      architectural_pc <= csr_tvec;
      wb_valid <= 1'b0;
    end else if (ctl_fault) begin
      error <= 1'b1;
      error_code <= wb_error_code;
      architectural_pc <= wb_pc;
      wb_valid <= 1'b0;
    end else begin
      if (ctl_retire) begin
        instruction_retired <= 1'b1;
        perf_muldiv_retired <= wb_md_counted;
        architectural_pc <= ctl_irq ? csr_tvec :
                            (wb_sys == SYS_ERET) ? csr_epc : wb_next_pc;
        wb_valid <= 1'b0;
      end
      // A memory access moves on in the cycle it ends (mem_done), with its
      // data or its error.
      if (ctl_mem_advance && mem_valid) begin
        wb_valid <= 1'b1;
        wb_pc <= mem_pc;
        wb_next_pc <= mem_next_pc;
        wb_rd <= mem_rd;
        wb_result <= mem_mul ? md_mul_result : mem_result;
        wb_reg_write <= mem_reg_write;
        wb_halt_after_retire <= mem_halt_after_retire;
        wb_md_counted <= mem_md_counted;
        wb_error <= mem_is_csr ? mem_csr_bad :
                    mem_is_rop ? (mem_rop_bad || mem_rop_err) :
                    !mem_is_memory ? (mem_class == OPCLASS_ERROR) :
                    mem_is_load ? mem_load_error : (!mem_posted && dmem_error);
        wb_error_code <= mem_is_csr ? ERROR_INVALID_ENCODING :
                         mem_is_rop ? (mem_rop_bad ? ERROR_INVALID_ENCODING : ERROR_ROP) :
                         mem_is_memory ? ERROR_MEMORY_ACCESS : mem_error_code;
        wb_sys <= mem_sys;
        wb_csr <= mem_rop_bits[11:0];
        wb_aux <= mem_address;
      end
    end
  end

endmodule

`default_nettype wire
