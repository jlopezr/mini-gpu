"""Draws the sample icons of the mini-shell as real Windows 3.x .ICO files.

32x32 pixels, 16 colors (4 bits per pixel), the standard palette of Windows, and a mask
for the transparent pixels. 766 bytes each.

Writes:
  icons/NAME.ICO         the icons
  apps/iconview_data.h   the same bytes as C arrays, for apps/iconview.c
  <png>                  (optional, argument 1) a contact sheet to look at on the PC

    python 46.mini-shell/icons/make_icons.py [sheet.png]
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APPS = os.path.join(os.path.dirname(HERE), "apps")

# Standard 16 colors of Windows, in the order of the .ICO palette.
PALETTE = [
    (0, 0, 0), (128, 0, 0), (0, 128, 0), (128, 128, 0),
    (0, 0, 128), (128, 0, 128), (0, 128, 128), (192, 192, 192),
    (128, 128, 128), (255, 0, 0), (0, 255, 0), (255, 255, 0),
    (0, 0, 255), (255, 0, 255), (0, 255, 255), (255, 255, 255),
]
BLACK, MAROON, GREEN, OLIVE, NAVY, PURPLE, TEAL, SILVER = range(8)
GRAY, RED, LIME, YELLOW, BLUE, FUCHSIA, AQUA, WHITE = range(8, 16)

SIZE = 32


class Canvas:
    def __init__(self):
        self.px = [[None] * SIZE for _ in range(SIZE)]   # None: transparent

    def set(self, x, y, c):
        if 0 <= x < SIZE and 0 <= y < SIZE:
            self.px[y][x] = c

    def rect(self, x0, y0, x1, y1, c):
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                self.set(x, y, c)

    def frame(self, x0, y0, x1, y1, c):
        for x in range(x0, x1 + 1):
            self.set(x, y0, c)
            self.set(x, y1, c)
        for y in range(y0, y1 + 1):
            self.set(x0, y, c)
            self.set(x1, y, c)


def folder():
    c = Canvas()
    c.rect(2, 6, 13, 10, YELLOW)
    c.frame(2, 6, 13, 10, OLIVE)
    c.rect(2, 10, 29, 27, YELLOW)
    c.frame(2, 10, 29, 27, OLIVE)
    c.rect(3, 12, 28, 12, WHITE)          # light on the edge of the flap
    c.rect(4, 28, 30, 28, GRAY)           # shadow
    c.rect(30, 12, 30, 28, GRAY)
    return c


def application():
    c = Canvas()
    c.rect(1, 2, 30, 29, SILVER)
    c.frame(1, 2, 30, 29, BLACK)
    c.rect(2, 3, 29, 3, WHITE)
    c.rect(2, 3, 2, 28, WHITE)
    c.rect(3, 28, 29, 28, GRAY)
    c.rect(29, 4, 29, 28, GRAY)
    c.rect(4, 5, 27, 9, BLUE)             # title bar
    c.rect(6, 7, 11, 7, WHITE)
    c.rect(24, 6, 26, 8, SILVER)
    c.frame(24, 6, 26, 8, BLACK)
    c.rect(4, 11, 27, 26, WHITE)          # client area
    c.frame(4, 11, 27, 26, GRAY)
    c.rect(7, 14, 13, 17, RED)
    c.rect(15, 14, 24, 17, GREEN)
    c.rect(7, 20, 24, 20, GRAY)
    c.rect(7, 23, 18, 23, GRAY)
    return c


def sdcard():
    c = Canvas()
    c.rect(7, 2, 24, 29, BLUE)
    c.frame(7, 2, 24, 29, BLACK)
    for d in range(6):                    # the cut corner: a diagonal edge
        for dx in range(6):
            if dx > d:
                c.set(19 + dx, 2 + d, None)
            elif dx == d:
                c.set(19 + dx, 2 + d, BLACK)
    c.rect(10, 9, 21, 17, WHITE)          # label
    c.frame(10, 9, 21, 17, BLACK)
    c.rect(12, 12, 19, 12, BLACK)
    c.rect(12, 14, 17, 14, GRAY)
    for k in range(5):                    # contacts
        c.rect(9 + k * 3, 22, 10 + k * 3, 27, YELLOW)
    return c


def document():
    c = Canvas()
    c.rect(6, 2, 25, 29, WHITE)
    c.frame(6, 2, 25, 29, BLACK)
    fold = 7
    for dy in range(fold):
        for dx in range(fold):
            x, y = 19 + dx, 2 + dy
            if dx > dy:
                c.set(x, y, None)          # cut
            elif dx == dy:
                c.set(x, y, BLACK)         # the edge of the fold
            else:
                c.set(x, y, SILVER)        # the folded flap
    for y, end in ((12, 22), (15, 22), (18, 22), (21, 22), (24, 16)):
        c.rect(9, y, end, y, GRAY)
    return c


INVADER = [
    "..#.....#..",
    "...#...#...",
    "..#######..",
    ".##.###.##.",
    "###########",
    "#.#######.#",
    "#.#.....#.#",
    "...##.##...",
]


def game():
    c = Canvas()
    c.rect(1, 3, 30, 28, BLACK)
    c.frame(1, 3, 30, 28, GRAY)
    for y, row in enumerate(INVADER):
        for x, ch in enumerate(row):
            if ch == "#":
                c.rect(5 + x * 2, 7 + y * 2, 6 + x * 2, 8 + y * 2, LIME)
    for x, y in ((5, 5), (25, 6), (27, 20), (4, 22), (15, 5)):
        c.set(x, y, WHITE)
    c.rect(12, 25, 19, 25, RED)
    c.rect(14, 24, 17, 24, RED)
    return c


def chip():
    c = Canvas()
    for k in range(5):
        p = 9 + k * 3
        c.rect(3, p, 6, p + 1, SILVER)
        c.rect(25, p, 28, p + 1, SILVER)
        c.rect(p, 3, p + 1, 6, SILVER)
        c.rect(p, 25, p + 1, 28, SILVER)
    c.rect(7, 7, 24, 24, GRAY)
    c.frame(7, 7, 24, 24, BLACK)
    c.rect(11, 11, 20, 20, TEAL)
    c.frame(11, 11, 20, 20, AQUA)
    c.rect(14, 14, 17, 17, AQUA)
    c.set(9, 9, WHITE)
    return c


ICONS = [("FOLDER", folder), ("APP", application), ("SDCARD", sdcard),
         ("TEXT", document), ("GAME", game), ("CHIP", chip)]


def to_ico(c):
    xor = bytearray()
    mask = bytearray()
    for y in range(SIZE - 1, -1, -1):     # bottom row first
        row = c.px[y]
        for x in range(0, SIZE, 2):
            hi = row[x] or 0
            lo = row[x + 1] or 0
            xor.append(hi << 4 | lo)
        bits = 0
        for x in range(SIZE):
            bits = bits << 1 | (1 if row[x] is None else 0)
        mask += struct.pack(">I", bits)
    palette = b"".join(struct.pack("BBBB", b, g, r, 0) for r, g, b in PALETTE)
    header = struct.pack("<IiiHHIIiiII", 40, SIZE, SIZE * 2, 1, 4, 0,
                         len(xor) + len(mask), 0, 0, 16, 0)
    image = header + palette + bytes(xor) + bytes(mask)
    directory = struct.pack("<HHH", 0, 1, 1) + struct.pack(
        "<BBBBHHII", SIZE, SIZE, 16, 0, 1, 4, len(image), 22)
    return directory + image


def c_array(name, data):
    lines = []
    for i in range(0, len(data), 16):
        lines.append("    " + ", ".join("0x%02X" % b for b in data[i:i + 16]) + ",")
    return "static const unsigned char icon_%s[%d] = {\n%s\n};\n" % (
        name.lower(), len(data), "\n".join(lines))


def contact_sheet(path, canvases):
    from PIL import Image
    scale = 8
    gap = 4
    w = len(canvases) * (SIZE + gap) + gap
    img = Image.new("RGB", (w, SIZE + 2 * gap), PALETTE[1] and (0, 0, 170))
    for n, c in enumerate(canvases):
        for y in range(SIZE):
            for x in range(SIZE):
                if c.px[y][x] is not None:
                    img.putpixel((gap + n * (SIZE + gap) + x, gap + y), PALETTE[c.px[y][x]])
    img.resize((img.width * scale, img.height * scale), Image.NEAREST).save(path)


def main():
    os.makedirs(HERE, exist_ok=True)
    out = ["/* Generated by icons/make_icons.py: do not edit. */\n"]
    canvases = []
    for name, draw in ICONS:
        c = draw()
        canvases.append(c)
        data = to_ico(c)
        assert len(data) == 766, len(data)
        with open(os.path.join(HERE, name + ".ICO"), "wb") as f:
            f.write(data)
        out.append(c_array(name, data))
    out.append("#define ICON_COUNT %d\n" % len(ICONS))
    out.append("static const unsigned char *const icon_data[ICON_COUNT] = { %s };\n" %
               ", ".join("icon_" + n.lower() for n, _ in ICONS))
    out.append("static const char *const icon_name[ICON_COUNT] = { %s };\n" %
               ", ".join('"%s.ICO"' % n for n, _ in ICONS))
    with open(os.path.join(APPS, "iconview_data.h"), "w", newline="\n") as f:
        f.write("\n".join(out))
    if len(sys.argv) > 1:
        contact_sheet(sys.argv[1], canvases)
    print("%d icons" % len(ICONS))


if __name__ == "__main__":
    main()
