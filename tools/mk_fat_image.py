"""Crea una imagen FAT16 o FAT32 pequena, sin particionar, con unos ficheros.

Sirve de microSD para el simulador (--sd-image). Un argumento que es una carpeta
entra con todo lo que tiene, subcarpetas incluidas; los nombres que no caben en 8.3
llevan entradas de nombre largo (LFN) y un alias NOMBRE~1. Para probar, no para
formatear tarjetas.

    python tools/mk_fat_image.py card.img hola.txt datos.bin carpeta
"""

from __future__ import annotations

import argparse
import struct
from pathlib import Path

SECTOR = 512
ROOT_ENTRIES = 512
FAT32_ROOT_CLUSTERS = 4
# Lo que FAT no admite en un nombre corto, ademas del espacio y el punto.
NOT_SHORT = '"*+,/:;<=>?[\\]| .'


def pack_short(stem: str, extension: str) -> bytes:
    return (stem.ljust(8) + extension.ljust(3)).encode("ascii")


def short_name(name: str) -> bytes | None:
    """La entrada 8.3 de un nombre, o None si necesita nombre largo."""
    stem, dot, extension = name.upper().partition(".")
    if (not 1 <= len(stem) <= 8 or len(extension) > 3 or (dot and not extension)
            or not name.isascii()
            or any(char in NOT_SHORT for char in stem + extension)):
        return None
    return pack_short(stem, extension)


def alias(name: str, taken: set[bytes]) -> bytes:
    """El nombre corto NOMBRE~N de un nombre largo, sin repetir."""
    stem, dot, extension = name.upper().rpartition(".")
    if not dot:
        stem, extension = extension, ""
    stem, extension = (
        "".join(c if c.isascii() and c not in NOT_SHORT else "_"
                for c in part if c not in " .")
        for part in (stem, extension))
    for number in range(1, 1000):
        tail = f"~{number}"
        short = pack_short((stem or "_")[:8 - len(tail)] + tail, extension[:3])
        if short not in taken:
            return short
    raise ValueError(f"demasiados alias para {name}")


def long_entries(name: str, short: bytes) -> bytes:
    """Las entradas LFN que preceden a la entrada corta, de la ultima a la primera."""
    units = name.encode("utf-16-le")
    if len(units) // 2 > 255:
        raise ValueError(f"nombre de mas de 255 caracteres: {name}")
    if len(units) % 26:
        units = (units + b"\0\0")
        units += b"\xff" * (-len(units) % 26)
    checksum = 0
    for byte in short:
        checksum = (((checksum & 1) << 7) + (checksum >> 1) + byte) & 0xFF

    count = len(units) // 26
    result = bytearray()
    for number in range(count, 0, -1):
        piece = units[(number - 1) * 26:number * 26]
        entry = bytearray(32)
        entry[0] = number | (0x40 if number == count else 0)
        entry[1:11] = piece[0:10]
        entry[11] = 0x0F
        entry[13] = checksum
        entry[14:26] = piece[10:22]
        entry[28:32] = piece[22:26]
        result += entry
    return bytes(result)


def entries_length(children: dict) -> int:
    """Bytes que ocupan en un directorio las entradas de `children` (sin . ni ..)."""
    total = 0
    for name in children:
        total += 32
        if short_name(name) is None:
            total += 32 * ((len(name.encode("utf-16-le")) // 2 + 12) // 13)
    return total


def build(files: dict, fat32: bool = False) -> bytes:
    """`files`: nombre -> bytes (un fichero) o nombre -> dict (una carpeta, igual)."""
    # El tipo de FAT lo decide el numero de clusteres, no una etiqueta.
    clusters = 66_000 if fat32 else 8_000
    width = 4 if fat32 else 2
    reserved = 32 if fat32 else 1
    fat_sectors = ((clusters + 2) * width + SECTOR - 1) // SECTOR
    root_sectors = 0 if fat32 else ROOT_ENTRIES * 32 // SECTOR
    data_start = reserved + fat_sectors + root_sectors
    total = data_start + clusters
    image = bytearray(total * SECTOR)

    boot = image
    boot[0:3] = b"\xeb\x58\x90"
    boot[3:11] = b"MINIGPU "
    # bytes/sector, sectores/cluster, reservados, FATs, raiz, total16, medio
    struct.pack_into("<HBHBHHB", boot, 11, SECTOR, 1, reserved, 1,
                     0 if fat32 else ROOT_ENTRIES,
                     0 if total > 0xFFFF else total, 0xF8)
    struct.pack_into("<H", boot, 22, 0 if fat32 else fat_sectors)
    struct.pack_into("<I", boot, 32, total if total > 0xFFFF else 0)
    if fat32:
        struct.pack_into("<IHHIHH", boot, 36, fat_sectors, 0, 0, 2, 0, 0)
        boot[66] = 0x29
        boot[82:90] = b"FAT32   "
    else:
        boot[38] = 0x29
        boot[54:62] = b"FAT16   "
    boot[510:512] = b"\x55\xaa"

    end = 0x0FFFFFFF if fat32 else 0xFFFF
    table = [0] * (clusters + 2)
    table[0], table[1] = end - 7, end
    free = 2
    if fat32:
        # El directorio raiz: unos clusteres seguidos a partir del 2.
        free = 2 + FAT32_ROOT_CLUSTERS
        for cluster in range(2, free):
            table[cluster] = cluster + 1 if cluster + 1 < free else end

    def store(data: bytes) -> int:
        """Pone `data` en clusteres seguidos y devuelve el primero (0 si esta vacio)."""
        nonlocal free
        count = (len(data) + SECTOR - 1) // SECTOR
        first = free if count else 0
        for index in range(count):
            table[free] = free + 1 if index + 1 < count else end
            start = (data_start + free - 2) * SECTOR
            chunk = data[index * SECTOR:(index + 1) * SECTOR]
            image[start:start + len(chunk)] = chunk
            free += 1
        return first

    def reserve(length: int) -> int:
        """Encadena los clusteres de `length` bytes y devuelve el primero; se rellenan despues."""
        nonlocal free
        first = free
        for index in range((length + SECTOR - 1) // SECTOR):
            table[free] = free + 1 if (index + 1) * SECTOR < length else end
            free += 1
        return first

    def dot_entry(name: bytes, cluster: int) -> bytes:
        entry = bytearray(32)
        entry[0:11] = name.ljust(11)
        entry[11] = 0x10
        struct.pack_into("<H", entry, 20, cluster >> 16)
        struct.pack_into("<H", entry, 26, cluster & 0xFFFF)
        return bytes(entry)

    def directory(children: dict, own: int, parent: int) -> bytes:
        """Las entradas de `children`; `own` y `parent` son los clusteres de . y .. (0: la raiz)."""
        entries = bytearray()
        if own:
            entries += dot_entry(b".", own) + dot_entry(b"..", parent)
        taken = {short for short in map(short_name, children) if short}
        for name, node in children.items():
            if isinstance(node, dict):
                # Su sitio se reserva antes de los hijos: . y .. necesitan el cluster.
                first = reserve(64 + entries_length(node))
                content = directory(node, first, own)
                start = (data_start + first - 2) * SECTOR
                image[start:start + len(content)] = content
                attributes, size = 0x10, 0
            else:
                first = store(node)
                attributes, size = 0x20, len(node)
            short = short_name(name)
            if short is None:
                short = alias(name, taken)
                taken.add(short)
                entries += long_entries(name, short)
            entry = bytearray(32)
            entry[0:11] = short
            entry[11] = attributes
            struct.pack_into("<H", entry, 20, first >> 16)
            struct.pack_into("<HI", entry, 26, first & 0xFFFF, size)
            entries += entry
        return bytes(entries)

    entries = directory(files, 0, 0)
    if len(entries) > (FAT32_ROOT_CLUSTERS * SECTOR if fat32 else ROOT_ENTRIES * 32):
        raise ValueError("demasiados ficheros para el directorio raiz")
    root = data_start * SECTOR if fat32 else (reserved + fat_sectors) * SECTOR
    image[root:root + len(entries)] = entries
    fmt = f"<{len(table)}{'I' if fat32 else 'H'}"
    struct.pack_into(fmt, image, reserved * SECTOR, *table)
    return bytes(image)


def read_tree(path: Path):
    """Los bytes de un fichero, o un dict nombre -> contenido de una carpeta."""
    if path.is_dir():
        return {child.name: read_tree(child) for child in sorted(path.iterdir())}
    return path.read_bytes()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("image", type=Path)
    parser.add_argument("files", type=Path, nargs="*")
    parser.add_argument("--fat32", action="store_true", help="FAT32 (unos 33 MB)")
    args = parser.parse_args(argv)
    content = {path.name: read_tree(path) for path in args.files}
    args.image.write_bytes(build(content, args.fat32))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
