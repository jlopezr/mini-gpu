/*
 * The exception window: what the handler left in the report (ms_exc.h), in red, with the
 * TUI. Included by ms_main.c, so everything here is static and shares its includes.
 *
 * It says what happened and gives a few clues, none of which is more than a guess:
 *   - the instruction at EPC, by opcode only (the operands would need a bigger table),
 *   - what the faulting address is (outside RAM, a device, the shell itself),
 *   - "probable callers": words of the stack, from SP up, that look like a return address,
 *     meaning the word before them is a JAL or JALR that links in R31. The compiler keeps no
 *     frame pointer and the frame size is not recorded anywhere, so a real backtrace is not
 *     possible; this scan can show a stale word as well as miss a caller.
 */
#include "ms_exc.h"

/* CMD_EXC_OK is one of the shell's command numbers: it is defined with the others in ms_main.c. A repeated
 * number is not an error to the compiler, and sent F3 to the wrong handler once. */

#define EXC_W       74
#define EXC_H       22
#define EXC_ROWS    18
#define EXC_COLS    70
#define EXC_SHELL   0x01F00000u              /* where the shell lives: ms_exec_mini.c, README.md */
#define EXC_REG_ROW 7                        /* the register grid starts at this line */
#define EXC_CALLERS 6
#define EXC_SCAN    64                       /* words of stack looked at */

typedef struct ExcView {
    TuiWindow window;
    TuiLabel line[EXC_ROWS];
    TuiButton ok;
    char text[EXC_ROWS][EXC_COLS + 1];
    char title[56];
    int open;
} ExcView;

static ExcView exc_view;

/* A line being written: nothing past EXC_COLS is kept, and it is always a string. */
typedef struct ExcOut {
    char *text;
    int length;
} ExcOut;

static void out_start(ExcOut *o, char *text)
{
    o->text = text;
    o->length = 0;
    text[0] = '\0';
}

static void out_char(ExcOut *o, char c)
{
    if (o->length < EXC_COLS) {
        o->text[o->length++] = c;
        o->text[o->length] = '\0';
    }
}

static void out_str(ExcOut *o, const char *s)
{
    while (*s != '\0')
        out_char(o, *s++);
}

static void out_hex(ExcOut *o, unsigned value, int digits)
{
    int i;

    for (i = digits - 1; i >= 0; --i)
        out_char(o, "0123456789ABCDEF"[(value >> (4 * i)) & 15u]);
}

static void out_dec(ExcOut *o, unsigned value)
{
    char digits[11];
    int n = 0;

    do {
        digits[n++] = (char)('0' + value % 10u);
        value /= 10u;
    } while (value != 0u);
    while (n > 0)
        out_char(o, digits[--n]);
}

static void out_pad(ExcOut *o, int column)
{
    while (o->length < column && o->length < EXC_COLS)
        out_char(o, ' ');
}

/* Indexed by opcode (bits 31:26). The families that share an opcode show their first name or a group. */
static const char *const exc_opcode_name[64] = {
    "NOP",   "ADD",   "SUB",   "MULFX", "AND",   "OR",    "XOR",   "SHL",
    "SHR",   "SAR",   "MUL",   "MULHI", "DIV",   "DIVU",  "REM",   "REMU",
    "MOVI",  "ADDI",  "ANDI",  "ORI",   "XORI",  "LOAD",  "STORE", "MOVHI",
    "LOADB", "LOADUB", "STOREB", "LOADH", "LOADUH", "STOREH", "MIN/MAX/CLZ", "(reserved)",
    "BEQ",   "BNE",   "BLT",   "BGE",   "BLTU",  "BGEU",  "SLT",   "SLTU",
    "BLTI",  "BGEI",  "BLTUI", "BGEUI", "JAL",   "JALR",  "JR",    "BRA",
    "GETTID", "SSY",  "BAR",   "EXIT",  "BEQI",  "BNEI",  "(reserved)", "ROP",
    "FADD",  "FSUB",  "FMUL",  "FDIV",  "FEQ/FLT/FLE", "FTOI/ITOF", "SYSTEM", "HALT"
};

static const char *const exc_system_name[6] = { "TRAP", "BREAK", "ERET", "CSRR", "CSRW", "CSRRW" };

static const char *exc_mnemonic(unsigned word)
{
    unsigned opcode = word >> 26;

    if (opcode == 0x3Eu) {
        unsigned type = (word >> 12) & 15u;

        return type < 6u ? exc_system_name[type] : "SYSTEM (unknown)";
    }
    return exc_opcode_name[opcode];
}

/* JAL or JALR that links in R31: the instruction before a return address. */
static int exc_is_call(unsigned word)
{
    unsigned opcode = word >> 26;

    return (opcode == 0x2Cu || opcode == 0x2Du) && ((word >> 21) & 31u) == 31u;
}

static const char *exc_cause_name(unsigned cause)
{
    switch (cause) {
    case 1:  return "Invalid instruction";
    case 2:  return "Memory access error";
    case 3:  return "TRAP";
    case 4:  return "Division by zero";
    case 5:  return "Invalid instruction encoding";
    case 6:  return "SIMT error";
    case 8:  return "BREAK";
    default: return "Unknown exception";
    }
}

/* Two lines of text per cause. */
static const char *const exc_why_1[9] = {
    "", "The CPU fetched a word that is not an instruction.",
    "A load or store used an address that is not allowed.",
    "The program executed TRAP. No system calls exist yet,",
    "An integer division or remainder had a divisor of zero.",
    "The word is an instruction, but one of its fields is not",
    "A GPU warp took a divergent jump the hardware cannot do.",
    "", "The program executed BREAK, the breakpoint instruction."
};

static const char *const exc_why_2[9] = {
    "", "It jumped into data, or the code was overwritten.",
    "Misaligned, outside RAM, or no device at that address.",
    "so nothing handled it and the shell was restarted.",
    "",
    "valid (for example a CSR that does not exist).",
    "",
    "", ""
};

static const char *exc_where(unsigned address, unsigned memory)
{
    if (address >= 0x80000000u)
        return "device registers: nothing there, or not allowed";
    if (address >= memory)
        return "outside RAM";
    if (address >= EXC_SHELL)
        return "inside the shell";
    return "inside RAM";
}

static void exc_label(int row, int bright)
{
    tui_label_init(&exc_view.line[row], 1, row, exc_view.text[row]);
    if (bright)
        exc_view.line[row].control.attr = TUI_ATTR(TUI_YELLOW, TUI_RED);
}

static void exc_cell(ExcOut *o, int reg, unsigned value)
{
    if (reg == 30)
        out_str(o, "SP ");
    else if (reg == 31)
        out_str(o, "RA ");
    else {
        out_char(o, 'R');
        if (reg < 10)
            out_char(o, ' ');
        out_dec(o, (unsigned)reg);
        out_char(o, ' ');
    }
    out_hex(o, value, 8);
}

static void exc_view_fill(const MsExcReport *r)
{
    ExcOut o;
    unsigned memory = ms_exc_memory_size();
    unsigned word = 0u;
    unsigned sp = r->reg[30];
    unsigned address, found;
    int have_word, row, column, reg, shown;
    const char *hint;

    /* Title: the name of the exception and its code. */
    {
        const char *name = exc_cause_name(r->cause);
        int n = 0;

        while (name[n] != '\0' && n < 40) {
            exc_view.title[n] = name[n];
            ++n;
        }
        exc_view.title[n++] = ' ';
        exc_view.title[n++] = '(';
        exc_view.title[n++] = (char)('0' + (r->cause % 10u));
        exc_view.title[n++] = ')';
        exc_view.title[n] = '\0';
    }

    for (row = 0; row < EXC_ROWS; ++row)
        out_start(&o, exc_view.text[row]);

    /* 0: whose it is. */
    out_start(&o, exc_view.text[0]);
    out_str(&o, "Program  ");
    if (r->program[0] != '\0') {
        out_str(&o, r->program);
        out_str(&o, "  (");
        out_dec(&o, r->loaded_size);
        out_str(&o, " bytes)");
    } else {
        out_str(&o, "none: the shell itself took the exception");
    }

    /* 1, 2: what it means. */
    out_start(&o, exc_view.text[1]);
    out_str(&o, r->cause < 9u ? exc_why_1[r->cause] : "");
    out_start(&o, exc_view.text[2]);
    out_str(&o, r->cause < 9u ? exc_why_2[r->cause] : "");

    /* 4: where. */
    have_word = ms_exc_read_word(r->epc, &word);
    out_start(&o, exc_view.text[4]);
    out_str(&o, "At       EPC ");
    out_hex(&o, r->epc, 8);
    out_pad(&o, 26);
    if (have_word) {
        out_str(&o, "word ");
        out_hex(&o, word, 8);
        out_str(&o, "  ");
        out_str(&o, exc_mnemonic(word));
    } else {
        out_str(&o, "(not readable: not in RAM)");
    }

    /* 5: the address of a memory fault. */
    out_start(&o, exc_view.text[5]);
    if (r->cause == 2u) {
        out_str(&o, "Address  ");
        out_hex(&o, r->badaddr, 8);
        out_str(&o, "  ");
        out_str(&o, exc_where(r->badaddr, memory));
        if ((r->badaddr & 3u) != 0u)
            out_str(&o, ", not a multiple of 4");
    }

    /* 7..14: the registers, four columns of eight. */
    for (row = 0; row < 8; ++row) {
        out_start(&o, exc_view.text[EXC_REG_ROW + row]);
        for (column = 0; column < 4; ++column) {
            reg = row + 8 * column;
            out_pad(&o, column * 17);
            exc_cell(&o, reg, r->reg[reg]);
        }
    }

    /* 16: probable callers. */
    out_start(&o, exc_view.text[16]);
    out_str(&o, "Callers? ");
    shown = 0;
    if ((sp & 3u) == 0u) {
        for (found = 0; found < EXC_SCAN && shown < EXC_CALLERS; ++found) {
            unsigned candidate, before;

            address = sp + 4u * found;
            if (address >= MS_EXC_REPORT || !ms_exc_read_word(address, &candidate))
                break;
            if ((candidate & 3u) != 0u || candidate < 4u ||
                (r->loaded_size != 0u && candidate > r->loaded_size))
                continue;
            if (!ms_exc_read_word(candidate - 4u, &before) || !exc_is_call(before))
                continue;
            out_hex(&o, candidate, 6);
            out_char(&o, ' ');
            ++shown;
        }
    }
    if (shown == 0)
        out_str(&o, "none found on the stack");
    else
        out_str(&o, "(approximate)");

    /* 17: the one most likely cause that can be read from the numbers. */
    hint = "";
    if (r->loaded_size != 0u) {
        if ((sp & 3u) != 0u)
            hint = "SP is not a multiple of 4.";
        else if (sp < r->loaded_size)
            hint = "SP is inside the program: the stack probably overflowed.";
        else if (sp >= MS_EXC_REPORT)
            hint = "SP is above the program area: the stack is corrupt.";
        else if (r->epc >= r->loaded_size)
            hint = "EPC is outside the program: it jumped to data or nowhere.";
    }
    out_start(&o, exc_view.text[17]);
    out_str(&o, hint);

    exc_label(0, 0);
    exc_label(1, 1);
    exc_label(2, 1);
    exc_label(3, 0);
    exc_label(4, 0);
    exc_label(5, 0);
    exc_label(6, 0);
    for (row = EXC_REG_ROW; row < EXC_REG_ROW + 8; ++row)
        exc_label(row, 0);
    exc_label(15, 0);
    exc_label(16, 0);
    exc_label(17, 1);
}

static void exc_view_open(TuiDesktop *desktop, const MsExcReport *report)
{
    int row;

    if (exc_view.open)
        return;
    exc_view_fill(report);
    tui_window_init(&exc_view.window, (80 - EXC_W) / 2, 3, EXC_W, EXC_H, exc_view.title);
    tui_window_set_flags(&exc_view.window, TUI_WINDOW_FIXED | TUI_WINDOW_ACTIVE_DOUBLE);
    exc_view.window.control.attr = TUI_ATTR(TUI_WHITE, TUI_RED);
    for (row = 0; row < EXC_ROWS; ++row)
        tui_add(&exc_view.window.control, &exc_view.line[row].control);
    tui_button_init(&exc_view.ok, (EXC_W - 2 - 18) / 2, EXC_ROWS + 1, 18, "Back to the shell", CMD_EXC_OK);
    tui_add(&exc_view.window.control, &exc_view.ok.control);
    tui_add(&desktop->control, &exc_view.window.control);
    tui_desktop_set_focus(desktop, &exc_view.ok.control);
    exc_view.open = 1;
}

/* Takes the window away and lets the next exception be reported. */
static void exc_view_close(TuiDesktop *desktop, TuiControl *focus)
{
    if (!exc_view.open)
        return;
    exc_view.open = 0;
    tui_remove(&exc_view.window.control);
    tui_desktop_set_focus(desktop, focus);
    ms_exc_acknowledge();
}
