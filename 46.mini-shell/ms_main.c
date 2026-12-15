/*
 * mini-shell: a Norton Commander-like file manager. One tree, as in Unix: "/" holds
 * the mount points "sd" (the microSD) and "pc" (a folder of the PC, when there is
 * one). Two panels list a directory each; Tab changes panel, Enter opens a
 * directory, Backspace goes up. For now it only looks: it does not copy, delete or
 * run anything yet.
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

#define MAX_ENTRIES 256
#define VIEW_MAX    (MAX_ENTRIES + 1)   /* the entries and the ".." row */
#define PATH_CAP    256
/* Characters of a row, and so the widest panel. The MiniCPU console has 80 columns,
   and its static buffers go inside the .bin (they also push the .inc of the runtime
   out of the reach of a JAL): keep them small there. */
#ifdef __MINIGPU__
#define ROW_CAP     80
#else
#define ROW_CAP     160
#endif
#define STATUS_CAP  64
#define MIN_ROW     20

#define CMD_OPEN    101
#define CMD_UP      102
#define CMD_RELOAD  103
#define CMD_QUIT    104
#define CMD_ABOUT   105
#define CMD_ABOUT_OK 106

/* Norton-style: light cyan on blue, and the cursor black on cyan. */
#define PANEL_ATTR   TUI_ATTR(TUI_LIGHTCYAN, TUI_BLUE)
#define CURSOR_ATTR  TUI_ATTR(TUI_BLACK, TUI_CYAN)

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

typedef struct App {
    int running;

    TuiDesktop desktop;
    TuiMenuBar menu_bar;
    TuiStatusBar status_bar;
    TuiPanel screen;
    Panel left;
    Panel right;

    TuiWindow about_window;
    TuiLabel about_title;
    TuiLabel about_line1;
    TuiLabel about_line2;
    TuiLabel about_line3;
    TuiButton about_ok;
    int about_open;

    char status[STATUS_CAP];
    const char *notice;         /* a message that stays in the status bar until the next event */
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

static OpenAction opener_for(const char *name)
{
    int len = (int)strlen(name);
    int i, k, ext_len;

    for (i = 0; i < (int)(sizeof(openers) / sizeof(openers[0])); ++i) {
        ext_len = (int)strlen(openers[i].extension);
        if (len <= ext_len)
            continue;
        for (k = 0; k < ext_len; ++k) {
            if (toupper((unsigned char)name[len - ext_len + k]) != openers[i].extension[k])
                break;
        }
        if (k == ext_len)
            return openers[i].action;
    }
    return 0;
}

/* Enter on the selected row: ".." and directories open, a file runs its action.
 * Returns a message when a file could not be opened, otherwise 0. */
static const char *panel_open(Panel *p)
{
    const MsEntry *e;
    OpenAction action;
    const char *error;
    char full[PATH_CAP + MS_NAME_MAX + 2];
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
        full[0] = '\0';
        append(full, sizeof(full), p->path);
        if (p->path[1] != '\0')
            append(full, sizeof(full), "/");
        append(full, sizeof(full), e->name);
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

static void cmd_reload(void *context, int command)
{
    Panel *p;
    const MsEntry *e;
    char keep[MS_NAME_MAX];
    int v;

    (void)command;
    p = active_panel((App *)context);

    /* At the root, ask again whether a PC is there: it may have arrived since. */
    if (at_root(p))
        ms_pc_present(1);

    /* Keep the same row selected, if it is still there. */
    keep[0] = '\0';
    v = tui_listbox_get_selected(&p->list);
    if (v >= 0) {
        e = panel_entry(p, v);
        if (e != 0)
            append(keep, MS_NAME_MAX, e->name);
    }
    panel_load(p, keep[0] != '\0' ? keep : 0);
}

static void cmd_quit(void *context, int command)
{
    (void)command;
    ((App *)context)->running = 0;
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
    { CMD_OPEN,   0, cmd_open },
    { CMD_UP,     0, cmd_up },
    { CMD_RELOAD, 0, cmd_reload },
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

static TuiMenuItem help_items[] = {
    { "About", CMD_ABOUT, TUI_KEY_F1, 0 }
};

static TuiMenu menus[] = {
    { "File", file_items, 5 },
    { "Help", help_items, 1 }
};

static TuiStatusItem status_items[] = {
    { "Help",   TUI_KEY_F1,  CMD_ABOUT  },
    { "Reload", TUI_KEY_F5,  CMD_RELOAD },
    { "Exit",   TUI_KEY_F10, CMD_QUIT   }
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

    /* The left one docks first; the right one takes what is left. */
    app->left.window.control.dock = TUI_DOCK_LEFT;
    app->right.window.control.dock = TUI_DOCK_FILL;
    tui_add(&app->screen.control, &app->left.window.control);
    tui_add(&app->screen.control, &app->right.window.control);

    /* Built here, added to the desktop only while it is open. */
    tui_window_init(&app->about_window, (total - 44) / 2, 8, 44, 11, "About");
    tui_window_set_flags(&app->about_window, TUI_WINDOW_FIXED | TUI_WINDOW_ACTIVE_DOUBLE);
    app->about_window.control.attr = TUI_ATTR(TUI_BLACK, TUI_LIGHTGRAY);
    tui_label_init(&app->about_title, 1, 1, "mini-shell");
    tui_label_init(&app->about_line1, 1, 3, "A file manager for /sd and /pc.");
    tui_label_init(&app->about_line2, 1, 4, "TUI: v.tui    Files: FatFs, read-only");
    tui_label_init(&app->about_line3, 1, 6, "Tab panel  Enter open  Bksp up  F10 exit");
    tui_button_init(&app->about_ok, 17, 8, 8, "OK", CMD_ABOUT_OK);
    tui_add(&app->about_window.control, &app->about_title.control);
    tui_add(&app->about_window.control, &app->about_line1.control);
    tui_add(&app->about_window.control, &app->about_line2.control);
    tui_add(&app->about_window.control, &app->about_line3.control);
    tui_add(&app->about_window.control, &app->about_ok.control);
}

int main(void)
{
    /* Static: far bigger than the 8 KiB stack of the MiniCPU start-up code. */
    static App app;
    TuiEvent event;
    TuiControl *focus;

    if (!tui_init())
        return 1;

    tui_desktop_init(&app.desktop);
    tui_menubar_init(&app.menu_bar, menus, 2);
    tui_statusbar_init(&app.status_bar, status_items, 3);
    tui_add(&app.desktop.control, &app.menu_bar.control);
    tui_add(&app.desktop.control, &app.status_bar.control);
    tui_desktop_set_commands(&app.desktop, command_table, &app, &app.status_bar);

    build_screen(&app);
    tui_add(&app.desktop.control, &app.screen.control);

    panel_load(&app.left, 0);
    panel_load(&app.right, 0);

    app.running = 1;
    app.notice = 0;
    tui_desktop_set_focus(&app.desktop, &app.left.list.control);

    while (app.running) {
        status_update(&app);
        tui_draw_pending(&app.desktop);

        if (!tui_read_event(&event))
            continue;
        app.notice = 0;

        focus = tui_desktop_get_focus(&app.desktop);
        if (event.type == TUI_EV_KEY &&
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
