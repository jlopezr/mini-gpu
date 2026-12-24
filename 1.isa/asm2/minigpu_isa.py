#!/usr/bin/env python3
"""
MiniISA - declarative MiniGPU ISA definition.

This module is the MiniGPU-specific source of truth: physical fields, formats,
instruction declarations, public indexes, disassembly formatting and Markdown
documentation. Generic machinery lives in isa_core.py.
"""

from __future__ import annotations

from isa_core import (
    Field,
    Format,
    ISA,
    ISAEncodingError,
    check_signed,
    check_unsigned,
    Instruction,
    Operand,
    mask_bits,
    sign_extend,
)


# Physical fields

OPCODE = Field("opcode", 26, 6)

R_RD = Field("rd", 21, 5)
R_RA = Field("ra", 16, 5)
R_RB = Field("rb", 11, 5)
R_EXTRA = Field("extra", 0, 11)

I_X = Field("x", 21, 5)
I_Y = Field("y", 16, 5)
I_IMM16 = Field("imm16", 0, 16)

B_OFFSET26 = Field("offset26", 0, 26)


# Formats

R = Format("R", (OPCODE, R_RD, R_RA, R_RB, R_EXTRA))
I = Format("I", (OPCODE, I_X, I_Y, I_IMM16))
B = Format("B", (OPCODE, B_OFFSET26))


# Operand helpers

def reg(name: str, field: Field) -> Operand:
    return Operand(name, field, "reg", field.width)


def simm(name: str, field: Field, bits: int | None = None) -> Operand:
    return Operand(name, field, "simm", bits or field.width)


def uimm(name: str, field: Field, bits: int | None = None) -> Operand:
    return Operand(name, field, "uimm", bits or field.width)


def branch(name: str, field: Field, bits: int | None = None) -> Operand:
    return Operand(
        name,
        field,
        "branch",
        bits or field.width,
        scale=4,
        pc_relative=True,
        pc_bias=4,
    )


# Declarative instruction helpers

def r3(
    name: str,
    opcode: int,
    description: str,
    *,
    category: str = "ALU",
) -> Instruction:
    return Instruction(
        name,
        opcode,
        R,
        (reg("Rd", R_RD), reg("Ra", R_RA), reg("Rb", R_RB)),
        f"{name} Rd, Ra, Rb",
        description,
        category=category,
    )


def i3s(
    name: str,
    opcode: int,
    description: str,
    *,
    category: str = "Immediate",
) -> Instruction:
    return Instruction(
        name,
        opcode,
        I,
        (reg("Rd", I_X), reg("Ra", I_Y), simm("imm16", I_IMM16)),
        f"{name} Rd, Ra, imm16",
        description,
        category=category,
    )


def i3u(
    name: str,
    opcode: int,
    description: str,
    *,
    category: str = "Immediate",
) -> Instruction:
    return Instruction(
        name,
        opcode,
        I,
        (reg("Rd", I_X), reg("Ra", I_Y), uimm("imm16", I_IMM16)),
        f"{name} Rd, Ra, imm16",
        description,
        category=category,
    )


def branch16(name: str, opcode: int, description: str) -> Instruction:
    return Instruction(
        name,
        opcode,
        I,
        (reg("Ra", I_X), reg("Rb", I_Y), branch("target", I_IMM16)),
        f"{name} Ra, Rb, target",
        description,
        category="Control",
    )


FCMP_SELECT = Field("fcmp_select", 0, 2)
# R-Type with extra split for FTOI/ITOF: extra[10:5] selects, extra[4:0] = fbits.
RF_SELECT = Field("extra_select", 5, 6)
RF_FBITS = Field("fbits", 0, 5)
RF = Format("R", (OPCODE, R_RD, R_RA, R_RB, RF_SELECT, RF_FBITS))


def fcmp(name: str, select: int, description: str) -> Instruction:
    """FP32 compare, opcode 0x3C: extra[1:0] chooses it, extra[10:2] = 0."""
    return Instruction(
        name,
        0x3C,
        R,
        (reg("Rd", R_RD), reg("Ra", R_RA), reg("Rb", R_RB)),
        f"{name} Rd, Ra, Rb",
        description,
        fixed_mask=R_EXTRA.mask,
        fixed_value=FCMP_SELECT.encode(select),
        category="FP32",
    )


def fcvt(name: str, select: int, description: str) -> Instruction:
    """FP32 conversion, opcode 0x3D: Rb = 0, extra[6:5] chooses it, extra[4:0] = fbits."""
    return Instruction(
        name,
        0x3D,
        RF,
        (reg("Rd", R_RD), reg("Ra", R_RA), uimm("fbits", RF_FBITS, 5)),
        f"{name} Rd, Ra, fbits",
        description,
        fixed_mask=R_RB.mask | RF_SELECT.mask,
        fixed_value=RF_SELECT.encode(select),
        category="FP32",
    )


# EXT (0x1E): Rd, Ra, Rb, Rc and func6 (isa.md §3, EXT).
EXT_RC = Field("rc", 6, 5)
EXT_FUNC6 = Field("func6", 0, 6)
EXT = Format("EXT", (OPCODE, R_RD, R_RA, R_RB, EXT_RC, EXT_FUNC6))


def ext3(name: str, func6: int, description: str) -> Instruction:
    return Instruction(
        name,
        0x1E,
        EXT,
        (reg("Rd", R_RD), reg("Ra", R_RA), reg("Rb", R_RB)),
        f"{name} Rd, Ra, Rb",
        description,
        fixed_mask=EXT_RC.mask | EXT_FUNC6.mask,
        fixed_value=EXT_FUNC6.encode(func6),
        category="ALU",
    )


def ext2(name: str, func6: int, description: str) -> Instruction:
    return Instruction(
        name,
        0x1E,
        EXT,
        (reg("Rd", R_RD), reg("Ra", R_RA)),
        f"{name} Rd, Ra",
        description,
        fixed_mask=R_RB.mask | EXT_RC.mask | EXT_FUNC6.mask,
        fixed_value=EXT_FUNC6.encode(func6),
        category="ALU",
    )


def getid(name: str, type_id: int, description: str) -> Instruction:
    return Instruction(
        name,
        0x30,
        I,
        (reg("Rd", I_X),),
        f"{name} Rd",
        description,
        fixed_mask=I_Y.mask | I_IMM16.mask,
        fixed_value=I_Y.encode(type_id),
        category="SIMT",
    )


# La familia 0x3E: TRAP, BREAK, ERET y las instrucciones CSR. X y Y son Rd y Ra
# donde la instruccion los usa; [15:12] es el tipo y [11:0] el numero de CSR.
SYS_TYPE = Field("type", 12, 4)
SYS_CSR = Field("csr", 0, 12)
SYS_FMT = Format("SYS", (OPCODE, I_X, I_Y, SYS_TYPE, SYS_CSR))
SYS_ALL_MASK = I_X.mask | I_Y.mask | SYS_TYPE.mask | SYS_CSR.mask

# Los CSR con nombre (excepciones-interrupciones.md §3). El desensamblador los
# escribe asi y el ensamblador los acepta; el numero tambien vale.
CSR_NAMES = {
    "STATUS": 0x000,
    "EPC": 0x001,
    "CAUSE": 0x002,
    "TVEC": 0x003,
    "BADADDR": 0x004,
    "IRQ_MASK": 0x005,
    "SCRATCH": 0x006,
}
CSR_BY_NUMBER = {number: name for name, number in CSR_NAMES.items()}


def sys0(name: str, type_id: int, description: str) -> Instruction:
    """BREAK y ERET: sin operandos, con el tipo fijo y el resto a cero."""
    return Instruction(
        name,
        0x3E,
        SYS_FMT,
        (),
        name,
        description,
        fixed_mask=SYS_ALL_MASK,
        fixed_value=SYS_TYPE.encode(type_id),
        category="System",
    )


# ROP (0x37, isa.md §7.5): X y Y son Ra y Rb (o Rd en ROPSTATUS), [15:12] es
# la suboperacion y el resto depende de ella.
ROP_SUB = Field("sub", 12, 4)
ROP_SET_PA = Field("pa_set", 8, 4)
ROP_SET_PB = Field("pb_set", 4, 4)
ROP_SET_LOW = Field("low", 0, 4)
ROP_SUB_OP = Field("op", 9, 3)
ROP_SUB_F = Field("f", 8, 1)
ROP_SUB_PA = Field("pa_submit", 4, 4)
ROP_SUB_PB = Field("pb_submit", 0, 4)
ROP_RES = Field("reserved", 1, 11)
ROP_FLAG = Field("flag", 0, 1)
ROPSET_FMT = Format("ROPSET", (OPCODE, I_X, I_Y, ROP_SUB, ROP_SET_PA, ROP_SET_PB, ROP_SET_LOW))
ROPSUBMIT_FMT = Format("ROPSUBMIT", (OPCODE, I_X, I_Y, ROP_SUB, ROP_SUB_OP, ROP_SUB_F,
                                     ROP_SUB_PA, ROP_SUB_PB))
ROPW_FMT = Format("ROPW", (OPCODE, I_X, I_Y, ROP_SUB, ROP_RES, ROP_FLAG))


def ropsubmit(name: str, f: int) -> Instruction:
    return Instruction(
        name,
        0x37,
        ROPSUBMIT_FMT,
        (uimm("op", ROP_SUB_OP), uimm("pA", ROP_SUB_PA), reg("Ra", I_X),
         uimm("pB", ROP_SUB_PB), reg("Rb", I_Y)),
        f"{name} op, pA, Ra, pB, Rb",
        "Write two ROP parameters, snapshot them and queue operation op"
        + (" after every earlier CPU store is confirmed" if f else ""),
        fixed_mask=ROP_SUB.mask | ROP_SUB_F.mask,
        fixed_value=ROP_SUB.encode(1) | ROP_SUB_F.encode(f),
        category="ROP",
    )


def ropw(name: str, sub: int, flag: int, operands: tuple, syntax: str,
         description: str) -> Instruction:
    fixed = ROP_SUB.mask | ROP_RES.mask | ROP_FLAG.mask | I_Y.mask
    if not operands:
        fixed |= I_X.mask
    return Instruction(
        name,
        0x37,
        ROPW_FMT,
        operands,
        syntax,
        description,
        fixed_mask=fixed,
        fixed_value=ROP_SUB.encode(sub) | ROP_FLAG.encode(flag),
        category="ROP",
    )


SHIFT_IMMEDIATE_BIT = 1 << 10


INSTRUCTIONS: tuple[Instruction, ...] = (
    Instruction("NOP", 0x00, R, (), "NOP", "No operation", category="System"),
    r3("ADD", 0x01, "Rd = Ra + Rb"),
    r3("SUB", 0x02, "Rd = Ra - Rb"),
    r3("MULFX", 0x03, "Fixed-point multiply"),
    r3("AND", 0x04, "Rd = Ra & Rb"),
    r3("OR", 0x05, "Rd = Ra | Rb"),
    r3("XOR", 0x06, "Rd = Ra ^ Rb"),
    Instruction(
        "SHL",
        0x07,
        R,
        (reg("Rd", R_RD), reg("Ra", R_RA), reg("Rb", R_RB)),
        "SHL Rd, Ra, Rb",
        "Rd = Ra << Rb",
        fixed_mask=SHIFT_IMMEDIATE_BIT,
        fixed_value=0,
        category="ALU",
    ),
    Instruction(
        "SHR",
        0x08,
        R,
        (reg("Rd", R_RD), reg("Ra", R_RA), reg("Rb", R_RB)),
        "SHR Rd, Ra, Rb",
        "Logical shift right",
        fixed_mask=SHIFT_IMMEDIATE_BIT,
        fixed_value=0,
        category="ALU",
    ),
    Instruction(
        "SAR",
        0x09,
        R,
        (reg("Rd", R_RD), reg("Ra", R_RA), reg("Rb", R_RB)),
        "SAR Rd, Ra, Rb",
        "Arithmetic shift right",
        fixed_mask=SHIFT_IMMEDIATE_BIT,
        fixed_value=0,
        category="ALU",
    ),
    Instruction(
        "SHLI",
        0x07,
        R,
        (reg("Rd", R_RD), reg("Ra", R_RA), uimm("imm5", R_RB, 5)),
        "SHLI Rd, Ra, imm5",
        "Rd = Ra << imm5",
        fixed_mask=SHIFT_IMMEDIATE_BIT,
        fixed_value=SHIFT_IMMEDIATE_BIT,
        category="ALU",
    ),
    Instruction(
        "SHRI",
        0x08,
        R,
        (reg("Rd", R_RD), reg("Ra", R_RA), uimm("imm5", R_RB, 5)),
        "SHRI Rd, Ra, imm5",
        "Logical shift right immediate",
        fixed_mask=SHIFT_IMMEDIATE_BIT,
        fixed_value=SHIFT_IMMEDIATE_BIT,
        category="ALU",
    ),
    Instruction(
        "SARI",
        0x09,
        R,
        (reg("Rd", R_RD), reg("Ra", R_RA), uimm("imm5", R_RB, 5)),
        "SARI Rd, Ra, imm5",
        "Arithmetic shift right immediate",
        fixed_mask=SHIFT_IMMEDIATE_BIT,
        fixed_value=SHIFT_IMMEDIATE_BIT,
        category="ALU",
    ),
    r3("MUL", 0x0A, "Low 32 bits of signed multiply"),
    r3("MULHI", 0x0B, "High 32 bits of signed multiply"),
    r3("DIV", 0x0C, "Signed division"),
    r3("DIVU", 0x0D, "Unsigned division"),
    r3("REM", 0x0E, "Signed remainder"),
    r3("REMU", 0x0F, "Unsigned remainder"),
    ext3("MIN", 0x00, "Rd = min(signed(Ra), signed(Rb))"),
    ext3("MAX", 0x01, "Rd = max(signed(Ra), signed(Rb))"),
    ext3("MINU", 0x02, "Rd = min(unsigned(Ra), unsigned(Rb))"),
    ext3("MAXU", 0x03, "Rd = max(unsigned(Ra), unsigned(Rb))"),
    ext2("CLZ", 0x09, "Rd = leading zeros of Ra (32 if Ra = 0)"),
    r3("FADD", 0x38, "FP32 add (RNE, DAZ/FTZ)", category="FP32"),
    r3("FSUB", 0x39, "FP32 subtract (RNE, DAZ/FTZ)", category="FP32"),
    r3("FMUL", 0x3A, "FP32 multiply (RNE, DAZ/FTZ)", category="FP32"),
    r3("FDIV", 0x3B, "FP32 divide (RNE, DAZ/FTZ)", category="FP32"),
    fcmp("FEQ", 0, "Rd = binary32(Ra) == binary32(Rb) (NaN: 0)"),
    fcmp("FLT", 1, "Rd = binary32(Ra) < binary32(Rb) (NaN: 0)"),
    fcmp("FLE", 2, "Rd = binary32(Ra) <= binary32(Rb) (NaN: 0)"),
    fcvt("FTOI", 0, "Rd = int32(trunc(binary32(Ra) * 2^fbits)), saturating; NaN: 0"),
    fcvt("ITOF", 1, "Rd = binary32(int32(Ra) / 2^fbits), RNE"),
    Instruction(
        "MOVI",
        0x10,
        I,
        (reg("Rd", I_X), simm("imm16", I_IMM16)),
        "MOVI Rd, imm16",
        "Rd = sign_extend(imm16)",
        category="Immediate",
    ),
    i3s("ADDI", 0x11, "Rd = Ra + sign_extend(imm16)"),
    i3u("ANDI", 0x12, "Rd = Ra & imm16"),
    i3u("ORI", 0x13, "Rd = Ra | imm16"),
    i3u("XORI", 0x14, "Rd = Ra ^ imm16"),
    i3s("LOAD", 0x15, "Rd = mem32[Ra + sign_extend(imm16)]", category="Memory"),
    i3s("STORE", 0x16, "mem32[Ra + sign_extend(imm16)] = Rd", category="Memory"),
    Instruction(
        "MOVHI",
        0x17,
        I,
        (reg("Rd", I_X), uimm("imm16", I_IMM16)),
        "MOVHI Rd, imm16",
        "Rd = imm16 << 16",
        category="Immediate",
    ),
    i3s("LOADB", 0x18, "Rd = sign_extend(mem8[Ra + sign_extend(imm16)])", category="Memory"),
    i3s("LOADUB", 0x19, "Rd = zero_extend(mem8[Ra + sign_extend(imm16)])", category="Memory"),
    i3s("STOREB", 0x1A, "mem8[Ra + sign_extend(imm16)] = Rd[7:0]", category="Memory"),
    i3s("LOADH", 0x1B, "Rd = sign_extend(mem16[Ra + sign_extend(imm16)])", category="Memory"),
    i3s("LOADUH", 0x1C, "Rd = zero_extend(mem16[Ra + sign_extend(imm16)])", category="Memory"),
    i3s("STOREH", 0x1D, "mem16[Ra + sign_extend(imm16)] = Rd[15:0]", category="Memory"),
    branch16("BEQ", 0x20, "Branch if Ra == Rb"),
    branch16("BNE", 0x21, "Branch if Ra != Rb"),
    branch16("BLT", 0x22, "Branch if signed(Ra) < signed(Rb)"),
    branch16("BGE", 0x23, "Branch if signed(Ra) >= signed(Rb)"),
    branch16("BLTU", 0x24, "Branch if unsigned(Ra) < unsigned(Rb)"),
    branch16("BGEU", 0x25, "Branch if unsigned(Ra) >= unsigned(Rb)"),
    r3("SLT", 0x26, "Rd = signed(Ra) < signed(Rb)", category="Compare"),
    r3("SLTU", 0x27, "Rd = unsigned(Ra) < unsigned(Rb)", category="Compare"),
    Instruction(
        "JAL",
        0x2C,
        I,
        (reg("Rd", I_X), branch("target", I_IMM16)),
        "JAL Rd, target",
        "Rd = PC + 4; PC = target",
        category="Control",
    ),
    Instruction(
        "JALR",
        0x2D,
        I,
        (reg("Rd", I_X), reg("Ra", I_Y), simm("imm16", I_IMM16)),
        "JALR Rd, Ra, imm16",
        "Rd = PC + 4; PC = Ra + sign_extend(imm16) * 4",
        category="Control",
    ),
    Instruction(
        "JR",
        0x2E,
        I,
        (reg("Ra", I_Y),),
        "JR Ra",
        "PC = Ra",
        category="Control",
    ),
    Instruction(
        "BRA",
        0x2F,
        B,
        (branch("target", B_OFFSET26),),
        "BRA target",
        "Unconditional PC-relative branch",
        category="Control",
    ),
    getid("GETTID", 0, "Rd = thread ID"),
    getid("GETLANE", 1, "Rd = lane ID within the warp"),
    getid("GETWARP", 2, "Rd = physical warp slot"),
    getid("GETLWARP", 3, "Rd = logical warp ID"),
    getid("GETARG", 4, "Rd = warp argument pointer"),
    Instruction(
        "SSY",
        0x31,
        B,
        (branch("target", B_OFFSET26),),
        "SSY target",
        "Set SIMT synchronization/reconvergence target",
        category="SIMT",
    ),
    Instruction("BAR", 0x32, R, (), "BAR", "SIMT barrier", category="SIMT"),
    Instruction("EXIT", 0x33, R, (), "EXIT", "Terminate current SIMT thread/lane", category="SIMT"),
    Instruction(
        "ROPSET",
        0x37,
        ROPSET_FMT,
        (uimm("pA", ROP_SET_PA), reg("Ra", I_X), uimm("pB", ROP_SET_PB), reg("Rb", I_Y)),
        "ROPSET pA, Ra, pB, Rb",
        "ROP parameter pA = Ra, pB = Rb (P0-P9, 10 PMODE, 15 none)",
        fixed_mask=ROP_SUB.mask | ROP_SET_LOW.mask,
        fixed_value=ROP_SUB.encode(0),
        category="ROP",
    ),
    ropsubmit("ROPSUBMIT", 0),
    ropsubmit("ROPSUBMIT.F", 1),
    ropw("ROPWAIT", 2, 0, (), "ROPWAIT", "Wait until every earlier ROP job is done"),
    ropw("ROPWAIT.INV", 2, 1, (), "ROPWAIT.INV",
         "ROPWAIT, then invalidate the D-cache"),
    ropw("ROPSTATUS", 3, 0, (reg("Rd", I_X),), "ROPSTATUS Rd", "Rd = ROP status"),
    ropw("ROPSTATUS.CLEAR", 3, 1, (reg("Rd", I_X),), "ROPSTATUS.CLEAR Rd",
         "Rd = ROP status, then clear the sticky error"),
    # La familia 0x3E (isa.md, capability `exceptions`): el tipo va en [15:12] y
    # el numero de CSR en [11:0]. TRAP es el tipo 0 con todo a cero, que es lo
    # que siempre fue; la CPU exige esos ceros (ERROR_INVALID_ENCODING si no).
    Instruction("TRAP", 0x3E, SYS_FMT, (), "TRAP", "Trap",
                fixed_mask=SYS_ALL_MASK, fixed_value=0, category="System"),
    sys0("BREAK", 1, "Breakpoint: exception 8 (stops like TRAP if exceptions are off)"),
    sys0("ERET", 2, "Return from exception: PC = EPC, IE = PIE, IN_EXC = 0"),
    Instruction("CSRR", 0x3E, SYS_FMT, (reg("Rd", I_X), uimm("csr", SYS_CSR)),
                "CSRR Rd, csr", "Rd = CSR[csr]",
                fixed_mask=I_Y.mask | SYS_TYPE.mask, fixed_value=SYS_TYPE.encode(3),
                category="System"),
    Instruction("CSRW", 0x3E, SYS_FMT, (uimm("csr", SYS_CSR), reg("Ra", I_Y)),
                "CSRW csr, Ra", "CSR[csr] = Ra (when it retires)",
                fixed_mask=I_X.mask | SYS_TYPE.mask, fixed_value=SYS_TYPE.encode(4),
                category="System"),
    Instruction("CSRRW", 0x3E, SYS_FMT,
                (reg("Rd", I_X), uimm("csr", SYS_CSR), reg("Ra", I_Y)),
                "CSRRW Rd, csr, Ra", "Rd = CSR[csr], then CSR[csr] = Ra",
                fixed_mask=SYS_TYPE.mask, fixed_value=SYS_TYPE.encode(5),
                category="System"),
    Instruction("HALT", 0x3F, R, (), "HALT", "Halt processor", category="System"),
)


_ISA = ISA(INSTRUCTIONS)

BY_NAME: dict[str, Instruction] = dict(_ISA.by_name)
BY_OPCODE: dict[int, tuple[Instruction, ...]] = dict(_ISA.by_opcode)


def instruction(name: str) -> Instruction:
    try:
        return BY_NAME[name.upper()]
    except KeyError:
        raise KeyError(f"instruccion MiniISA desconocida: {name}") from None


def encode(name: str, **operands: int) -> int:
    return instruction(name).encode(**operands)


def decode(word: int) -> Instruction | None:
    word &= 0xFFFFFFFF
    opcode = OPCODE.extract(word)
    for candidate in BY_OPCODE.get(opcode, ()):
        if candidate.matches(word):
            return candidate
    return None


def validate_isa() -> None:
    _ISA.validate()


def format_operand(operand: Operand, value: int) -> str:
    if operand.kind == "reg":
        return f"R{value}"
    if operand.kind == "branch":
        return f"0x{value:08X}"
    if operand.name == "csr":
        return CSR_BY_NUMBER.get(value, f"0x{value:03X}")
    return str(value)


def disassemble_word(word: int, pc: int = 0) -> str:
    ins = decode(word)
    if ins is None:
        return f".word 0x{word & 0xFFFFFFFF:08X}"

    values = ins.decode_operands(word, pc)
    if not values:
        return ins.name

    args = [
        format_operand(operand, value)
        for operand, value in zip(ins.operands, values)
    ]
    return f"{ins.name} " + ", ".join(args)


def markdown() -> str:
    out: list[str] = [
        "# MiniISA",
        "",
        "Todas las instrucciones tienen 32 bits.",
        "",
    ]

    categories: list[str] = []
    for ins in INSTRUCTIONS:
        if ins.category not in categories:
            categories.append(ins.category)

    for category in categories:
        out.append(f"## {category}")
        out.append("")
        out.append("| Opcode | Instruccion | Formato | Sintaxis | Semantica |")
        out.append("|---:|---|:---:|---|---|")

        for ins in INSTRUCTIONS:
            if ins.category != category:
                continue
            syntax = ins.syntax.replace("|", "\\|")
            description = ins.description.replace("|", "\\|")
            out.append(
                f"| `0x{ins.opcode:02X}` "
                f"| `{ins.name}` "
                f"| {ins.fmt.name} "
                f"| `{syntax}` "
                f"| {description} |"
            )
        out.append("")

    return "\n".join(out)


def main() -> int:
    print(markdown())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
