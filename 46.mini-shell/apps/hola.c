/*
 * HOLA.APP - the smallest program the shell can run that you can see.
 *
 * Draws a banner in the middle of the text screen, waits three seconds and returns;
 * crt0 then jumps back to the resident mini-shell, which draws its own screen again.
 * Only for the text console of prototype 45 (mmio.md: text RAM at 0x80206000, one word
 * per cell: character in bits 7:0, foreground 11:8, background 15:12).
 */
#define TEXT_RAM     ((volatile unsigned *)0x80206000)
#define VIDEO_FRAMES (*(volatile unsigned *)0x80200014)   /* 60 per second */
#define WIDTH        80
#define BANNER_ROW   14
/* The text RAM holds palette slots (color + 1; see v.tui/console_mini.c): red is slot 5. */
#define ATTR         0x5F00   /* white on red */

int main(void)
{
    static const char text[] = "  HOLA DESDE UN .APP  -  volviendo al shell en 3 s  ";
    unsigned start;
    int i, row, col;

    for (row = BANNER_ROW - 1; row <= BANNER_ROW + 1; ++row)
        for (col = 0; col < WIDTH; ++col)
            TEXT_RAM[row * WIDTH + col] = ATTR | ' ';
    for (i = 0; text[i] != '\0'; ++i)
        TEXT_RAM[BANNER_ROW * WIDTH + 14 + i] = ATTR | (unsigned char)text[i];

    start = VIDEO_FRAMES;
    while (VIDEO_FRAMES - start < 180)
        ;
    return 0;
}