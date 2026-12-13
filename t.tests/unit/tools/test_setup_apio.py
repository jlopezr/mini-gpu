"""El ajuste del PATH de apio que hace tools/setup."""

import importlib.machinery
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
loader = importlib.machinery.SourceFileLoader("repo_setup", str(ROOT / "tools" / "setup"))
spec = importlib.util.spec_from_loader("repo_setup", loader)
setup = importlib.util.module_from_spec(spec)
loader.exec_module(setup)


def packages(*names):
    body = "".join(f'  // "{name}" package\n  "{name}": {{}},\n' for name in names)
    return "// cabecera\n{\n" + body + "}\n"


class OssCadFirstTest(unittest.TestCase):
    def test_pasa_al_principio_sin_tocar_lo_demas(self):
        self.assertEqual(
            packages("oss-cad-suite", "drivers", "openxc7", "verible"),
            setup.oss_cad_first(packages("drivers", "openxc7", "oss-cad-suite", "verible")))

    def test_repetirlo_no_cambia_nada(self):
        text = packages("oss-cad-suite", "openxc7", "verible")
        self.assertEqual(text, setup.oss_cad_first(text))

    def test_formato_desconocido(self):
        for names in (("drivers", "openxc7"), ("drivers", "oss-cad-suite")):
            with self.subTest(names=names), self.assertRaises(ValueError):
                setup.oss_cad_first(packages(*names))


if __name__ == "__main__":
    unittest.main()
