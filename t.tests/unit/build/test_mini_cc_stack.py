"""`mini-cc --stack`: el tamano de la pila sale de `CRT_STACK_SIZE` en crt0.s.

Sin compilador ni placa: se ensambla crt0.s a mano, con y sin la constante, y se
mira cuanto crece la imagen (la pila va en el .bss, que forma parte de la imagen).
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))

import mini_cc  # noqa: E402

DEFAULT_STACK = 8192


def image_size(prefix: str = "") -> int:
    source = prefix + '.include "crt0.s"\nmain:\n    HALT\n'
    return len(mini_cc.assemble_bytes(source, mini_cc.SRC, "crt0_test.s", mini_cc.INCLUDE_DIRS))


class Crt0StackTest(unittest.TestCase):
    def test_sin_constante_la_pila_es_de_8_kib(self):
        self.assertEqual(image_size() - image_size(".define CRT_STACK_CUSTOM\n.equ CRT_STACK_SIZE, 0\n"),
                         DEFAULT_STACK)

    def test_la_constante_cambia_el_tamano_de_la_pila(self):
        custom = image_size(".define CRT_STACK_CUSTOM\n.equ CRT_STACK_SIZE, 32768\n")
        self.assertEqual(custom - image_size(), 32768 - DEFAULT_STACK)


class StackOptionTest(unittest.TestCase):
    def run_main(self, *args):
        image = mock.Mock(spec=Path)
        image.stat.return_value.st_size = 4
        image.__str__ = lambda self: "img.bin"
        with mock.patch.object(mini_cc, "build", return_value=image) as build:
            mini_cc.main(["prog.c", *args])
        return build

    def test_por_defecto_no_se_pide_pila(self):
        self.assertEqual(self.run_main().call_args.args[-1], 0)

    def test_stack_llega_a_build(self):
        self.assertEqual(self.run_main("--stack", "32768").call_args.args[-1], 32768)
        self.assertEqual(self.run_main("--stack", "0x8000").call_args.args[-1], 0x8000)

    def test_un_tamano_no_multiplo_de_4_es_un_error(self):
        for bad in (10, -4):
            with self.subTest(stack=bad), self.assertRaises(mini_cc.BuildError):
                mini_cc.build(Path("prog.c"), stack=bad)


if __name__ == "__main__":
    unittest.main()
