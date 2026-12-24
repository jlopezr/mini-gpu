"""`mini-cc` con varios .c que se llaman igual en carpetas distintas (`frame/x.c` y `supersight/x.c`).

Cada unidad deja `<nombre>.s` en la carpeta de intermedios, asi que el nombre tiene que ser unico. Solo
las unidades repetidas llevan prefijo: los programas de siempre mantienen los nombres de sus intermedios.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))

import mini_cc  # noqa: E402


class UnitNamesTest(unittest.TestCase):
    def test_unique_stems_are_kept(self):
        units = [Path("/a/main.c"), Path("/a/util.c"), Path("/b/other.c")]
        self.assertEqual(mini_cc.unit_names(units), {unit: unit.stem for unit in units})

    def test_repeated_stems_get_their_folder(self):
        frame, ss, solo = Path("/a/frame/ft.c"), Path("/a/supersight/ft.c"), Path("/a/solo.c")
        names = mini_cc.unit_names([frame, ss, solo])
        self.assertEqual((names[frame], names[ss], names[solo]), ("frame_ft", "supersight_ft", "solo"))

    def test_same_folder_name_goes_one_level_up(self):
        first, second = Path("/p/x/src/m.c"), Path("/p/y/src/m.c")
        names = mini_cc.unit_names([first, second])
        self.assertEqual((names[first], names[second]), ("x_src_m", "y_src_m"))
        self.assertEqual(len(set(names.values())), 2)

    def test_names_are_valid_for_symbols(self):
        names = mini_cc.unit_names([Path("/a-b/c.d/m.c"), Path("/a-b/e/m.c")])
        for name in names.values():
            self.assertRegex(name, r"^[A-Za-z0-9_]+$")


if __name__ == "__main__":
    unittest.main()
