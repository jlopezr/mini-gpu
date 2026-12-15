/*
 * ICONVIEW.APP - shows the sample icons (icons/*.ICO) on the text console, to see how
 * they look. The icons are embedded (iconview_data.h, made by icons/make_icons.py) so it
 * needs no files; the drawing code is what a preview panel in the shell would use.
 *
 * A 32x32 icon of 16 colors becomes 32x16 text cells: every cell is the character
 * 0xDF (upper half block) with the upper pixel as foreground and the lower one as
 * background. Two icons per page, PAGE_FRAMES frames each page, then it returns.
 *
 * Text RAM of prototype 45: one word per cell, character in bits 7:0, foreground
 * 11:8, background 15:12 (mmio.md).
 */
#include "iconview_data.h"
#include "../ms_icon.h"

#define TEXT_RAM     ((volatile unsigned *)0x80206000)
#define VIDEO_FRAMES (*(volatile unsigned *)0x80200014)   /* 60 per second */
#define WIDTH        80
#define HEIGHT       30
#define BACKGROUND   1                    /* blue, like the panels of the shell */
#define PAGE_FRAMES  300                  /* 5 s */
#define UPPER_HALF   0xDF
#define LOWER_HALF   0xDC

/* The text RAM holds palette slots, not colors: slot 0 is reserved, so color c (VGA
   order) is in slot c + 1, except light magenta, which shares the slot of magenta.
   This is the table of v.tui/console_mini.c. */
static const unsigned char slot[16] = {
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 6, 14, 15
};

static void put(int col, int row, unsigned ch, unsigned fg, unsigned bg)
{
    TEXT_RAM[row * WIDTH + col] = ((unsigned)slot[bg] << 12) | ((unsigned)slot[fg] << 8) | ch;
}

/* What tui_console_init does, so that the program also runs without the shell having
   set the screen up (in the simulator, alone). Harmless on the board. */
static void console_setup(void)
{
    static const unsigned palette[16] = {
        0x00000000, 0x000000aa, 0x0000aa00, 0x0000aaaa,
        0x00aa0000, 0x00aa00aa, 0x00aa5500, 0x00aaaaaa,
        0x00555555, 0x005555ff, 0x0055ff55, 0x0055ffff,
        0x00ff5555, 0x00ff55ff, 0x00ffff55, 0x00ffffff
    };
    int i;

    for (i = 15; i >= 0; --i)
        ((volatile unsigned *)0x80201000)[slot[i]] = palette[i];
    *(volatile unsigned *)0x80200040 = 4;      /* text enable */
    *(volatile unsigned *)0x8020000c = 2;      /* commit */
    while (*(volatile unsigned *)0x8020000c != 0)
        ;
}

static void text(int col, int row, const char *s, unsigned fg)
{
    int i;

    for (i = 0; s[i] != '\0'; ++i)
        put(col + i, row, (unsigned char)s[i], fg, BACKGROUND);
}

static void draw_icon(const unsigned char *ico, int col, int row)
{
    int x, y, top, bottom;

    for (y = 0; y < 32; y += 2) {
        for (x = 0; x < 32; ++x) {
            top = ms_ico_pixel(ico, x, y);
            bottom = ms_ico_pixel(ico, x, y + 1);
            if (top < 0 && bottom < 0)
                put(col + x, row + y / 2, ' ', 0, BACKGROUND);
            else if (top < 0)
                put(col + x, row + y / 2, LOWER_HALF, ms_ico_color((unsigned)bottom), BACKGROUND);
            else if (bottom < 0)
                put(col + x, row + y / 2, UPPER_HALF, ms_ico_color((unsigned)top), BACKGROUND);
            else
                put(col + x, row + y / 2, UPPER_HALF, ms_ico_color((unsigned)top), ms_ico_color((unsigned)bottom));
        }
    }
}

static void clear(void)
{
    int i;

    for (i = 0; i < WIDTH * HEIGHT; ++i)
        TEXT_RAM[i] = ((unsigned)slot[BACKGROUND] << 12) | ' ';
}

static void wait_frames(unsigned frames)
{
    unsigned start = VIDEO_FRAMES;

    while (VIDEO_FRAMES - start < frames)
        ;
}

int main(void)
{
    int first, k, n, col;

    console_setup();
    for (first = 0; first < ICON_COUNT; first += 2) {
        clear();
        text(2, 1, "mini-shell - icon preview (32x32, 16 colors)", 11);
        for (k = 0; k < 2; ++k) {
            n = first + k;
            if (n >= ICON_COUNT)
                break;
            col = 5 + k * 40;
            if (ms_ico_valid(icon_data[n], MS_ICO_BYTES))
                draw_icon(icon_data[n], col, 5);
            else
                text(col, 5, "not a 32x32 16 color icon", 12);
            text(col, 23, icon_name[n], 15);
        }
        wait_frames(PAGE_FRAMES);
    }
    return 0;
}
