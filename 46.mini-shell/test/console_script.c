/*
 * A console backend with the keys written down, for running mini-shell without a
 * terminal: it feeds the keys of a scenario (MS_SCENARIO=1..17), and when they run
 * out it prints the screen and exits. The scenarios depend on the card in test\sd.
 */
#include <stdio.h>
#include <stdlib.h>

#include "console.h"

#define W 80
#define H 30

static int chars[H][W];
static const int *keys;
static int key_count;
static int key_pos;

#define E  TUI_KEY_ENTER
#define D  TUI_KEY_DOWN
#define B  TUI_KEY_BACKSPACE
#define T  TUI_KEY_TAB

/* Nothing typed: both panels at the root, with sd and pc. */
static const int scenario1[] = { TUI_KEY_NONE };

/* Into sd (second row of the root), into DOCS (below the ".." row), then down to the
   last file of it. */
static const int scenario2[] = { D, E, D, E, D, D, D };

/* sd, GAMES, DOOM, then Backspace three times: the root again, with sd selected. */
static const int scenario3[] = { D, E, D, D, E, D, E, B, B, B };

/* Tab to the right panel and open sd, then DOCS there only. */
static const int scenario4[] = { T, D, E, D, E };

/* F1 opens the About window. */
static const int scenario5[] = { TUI_KEY_F1 };

/* F1, then Esc: the window is gone and the list answers again (Enter on pc). */
static const int scenario6[] = { TUI_KEY_F1, TUI_KEY_ESCAPE, E };

/* Into pc, into its JUEGOS folder. */
static const int scenario7[] = { E, D, E };

/* The same as 1 but without a PC (run_scenarios.ps1 clears MS_PC_ROOT): only sd. */
static const int scenario8[] = { TUI_KEY_NONE };

/* Enter on TETRIS.APP in pc/JUEGOS: the program cannot run on Windows. */
static const int scenario9[] = { E, D, E, D, E };

/* Enter on PCFILE.TXT: no action for that type. */
static const int scenario10[] = { E, D, D, E };

/* The next ones run with the preview on the right (the default; 1 to 10 set MS_PANELS=2). */

/* Nothing typed: the root, with pc selected and the preview of that folder. */
static const int scenario11[] = { TUI_KEY_NONE };

/* Into pc and down to SPLASH.ICO: its icon is drawn. */
static const int scenario12[] = { E, D, D, D };

/* Into pc and down to PCFILE.TXT: name, type and size. */
static const int scenario13[] = { E, D, D };

/* F3: the second list in place of the preview, in the same place as the first one. */
static const int scenario14[] = { E, D, TUI_KEY_F3 };

/* Into pc and F4: View > Show hidden brings out .hidden.txt, which was not in the list. */
static const int scenario15[] = { E, TUI_KEY_F4 };

/* Into sd and down to DOCS: it has a .directory.ico, so the preview draws its icon. */
static const int scenario16[] = { D, E, D };

/* Into pc, into JUEGOS and down to TETRIS.APP: .TETRIS.ICO next to it gives it an icon. */
static const int scenario17[] = { E, D, E, D };

int tui_console_init(void)
{
    const char *s;
    int n;

    static const int *const table[] = {
        scenario1, scenario2, scenario3, scenario4,
        scenario5, scenario6, scenario7, scenario8, scenario9, scenario10,
scenario11, scenario12, scenario13, scenario14, scenario15, scenario16, scenario17
    };
    static const int lengths[] = {
        (int)(sizeof(scenario1) / sizeof(scenario1[0])),
        (int)(sizeof(scenario2) / sizeof(scenario2[0])),
        (int)(sizeof(scenario3) / sizeof(scenario3[0])),
        (int)(sizeof(scenario4) / sizeof(scenario4[0])),
        (int)(sizeof(scenario5) / sizeof(scenario5[0])),
        (int)(sizeof(scenario6) / sizeof(scenario6[0])),
        (int)(sizeof(scenario7) / sizeof(scenario7[0])),
        (int)(sizeof(scenario8) / sizeof(scenario8[0])),
        (int)(sizeof(scenario9) / sizeof(scenario9[0])),
        (int)(sizeof(scenario10) / sizeof(scenario10[0])),
(int)(sizeof(scenario11) / sizeof(scenario11[0])),
(int)(sizeof(scenario12) / sizeof(scenario12[0])),
(int)(sizeof(scenario13) / sizeof(scenario13[0])),
(int)(sizeof(scenario14) / sizeof(scenario14[0])),
(int)(sizeof(scenario15) / sizeof(scenario15[0])),
(int)(sizeof(scenario16) / sizeof(scenario16[0])),
(int)(sizeof(scenario17) / sizeof(scenario17[0]))
    };

    s = getenv("MS_SCENARIO");
    n = s != 0 ? atoi(s) : 1;
    if (n < 1 || n > 17)
        n = 1;
    keys = table[n - 1];
    key_count = lengths[n - 1];
    return 1;
}

void tui_console_shutdown(void) {}
int tui_console_width(void) { return W; }
int tui_console_height(void) { return H; }
int tui_console_has_mouse(void) { return 0; }
int tui_console_printable(int key) { return TUI_ASCII_PRINTABLE(key); }
void tui_console_mouse(int *x, int *y, int *a, int *b) { *x = *y = *a = *b = 0; }
void tui_console_cursor(int x, int y, int visible) { (void)x; (void)y; (void)visible; }
void tui_console_present(void) {}

void tui_console_cell(int x, int y, int ch, int attr)
{
    (void)attr;
    if (x >= 0 && x < W && y >= 0 && y < H)
        chars[y][x] = ch;
}

int tui_console_poll(void)
{
    if (key_pos < key_count)
        return keys[key_pos++];
    return TUI_KEY_NONE;
}

/* Blocking read with nothing left to type: the scenario is over, show the screen. */
int tui_console_key(void)
{
    int x;
    int y;
    int last;
    int c;

    while (key_pos < key_count) {
        c = keys[key_pos++];
        if (c != TUI_KEY_NONE)
            return c;
    }

    for (y = 0; y < H; ++y) {
        last = -1;
        for (x = 0; x < W; ++x) {
            if (chars[y][x] != ' ' && chars[y][x] != 0)
                last = x;
        }
        for (x = 0; x <= last; ++x) {
            c = chars[y][x];
            putchar(c >= 32 && c < 127 ? c : (c == 0 ? ' ' : '#'));
        }
        putchar('\n');
    }
    exit(0);
    return TUI_KEY_NONE;
}
