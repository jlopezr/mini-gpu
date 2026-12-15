/*
 * Windows 3.x icons (.ICO): 32x32 pixels, 16 colors, 4 bits per pixel, plus a mask.
 * The only kind that is read: 766 bytes (icons/make_icons.py writes them).
 *
 *   0   ICONDIR       6 bytes (type 1, one image)
 *   6   ICONDIRENTRY 16 bytes (32x32, 16 colors, 4 bits, offset 22)
 *   22  BITMAPINFOHEADER 40 bytes (32 wide, 64 high: image and mask)
 *   62  palette      64 bytes (not used: the colors are the standard 16)
 *   126 pixels      512 bytes, bottom row first, two pixels per byte (left one in
 *                   the high nibble)
 *   638 mask        128 bytes, bottom row first, 1 bit per pixel, 1 = transparent
 *
 * Header only, all static: it is included by the shell (ms_main.c) and by the
 * programs of apps/, which are built alone.
 */
#ifndef MS_ICON_H
#define MS_ICON_H

#define MS_ICO_SIZE   32
#define MS_ICO_BYTES  766

/* Is it an icon of this kind? `size` is the number of bytes of data. */
static int ms_ico_valid(const unsigned char *ico, int size)
{
    return size == MS_ICO_BYTES &&
           ico[2] == 1 && ico[4] == 1 &&
           ico[6] == MS_ICO_SIZE && ico[7] == MS_ICO_SIZE &&
           ico[12] == 4 &&
           ico[22] == 40 && ico[22 + 14] == 4;
}

/* Color index (0-15, the palette of Windows) of the pixel, or -1 if it is transparent. */
static int ms_ico_pixel(const unsigned char *ico, int x, int y)
{
    const unsigned char *pixels = ico + 22 + 40 + 64;
    const unsigned char *mask = pixels + 512;
    int row = MS_ICO_SIZE - 1 - y;            /* stored from the bottom row up */
    unsigned char b;

    if ((mask[row * 4 + (x >> 3)] >> (7 - (x & 7))) & 1)
        return -1;
    b = pixels[row * 16 + (x >> 1)];
    return (x & 1) ? (b & 15) : (b >> 4);
}

/*
 * The same color in the numbering of the text console (VGA, which the TUI uses): the
 * palette of Windows has red in bit 0 and blue in bit 2, VGA the other way round.
 */
static unsigned ms_ico_color(unsigned index)
{
    return (index & 0x0Au) | ((index & 1u) << 2) | ((index >> 2) & 1u);
}

#endif
