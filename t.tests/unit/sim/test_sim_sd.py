"""La microSD simulada (tools/sim_sd.py): lo estricta que es y los registros."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.mmio_map import (  # noqa: E402
    MMIO_SD_CTRL_OFF as CTRL, MMIO_SD_DATA_OFF as DATA, MMIO_SD_ID_OFF as ID,
    MMIO_SD_STATUS_OFF as STATUS,
)
from tools.mk_fat_image import alias, long_entries, short_name  # noqa: E402
from tools.sim_sd import SDCardDevice  # noqa: E402

SLOW = 62 << 8


def transfer(card, byte):
    card.write(DATA, byte)
    return card.read(DATA)


def cmd0(card):
    card.write(CTRL, SLOW | 1)
    for byte in (0x40, 0, 0, 0, 0, 0x95):
        transfer(card, byte)
    replies = [transfer(card, 0xFF) for _ in range(3)]
    card.write(CTRL, SLOW)
    return replies


def power_up(card):
    card.write(CTRL, SLOW)
    for _ in range(10):
        transfer(card, 0xFF)


class SimSdTest(unittest.TestCase):
    def setUp(self):
        self.card = SDCardDevice(bytes(4 * 512))

    def test_cmd0_tras_los_pulsos_de_arranque(self):
        power_up(self.card)
        self.assertIn(0x01, cmd0(self.card))

    def test_sin_pulsos_no_contesta(self):
        self.assertEqual([0xFF] * 3, cmd0(self.card))

    def test_deprisa_antes_de_inicializar_no_contesta(self):
        self.card.write(CTRL, 0)
        for _ in range(10):
            transfer(self.card, 0xFF)
        self.assertEqual([0xFF] * 3, cmd0(self.card))

    def test_sin_ocr_rechaza_cmd58_y_da_el_csd(self):
        card = SDCardDevice(bytes(4 * 512), ocr=False)

        def command(index, argument, crc, count):
            card.write(CTRL, SLOW | 1)
            for byte in (0x40 | index, *argument.to_bytes(4, "big"), crc):
                transfer(card, byte)
            replies = [transfer(card, 0xFF) for _ in range(count)]
            card.write(CTRL, SLOW)
            return replies

        power_up(card)
        cmd0(card)
        for _ in range(3):
            command(55, 0, 1, 3)
            command(41, 0x40000000, 1, 3)
        self.assertEqual(0x04, command(58, 0, 1, 3)[1])
        reply = command(9, 0, 1, 22)
        self.assertEqual([0x00, 0xFF, 0xFE, 0x40], reply[1:5])      # CSD 2.0

    def test_registros(self):
        self.assertEqual(0x53445331, self.card.read(ID))
        self.assertEqual(255 << 8, self.card.read(CTRL))
        self.assertEqual(0, self.card.read(STATUS))
        transfer(self.card, 0xFF)
        self.assertEqual(2, self.card.read(STATUS))

    def test_errores_como_en_el_rtl(self):
        for offset, value in ((ID, 0), (STATUS, 0), (CTRL, 0x10), (DATA, 0x100),
                              (0x20, 0)):
            with self.subTest(offset=offset, value=value):
                with self.assertRaises(RuntimeError):
                    self.card.write(offset, value)

    def test_imagen_que_no_es_multiplo_de_sector(self):
        with self.assertRaises(ValueError):
            SDCardDevice(bytes(100))


class MkFatImageTest(unittest.TestCase):
    def test_nombres_cortos(self):
        self.assertEqual(b"HOLA    TXT", short_name("hola.txt"))
        for name in ("largisimo.txt", "a b.txt", "a.text", "a.b.c", "año.txt"):
            with self.subTest(name=name):
                self.assertIsNone(short_name(name))

    def test_alias_sin_repetir(self):
        first = alias("Un nombre largo.text", set())
        self.assertEqual(b"UNNOMB~1TEX", first)
        self.assertEqual(b"UNNOMB~2TEX", alias("Un nombre largo.text", {first}))

    def test_entradas_de_nombre_largo(self):
        entries = long_entries("Un nombre largo.text", b"UNNOMB~1TEX")
        self.assertEqual(64, len(entries))          # 20 caracteres, 13 por entrada
        self.assertEqual((0x42, 0x01), (entries[0], entries[32]))
        self.assertEqual(entries[13], entries[45])  # la misma suma de control


if __name__ == "__main__":
    unittest.main()
