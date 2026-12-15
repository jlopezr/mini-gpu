/*
 * A console backend with the keys written down, for running mini-shell without a
 * terminal: it feeds the keys of a scenario (MS_SCENARIO=1..6), and when they run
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

/* Nothing typed: both panels at the root. */
static const int scenario1[] = { TUI_KEY_NONE };

/* Enter on DOCS (the first row), then down to the last file of it. */
static const int scenario2[] = { E, D, D, D };

/* Into GAMES, into DOOM, then Backspace twice: the root again, GAMES selected. */
static const int scenario3[] = { D, E, D, E, B, B };

/* Tab to the right panel and open DOCS there only. */
static const int scenario4[] = { T, E };

/* F1 opens the About window. */
static const int scenario5[] = { TUI_KEY_F1 };

/* F1, then Esc: the window is gone and the list answers again (Enter on DOCS). */
static const int scenario6[] = { TUI_KEY_F1, TUI_KEY_ESCAPE, E };

int tui_console_init(void)
{
    const char *s;
    int n;

    s = getenv("MS_SCENARIO");
    n = s != 0 ? atoi(s) : 1;
    if (n == 6) {
        keys = scenario6;
        key_count = (int)(sizeof(scenario6) / sizeof(scenario6[0]));
    } else if (n == 5) {
        keys = scenario5;
        key_count = (int)(sizeof(scenario5) / sizeof(scenario5[0]));
    } else if (n == 4) {
        keys = scenario4;
        key_count = (int)(sizeof(scenario4) / sizeof(scenario4[0]));
    } else if (n == 3) {
        keys = scenario3;
        key_count = (int)(sizeof(scenario3) / sizeof(scenario3[0]));
    } else if (n == 2) {
        keys = scenario2;
        key_count = (int)(sizeof(scenario2) / sizeof(scenario2[0]));
    } else {
        keys = scenario1;
        key_count = (int)(sizeof(scenario1) / sizeof(scenario1[0]));
    }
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
