"""`romconst`: las constantes de .rodata, como inmediato."""
import sys
import unittest
from pathlib import Path

# Con `discover -t t.tests` el modulo se importa como unit.compiler.*, y entonces
# `test_mini_opt` (su vecino) no esta en sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mini_opt import PASSES, final_registers, parse_unit, render_unit  # noqa: E402

PROGRAM = """\
.text
.globl main
main:
LI R14, L.1
LOAD R1, R14, 0
LI R14, L.2
LOAD R2, R14, 0
LI R14, L.3
LOAD R3, R14, 0
LI R14, L.4
LOAD R4, R14, 0
LI R14, L.5
LOAD R5, R14, 0
HALT
.rodata
.align 4
L.1:
.word 0x3f000000
L.2:
.word 0x0
L.3:
.word 0x4bffff00
L.4:
.word 100
.data
L.5:
.word 7
"""


class RomConstTest(unittest.TestCase):
    def rewritten(self, source):
        unit = parse_unit(source, "p.s")
        stats = {}
        PASSES["romconst"][0](unit, stats)
        return render_unit(unit), stats

    def test_rodata_words_become_immediates_and_data_stays(self):
        text, stats = self.rewritten(PROGRAM)
        self.assertEqual(stats["romconst.loads"], 4)
        for line in ("MOVHI R1, 16128", "ADD R2, R0, R0", "LI R3, 1275068160", "MOVI R4, 100", "LOAD R5, R14, 0"):
            self.assertIn(line + "\n", text)
        self.assertEqual(final_registers(PROGRAM, 0), final_registers(text, 0))

    def test_address_from_another_block_is_left_alone(self):
        text, stats = self.rewritten(PROGRAM.replace("LI R14, L.1\n", "LI R14, L.1\nL.9:\n"))
        self.assertEqual(stats["romconst.loads"], 3)
        self.assertIn("LOAD R1, R14, 0\n", text)

    def test_volatile_constant_is_read(self):
        text, _ = self.rewritten("; @miniopt volatile L.1\n" + PROGRAM)
        self.assertIn("LOAD R1, R14, 0\n", text)


if __name__ == "__main__":
    unittest.main()
