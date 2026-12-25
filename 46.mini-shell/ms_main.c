/*
 * mini-shell: a Norton Commander-like file manager. One tree, as in Unix: "/" holds
 * the mount points "sd" (the microSD) and "pc" (a folder of the PC, when there is
 * one). The left panel lists a directory; Enter opens a directory or runs a program,
 * Backspace goes up. The right one is by default a preview of the selected file (an
 * icon is drawn, anything else shows its name, type and size); F3 swaps it for a
 * second list, and Tab changes panel then. It does not copy or delete yet.
 *
 * Plain libc string functions only (the MiniCPU runtime has them); what it needs
 * from the file system is in ms_fs.h.
 */
#include <ctype.h>
#include <string.h>

#include "../v.tui/tui.h"
#include "../v.tui/console.h"
#include "ms_fs.h"
#include "ms_exec.h"
#include "ms_builtin_icons.h"
#include "ms_icon.h"

#define MAX_ENTRIES 256
#define VIEW_MAX    (MAX_ENTRIES + 1)   /* the entries and the ".." row */
#define PATH_CAP    256
/* Characters of a row, and so the widest panel. The MiniCPU console has 80 columns
   and a panel is half of it; its static buffers go inside the .bin (they also push
   the .inc of the runtime out of the reach of a JAL, 128 KB): keep them small there. */
#ifdef __MINIGPU__
#define ROW_CAP     48
#else
#define ROW_CAP     160
#endif
#define STATUS_CAP  64
#define MIN_ROW     20

/* Cells of the preview (the inside of its window); the same reasons as ROW_CAP. */
#ifdef __MINIGPU__
#define PV_COLS_MAX 40
#define PV_ROWS_MAX 28
#else
#define PV_COLS_MAX 100
#define PV_ROWS_MAX 60
#endif
#define ICO_BUFFER  1024   /* a file of more than MS_ICO_BYTES is not an icon: cut here */
#define FULL_CAP    (PATH_CAP + MS_NAME_MAX + 2)

#define CMD_OPEN    101
#define CMD_UP      102
#define CMD_RELOAD  103
#define CMD_QUIT    104
#define CMD_ABOUT   105
#define CMD_ABOUT_OK 106
#define CMD_VIEW    107
#define CMD_HIDDEN  108
#define CMD_EXC_OK  109                      /* "Back to the shell" in the exception window (ms_exc_view.c) */
#define PC_PROBE_MS 4000ul   /* how often the root looks again for a PC */
#define FIND_CAP    16       /* characters of the name typed after "/" (and the end mark) */

/* Norton-style: light cyan on blue, and the cursor black on cyan. */
#define PANEL_ATTR   TUI_ATTR(TUI_LIGHTCYAN, TUI_BLUE)
#define CURSOR_ATTR  TUI_ATTR(TUI_BLACK, TUI_CYAN)
#define TITLE_ATTR   TUI_ATTR(TUI_WHITE, TUI_BLUE)

typedef struct Panel {
    TuiWindow window;
    TuiListBox list;

    int row_width;             /* characters of a row when the scroll bar shows */
    int visible_rows;          /* rows the list shows without a scroll bar */
    char path[PATH_CAP];       /* "/" or "/A/B" */
    char title[ROW_CAP];
    char rows[VIEW_MAX][ROW_CAP];
    const char *items[VIEW_MAX];

    MsEntry entries[MAX_ENTRIES];
    int order[MAX_ENTRIES];    /* entries[] sorted: directories first, then by name */
    int count;                 /* entries read */
    int skipped;               /* entries that did not fit */
    int failed;                /* the directory could not be read */
    int has_up;                /* row 0 is ".." */
} Panel;

/*
 * The right side when it is a preview: a window with a canvas of cells that
 * preview_render() fills in for the selected row of the left panel.
 */
typedef struct Preview {
    TuiWindow window;
    TuiCanvas canvas;
    TuiCell cells[PV_COLS_MAX * PV_ROWS_MAX];
    int cols;                  /* the part of cells[] in use: the inside of the window */
    int rows;
    int valid;                 /* the cells show `shown` (0 forces a new render) */
    char shown[FULL_CAP];      /* path of what is shown; ".." or "!" or "" otherwise */
    unsigned char file[ICO_BUFFER];
} Preview;

typedef struct App {
    int running;

    TuiDesktop desktop;
    TuiMenuBar menu_bar;
    TuiStatusBar status_bar;
    TuiPanel screen;
    Panel left;
    Panel right;
    Preview preview;
    int preview_on;            /* the right side is the preview (else the list `right`) */

    TuiWindow about_window;
    TuiLabel about_title;
    TuiLabel about_line1;
    TuiLabel about_line2;
    TuiLabel about_line3;
    TuiButton about_ok;
    int about_open;

    char status[STATUS_CAP];
    const char *notice;         /* a message that stays in the status bar until the next event */

    int search;                 /* "/" was pressed: the keys type a name to find in the list */
    char find[FIND_CAP];
    int find_len;
    int find_hit;               /* some row matches what is typed (or nothing is typed yet) */
    int find_origin;            /* the row that was selected when the search began (Escape goes back) */
} App;

/*
 * ------------------------------------------------------------
 * Small text helpers
 * ------------------------------------------------------------
 */

/* Appends src to dst (which holds `cap` bytes), cutting it if it does not fit. */
static void append(char *dst, int cap, const char *src)
{
    int n;
    int i;

    n = (int)strlen(dst);
    for (i = 0; src[i] != '\0' && n < cap - 1; ++i)
        dst[n++] = src[i];
    dst[n] = '\0';
}

/* Writes the decimal text of v at dst (room for 11) and returns its length. */
static int format_ulong(char *dst, unsigned long v)
{
    char tmp[12];
    int n;
    int i;

    i = 0;
    do {
        tmp[i++] = (char)('0' + (int)(v % 10UL));
        v /= 10UL;
    } while (v != 0UL);
    n = 0;
    while (i > 0)
        dst[n++] = tmp[--i];
    dst[n] = '\0';
    return n;
}

/* -1, 0 or 1: names compare ignoring case, the way the card shows them. */
static int compare_names(const char *a, const char *b)
{
    int i;

    for (i = 0; a[i] != '\0' && toupper((unsigned char)a[i]) == toupper((unsigned char)b[i]); ++i)
        ;
    if (toupper((unsigned char)a[i]) == toupper((unsigned char)b[i]))
        return 0;
    return toupper((unsigned char)a[i]) < toupper((unsigned char)b[i]) ? -1 : 1;
}

/* Directories before files, then by name. */
static int entry_before(const MsEntry *a, const MsEntry *b)
{
    if (a->is_dir != b->is_dir)
        return a->is_dir;
    return compare_names(a->name, b->name) < 0;
}

/*
 * ------------------------------------------------------------
 * A panel
 * ------------------------------------------------------------
 */

/* Entry shown in row v of the list, or 0 for the ".." row. */
static const MsEntry *panel_entry(const Panel *p, int v)
{
    if (p->has_up) {
        if (v == 0)
            return 0;
        --v;
    }
    return &p->entries[p->order[v]];
}

static void sort_entries(Panel *p)
{
    int i;
    int j;
    int key;

    for (i = 0; i < p->count; ++i)
        p->order[i] = i;
    for (i = 1; i < p->count; ++i) {
        key = p->order[i];
        for (j = i - 1; j >= 0 && entry_before(&p->entries[key], &p->entries[p->order[j]]); --j)
            p->order[j + 1] = p->order[j];
        p->order[j + 1] = key;
    }
}

/* "name ........ 12345" or "name ......... <DIR>", as wide as the panel. */
static void format_row(char *row, int width, const char *name, int is_dir, unsigned long size)
{
    char num[12];
    int name_cols;
    int size_len;
    int length;
    int i;

    name_cols = width - 11;   /* a space and ten columns for the size */
    length = (int)strlen(name);
    for (i = 0; i < width; ++i)
        row[i] = ' ';
    row[width] = '\0';

    for (i = 0; i < length && i < name_cols; ++i)
        row[i] = name[i];
    if (length > name_cols)
        row[name_cols - 1] = '~';

    if (is_dir) {
        size_len = 5;
        for (i = 0; i < size_len; ++i)
            row[width - size_len + i] = "<DIR>"[i];
    } else {
        size_len = format_ulong(num, size);
        for (i = 0; i < size_len; ++i)
            row[width - size_len + i] = num[i];
    }
}

/* The title shows the end of a long path, which is the part that matters. */
static void title_update(Panel *p)
{
    int room;
    int length;
    int skip;

    p->title[0] = '\0';
    room = p->row_width - 1;
    length = (int)strlen(p->path);
    skip = length > room - 3 ? length - (room - 3) : 0;
    if (skip > 0)
        append(p->title, ROW_CAP, "...");
    append(p->title, ROW_CAP, p->path + skip);
    tui_invalidate(&p->window.control);
}

/* Names that start with a dot are hidden unless View > Show hidden is on (the card of a
 * Mac has .fseventsd and .Spotlight-V100 on it). ".." is not a name of the list. */
static int show_hidden;

static int at_root(const Panel *p)
{
    return p->path[0] == '/' && p->path[1] == '\0';
}

/* Puts one directory in entries[n] and returns n + 1. */
static int add_folder(Panel *p, int n, const char *name)
{
    p->entries[n].name[0] = '\0';
    append(p->entries[n].name, MS_NAME_MAX, name);
    p->entries[n].size = 0UL;
    p->entries[n].is_dir = 1;
    return n + 1;
}

/*
 * "/" belongs to no volume: it is drawn here, with the mount points of the VFS. /sd
 * is always there (the card may or may not answer when it is opened); /pc only if
 * there is a PC to serve it.
 */
static int root_entries(Panel *p)
{
    int n;

    p->skipped = 0;
    n = add_folder(p, 0, "sd");
    if (ms_pc_present(0))
        n = add_folder(p, n, "pc");
    return n;
}

/*
 * Reads the directory at p->path again and shows it. The row of `select_name` (the
 * directory we just came out of) is selected; otherwise the first one.
 */
static void panel_load(Panel *p, const char *select_name)
{
    int n;
    int i;
    int v;
    int selected;
    int width;
    const MsEntry *e;

    if (at_root(p))
        n = root_entries(p);
    else
        n = ms_list_dir(p->path, p->entries, MAX_ENTRIES, &p->skipped);
    if (n > 0 && !show_hidden) {
        int kept = 0;

        for (i = 0; i < n; ++i) {
            if (p->entries[i].name[0] == '.')
                continue;
            if (kept != i)
                p->entries[kept] = p->entries[i];
            ++kept;
        }
        n = kept;
    }
    p->failed = n < 0;
    p->count = n < 0 ? 0 : n;
    if (p->failed)
        p->skipped = 0;

    p->has_up = !at_root(p);
    sort_entries(p);

    n = p->count + p->has_up;

    /* The scroll bar takes a column only when the list does not fit. */
    width = n > p->visible_rows ? p->row_width : p->row_width + 1;
    selected = 0;
    for (v = 0; v < n; ++v) {
        e = panel_entry(p, v);
        if (e == 0) {
            format_row(p->rows[v], width, "..", 1, 0UL);
        } else {
            format_row(p->rows[v], width, e->name, e->is_dir, e->size);
            if (select_name != 0 && compare_names(e->name, select_name) == 0)
                selected = v;
        }
    }
    for (i = 0; i < VIEW_MAX; ++i)
        p->items[i] = p->rows[i];

    tui_listbox_set_items(&p->list, p->items, n);
    tui_listbox_set_selected(&p->list, selected);
    title_update(p);
}

/* Index in p->path where the last name starts: "/A/B" -> 3, "/A" -> 1. */
static int last_segment(const Panel *p)
{
    int i;

    i = (int)strlen(p->path);
    while (i > 0 && p->path[i - 1] != '/')
        --i;
    return i;
}

static void panel_up(Panel *p)
{
    char came_from[MS_NAME_MAX];
    int start;

    if (p->path[1] == '\0')
        return;   /* already at the root */
    start = last_segment(p);
    came_from[0] = '\0';
    append(came_from, MS_NAME_MAX, p->path + start);
    p->path[start > 1 ? start - 1 : 1] = '\0';
    panel_load(p, came_from);
}

/*
 * What Enter does with a file depends on its type: the extension picks the action.
 * Only programs for now; a .BAS or a .FTH would add a line here. An action returns
 * only when it fails, with the reason in *error (ms_exec.h).
 */
typedef int (*OpenAction)(const char *path, const char **error);

typedef struct {
    const char *extension;      /* upper case, with the dot */
    OpenAction  action;
} Opener;

static const Opener openers[] = {
    { ".APP", ms_exec },
};

/* Does the name end in `extension` (upper case, with the dot), whatever its case? */
static int has_extension(const char *name, const char *extension)
{
    int len = (int)strlen(name);
    int ext_len = (int)strlen(extension);
    int k;

    if (len <= ext_len)
        return 0;
    for (k = 0; k < ext_len; ++k) {
        if (toupper((unsigned char)name[len - ext_len + k]) != extension[k])
            return 0;
    }
    return 1;
}

static OpenAction opener_for(const char *name)
{
    int i;

    for (i = 0; i < (int)(sizeof(openers) / sizeof(openers[0])); ++i) {
        if (has_extension(name, openers[i].extension))
            return openers[i].action;
    }
    return 0;
}

/* The VFS path of an entry of the panel: "/sd/GAMES" + "DOOM" -> "/sd/GAMES/DOOM". */
static void entry_path(const Panel *p, const MsEntry *e, char *out, int cap)
{
    out[0] = '\0';
    append(out, cap, p->path);
    if (p->path[1] != '\0')
        append(out, cap, "/");
    append(out, cap, e->name);
}

/* Enter on the selected row: ".." and directories open, a file runs its action.
 * Returns a message when a file could not be opened, otherwise 0. */
static const char *panel_open(Panel *p)
{
    const MsEntry *e;
    OpenAction action;
    const char *error;
    char full[FULL_CAP];
    int v;

    v = tui_listbox_get_selected(&p->list);
    if (v < 0)
        return 0;
    e = panel_entry(p, v);
    if (e == 0) {
        panel_up(p);
        return 0;
    }
    if (!e->is_dir) {
        action = opener_for(e->name);
        if (action == 0)
            return "No action for this file type";
        entry_path(p, e, full, sizeof(full));
        error = 0;
        if (action(full, &error) != 0 && error != 0)
            return error;
        return "Could not open the file";
    }
    if ((int)strlen(p->path) + 1 + (int)strlen(e->name) >= PATH_CAP)
        return 0;
    if (p->path[1] != '\0')
        append(p->path, PATH_CAP, "/");
    append(p->path, PATH_CAP, e->name);
    panel_load(p, 0);
    return 0;
}

static void panel_init(Panel *p, int width, int row_width, const char *path)
{
    p->row_width = row_width;
    p->path[0] = '\0';
    append(p->path, PATH_CAP, path);

    tui_window_init(&p->window, 0, 0, width, 1, p->title);
    tui_window_set_flags(&p->window,
                         TUI_WINDOW_FIXED | TUI_WINDOW_ACTIVE_DOUBLE | TUI_WINDOW_TITLE_LEFT);
    p->window.control.attr = PANEL_ATTR;

    tui_listbox_init(&p->list, 0, 0, 1, 1, 0, 0);
    p->list.control.dock = TUI_DOCK_FILL;
    tui_listbox_set_selected_attr(&p->list, CURSOR_ATTR);
    tui_listbox_set_scrollbar(&p->list, 1);
    tui_listbox_set_command(&p->list, CMD_OPEN);
    tui_add(&p->window.control, &p->list.control);
}

/*
 * ------------------------------------------------------------
 * Preview
 * ------------------------------------------------------------
 */

static void pv_fill(Preview *pv, int attr)
{
    int i;

    for (i = 0; i < pv->cols * pv->rows; ++i) {
        pv->cells[i].ch = ' ';
        pv->cells[i].attr = (unsigned short)attr;
    }
}

static void pv_cell(Preview *pv, int col, int row, int ch, int attr)
{
    TuiCell *cell;

    if (col < 0 || col >= pv->cols || row < 0 || row >= pv->rows)
        return;
    cell = &pv->cells[row * pv->cols + col];
    cell->ch = (unsigned short)ch;
    cell->attr = (unsigned short)attr;
}

/* A line of text from (col, row); what does not fit is cut. */
static void pv_text(Preview *pv, int col, int row, const char *text, int attr)
{
    int i;

    for (i = 0; text[i] != '\0'; ++i)
        pv_cell(pv, col + i, row, (unsigned char)text[i], attr);
}

/*
 * Two pixels, one over the other, in one cell: an upper half block with the pixel
 * above in the foreground and the one below in the background. A pixel of -1 is
 * transparent and shows `background` (a TUI color); the colors are TUI colors too.
 */
static void pv_pair(Preview *pv, int col, int row, int top, int bottom, int background)
{
    if (top < 0 && bottom < 0)
        pv_cell(pv, col, row, ' ', TUI_ATTR(TUI_LIGHTGRAY, background));
    else if (top < 0)
        pv_cell(pv, col, row, TUI_CH_LOWER_HALF, TUI_ATTR(bottom, background));
    else if (bottom < 0)
        pv_cell(pv, col, row, TUI_CH_UPPER_HALF, TUI_ATTR(top, background));
    else
        pv_cell(pv, col, row, TUI_CH_UPPER_HALF, TUI_ATTR(top, bottom));
}

/* An icon of 32x32 pixels in 32x16 cells, over the panel's blue. */
static void pv_icon(Preview *pv, const unsigned char *ico, int col, int row)
{
    int x, y, top, bottom;

    for (y = 0; y < MS_ICO_SIZE; y += 2) {
        for (x = 0; x < MS_ICO_SIZE; ++x) {
            top = ms_ico_pixel(ico, x, y);
            bottom = ms_ico_pixel(ico, x, y + 1);
            pv_pair(pv, col + x, row + y / 2,
                    top < 0 ? -1 : (int)ms_ico_color((unsigned)top),
                    bottom < 0 ? -1 : (int)ms_ico_color((unsigned)bottom),
                    TUI_BLUE);
        }
    }
}

/*
 * ------------------------------------------------------------
 * The welcome screen: what the right side shows at the root, with nothing chosen
 * yet. The "MiniGPU" of the logo (1.isa/minigpu.png) in its blocks, 5 pixels tall,
 * and what the machine says about itself.
 * ------------------------------------------------------------
 */

#define MS_VERSION   "0.1"
#define LOGO_W       30
#define LOGO_H       8      /* 5 of letters, a blank row, the line, a blank row */
#define WELCOME_BG   TUI_BLACK
#define WELCOME_ATTR TUI_ATTR(TUI_LIGHTGRAY, WELCOME_BG)
#define LABEL_ATTR   TUI_ATTR(TUI_LIGHTCYAN, WELCOME_BG)
#define VALUE_ATTR   TUI_ATTR(TUI_WHITE, WELCOME_BG)

typedef struct {
    const char *rows[5];   /* '#' is a pixel */
    int width;
    int gap;               /* blank pixels after the letter */
    int color;             /* a TUI color */
} Glyph;

static const Glyph wordmark[] = {
    { { "#...#", "##.##", "#.#.#", "#...#", "#...#" }, 5, 1, TUI_WHITE },       /* M */
    { { "#", ".", "#", "#", "#" },                     1, 1, TUI_WHITE },       /* i */
    { { "....", "###.", "#..#", "#..#", "#..#" },      4, 1, TUI_WHITE },       /* n */
    { { "#", ".", "#", "#", "#" },                     1, 2, TUI_WHITE },       /* i */
    { { ".###", "#...", "#.##", "#..#", ".###" },      4, 1, TUI_LIGHTRED },    /* G */
    { { "###.", "#..#", "####", "#...", "#..." },      4, 1, TUI_LIGHTGREEN },  /* P */
    { { "#..#", "#..#", "#..#", "#..#", ".###" },      4, 0, TUI_LIGHTBLUE }    /* U */
};

/* The line under it, in the colors of the logo: five stretches of six pixels. */
static const int underline[5] = {
    TUI_LIGHTRED, TUI_YELLOW, TUI_LIGHTGREEN, TUI_LIGHTCYAN, TUI_LIGHTBLUE
};

static void pv_logo(Preview *pv, int col, int row)
{
    signed char px[LOGO_H][LOGO_W];
    int g, x, y, at;

    for (y = 0; y < LOGO_H; ++y)
        for (x = 0; x < LOGO_W; ++x)
            px[y][x] = -1;
    at = 0;
    for (g = 0; g < (int)(sizeof wordmark / sizeof wordmark[0]); ++g) {
        for (y = 0; y < 5; ++y)
            for (x = 0; x < wordmark[g].width; ++x)
                if (wordmark[g].rows[y][x] == '#' && at + x < LOGO_W)
                    px[y][at + x] = (signed char)wordmark[g].color;
        at += wordmark[g].width + wordmark[g].gap;
    }
    for (x = 0; x < LOGO_W; ++x)
        px[6][x] = (signed char)underline[x / 6];

    for (y = 0; y < LOGO_H; y += 2)
        for (x = 0; x < LOGO_W; ++x)
            pv_pair(pv, col + x, row + y / 2, px[y][x], px[y + 1][x], WELCOME_BG);
}

/* The decimal text of v appended to dst. */
static void append_uint(char *dst, int cap, unsigned long v)
{
    char num[12];

    format_ulong(num, v);
    append(dst, cap, num);
}

/* "label    value" on a line: the label in one color, the value in another. */
static void pv_info(Preview *pv, int row, const char *label, const char *value)
{
    pv_text(pv, 1, row, label, LABEL_ATTR);
    pv_text(pv, 11, row, value, VALUE_ATTR);
}

typedef struct {
    int bit;               /* in DEVICES */
    const char *name;
} DeviceName;

static const DeviceName device_names[] = {
    { 2, "SDRAM" }, { 3, "EBR" }, { 4, "SERIAL" }, { 5, "VIDEO" }, { 6, "TIMER" },
    { 7, "IRQ" }, { 8, "DMA" }, { 11, "INPUT" }, { 12, "AUDIO" }, { 13, "SD" }
};

static void pv_welcome(Preview *pv)
{
    MsSystem sys;
    char line[48];
    int row, i, used, width, length;

    pv_fill(pv, WELCOME_ATTR);
    pv_logo(pv, (pv->cols - LOGO_W) / 2, 1);
    pv_text(pv, (pv->cols - 23) / 2, 5, "SMALL CHIP. BIG WORLDS.", WELCOME_ATTR);

    ms_system_info(&sys);
    row = 7;
    line[0] = '\0';
    append(line, (int)sizeof line, "mini-shell ");
    append(line, (int)sizeof line, MS_VERSION);
    pv_info(pv, row++, "Shell", line);

    if (!sys.known) {
        pv_info(pv, row++, "System", "Windows (no MMIO)");
    } else {
        line[0] = '\0';
        append(line, (int)sizeof line, "prototype ");
        append_uint(line, (int)sizeof line, sys.system_id);
        pv_info(pv, row++, "System", line);

        line[0] = '\0';
        if (sys.has_cpu)
            append(line, (int)sizeof line, "MiniCPU");
        if (sys.has_gpu)
            append(line, (int)sizeof line, line[0] != '\0' ? " + MiniGPU" : "MiniGPU");
        if (line[0] == '\0')
            append(line, (int)sizeof line, "none declared");
        pv_info(pv, row++, "Cores", line);

        line[0] = '\0';
        append_uint(line, (int)sizeof line, sys.mem_size >> 20);
        append(line, (int)sizeof line, " MiB");
        pv_info(pv, row++, "RAM", line);

        line[0] = '\0';
        append(line, (int)sizeof line, "v");
        append_uint(line, (int)sizeof line, (sys.mmio_version >> 8) & 0xffu);
        append(line, (int)sizeof line, ".");
        append_uint(line, (int)sizeof line, sys.mmio_version & 0xffu);
        pv_info(pv, row++, "MMIO", line);

        /* Like MMIO_VERSION, major in the high byte and minor in the low one: 0x062D is 6.45. */
        line[0] = '\0';
        append(line, (int)sizeof line, "v");
        append_uint(line, (int)sizeof line, (sys.monitor_version >> 8) & 0xffu);
        append(line, (int)sizeof line, ".");
        append_uint(line, (int)sizeof line, sys.monitor_version & 0xffu);
        pv_info(pv, row++, "Monitor", line);

        /* The devices, as many per line as fit after the label. */
        pv_text(pv, 1, row, "Devices", LABEL_ATTR);
        used = 0;
        width = pv->cols - 11;
        for (i = 0; i < (int)(sizeof device_names / sizeof device_names[0]); ++i) {
            if (!((sys.devices >> device_names[i].bit) & 1u))
                continue;
            length = (int)strlen(device_names[i].name);
            if (used > 0 && used + 1 + length > width) {
                ++row;
                used = 0;
            }
            if (used > 0)
                ++used;
            pv_text(pv, 11 + used, row, device_names[i].name, VALUE_ATTR);
            used += length;
        }
        ++row;
    }

    pv_info(pv, row++, "PC", ms_pc_present(0) ? "serving /pc" : "not connected");

    if (pv->rows >= 2)
        pv_text(pv, 1, pv->rows - 1, "F3 preview / lists    F1 about", WELCOME_ATTR);
}

/*
 * Fills the cells for `e` (an entry of the left panel at `path`; 0 for the ".." row or
 * when nothing is selected). `failed`: the folder could not be read.
 */
/*
 * The icon of a folder is the file .directory.ico inside it (hidden, since its name starts
 * with a dot), if it is there and is a 32x32, 16-color icon. /sd and /pc are mount points, not
 * folders of a volume: the shell has an icon for each of them for when they bring none.
 */
static int folder_icon(const char *path, unsigned char *buffer)
{
    char icon_path[FULL_CAP];
    int n;

    icon_path[0] = '\0';
    append(icon_path, FULL_CAP, path);
    append(icon_path, FULL_CAP, path[1] == '\0' ? ".directory.ico" : "/.directory.ico");
    n = ms_read_file(icon_path, buffer, ICO_BUFFER);
    if (n >= 0 && ms_ico_valid(buffer, n))
        return 1;
    if (strcmp(path, "/sd") == 0) {
        memcpy(buffer, icon_sdcard, MS_ICO_BYTES);
        return 1;
    }
    if (strcmp(path, "/pc") == 0) {
        memcpy(buffer, icon_pc, MS_ICO_BYTES);
        return 1;
    }
    return 0;
}

/*
 * The icon of a program NAME.APP is the hidden file .NAME.ICO next to it.
 */
static int program_icon(const char *path, unsigned char *buffer)
{
    char icon_path[FULL_CAP];
    int slash, dot, n;

    slash = (int)strlen(path);
    while (slash > 0 && path[slash - 1] != '/')
        --slash;
    dot = (int)strlen(path);
    while (dot > slash && path[dot - 1] != '.')
        --dot;
    if (dot <= slash + 1)
        return 0;
    icon_path[0] = '\0';
    n = slash;                                   /* the folder, with its last slash */
    if (n >= FULL_CAP - 1)
        return 0;
    memcpy(icon_path, path, (size_t)n);
    icon_path[n] = '\0';
    append(icon_path, FULL_CAP, ".");
    n = (int)strlen(icon_path);
    if (n + (dot - 1 - slash) + 5 >= FULL_CAP)
        return 0;
    memcpy(icon_path + n, path + slash, (size_t)(dot - 1 - slash));
    icon_path[n + dot - 1 - slash] = '\0';
    append(icon_path, FULL_CAP, ".ICO");
    n = ms_read_file(icon_path, buffer, ICO_BUFFER);
    return n >= 0 && ms_ico_valid(buffer, n);
}

static void preview_render(Preview *pv, const MsEntry *e, int is_up, int failed,
                           const char *path)
{
    char num[24];             /* "4294967295 bytes" */
    const char *kind;
    int icon;
    int n;

    pv_fill(pv, PANEL_ATTR);
    if (failed) {
        pv_text(pv, 1, 1, "Cannot read this folder", PANEL_ATTR);
        return;
    }
    if (is_up) {
        pv_text(pv, 1, 1, "..", TITLE_ATTR);
        pv_text(pv, 1, 2, "Up one level", PANEL_ATTR);
        return;
    }
    if (e == 0)
        return;

    pv_text(pv, 1, 1, e->name, TITLE_ATTR);

    icon = 0;
    if (e->is_dir) {
        kind = "Folder";
        icon = folder_icon(path, pv->file);
    } else if (has_extension(e->name, ".ICO")) {
        n = ms_read_file(path, pv->file, ICO_BUFFER);
        if (n >= 0 && ms_ico_valid(pv->file, n)) {
            icon = 1;
            kind = "Icon, 32x32 in 16 colors";
        } else {
            kind = "Not a 32x32, 16-color icon";
        }
    } else if (has_extension(e->name, ".APP")) {
        kind = "Program";
        icon = program_icon(path, pv->file);
    } else {
        kind = "File";
    }
    pv_text(pv, 1, 2, kind, PANEL_ATTR);

    if (!e->is_dir) {
        format_ulong(num, e->size);
        append(num, (int)sizeof num, " bytes");
        pv_text(pv, 1, 3, num, PANEL_ATTR);
    }
    if (icon)
        pv_icon(pv, pv->file, (pv->cols - MS_ICO_SIZE) / 2, 5);
}

/*
 * Keeps the preview showing the selected row of the left panel. Cheap when nothing
 * changed; reading an icon from the card or the PC happens once per new selection.
 */
static void preview_update(App *app)
{
    Preview *pv;
    Panel *p;
    const MsEntry *e;
    char key[FULL_CAP];
    int v;
    int is_up;

    if (!app->preview_on)
        return;
    pv = &app->preview;
    p = &app->left;

    e = 0;
    is_up = 0;
    key[0] = '\0';
    v = tui_listbox_get_selected(&p->list);
    if (at_root(p)) {
        append(key, FULL_CAP, "/");   /* the root shows the welcome, whatever is selected */
    } else if (p->failed) {
        append(key, FULL_CAP, "!");
    } else if (v >= 0) {
        e = panel_entry(p, v);
        if (e == 0) {
            is_up = 1;
            append(key, FULL_CAP, "..");
        } else {
            entry_path(p, e, key, FULL_CAP);
        }
    }

    if (pv->valid && strcmp(key, pv->shown) == 0)
        return;
    pv->shown[0] = '\0';
    append(pv->shown, FULL_CAP, key);
    pv->valid = 1;
    if (key[0] == '/' && key[1] == '\0')
        pv_welcome(pv);
    else
        preview_render(pv, e, is_up, p->failed, key);
    tui_invalidate(&pv->canvas.control);
}

static void preview_init(Preview *pv, int width, int height)
{
    pv->cols = width - 2;
    pv->rows = height - 4;
    if (pv->cols > PV_COLS_MAX)
        pv->cols = PV_COLS_MAX;
    if (pv->rows > PV_ROWS_MAX)
        pv->rows = PV_ROWS_MAX;
    if (pv->cols < 1)
        pv->cols = 1;
    if (pv->rows < 1)
        pv->rows = 1;
    pv->valid = 0;
    pv->shown[0] = '\0';
    pv_fill(pv, PANEL_ATTR);

    tui_window_init(&pv->window, 0, 0, width, 1, "Preview");
    tui_window_set_flags(&pv->window, TUI_WINDOW_FIXED | TUI_WINDOW_TITLE_LEFT);
    pv->window.control.attr = PANEL_ATTR;

    tui_canvas_init(&pv->canvas, 0, 0, 1, 1, pv->cells, pv->cols, pv->rows);
    pv->canvas.control.dock = TUI_DOCK_FILL;
    pv->canvas.control.attr = PANEL_ATTR;
    tui_add(&pv->window.control, &pv->canvas.control);
}

/*
 * ------------------------------------------------------------
 * Status bar
 * ------------------------------------------------------------
 */

static Panel *active_panel(App *app)
{
    if (tui_desktop_get_focus(&app->desktop) == &app->right.list.control)
        return &app->right;
    return &app->left;
}

static void status_set(App *app, const char *text)
{
    int i;

    for (i = 0; text[i] != '\0' && i < STATUS_CAP - 1; ++i) {
        if (app->status[i] != text[i])
            break;
    }
    if (text[i] == '\0' && app->status[i] == '\0')
        return;   /* unchanged: do not invalidate the bar */

    for (i = 0; text[i] != '\0' && i < STATUS_CAP - 1; ++i)
        app->status[i] = text[i];
    app->status[i] = '\0';
    tui_statusbar_set_text(&app->status_bar, app->status);
}

/* What the selected row is: name and size, and what did not fit. */
static void status_update(App *app)
{
    char text[STATUS_CAP];
    char num[12];
    char name[24];
    Panel *p;
    const MsEntry *e;
    int v;

    if (app->search) {
        text[0] = '\0';
        append(text, STATUS_CAP, "Find: ");
        append(text, STATUS_CAP, app->find);
        append(text, STATUS_CAP, "_");
        if (!app->find_hit)
            append(text, STATUS_CAP, "  (no match)");
        status_set(app, text);
        return;
    }
    if (app->notice != 0) {
        status_set(app, app->notice);
        return;
    }
    p = active_panel(app);
    text[0] = '\0';

    if (p->failed) {
        append(text, STATUS_CAP, "Cannot read this folder");
    } else {
        v = tui_listbox_get_selected(&p->list);
        if (v >= 0) {
            e = panel_entry(p, v);
            if (e == 0) {
                append(text, STATUS_CAP, "Up one level");
            } else {
                name[0] = '\0';
                append(name, (int)sizeof name, e->name);
                append(text, STATUS_CAP, name);
                if (e->is_dir) {
                    append(text, STATUS_CAP, "  <DIR>");
                } else {
                    format_ulong(num, e->size);
                    append(text, STATUS_CAP, "  ");
                    append(text, STATUS_CAP, num);
                    append(text, STATUS_CAP, " bytes");
                }
            }
        }
        if (p->skipped > 0) {
            format_ulong(num, (unsigned long)p->skipped);
            append(text, STATUS_CAP, "  +");
            append(text, STATUS_CAP, num);
            append(text, STATUS_CAP, " not shown");
        }
    }
    status_set(app, text);
}

/*
 * ------------------------------------------------------------
 * Find by name: "/" and then the letters of the name
 * ------------------------------------------------------------
 */

static int lower_char(int c)
{
    return (c >= 'A' && c <= 'Z') ? c + ('a' - 'A') : c;
}

/* Does `name` start with the query (anywhere == 0) or contain it (anywhere == 1)? Case does not matter. */
static int name_matches(const char *name, const char *query, int len, int anywhere)
{
    int i;
    int j;

    for (i = 0; name[i] != '\0'; ++i) {
        for (j = 0; j < len; ++j) {
            if (name[i + j] == '\0' || lower_char(name[i + j]) != lower_char(query[j]))
                break;
        }
        if (j == len)
            return 1;
        if (!anywhere)
            break;
    }
    return 0;
}

/* The first row from `from` on (going round) whose name starts with the query; if there is none, the
 * first that contains it. -1 when nothing matches. ".." never does. */
static int panel_find(const Panel *p, const char *query, int len, int from)
{
    int n = p->count + p->has_up;
    int pass;
    int k;
    int v;
    const MsEntry *e;

    if (n <= 0 || len <= 0)
        return -1;
    if (from < 0 || from >= n)
        from = 0;
    for (pass = 0; pass < 2; ++pass) {
        for (k = 0; k < n; ++k) {
            v = (from + k) % n;
            e = panel_entry(p, v);
            if (e != 0 && name_matches(e->name, query, len, pass))
                return v;
        }
    }
    return -1;
}

/* Moves the selection to the first match, from the current row (so a longer query that still fits the
 * row you are on does not jump away). */
static void search_apply(App *app)
{
    Panel *p = active_panel(app);
    int v = panel_find(p, app->find, app->find_len, tui_listbox_get_selected(&p->list));

    if (v >= 0)
        tui_listbox_set_selected(&p->list, v);
    app->find_hit = v >= 0 || app->find_len == 0;
}

static void search_begin(App *app)
{
    app->search = 1;
    app->find[0] = '\0';
    app->find_len = 0;
    app->find_hit = 1;
    app->find_origin = tui_listbox_get_selected(&active_panel(app)->list);
}

/* A key while the search is on. Returns 1 if it was used up. Returns 0 when it ends the search and has to
 * go on to the list: Enter opens the row that was found, and the arrows, Tab or F-keys do what they always do. */
static int search_key(App *app, int key)
{
    Panel *p = active_panel(app);

    if (key == TUI_KEY_ESCAPE) {
        tui_listbox_set_selected(&p->list, app->find_origin);
        app->search = 0;
        return 1;
    }
    if (key == TUI_KEY_BACKSPACE) {
        if (app->find_len > 0) {
            app->find[--app->find_len] = '\0';
            tui_listbox_set_selected(&p->list, app->find_origin);
            search_apply(app);
        } else {
            app->search = 0;
        }
        return 1;
    }
    if (key >= 32 && key < 0x100) {
        if (app->find_len < FIND_CAP - 2) {
            app->find[app->find_len++] = (char)key;
            app->find[app->find_len] = '\0';
            search_apply(app);
        }
        return 1;
    }
    app->search = 0;
    return 0;
}

/*
 * ------------------------------------------------------------
 * Commands, menus and screen
 * ------------------------------------------------------------
 */

static void cmd_open(void *context, int command)
{
    App *app = (App *)context;
    const char *message;

    (void)command;
    message = panel_open(active_panel(app));
    app->notice = message;
}

static void cmd_up(void *context, int command)
{
    (void)command;
    panel_up(active_panel((App *)context));
}

/* Reads the panel again keeping the same row selected, if it is still there. */
static void panel_reload(Panel *p)
{
    const MsEntry *e;
    char keep[MS_NAME_MAX];
    int v;

    keep[0] = '\0';
    v = tui_listbox_get_selected(&p->list);
    if (v >= 0) {
        e = panel_entry(p, v);
        if (e != 0)
            append(keep, MS_NAME_MAX, e->name);
    }
    panel_load(p, keep[0] != '\0' ? keep : 0);
}

static void cmd_reload(void *context, int command)
{
    Panel *p;

    (void)command;
    p = active_panel((App *)context);
    ((App *)context)->preview.valid = 0;   /* the file may have changed */

    /* At the root, ask again whether a PC is there: it may have arrived since. */
    if (at_root(p))
        ms_pc_present(1);
    panel_reload(p);
}

static void cmd_quit(void *context, int command)
{
    (void)command;
    ((App *)context)->running = 0;
}

/*
 * The right side is the preview or a second list. Going to the list it starts where
 * the left one is, so that F3 is also a way to copy the place; going back, the focus
 * goes to the left list (the preview has none).
 */
static void view_labels_update(const App *app);

static void set_preview(App *app, int on)
{
    if (on == app->preview_on)
        return;
    if (on) {
        tui_desktop_set_focus(&app->desktop, &app->left.list.control);
        tui_remove(&app->right.window.control);
        tui_add(&app->screen.control, &app->preview.window.control);
        app->preview.valid = 0;
    } else {
        tui_remove(&app->preview.window.control);
        app->right.path[0] = '\0';
        append(app->right.path, PATH_CAP, app->left.path);
        panel_load(&app->right, 0);
        tui_add(&app->screen.control, &app->right.window.control);
    }
    app->preview_on = on;
    view_labels_update(app);
}

static void cmd_view(void *context, int command)
{
    App *app = (App *)context;

    (void)command;
    set_preview(app, !app->preview_on);
}

/* View > Show hidden: the dot names appear or disappear in both lists. */
static void cmd_hidden(void *context, int command)
{
    App *app = (App *)context;

    (void)command;
    show_hidden = !show_hidden;
    view_labels_update(app);
    app->preview.valid = 0;
    panel_reload(&app->left);
    if (!app->preview_on)
        panel_reload(&app->right);
}

/* The About window floats over the desktop until OK (or Esc) takes it away. */
static void about_close(App *app)
{
    if (!app->about_open)
        return;
    app->about_open = 0;
    tui_remove(&app->about_window.control);
    tui_desktop_set_focus(&app->desktop, &app->left.list.control);
}

#include "ms_exc_view.c"

static void cmd_exc_ok(void *context, int command)
{
    App *app = (App *)context;

    (void)command;
    exc_view_close(&app->desktop, &app->left.list.control);
}

static void cmd_about(void *context, int command)
{
    App *app;

    (void)command;
    app = (App *)context;
    if (app->about_open)
        return;
    app->about_open = 1;
    tui_add(&app->desktop.control, &app->about_window.control);
    tui_desktop_set_focus(&app->desktop, &app->about_ok.control);
}

static void cmd_about_ok(void *context, int command)
{
    (void)command;
    about_close((App *)context);
}

static const TuiCommand command_table[] = {
    { CMD_ABOUT,    0, cmd_about },
    { CMD_ABOUT_OK, 0, cmd_about_ok },
    { CMD_EXC_OK, 0, cmd_exc_ok },
    { CMD_OPEN,   0, cmd_open },
    { CMD_UP,     0, cmd_up },
    { CMD_RELOAD, 0, cmd_reload },
    { CMD_VIEW,   0, cmd_view },
{ CMD_HIDDEN, 0, cmd_hidden },
    { CMD_QUIT,   0, cmd_quit },
    TUI_COMMANDS_END
};

static TuiMenuItem file_items[] = {
    { "Open",      CMD_OPEN,   TUI_KEY_NONE, 0 },
    { "Up",        CMD_UP,     TUI_KEY_NONE, 0 },
    { "Reload",    CMD_RELOAD, TUI_KEY_F5,   0 },
    { 0,           0,          TUI_KEY_NONE, TUI_MENU_SEPARATOR },
    { "Exit",      CMD_QUIT,   TUI_KEY_F10,  0 }
};

static TuiMenuItem view_items[] = {
    { "Two lists",   CMD_VIEW,   TUI_KEY_F3,   0 },
    { "Show hidden", CMD_HIDDEN, TUI_KEY_F4,   0 }
};

/* The entries say what they will do, so they change with the state. */
static void view_labels_update(const App *app)
{
    view_items[0].text = app->preview_on ? "Two lists" : "Preview";
    view_items[1].text = show_hidden ? "Hide hidden" : "Show hidden";
}

static TuiMenuItem help_items[] = {
    { "About", CMD_ABOUT, TUI_KEY_F1, 0 }
};

static TuiMenu menus[] = {
    { "File", file_items, 5 },
    { "View", view_items, 2 },
    { "Help", help_items, 1 }
};

static TuiStatusItem status_items[] = {
    { "Help",    TUI_KEY_F1,  CMD_ABOUT  },
    { "Preview", TUI_KEY_F3,  CMD_VIEW   },
    { "Reload",  TUI_KEY_F5,  CMD_RELOAD },
    { "Exit",    TUI_KEY_F10, CMD_QUIT   }
};

static void build_screen(App *app)
{
    int total;
    int left_width;
    int right_width;

    total = tui_console_width();
    left_width = total / 2;
    right_width = total - left_width;

    /* A row is as wide as the inside of its window, less the scroll bar. */
    panel_init(&app->left, left_width, left_width - 3, "/");
    panel_init(&app->right, right_width, right_width - 3, "/");
    if (app->left.row_width < MIN_ROW)
        app->left.row_width = MIN_ROW;
    if (app->right.row_width < MIN_ROW)
        app->right.row_width = MIN_ROW;
    if (app->left.row_width > ROW_CAP - 2)
        app->left.row_width = ROW_CAP - 2;
    if (app->right.row_width > ROW_CAP - 2)
        app->right.row_width = ROW_CAP - 2;

    /* Screen less the menu bar, the status bar and the two borders. */
    app->left.visible_rows = tui_console_height() - 4;
    app->right.visible_rows = tui_console_height() - 4;

    tui_panel_init(&app->screen, 0, 0, 1, 1);
    app->screen.control.dock = TUI_DOCK_FILL;

    preview_init(&app->preview, right_width, tui_console_height());

    /* The left one docks first; the right one takes what is left: the preview or the
       second list, one of them at a time (set_preview swaps them). */
    app->left.window.control.dock = TUI_DOCK_LEFT;
    app->right.window.control.dock = TUI_DOCK_FILL;
    app->preview.window.control.dock = TUI_DOCK_FILL;
    tui_add(&app->screen.control, &app->left.window.control);
    if (app->preview_on)
        tui_add(&app->screen.control, &app->preview.window.control);
    else
        tui_add(&app->screen.control, &app->right.window.control);

    /* Built here, added to the desktop only while it is open. */
    tui_window_init(&app->about_window, (total - 44) / 2, 8, 44, 11, "About");
    tui_window_set_flags(&app->about_window, TUI_WINDOW_FIXED | TUI_WINDOW_ACTIVE_DOUBLE);
    app->about_window.control.attr = TUI_ATTR(TUI_BLACK, TUI_LIGHTGRAY);
    tui_label_init(&app->about_title, 1, 1, "mini-shell");
    tui_label_init(&app->about_line1, 1, 3, "A file manager for /sd and /pc.");
    tui_label_init(&app->about_line2, 1, 4, "TUI: v.tui    Files: FatFs, read-only");
    tui_label_init(&app->about_line3, 1, 6, "F3 preview  Enter open  Bksp up  F10 exit");
    tui_button_init(&app->about_ok, 17, 8, 8, "OK", CMD_ABOUT_OK);
    tui_add(&app->about_window.control, &app->about_title.control);
    tui_add(&app->about_window.control, &app->about_line1.control);
    tui_add(&app->about_window.control, &app->about_line2.control);
    tui_add(&app->about_window.control, &app->about_line3.control);
    tui_add(&app->about_window.control, &app->about_ok.control);
}

/* Where ms_exec reports how much of a program is loaded: a bar in the status line.
 * Only for programs of MS_PROGRESS_MIN bytes or more; the tiny ones start without it (the bar would
 * flash 0% and 100% at once). 64 KB is also the step of the updates (ms_exec_mini.c). */
#ifndef MS_PROGRESS_MIN
#define MS_PROGRESS_MIN (64u * 1024u)
#endif
static App *progress_app;

static void load_progress(const char *path, unsigned done, unsigned total)
{
    char text[STATUS_CAP];
    const char *name = path;
    char shown[13];
    int i, filled, bar = 12;

    /* The status text goes at the right of the key hints and is not drawn if it does not
     * fit (tui_statusbar.c): at most 36 characters, so a short name and a short bar. */
    for (i = 0; path[i] != '\0'; ++i) {
        if (path[i] == '/')
            name = path + i + 1;
    }
    for (i = 0; name[i] != '\0' && i < 12; ++i)
        shown[i] = name[i];
    shown[i] = '\0';
    text[0] = '\0';
    append(text, STATUS_CAP, shown);
    append(text, STATUS_CAP, " [");
    filled = (int)(done * (unsigned)bar / total);
    for (i = 0; i < bar; ++i)
        append(text, STATUS_CAP, i < filled ? "#" : ".");
    append(text, STATUS_CAP, "] ");
    append_uint(text, STATUS_CAP, done * 100u / total);
    append(text, STATUS_CAP, "%");
    status_set(progress_app, text);
    tui_draw_pending(&progress_app->desktop);
}

int main(void)
{
    /* Static: far bigger than the 8 KiB stack of the MiniCPU start-up code. */
    static App app;
    TuiEvent event;
    TuiControl *focus;
    int in_list;
    unsigned long last_probe;

    if (!tui_init())
        return 1;
    ms_exec_forget();                      /* what a program left for itself is not for us */
    progress_app = &app;
    ms_exec_set_progress(load_progress, MS_PROGRESS_MIN);

    tui_desktop_init(&app.desktop);
    tui_menubar_init(&app.menu_bar, menus, 3);
    tui_statusbar_init(&app.status_bar, status_items, 4);
    tui_add(&app.desktop.control, &app.menu_bar.control);
    tui_add(&app.desktop.control, &app.status_bar.control);
    tui_desktop_set_commands(&app.desktop, command_table, &app, &app.status_bar);

    app.preview_on = ms_preview_default();
    build_screen(&app);
    view_labels_update(&app);
    tui_add(&app.desktop.control, &app.screen.control);

    panel_load(&app.left, 0);
    panel_load(&app.right, 0);

    app.running = 1;
    app.notice = 0;
    tui_desktop_set_focus(&app.desktop, &app.left.list.control);

    /* On a CPU with exceptions, catch them; if the shell was restarted by one, say what it was. */
    if (ms_exc_available()) {
        const MsExcReport *report;

        ms_exc_install();
        report = ms_exc_take();
        if (report != 0)
            exc_view_open(&app.desktop, report);
    }

    last_probe = ms_clock_ms();

    while (app.running) {
        /* The PC may show up after the shell started (the monitor window opens later): at the
         * root, with no PC yet, look again every few seconds. Asking blocks for about half a
         * second when nobody answers, hence the long interval. */
        if (at_root(&app.left) && !ms_pc_present(0) &&
            ms_clock_ms() - last_probe >= PC_PROBE_MS) {
            if (ms_pc_present(1)) {
                app.preview.valid = 0;
                panel_reload(&app.left);
                if (!app.preview_on && at_root(&app.right))
                    panel_reload(&app.right);
            }
            last_probe = ms_clock_ms();
        }

        status_update(&app);
        preview_update(&app);
        tui_draw_pending(&app.desktop);

        if (!tui_read_event(&event))
            continue;
        app.notice = 0;

        focus = tui_desktop_get_focus(&app.desktop);
        in_list = focus == &app.left.list.control || focus == &app.right.list.control;
        if (app.search &&
            (event.type != TUI_EV_KEY || app.desktop.capture != 0 || !in_list))
            app.search = 0;                /* a click, a menu or another window ends the search */

        if (app.search && search_key(&app, event.key)) {
            /* the key was used up by the search */
        } else if (event.type == TUI_EV_KEY &&
            event.key == '/' &&
            app.desktop.capture == 0 &&
            in_list &&
            !app.about_open && !exc_view.open) {
            search_begin(&app);
        } else if (event.type == TUI_EV_KEY &&
            event.key == TUI_KEY_ESCAPE &&
            exc_view.open) {
            exc_view_close(&app.desktop, &app.left.list.control);
        } else if (event.type == TUI_EV_KEY &&
            event.key == TUI_KEY_ESCAPE &&
            app.about_open) {
            about_close(&app);
        } else if (event.type == TUI_EV_KEY &&
            event.key == TUI_KEY_BACKSPACE &&
            app.desktop.capture == 0 &&
            (focus == &app.left.list.control || focus == &app.right.list.control)) {
            panel_up(active_panel(&app));
        } else {
            tui_dispatch(&app.desktop, &event);
        }
    }

    tui_shutdown();
    return 0;
}
