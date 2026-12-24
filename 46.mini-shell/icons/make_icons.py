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


def computer():
    """The PC: a monitor on its stand, and a keyboard in front."""
    c = Canvas()
    c.rect(3, 3, 28, 20, SILVER)
    c.frame(3, 3, 28, 20, BLACK)
    c.rect(4, 4, 27, 4, WHITE)            # light on the edge of the case
    c.rect(4, 4, 4, 19, WHITE)
    c.rect(6, 6, 25, 17, NAVY)            # the screen
    c.frame(6, 6, 25, 17, BLACK)
    c.rect(8, 8, 15, 8, AQUA)             # something written on it
    c.rect(8, 10, 19, 10, WHITE)
    c.rect(8, 12, 13, 12, LIME)
    c.rect(24, 19, 26, 19, LIME)          # the power light
    c.rect(13, 21, 18, 23, GRAY)          # the neck
    c.rect(9, 24, 22, 25, SILVER)         # the stand
    c.frame(9, 24, 22, 25, BLACK)
    c.rect(4, 27, 27, 30, SILVER)         # the keyboard
    c.frame(4, 27, 27, 30, BLACK)
    for x in range(6, 26, 3):
        c.rect(x, 28, x + 1, 28, GRAY)
        c.rect(x, 30 - 1, x + 1, 29, GRAY)
    return c


def apps_folder():
    """apps: four little windows, one of each color."""
    c = Canvas()
    for x0, y0, color in ((2, 3, BLUE), (17, 3, RED), (2, 17, GREEN), (17, 17, YELLOW)):
        c.rect(x0, y0, x0 + 12, y0 + 11, SILVER)
        c.frame(x0, y0, x0 + 12, y0 + 11, BLACK)
        c.rect(x0 + 1, y0 + 1, x0 + 11, y0 + 3, color)      # title bar
        c.rect(x0 + 3, y0 + 6, x0 + 9, y0 + 6, GRAY)
        c.rect(x0 + 3, y0 + 8, x0 + 7, y0 + 8, GRAY)
    return c


def demos_folder():
    """demos: a screen with the play triangle, and film holes on the sides."""
    c = Canvas()
    c.rect(2, 4, 29, 27, BLACK)
    c.frame(2, 4, 29, 27, GRAY)
    for y in range(6, 27, 4):
        c.rect(3, y, 4, y + 1, SILVER)
        c.rect(27, y, 28, y + 1, SILVER)
    c.rect(7, 7, 24, 24, PURPLE)
    c.frame(7, 7, 24, 24, FUCHSIA)
    for k in range(7):                    # the triangle, pointing right
        c.rect(12 + k, 10 + k, 12 + k, 21 - k, WHITE)
    c.rect(19, 15, 19, 16, WHITE)
    return c


def games_folder():
    """games: a pad with a cross on the left and two buttons on the right."""
    c = Canvas()
    c.rect(3, 9, 28, 22, SILVER)          # the body
    c.rect(1, 12, 3, 27, SILVER)          # the grips
    c.rect(28, 12, 30, 27, SILVER)
    c.rect(4, 22, 9, 27, SILVER)
    c.rect(22, 22, 27, 27, SILVER)
    c.frame(3, 9, 28, 9, BLACK)
    c.frame(1, 12, 1, 27, BLACK)
    c.frame(30, 12, 30, 27, BLACK)
    c.frame(1, 27, 9, 27, BLACK)
    c.frame(22, 27, 30, 27, BLACK)
    c.frame(3, 9, 3, 12, BLACK)
    c.frame(28, 9, 28, 12, BLACK)
    c.rect(10, 22, 21, 22, GRAY)
    c.rect(7, 14, 9, 20, BLACK)           # the cross
    c.rect(5, 16, 11, 18, BLACK)
    c.rect(14, 15, 17, 16, GRAY)          # select / start
    c.rect(14, 18, 17, 19, GRAY)
    c.rect(21, 13, 24, 16, RED)           # the buttons
    c.rect(24, 17, 27, 20, YELLOW)
    return c


def basic():
    """BASIC: a blue screen with a listing, line numbers in yellow and the cursor at the end."""
    c = Canvas()
    c.rect(2, 3, 29, 28, GRAY)
    c.frame(2, 3, 29, 28, BLACK)
    c.rect(4, 5, 27, 26, NAVY)
    c.frame(4, 5, 27, 26, BLACK)
    for row, (end, color) in enumerate(((22, AQUA), (18, WHITE), (24, AQUA), (14, WHITE))):
        y = 8 + row * 4
        c.rect(6, y, 8, y + 1, YELLOW)                 # the line number
        c.rect(11, y, end, y + 1, color)               # the statement
    c.rect(6, 24, 8, 25, YELLOW)
    c.rect(11, 23, 13, 25, WHITE)                      # the cursor
    return c


def axelf():
    """AXELF: two beamed eighth notes on a dark blue tile, with level bars under them."""
    c = Canvas()
    c.rect(2, 3, 29, 28, GRAY)
    c.frame(2, 3, 29, 28, BLACK)
    c.rect(4, 5, 27, 26, NAVY)
    c.frame(4, 5, 27, 26, BLACK)
    c.rect(11, 8, 12, 17, YELLOW)                      # the stems
    c.rect(21, 8, 22, 17, YELLOW)
    c.rect(11, 8, 22, 10, YELLOW)                      # the beam
    for hx in (8, 18):                                 # the heads
        c.rect(hx, 16, hx + 3, 19, WHITE)
        for dx, dy in ((0, 16), (3, 16), (0, 19), (3, 19)):
            c.set(hx + dx, dy, NAVY)
    for n, h in enumerate((1, 3, 2, 3, 1, 2)):         # the level bars
        x = 7 + n * 3
        c.rect(x, 24 - h, x + 1, 24, LIME if h < 3 else AQUA)
    return c

def ellipse(c, cx, cy, rx, ry, color):
    for y in range(cy - ry, cy + ry + 1):
        for x in range(cx - rx, cx + rx + 1):
            if ((x - cx) / (rx + 0.5)) ** 2 + ((y - cy) / (ry + 0.5)) ** 2 <= 1:
                c.set(x, y, color)


def doom():
    """A skull with red eyes on black, over flames."""
    c = Canvas()
    c.rect(1, 1, 30, 30, BLACK)
    c.frame(1, 1, 30, 30, MAROON)
    ellipse(c, 16, 12, 10, 9, WHITE)                  # cranium
    ellipse(c, 19, 14, 7, 6, SILVER)                  # shade on the right
    ellipse(c, 14, 11, 7, 6, WHITE)
    c.rect(10, 18, 22, 24, WHITE)                     # cheeks and jaw
    c.rect(22, 18, 22, 24, SILVER)
    c.rect(11, 25, 21, 25, SILVER)
    ellipse(c, 12, 13, 3, 3, BLACK)                   # eye sockets
    ellipse(c, 20, 13, 3, 3, BLACK)
    c.rect(12, 13, 13, 14, RED)                       # the eyes
    c.rect(20, 13, 21, 14, RED)
    for x, y in ((16, 17), (15, 18), (16, 18), (17, 18), (15, 19), (17, 19)):
        c.set(x, y, BLACK)                            # nose
    c.rect(11, 22, 21, 22, BLACK)                     # mouth and teeth
    for x in range(12, 21, 2):
        c.rect(x, 22, x, 25, BLACK)
    for n, x in enumerate(range(3, 29, 2)):           # flames along the bottom
        h = 2 + (n * 5 % 4)
        c.rect(x, 30 - h, x + 1, 29, RED)
        c.rect(x, 30 - h // 2, x + 1, 29, YELLOW)
    return c


def stunts():
    """A red car jumping a ramp, with a road below and speed lines."""
    c = Canvas()
    c.rect(1, 1, 30, 30, AQUA)
    c.frame(1, 1, 30, 30, BLACK)
    c.rect(2, 26, 29, 29, GRAY)                       # road
    for x in range(3, 28, 6):
        c.rect(x, 28, x + 2, 28, YELLOW)
    for dy in range(7):                               # ramp on the left, rising to the right
        c.rect(2, 25 - dy, 2 + (dy + 1) * 2, 25 - dy, SILVER)
    c.rect(2, 26, 17, 26, BLACK)
    for y in (9, 12, 15):                             # speed lines
        c.rect(3, y, 8, y, WHITE)
    c.rect(9, 15, 28, 21, RED)                        # car body
    c.rect(13, 10, 24, 15, RED)                       # cabin
    c.rect(15, 11, 22, 14, WHITE)                     # windows
    c.rect(18, 11, 19, 14, AQUA)
    c.rect(9, 21, 28, 21, MAROON)
    c.rect(26, 17, 28, 18, YELLOW)                    # headlight
    c.rect(9, 17, 10, 18, FUCHSIA)                    # tail light
    for wx in (14, 24):
        ellipse(c, wx, 22, 3, 3, BLACK)
        c.rect(wx, 22, wx + 1, 23, SILVER)
    return c


ICONS = [("FOLDER", folder), ("APP", application), ("SDCARD", sdcard),
         ("TEXT", document), ("GAME", game), ("CHIP", chip),
         ("PC", computer), ("APPS", apps_folder), ("DEMOS", demos_folder),
         ("GAMES", games_folder), ("BASIC", basic)]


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
    # Icons of programs that the icon viewer does not show: only the .ICO file.
    for name, draw in (("AXELF", axelf), ("DOOM", doom), ("STUNTS", stunts)):
        c = draw()
        canvases.append(c)
        with open(os.path.join(HERE, name + ".ICO"), "wb") as f:
            f.write(to_ico(c))
    out.append("#define ICON_COUNT %d\n" % len(ICONS))
    out.append("static const unsigned char *const icon_data[ICON_COUNT] = { %s };\n" %
               ", ".join("icon_" + n.lower() for n, _ in ICONS))
    out.append("static const char *const icon_name[ICON_COUNT] = { %s };\n" %
               ", ".join('"%s.ICO"' % n for n, _ in ICONS))
    with open(os.path.join(APPS, "iconview_data.h"), "w", newline="\n") as f:
        f.write("\n".join(out))

    # The shell draws the card and the PC by itself at its root (they are mount points, not
    # folders with a .directory.ico).
    root = os.path.dirname(os.path.dirname(HERE))
    built = ["/* Generated by icons/make_icons.py: do not edit. */\n"]
    for name in ("SDCARD", "PC"):
        built.append(c_array(name, open(os.path.join(HERE, name + ".ICO"), "rb").read()))
    with open(os.path.join(os.path.dirname(HERE), "ms_builtin_icons.h"), "w", newline="\n") as f:
        f.write("\n".join(built))

    # A program has its icon in a hidden file next to it, ".NAME.ICO" for NAME.APP.
    for name, folder_name, hidden in (("BASIC", "apps", ".BASIC.ICO"), ("AXELF", "demos", ".AXELF.ICO"),
                                      ("DOOM", "games/doom", ".DOOM.ICO"),
                                      ("STUNTS", "games/stunts", ".STUNTS.ICO")):
        target = os.path.join(root, "pc", folder_name)
        os.makedirs(target, exist_ok=True)
        with open(os.path.join(target, hidden), "wb") as f:
            f.write(open(os.path.join(HERE, name + ".ICO"), "rb").read())

    # The folders of pc/ get theirs as a hidden .directory.ico, the one the shell looks for.
    for name, folder_name in (("APPS", "apps"), ("DEMOS", "demos"), ("GAMES", "games")):
        target = os.path.join(root, "pc", folder_name)
        os.makedirs(target, exist_ok=True)
        with open(os.path.join(target, ".directory.ico"), "wb") as f:
            f.write(open(os.path.join(HERE, name + ".ICO"), "rb").read())
    if len(sys.argv) > 1:
        contact_sheet(sys.argv[1], canvases)
    print("%d icons" % len(ICONS))


if __name__ == "__main__":
    main()
