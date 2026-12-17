"""`tools/mini_opt/` (paquete): filtro entre el `.s` de mini-lcc y mini-asm.

Los `.s` de entrada son salida real de `mini-lcc --no-crt` (copiada), asi que no hace
falta MSVC para correr la suite. Se comprueba:

  - que el troceado en funciones es fiel (reensamblar el `.s` troceado da los mismos
    bytes que el original);
  - el grafo de flujo y la vida de registros;
  - el pase `intrinsics`: `LI r,__gpu_tid ; LOAD d,r,0` pasa a `GETTID d`, y se rechaza
    lo que no se puede reescribir con seguridad;
  - el filtro entero y su salida junto al `crt0` y un anfitrion, por `.include`.
"""

import contextlib
import io
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "1.isa"))
sys.path.insert(0, str(ROOT / "2.cpu-sim-func"))

from mini_asm import assemble_bytes  # noqa: E402
from minicpu_sim import CPU  # noqa: E402
from tools.mini_opt import (  # noqa: E402
    OptError, build_cfg, liveness, optimize, parse_unit, pass_intrinsics, pass_kernels, pass_ssy,
    render_unit)
from tools.mini_opt.cli import main as optimize_main  # noqa: E402
from tools.mini_opt.isa import instr  # noqa: E402
from tools.mini_opt.merge import merge_sources  # noqa: E402
from tools.mini_opt.registry import DEFAULT_PASSES, PASSES  # noqa: E402
from tools.mini_opt.passes import deadfuncs as deadfuncs_module  # noqa: E402
from tools.mini_opt.passes import licm as licm_module  # noqa: E402

RUNTIME = ROOT / "runtime" / "src"

# Salida real de `mini-lcc --no-crt` para:
#   extern volatile int __gpu_tid;
#   void k_memset(int *dst, int value, int n) { int i; for (i = __gpu_tid; i < n; i += 64) dst[i] = value; }
#   int k_max(int a, int b) { return a > b ? a : b; }
KERNELS = """\
.text
.globl k_memset
.text
.align 4
k_memset:
ADDI R30, R30, -16
STORE R29, R30, 0
ADD R15, R1, R0
ADD R14, R2, R0
ADD R13, R3, R0
LI R12, __gpu_tid
LOAD R29, R12, 0
BRA L.5
L.2:
SHLI R12, R29, 2
ADD R12, R12, R15
STORE R14, R12, 0
L.3:
ADDI R29, R29, 64
L.5:
BLT R29, R13, L.2
L.1:
LOAD R29, R30, 0
ADDI R30, R30, 16
JR R31
.globl k_max
.align 4
k_max:
ADD R15, R1, R0
ADD R14, R2, R0
BGE R14, R15, L.9
ADD R1, R15, R0
BRA L.10
L.9:
ADD R1, R14, R0
L.10:
JR R31
.extern __gpu_tid 4
.bss
"""

# Un anfitrion compilado con `--no-crt` que tambien usa L.1 y L.2
HOST = """\
.text
.globl main
.align 4
main:
LI R1, 7
LI R2, 3
BLT R1, R2, L.2
JR R31
L.2:
MOVI R1, 0
JR R31
.bss
"""


def functions(unit):
    return {f.name: f for f in unit.functions()}


class ParseTest(unittest.TestCase):
    def test_functions_are_split_with_their_headers(self):
        unit = parse_unit(KERNELS, "k.s")
        fns = functions(unit)
        self.assertEqual(list(fns), ["k_memset", "k_max"])
        self.assertEqual([h.text for h in fns["k_memset"].header],
                         [".text", ".globl k_memset", ".text", ".align 4"])
        self.assertEqual([h.text for h in fns["k_max"].header], [".globl k_max", ".align 4"])
        # las etiquetas internas de lcc se quedan dentro de la funcion
        labels = [l.name for l in fns["k_memset"].body if l.kind == "label"]
        self.assertEqual(labels, ["k_memset", "L.2", "L.3", "L.5", "L.1"])

    def test_declarations_are_not_part_of_the_last_function(self):
        unit = parse_unit(KERNELS, "k.s")
        last = functions(unit)["k_max"].body[-1]
        self.assertEqual(last.render(), "JR R31")

    def test_softfloat_renamed_local_labels_stay_in_the_function(self):
        source = """\
.text
.globl __addsf3
__addsf3:
BEQ R1, R0, __sf.2
MOVI R1, 42
BRA __sf.1
__sf.2:
MOVI R1, 7
__sf.1:
JR R31
"""
        unit = parse_unit(source, "softfloat.s")
        fns = functions(unit)
        self.assertEqual(list(fns), ["__addsf3"])
        labels = [line.name for line in fns["__addsf3"].body if line.kind == "label"]
        self.assertEqual(labels, ["__addsf3", "__sf.2", "__sf.1"])
        optimized = optimize(source, ["constprop", "copyprop"])
        self.assertIn("MOVI R1, 42", optimized)
        self.assertIn("MOVI R1, 7", optimized)

    def test_backend_at_labels_stay_inside_opaque_helper(self):
        source = """\
.text
__mini_memcpy:
BEQ R7, R0, @fin
@bucle:
ADDI R7, R7, -1
BNE R7, R0, @bucle
@fin:
JR R31
"""
        unit = parse_unit(source, "runtime.s")
        fns = functions(unit)
        self.assertEqual(list(fns), ["__mini_memcpy"])
        self.assertTrue(fns["__mini_memcpy"].opaque)
        self.assertEqual(optimize(source), source)

    def test_private_abi_call_makes_the_caller_opaque(self):
        for call in ("JAL R31, __mini_memcpy", "JAL R15, __mini_udivmod64"):
            source = f".text\nf:\nMOVI R7, 12\n{call}\nADD R1, R7, R0\nJR R31\n"
            fn = functions(parse_unit(source, "runtime-caller.s"))["f"]
            self.assertTrue(fn.opaque)
            self.assertEqual(optimize(source), source)

    def test_reassembling_the_split_unit_gives_the_same_image(self):
        # autocontenido: sin la variable especial, que solo el pase resuelve
        source = KERNELS.replace("LI R12, __gpu_tid", "LI R12, k_max").replace(
            ".extern __gpu_tid 4\n", "")
        unit = parse_unit(source, "k.s")
        self.assertEqual(assemble_bytes(render_unit(unit)), assemble_bytes(source))


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.fn = functions(parse_unit(KERNELS, "k.s"))["k_max"]

    def test_basic_blocks_and_edges(self):
        blocks = build_cfg(self.fn)
        # entrada | BRA L.10 | L.9 | L.10
        self.assertEqual(len(blocks), 4)
        self.assertEqual(blocks[0].succ, [2, 1])        # BGE: salto a L.9 y caida
        self.assertEqual(blocks[1].succ, [3])           # BRA L.10
        self.assertEqual(blocks[2].succ, [3])

    def test_return_value_is_live_at_the_end(self):
        blocks = build_cfg(self.fn)
        live_out = liveness(blocks)
        # R1 se lee en el JR (valor de retorno): vivo a la salida de las ramas
        self.assertIn(1, live_out[1])
        self.assertIn(1, live_out[2])
        self.assertNotIn(15, live_out[3])


class IntrinsicsTest(unittest.TestCase):
    def test_gettid_replaces_the_load_of_the_magic_variable(self):
        unit = parse_unit(KERNELS, "k.s")
        stats = {}
        pass_intrinsics(unit, stats)
        text = render_unit(unit)
        self.assertEqual(stats["intrinsics"], 1)
        self.assertRegex(text, r"\nGETTID R\d+\n")          # el registro lo decide `leafregs` (R29 sin el)
        self.assertNotIn("__gpu_tid", text)         # tampoco el `.extern`

    def test_each_getid_and_bar(self):
        source = """\
.text
.globl k
.align 4
k:
LI R5, __gpu_lane
LOAD R6, R5, 0
LI R5, __gpu_lwarp
LOAD R7, R5, 0
LI R5, __gpu_arg
LOAD R8, R5, 0
LI R5, __gpu_bar
STORE R0, R5, 0
EXIT
.extern __gpu_lane 4
.extern __gpu_lwarp 4
.extern __gpu_arg 4
.extern __gpu_bar 4
"""
        unit = parse_unit(source, "k.s")
        pass_intrinsics(unit, {})
        body = [l.render() for l in functions(unit)["k"].body if l.kind == "instr"]
        self.assertEqual(body, ["GETLANE R6", "GETLWARP R7", "GETARG R8", "BAR", "EXIT"])
        assemble_bytes(render_unit(unit))               # y el ensamblador lo acepta

    def test_address_register_still_live_is_rejected(self):
        source = """\
.text
.globl k
k:
LI R5, __gpu_tid
LOAD R6, R5, 0
ADD R1, R5, R6
JR R31
.extern __gpu_tid 4
"""
        with self.assertRaisesRegex(OptError, "sigue vivo"):
            pass_intrinsics(parse_unit(source, "k.s"), {})

    def test_taking_the_address_is_rejected(self):
        source = """\
.text
.globl k
k:
LI R1, __gpu_tid
JR R31
.extern __gpu_tid 4
"""
        with self.assertRaisesRegex(OptError, "variable entera"):
            pass_intrinsics(parse_unit(source, "k.s"), {})


KERNEL_S = """\
.text
.globl __kernel_k
.align 4
__kernel_k:
ADD R15, R1, R0
ADD R14, R3, R0
SHLI R12, R15, 2
ADD R12, R12, R14
STORE R15, R12, 0
JR R31
"""


def kernel_body(source, name="__kernel_k", **kwargs):
    unit = parse_unit(source, "k.s")
    pass_kernels(unit, {})
    return [l.render() for l in functions(unit)[name].body if l.kind == "instr"]


class KernelsTest(unittest.TestCase):
    def test_entry_loads_only_the_parameters_read(self):
        body = kernel_body(KERNEL_S)
        # lee R1 y R3 (parametros 0 y 2); R2 no se carga
        self.assertEqual(body[:3], ["GETARG R5", "LOAD R1, R5, 8", "LOAD R3, R5, 16"])

    def test_a_kernel_that_does_not_touch_the_stack_gets_no_stack(self):
        body = kernel_body(KERNEL_S)
        self.assertFalse(any("R30" in text or "__gpu_stack" in text for text in body))

    def test_the_frame_that_only_saved_preserved_registers_is_dropped(self):
        source = KERNEL_S.replace("ADD R15, R1, R0\n", """\
ADDI R30, R30, -16
STORE R28, R30, 0
STORE R29, R30, 4
ADD R15, R1, R0
""").replace("JR R31", "LOAD R28, R30, 0\nLOAD R29, R30, 4\nADDI R30, R30, 16\nJR R31")
        unit = parse_unit(source, "k.s")
        stats = {}
        pass_kernels(unit, stats)
        body = [l.render() for l in functions(unit)["__kernel_k"].body if l.kind == "instr"]
        self.assertEqual(stats["kernels.frames"], 1)
        self.assertFalse(any("R30" in text for text in body))
        self.assertEqual(body[-1], "EXIT")

    def test_a_kernel_that_really_uses_the_stack_keeps_it_and_gets_the_lane_stack(self):
        # un local en el marco (STORE de un registro que no es preservado): la pila se usa
        source = KERNEL_S.replace("ADD R15, R1, R0\n", """\
ADDI R30, R30, -16
STORE R1, R30, 4
ADD R15, R1, R0
""").replace("JR R31", "ADDI R30, R30, 16\nJR R31")
        body = kernel_body(source)
        self.assertEqual(body[:5], ["GETTID R5", "MOVI R6, 512", "MUL R5, R5, R6",
                                    "LI R30, __gpu_stack+496", "ADD R30, R30, R5"])   # 512 - 16 del hueco de R1..R4
        self.assertIn("ADDI R30, R30, -16", body)
        self.assertEqual(body[-1], "EXIT")

    def test_return_becomes_exit(self):
        body = kernel_body(KERNEL_S)
        self.assertEqual(body[-1], "EXIT")
        self.assertNotIn("JR R31", body)

    def test_immediate_shifts_use_a_free_register(self):
        body = kernel_body(KERNEL_S)
        self.assertNotIn("SHLI", " ".join(body))
        index = next(i for i, text in enumerate(body) if text.startswith("SHL "))
        self.assertTrue(body[index - 1].startswith("MOVI R"))
        temp = body[index - 1].split()[1].rstrip(",")
        self.assertIn(f"R{temp[1:]}", body[index])
        self.assertNotIn(temp, ("R12", "R15"))         # ni el destino ni el origen

    def test_other_functions_are_left_alone(self):
        source = KERNEL_S + ".globl host\n.align 4\nhost:\nSHLI R1, R1, 2\nJR R31\n"
        body = kernel_body(source, "host")
        self.assertEqual(body, ["SHLI R1, R1, 2", "JR R31"])

    def test_an_instruction_the_gpu_lacks_is_an_error(self):
        for op in ("REM R1, R1, R2", "SLT R1, R1, R2", "MULHI R1, R1, R2", "JAL R31, other"):
            source = KERNEL_S.replace("STORE R15, R12, 0", op + "\nSTORE R15, R12, 0")
            with self.assertRaisesRegex(OptError, "no ejecuta"):
                pass_kernels(parse_unit(source, "k.s"), {})

    def test_more_than_four_parameters_is_an_error(self):
        source = """\
.text
.globl __kernel_k
__kernel_k:
ADDI R30, R30, -16
STORE R29, R30, 0
LOAD R5, R30, 16+16
STORE R5, R1, 0
LOAD R29, R30, 0
ADDI R30, R30, 16
JR R31
"""
        # el quinto parametro, en la entrada + 16 (de +0 a +15 esta el hueco de R1..R4, que si es del kernel)
        with self.assertRaisesRegex(OptError, "parametros como maximo"):
            pass_kernels(parse_unit(source, "k.s"), {})

    def test_nthreads_reads_the_block_and_multiplies(self):
        source = """\
.text
.globl __kernel_k
__kernel_k:
LI R12, __gpu_nthreads
LOAD R28, R12, 0
ADD R1, R28, R0
JR R31
.extern __gpu_nthreads 4
"""
        unit = parse_unit(source, "k.s")
        pass_intrinsics(unit, {})
        body = [l.render() for l in functions(unit)["__kernel_k"].body if l.kind == "instr"]
        temp = body[1].split()[1].rstrip(",")                  # el registro libre que se haya elegido
        self.assertNotIn(temp, ("R28", "R1"))
        self.assertEqual(body[:4], ["GETARG R28", f"LOAD {temp}, R28, 0", "LOAD R28, R28, 4",
                                    f"MUL R28, R28, {temp}"])
        assemble_bytes(render_unit(unit))

    def test_one_loaded_address_serves_several_reads_even_across_blocks(self):
        """lcc carga la direccion de la variable una vez y la reutiliza (a veces antes de un bucle)."""
        source = """\
.text
.globl __kernel_k
__kernel_k:
LI R15, __gpu_arg
LOAD R14, R15, 0
BRA L.2
L.1:
LOAD R13, R15, 0
ADD R14, R14, R13
L.2:
BLT R14, R3, L.1
EXIT
.extern __gpu_arg 4
"""
        unit = parse_unit(source, "k.s")
        stats = {}
        pass_intrinsics(unit, stats)
        body = [l.render() for l in functions(unit)["__kernel_k"].body if l.kind == "instr"]
        self.assertEqual(stats["intrinsics"], 2)
        self.assertEqual(body.count("GETARG R14") + body.count("GETARG R13"), 2)
        self.assertFalse(any("R15" in text or "__gpu_arg" in text for text in body))   # y el LI desaparece
        assemble_bytes(render_unit(unit))


def ssy_body(source):
    unit = parse_unit(source, "k.s")
    pass_ssy(unit, {})
    return [l.render() for l in functions(unit)["__kernel_k"].body]


IF_ELSE = """\
.text
.globl __kernel_k
__kernel_k:
GETTID R5
ANDI R6, R5, 1
BEQ R6, R0, L.1
ADDI R7, R5, 3
BRA L.2
L.1:
ADDI R7, R5, 100
L.2:
STORE R7, R5, 0
EXIT
"""

LOOP = """\
.text
.globl __kernel_k
__kernel_k:
GETTID R5
BRA L.5
L.2:
STORE R5, R5, 0
ADDI R5, R5, 64
L.5:
BLT R5, R3, L.2
L.1:
EXIT
"""


class SsyTest(unittest.TestCase):
    def test_if_else_gets_an_ssy_before_the_branch_with_the_merge_point_as_join(self):
        body = ssy_body(IF_ELSE)
        branch = body.index("BEQ R6, R0, L.1")
        self.assertEqual(body[branch - 1], "SSY L.2")
        self.assertEqual(sum(l.startswith("SSY") for l in body), 1)

    def test_loop_opens_its_region_once_before_the_loop(self):
        body = ssy_body(LOOP)
        self.assertEqual(body.index("SSY L.1") + 1, body.index("BRA L.5"))   # en el preheader
        self.assertEqual(sum(l.startswith("SSY") for l in body), 1)          # ninguno dentro

    def test_a_branch_on_uniform_values_needs_no_ssy(self):
        # R3 sale de los parametros (nunca de GETTID/GETLANE): todas las lanes lo ven igual
        source = LOOP.replace("GETTID R5", "MOVI R5, 0")
        self.assertFalse(any(l.startswith("SSY") for l in ssy_body(source)))

    def test_what_is_defined_under_a_divergent_branch_varies_afterwards(self):
        # R7 vale cosas distintas segun la lane; el segundo salto, que solo mira R7, tambien diverge
        source = IF_ELSE.replace("STORE R7, R5, 0", "BEQ R7, R0, L.3\nSTORE R7, R5, 0\nL.3:")
        body = ssy_body(source)
        self.assertEqual(sum(l.startswith("SSY") for l in body), 2)

    def test_a_stack_slot_varies_only_if_what_was_stored_varies(self):
        # Como un parametro de una funcion expandida: se guarda en un hueco y se lee al otro lado de un marco.
        # El hueco es el mismo (-8 + 4 respecto al origen) aunque R30 se mueva entre el STORE y el LOAD.
        template = """\
.text
.globl __kernel_k
__kernel_k:
GETTID R5
MOVI R6, 512
MUL R5, R5, R6
LI R30, __gpu_stack+496
ADD R30, R30, R5
{value}
STORE R7, R30, -4
ADDI R30, R30, -8
LOAD R8, R30, 4
ADDI R30, R30, 8
BEQ R8, R0, L.1
STORE R8, R5, 0
L.1:
EXIT
"""
        uniform = ssy_body(template.format(value="GETARG R7"))
        self.assertFalse(any(l.startswith("SSY") for l in uniform))
        varying = ssy_body(template.format(value="GETLANE R7"))
        self.assertEqual(sum(l.startswith("SSY") for l in varying), 1)

    def test_if_a_stack_address_escapes_every_stack_load_varies(self):
        source = """\
.text
.globl __kernel_k
__kernel_k:
GETTID R5
MOVI R6, 512
MUL R5, R5, R6
LI R30, __gpu_stack+496
ADD R30, R30, R5
GETARG R7
STORE R7, R30, -4
ADDI R9, R30, -4
LOAD R8, R30, -4
BEQ R8, R0, L.1
STORE R8, R9, 0
L.1:
EXIT
"""
        self.assertEqual(sum(l.startswith("SSY") for l in ssy_body(source)), 1)

    def test_a_loop_entered_by_a_conditional_branch_gets_a_trampoline(self):
        # Como `if (x1 - x0 == 1) ... else for (...)` en box: el BNE salta a la cabecera de un bucle divergente. El
        # SSY no puede ir delante del BNE (abriria la region tambien en el camino que no entra): va en un bloque
        # nuevo al final, al que salta el BNE, y que sigue a la cabecera.
        source = """\
.text
.globl __kernel_k
__kernel_k:
GETLANE R5
MOVI R7, 3
BNE R7, R0, L.2
STORE R0, R5, 0
EXIT
L.1:
ADDI R5, R5, 1
L.2:
BLT R5, R7, L.1
STORE R5, R5, 0
EXIT
"""
        body = ssy_body(source)
        self.assertIn("BNE R7, R0, __ssy___kernel_k_pre1", body)
        start = body.index("__ssy___kernel_k_pre1:")
        self.assertTrue(body[start + 1].startswith("SSY "))
        self.assertEqual(body[start + 2], "BRA L.2")
        self.assertEqual(body[start - 1], "EXIT")                             # detras del ultimo salto
        self.assertEqual(sum(l.startswith("SSY") for l in body), 1)
        assemble_bytes("\n".join(body) + "\n")

    def test_more_nested_regions_than_the_gpu_has_is_an_error(self):
        def nested(n: int) -> str:
            ifs = "".join(f"MOVI R6, {k}\nBLT R5, R6, L.{k}\n" for k in range(1, n + 1))
            ends = "".join(f"L.{k}:\nADDI R7, R7, 1\n" for k in range(n, 0, -1))
            return f".text\n.globl __kernel_k\n__kernel_k:\nGETLANE R5\n{ifs}STORE R5, R5, 0\n{ends}EXIT\n"
        from tools.mini_opt.passes.ssy import MAX_REGIONS
        body = ssy_body(nested(MAX_REGIONS))
        self.assertEqual(sum(l.startswith("SSY") for l in body), MAX_REGIONS)
        with self.assertRaisesRegex(OptError, f"hasta {MAX_REGIONS + 1} regiones SIMT anidadas"):
            ssy_body(nested(MAX_REGIONS + 1))

    def test_ssy_all_treats_every_conditional_branch_as_divergent(self):
        from tools.mini_opt.passes import ssy as opt
        source = LOOP.replace("GETTID R5", "MOVI R5, 0")
        opt.SSY_ALL = True
        try:
            body = ssy_body(source)
        finally:
            opt.SSY_ALL = False
        self.assertTrue(any(l.startswith("SSY") for l in body))

    def test_functions_that_are_not_kernels_are_left_alone(self):
        source = IF_ELSE.replace("__kernel_k", "host")
        unit = parse_unit(source, "k.s")
        pass_ssy(unit, {})
        self.assertFalse(any(l.render().startswith("SSY") for l in unit.lines()))

    def test_output_assembles(self):
        for source in (IF_ELSE, LOOP):
            unit = parse_unit(source, "k.s")
            pass_ssy(unit, {})
            assemble_bytes(render_unit(unit))


def lines_of(text: str) -> list[str]:
    return [l.strip() for l in text.splitlines() if l.strip()]


class JumpsTest(unittest.TestCase):
    def test_a_branch_to_a_label_that_only_jumps_goes_straight_to_the_target(self):
        out = optimize(".text\nf:\nBEQ R1, R0, L.3\nADDI R2, R2, 1\nL.3:\nBRA L.4\nL.4:\nJR R31\n", ["jumps"])
        self.assertIn("BEQ R1, R0, L.4", lines_of(out))

    def test_a_jump_to_the_next_line_is_dropped(self):
        stats = {}
        out = optimize(".text\nf:\nADDI R2, R2, 1\nBRA L.1\nL.1:\nJR R31\n", ["jumps"], stats=stats)
        self.assertNotIn("BRA L.1", lines_of(out))
        self.assertEqual(stats["jumps.removed"], 1)


LICM_LOOP = """.text
.globl f
f:
MOVI R16, 0
BRA L.2
L.1:
{body}
ADDI R16, R16, 1
L.2:
MOVI R7, 10
BLT R16, R7, L.1
JR R31
"""


class LicmTest(unittest.TestCase):
    def licm(self, body: str):
        stats = {}
        out = lines_of(optimize(LICM_LOOP.format(body=body), ["licm"], stats=stats))
        return out, stats

    def test_constants_leave_the_loop_and_the_uses_follow_them(self):
        out, stats = self.licm("MOVI R8, 100\nADD R9, R16, R8\nSTORE R9, R1, 0")
        self.assertIn("MOVI R5, 100", out[:out.index("BRA L.2")])        # en el preheader
        loop = out[out.index("L.1:"):]
        self.assertFalse(any(l.startswith("MOVI") for l in loop), loop)
        self.assertIn("ADD R9, R16, R5", loop)
        self.assertEqual(stats["licm.loops"], 1)

    def test_what_is_only_in_a_cold_path_keeps_no_register(self):
        body = ("BEQ R1, R0, L.7\nCOLD\nMOVI R8, 100\nADD R9, R16, R8\nSTORE R9, R1, 0\nL.7:\n"
                "MOVI R10, 3\nADD R11, R16, R10\nSTORE R11, R2, 0")
        out, stats = self.licm(body)
        loop = out[out.index("L.1:"):]
        self.assertIn("MOVI R8, 100", loop)                     # la rara se queda donde esta
        self.assertFalse(any(l.startswith("MOVI R10") for l in loop), loop)
        self.assertFalse(any(l.endswith(", 100") for l in out[:out.index("L.1:")]), out)

    def test_what_runs_more_often_gets_the_register_first(self):
        # 100 esta escrito dos veces, cada una en media vuelta de media vuelta; 3, una vez en todas
        body = ("MOVI R10, 3\nADD R11, R16, R10\nSTORE R11, R2, 0\nBEQ R1, R0, L.7\nBEQ R2, R0, L.7\n"
                "MOVI R8, 100\nSTORE R8, R1, 0\nBEQ R3, R0, L.7\nMOVI R9, 100\nSTORE R9, R1, 4\nL.7:")
        out, _ = self.licm(body)
        hoisted = [l for l in out[:out.index("L.1:")] if l.startswith("MOVI R") and l.endswith((", 3", ", 100"))]
        self.assertEqual([l.split(", ")[1] for l in hoisted], ["3", "100"], out)

    def test_a_computation_with_fixed_operands_leaves_too(self):
        out, _ = self.licm("MOVI R8, 3\nSHL R9, R1, R8\nADD R10, R16, R9\nSTORE R10, R2, 0")
        loop = out[out.index("L.1:"):]
        self.assertFalse(any(l.startswith(("MOVI", "SHL")) for l in loop), loop)
        self.assertTrue(any(l.startswith("SHL") for l in out[:out.index("BRA L.2")]))

    def test_a_value_that_changes_in_the_loop_stays(self):
        out, _ = self.licm("ADD R9, R16, R16\nSTORE R9, R1, 0")
        self.assertIn("ADD R9, R16, R16", out[out.index("L.1:"):])

    def test_a_use_reached_by_two_definitions_stays(self):
        body = "BEQ R1, R0, L.7\nMOVI R8, 1\nBRA L.8\nL.7:\nMOVI R8, 2\nL.8:\nADD R9, R16, R8\nSTORE R9, R2, 0"
        out, _ = self.licm(body)
        loop = out[out.index("L.1:"):]
        self.assertIn("MOVI R8, 1", loop)
        self.assertIn("MOVI R8, 2", loop)

    def test_a_zero_uses_r0_and_no_register(self):
        out, stats = self.licm("MOVI R8, 0\nSTORE R8, R1, 0")
        self.assertIn("STORE R0, R1, 0", out)
        self.assertEqual(stats["licm.registers"], 1)                    # solo el `10` de la comparacion

    def test_a_loop_with_a_call_is_left_alone(self):
        out, stats = self.licm("MOVI R8, 100\nJAL R31, g\nADD R9, R16, R8")
        self.assertIn("MOVI R8, 100", out[out.index("L.1:"):])
        self.assertNotIn("licm.loops", stats)


NESTED_LOOP = """.text
.globl f
f:
MOVI R16, 0
BRA L.4
L.1:
{outer}
MOVI R17, 0
BRA L.3
L.2:
STORE R10, R1, 0
ADDI R17, R17, 1
L.3:
BLT R17, R8, L.2
ADDI R16, R16, 1
L.4:
MOVI R11, 10
BLT R16, R11, L.1
JR R31
"""


class LicmKeptTest(unittest.TestCase):
    """`licmkept`: constantes fuera de un bucle con llamada, a un registro preservado que la funcion salva."""

    PROGRAM = (".text\nf:\nADDI R30, R30, -16\nSTORE R27, R30, 0\nSTORE R31, R30, 4\nMOVI R16, 0\nBRA L.2\n"
               "L.1:\nMOVI R8, 100\nADD R1, R16, R8\nLOAD R9, R17, 0\nADD R1, R1, R9\nJAL R31, g\n"
               "ADDI R16, R16, 1\nL.2:\nBLT R16, R18, L.1\nLOAD R27, R30, 0\nLOAD R31, R30, 4\n"
               "ADDI R30, R30, 16\nJR R31\n")

    def test_the_constant_leaves_and_the_load_stays(self):
        stats = {}
        out = lines_of(optimize(self.PROGRAM, ["licmkept"], stats=stats))
        before, loop = out[:out.index("BRA L.2")], out[out.index("L.1:"):]
        self.assertIn("MOVI R27, 100", before)
        self.assertIn("ADD R1, R16, R27", loop)
        self.assertIn("LOAD R9, R17, 0", loop)              # lo llamado puede escribir ahi

    def test_without_a_saved_register_nothing_moves(self):
        source = self.PROGRAM.replace("STORE R27, R30, 0\n", "").replace("LOAD R27, R30, 0\n", "")
        stats = {}
        optimize(source, ["licmkept"], stats=stats)
        self.assertEqual(stats.get("licm.registers", 0), 0)


class LicmNestedTest(unittest.TestCase):
    """Un bucle que tiene otro dentro tambien saca lo suyo: lo que el interior deja en su preheader sigue siendo
    invariante para el exterior si nada de lo que lo calcula cambia en el."""

    def licm(self, outer: str):
        stats = {}
        out = lines_of(optimize(NESTED_LOOP.format(outer=outer), ["licm"], stats=stats))
        return out, stats

    def test_what_does_not_depend_on_the_outer_variable_leaves_both_loops(self):
        out, stats = self.licm("MOVI R8, 160\nMUL R9, R2, R3\nADD R10, R9, R16")
        before = out[:out.index("BRA L.4")]
        loop = out[out.index("L.1:"):]
        self.assertTrue(any(l.startswith("MUL") for l in before), out)        # el producto, una vez
        self.assertFalse(any(l.startswith(("MUL", "MOVI R8")) for l in loop), loop)
        self.assertEqual(stats["licm.loops"], 1)                              # el interior no tiene nada propio

    def test_what_depends_on_the_outer_variable_stays_in_the_outer_loop(self):
        out, _ = self.licm("MOVI R8, 160\nMUL R9, R2, R3\nADD R10, R9, R16")
        loop = out[out.index("L.1:"):out.index("L.2:")]
        self.assertTrue(any(l.startswith("ADD R10") for l in loop), loop)      # lleva R16 (y)

    def test_a_value_carried_from_one_iteration_to_the_next_is_not_invariant(self):
        # R12 se lee antes de escribirse: cada vuelta ve lo de la anterior
        out, _ = self.licm("MOVI R8, 160\nADD R12, R12, R3\nMOVI R9, 0\nADD R10, R12, R9")
        self.assertIn("ADD R12, R12, R3", out[out.index("L.1:"):])

    def test_a_constant_defined_in_the_loop_and_redefined_later_in_it_is_not_merged(self):
        # R8 vale 160 en el interior y 5 al acabar la vuelta: la del final no puede ocupar el lugar de la primera
        out, _ = self.licm("MOVI R8, 160\nADD R10, R16, R8")
        self.assertFalse(any(l.startswith("MOVI R8, 160") for l in out[out.index("L.1:"):]), out)

    def test_an_inner_loop_that_runs_zero_times_still_reads_the_right_bound(self):
        out, _ = self.licm("MOVI R8, 160\nADD R10, R16, R16")
        hoisted = [l for l in out[:out.index("BRA L.4")] if l.startswith("MOVI")]
        self.assertTrue(any(l.endswith(", 160") for l in hoisted), out)
        compare = next(l for l in out if l.startswith("BLT R17,"))
        self.assertNotEqual(compare, "BLT R17, R8, L.2")                       # lee el registro nuevo


LOAD_LOOP = """.text
.globl {name}
{name}:
LI R7, cube_faces
MOVI R16, 0
BRA L.2
L.1:
{body}
ADDI R16, R16, 1
L.2:
MOVI R10, 10
BLT R16, R10, L.1
{end}
"""


class LicmLoadsTest(unittest.TestCase):
    """Con `--assume-noalias`, en un kernel, las cargas por la direccion de un simbolo que el kernel solo lee salen del bucle."""

    def run_pass(self, body: str, noalias: bool = True, name: str = "__kernel_k"):
        stats = {}
        source = LOAD_LOOP.format(name=name, body=body, end="EXIT" if name.startswith("__kernel_") else "JR R31")
        licm_module.NOALIAS = noalias
        try:
            out = lines_of(optimize(source, ["licm"], stats=stats))
        finally:
            licm_module.NOALIAS = False
        return out, stats

    BODY = "LOAD R12, R7, 4\nADD R9, R16, R12\nSTORE R9, R1, 0"

    def test_a_load_through_a_symbol_the_kernel_only_reads_leaves_the_loop(self):
        out, _ = self.run_pass(self.BODY)
        before = out[:out.index("BRA L.2")]
        self.assertTrue(any(l.startswith("LOAD") and l.endswith("R7, 4") for l in before), out)
        self.assertFalse(any(l.startswith("LOAD") for l in out[out.index("L.1:"):]), out)

    def test_the_hoisted_load_comes_after_its_base_and_the_loop_no_longer_reads_it(self):
        out, stats = self.run_pass(self.BODY)
        load = next(i for i, l in enumerate(out) if l.startswith("LOAD"))
        self.assertLess(out.index("LI R7, cube_faces"), load)
        self.assertLess(load, out.index("BRA L.2"))
        self.assertFalse(any("R7" in l for l in out[out.index("L.1:"):]), out)
        self.assertEqual(stats["licm.registers"], 2)                 # la carga y el `10` de la comparacion

    def test_without_the_option_the_load_stays(self):
        out, _ = self.run_pass(self.BODY, noalias=False)
        self.assertIn("LOAD R12, R7, 4", out[out.index("L.1:"):])

    def test_a_function_that_is_not_a_kernel_keeps_its_loads(self):
        out, _ = self.run_pass(self.BODY, name="f")
        self.assertIn("LOAD R12, R7, 4", out[out.index("L.1:"):])

    def test_the_load_stays_if_the_symbol_address_is_used_for_anything_else(self):
        for use in ("ADD R9, R7, R16", "STORE R9, R7, 8", "STORE R7, R1, 4", "ADDI R13, R7, 8"):
            with self.subTest(use=use):
                out, _ = self.run_pass(f"{use}\n{self.BODY}")
                self.assertIn("LOAD R12, R7, 4", out[out.index("L.1:"):])

    def test_a_load_through_another_pointer_stays(self):
        out, _ = self.run_pass("LOAD R12, R2, 4\nADD R9, R16, R12\nSTORE R9, R1, 0")
        self.assertIn("LOAD R12, R2, 4", out[out.index("L.1:"):])

    def test_a_load_whose_base_changes_in_the_loop_stays(self):
        out, _ = self.run_pass("LOAD R12, R7, 4\nADDI R7, R7, 4\nADD R9, R16, R12\nSTORE R9, R1, 0")
        self.assertIn("LOAD R12, R7, 4", out[out.index("L.1:"):])


PROVED_UNIT = """{facts}.text
.globl __kernel_k
__kernel_k:
LI R7, cube_faces
MOVI R16, 0
BRA L.2
L.1:
LOAD R12, R7, 4
ADD R9, R16, R12
STORE R9, R1, 0
ADDI R16, R16, 1
L.2:
MOVI R10, 10
BLT R16, R10, L.1
EXIT
{other}
.data
.align 4
cube_faces:
.word 1
.word 2
{data}
"""


CONST_UNIT = """\
{facts}.text
.globl f
f:
MOVI R10, 0
MOVI R11, 8
BRA L.2
L.1:
LI R6, {symbol}+4
LOAD R7, R6, 0
ADD R16, R16, R7
ADDI R10, R10, 1
L.2:
BLT R10, R11, L.1
JR R31
.data
{symbol}:
.word 1, 2
"""


class ConstFactTest(unittest.TestCase):
    """`; @miniopt const NOMBRE` (lcc, de un objeto const): nadie lo escribe, y su lectura a una direccion fija sale
    del bucle en cualquier funcion, no solo en los kernels."""

    def loop(self, facts: str, symbol: str = "tbl") -> list[str]:
        out = lines_of(optimize(CONST_UNIT.format(facts=facts, symbol=symbol), ["licm"]))
        return out[out.index("L.1:"):out.index("BLT R10, R11, L.1")]

    def test_the_fact_is_read_into_the_unit(self):
        unit = parse_unit(CONST_UNIT.format(facts="; @miniopt const tbl\n; @miniopt volatile reg\n", symbol="tbl"), "x")
        self.assertEqual((unit.const, unit.volatile), ({"tbl"}, {"reg"}))

    def test_a_load_from_a_const_object_leaves_the_loop_in_a_normal_function(self):
        inside = self.loop("; @miniopt const tbl\n")
        self.assertFalse([l for l in inside if l.startswith("LOAD")], inside)

    def test_without_the_fact_the_load_stays(self):
        inside = self.loop("")
        self.assertTrue([l for l in inside if l.startswith("LOAD")], inside)

    def test_volatile_wins_over_const(self):
        inside = self.loop("; @miniopt const tbl\n; @miniopt volatile tbl\n")
        self.assertTrue([l for l in inside if l.startswith("LOAD")], inside)

    def test_another_symbol_being_const_changes_nothing(self):
        inside = self.loop("; @miniopt const other\n")
        self.assertTrue([l for l in inside if l.startswith("LOAD")], inside)

    def test_the_result_is_the_same(self):
        facts = "; @miniopt const tbl\n"
        source = CONST_UNIT.format(facts=facts, symbol="tbl").replace("JR R31", "HALT")
        self.assertEqual(final_registers(optimize(source, ["licm"]), 0), final_registers(source, 0))


NOALIAS_UNIT = """\
{facts}.text
.globl f
f:
LI R20, 4096
LI R21, 8192
MOVI R10, 0
MOVI R11, 32
MOVI R16, 0
{marks}BRA L.2
L.1:
{read}
{write}
ADD R16, R16, R7
ADDI R10, R10, 4
L.2:
BLT R10, R11, L.1
HALT
.data
tbl:
.word 1, 2, 3, 4, 5, 6, 7, 8
"""

SYMBOL_READ = "LI R6, tbl+4\nLOAD R7, R6, 0"
STORE_P = "ADD R8, R20, R10\nSTORE R10, R8, 0"


class NoAliasTest(unittest.TestCase):
    """`__noalias_mark` (gpu.h: `NOALIAS(p)`): lo que se accede por un puntero marcado no se accede por ninguno que no
    derive de el. `licm` saca de un bucle una carga invariante que ningun store del bucle puede tocar."""

    def loop(self, read=SYMBOL_READ, write=STORE_P, marks="NOALIAS R20\n", facts="") -> list[str]:
        source = NOALIAS_UNIT.format(read=read, write=write, marks=marks, facts=facts)
        out = lines_of(optimize(source, ["licm"]))
        return out[out.index("L.1:"):out.index("BLT R10, R11, L.1")]

    def loads_inside(self, **kwargs) -> bool:
        """La lectura que se prueba (siempre al registro R7) sigue dentro del bucle."""
        return any(line.startswith("LOAD R7,") for line in self.loop(**kwargs))

    def test_a_symbol_load_leaves_the_loop_when_the_stores_go_through_a_marked_pointer(self):
        self.assertFalse(self.loads_inside())

    def test_without_the_mark_it_stays(self):
        self.assertTrue(self.loads_inside(marks=""))

    def test_a_volatile_symbol_is_never_taken_out(self):
        self.assertTrue(self.loads_inside(facts="; @miniopt volatile tbl\n"))

    def test_a_load_through_the_same_marked_pointer_as_the_store_stays(self):
        self.assertTrue(self.loads_inside(read="ADDI R6, R20, 4\nLOAD R7, R6, 0"))

    def test_a_load_through_another_marked_pointer_leaves(self):
        self.assertFalse(self.loads_inside(read="ADDI R6, R21, 4\nLOAD R7, R6, 0", marks="NOALIAS R20\nNOALIAS R21\n"))

    def test_a_load_through_an_unmarked_pointer_that_is_not_a_symbol_stays(self):
        # podria ser un registro de un dispositivo: sin marca ni simbolo no se sabe que se lee
        self.assertTrue(self.loads_inside(read="ADDI R6, R21, 4\nLOAD R7, R6, 0"))

    def test_a_store_through_an_unmarked_pointer_stops_it(self):
        self.assertTrue(self.loads_inside(write="ADD R8, R21, R10\nSTORE R10, R8, 0"))

    def test_the_stack_frame_does_not_stop_it(self):
        self.assertFalse(self.loads_inside(write=STORE_P + "\nSTORE R10, R30, 8"))

    def test_a_marked_pointer_that_is_stored_and_read_back_is_the_same_object(self):
        # R20 sale a memoria: lo que se cargue puede ser el mismo puntero, y el store por el choca con la carga por R20
        write = "STORE R20, R30, 0\nLOAD R9, R30, 0\nADD R8, R9, R10\nSTORE R10, R8, 0"
        self.assertTrue(self.loads_inside(read="ADDI R6, R20, 4\nLOAD R7, R6, 0", write=write))

    def test_spilling_the_marked_pointer_to_the_stack_does_not_make_it_escape(self):
        # Como el trabajo de mini-gl V2: lcc vuelca j a su hueco, y el bucle escribe por un puntero que lee de *j
        # (el framebuffer). Ese puntero no es j: la carga por j sale del bucle.
        spill = "NOALIAS R20\nSTORE R20, R30, 0\n"
        write = "LOAD R9, R20, 8\nADD R8, R9, R10\nSTORE R10, R8, 0"
        self.assertFalse(self.loads_inside(read="LOAD R7, R20, 4", write=write, marks=spill))
        # Si la direccion de un hueco se escapa, la pila no se sigue: volcar j lo hace escapar, como antes.
        escaped = spill + "ADDI R5, R30, 4\n"
        self.assertTrue(self.loads_inside(read="LOAD R7, R20, 4", write=write, marks=escaped))

    def test_a_marked_pointer_passed_to_a_call_may_be_what_a_later_load_returns(self):
        source = """\
.text
.globl f
f:
LI R20, 4096
NOALIAS R20
ADD R1, R20, R0
JAL R31, g
LI R12, 12288
LOAD R9, R12, 0
MOVI R10, 0
MOVI R11, 32
BRA L.2
L.1:
ADDI R6, R20, 4
LOAD R7, R6, 0
ADD R16, R16, R7
ADD R8, R9, R10
STORE R10, R8, 0
ADDI R10, R10, 4
L.2:
BLT R10, R11, L.1
JR R31
"""
        def loads_in_loop(text: str) -> bool:
            out = lines_of(optimize(text, ["licm"]))
            return any(l.startswith("LOAD") for l in out[out.index("L.1:"):out.index("BLT R10, R11, L.1")])

        self.assertTrue(loads_in_loop(source))
        # sin pasarlo a la llamada, el puntero cargado es otro objeto
        self.assertFalse(loads_in_loop(source.replace("ADD R1, R20, R0", "ADD R1, R0, R0")))

    ARG_UNIT = """\
.text
.globl f
f:
ADDI R30, R30, -16
{homing}{start}
NOALIAS R10
MOVI R11, 0
MOVI R12, 32
MOVI R16, 0
BRA L.2
L.1:
LI R6, tbl+4
LOAD R7, R6, 0
ADD R16, R16, R7
{pointer}
ADD R8, R9, R11
STORE R11, R8, 0
ADDI R11, R11, 4
L.2:
BLT R11, R12, L.1
ADDI R30, R30, 16
JR R31
.data
tbl:
.word 1, 2, 3, 4, 5, 6, 7, 8
"""

    def argument_loop(self, homing: str, pointer: str, start: str = "ADD R10, R1, R0") -> bool:
        out = lines_of(optimize(self.ARG_UNIT.format(homing=homing, pointer=pointer, start=start), ["licm"]))
        return any(l.startswith("LOAD R7,") for l in out[out.index("L.1:"):out.index("BLT R11, R12, L.1")])

    def test_the_mark_covers_every_copy_of_the_value(self):
        # lcc deja el argumento en R1 y en R10: se marca R10 y los stores van por R1
        self.assertFalse(self.argument_loop("", "ADD R9, R1, R0"))

    def test_the_mark_covers_the_copy_in_the_frame_slot(self):
        # el prologo volco R1 a su hueco y el bucle lo recarga: sigue siendo el mismo puntero
        self.assertFalse(self.argument_loop("STORE R1, R30, 0\n", "LOAD R9, R30, 0"))

    def test_another_argument_is_not_the_marked_value(self):
        # R1 y R2 son argumentos distintos: marcar la copia de R1 no marca a R2
        self.assertTrue(self.argument_loop("", "ADD R9, R2, R0"))

    def test_an_unrelated_value_in_the_slot_is_not_marked(self):
        # la marca es de un puntero local y el hueco guarda otro valor: el store va por un puntero sin marca,
        # y sin marca no se sabe nada
        self.assertTrue(self.argument_loop("STORE R2, R30, 0\n", "LOAD R9, R30, 0", start="LI R10, 4096"))

    def test_a_pointer_created_in_the_function_does_not_make_every_load_a_marked_one(self):
        # sin que el valor marcado haya estado en memoria, lo que se carga no deriva de la marca
        self.assertTrue(self.argument_loop("", "LOAD R9, R30, 4", start="LI R10, 4096"))

    def test_the_marks_are_removed_from_the_output(self):
        source = NOALIAS_UNIT.format(read=SYMBOL_READ, write=STORE_P, marks="NOALIAS R20\n", facts="")
        self.assertNotIn("NOALIAS", optimize(source))
        self.assertNotIn("NOALIAS", optimize(source, ["dce"]))          # aunque no se pida el pase

    def test_the_intrinsic_becomes_a_mark_that_licm_uses(self):
        marks = "LI R9, __noalias_mark\nSTORE R20, R9, 0\n"
        source = NOALIAS_UNIT.format(read=SYMBOL_READ, write=STORE_P, marks=marks, facts="") + ".extern __noalias_mark 4\n"
        out = lines_of(optimize(source, ["intrinsics", "licm", "noalias"]))
        inside = out[out.index("L.1:"):out.index("BLT R10, R11, L.1")]
        self.assertFalse([l for l in inside if l.startswith("LOAD")])
        self.assertFalse([l for l in out if "__noalias_mark" in l or "NOALIAS" in l])

    def test_the_result_is_the_same(self):
        source = NOALIAS_UNIT.format(read=SYMBOL_READ, write=STORE_P, marks="NOALIAS R20\n", facts="")
        self.assertEqual(final_registers(optimize(source, ["licm"]), 0), final_registers(source.replace("NOALIAS R20\n", ""), 0))


class LicmProvedLoadsTest(unittest.TestCase):
    """Sin `--assume-noalias`, una carga sale del bucle de un kernel si el simbolo es de la unidad, su direccion no
    escapa de ella, no es `volatile` y ningun fichero ajeno lo nombra: ningun puntero puede alcanzarlo."""

    def hoisted(self, other: str = "", data: str = "", facts: str = "", noalias: bool = False,
                external: tuple[str, ...] = ()) -> bool:
        source = PROVED_UNIT.format(facts=facts, other=other, data=data)
        licm_module.NOALIAS, licm_module.EXTERNAL = noalias, frozenset(external)
        try:
            out = lines_of(optimize(source, ["licm"]))
        finally:
            licm_module.NOALIAS, licm_module.EXTERNAL = False, frozenset()
        return "LOAD R12, R7, 4" not in out[out.index("L.1:"):out.index("EXIT")]

    def test_a_symbol_nobody_takes_the_address_of_is_hoisted_without_any_option(self):
        self.assertTrue(self.hoisted())

    def test_another_function_that_writes_or_reads_it_directly_does_not_stop_it(self):
        other = ".globl g\ng:\nLI R8, cube_faces\nSTORE R9, R8, 4\nLOAD R10, R8, 0\nJR R31"
        self.assertTrue(self.hoisted(other))

    def test_a_load_that_overwrites_its_own_base_is_not_an_escape(self):
        # el patron de lcc: `LI R9, sim+12 ; LOAD R9, R9, 0`
        other = ".globl g\ng:\nLI R9, cube_faces+12\nLOAD R9, R9, 0\nJR R31"
        self.assertTrue(self.hoisted(other))

    def test_a_pointer_computed_from_the_address_and_used_only_as_a_base_is_not_an_escape(self):
        # `&tabla[i]` en C: `ADD p, base, offset` y accesos por p
        other = ".globl g\ng:\nLI R8, cube_faces\nADD R9, R8, R2\nADDI R9, R9, 8\nLOAD R10, R9, 0\nSTORE R10, R9, 4\nJR R31"
        self.assertTrue(self.hoisted(other))

    def test_a_computed_pointer_that_is_stored_passed_or_returned_is_an_escape(self):
        for other in (".globl g\ng:\nLI R8, cube_faces\nADD R9, R8, R2\nSTORE R9, R3, 0\nJR R31",
                      ".globl g\ng:\nLI R8, cube_faces\nADDI R9, R8, 4\nADD R1, R9, R0\nJR R31",
                      ".globl g\ng:\nLI R8, cube_faces\nADD R9, R8, R2\nADDI R4, R9, 4\nJAL R31, h\nJR R31",
                      ".globl g\ng:\nLI R8, cube_faces\nSHL R9, R8, R2\nLOAD R10, R9, 0\nJR R31"):
            with self.subTest(other=other):
                self.assertFalse(self.hoisted(other))

    def test_storing_the_address_itself_is_an_escape(self):
        other = ".globl g\ng:\nLI R9, cube_faces\nSTORE R9, R9, 0\nJR R31"
        self.assertFalse(self.hoisted(other))

    def test_a_symbol_this_unit_does_not_define_is_not_hoisted(self):
        source = PROVED_UNIT.format(facts="", other="", data="").replace("cube_faces:\n", "other_name:\n")
        out = lines_of(optimize(source, ["licm"]))
        self.assertIn("LOAD R12, R7, 4", out[out.index("L.1:"):])

    def test_the_address_passed_to_a_function_or_returned_makes_it_escape(self):
        for other in (".globl g\ng:\nLI R1, cube_faces\nJR R31",
                      ".globl g\ng:\nLI R1, cube_faces\nADDI R2, R1, 8\nSTORE R3, R2, 0\nJR R31",
                      ".globl g\ng:\nLI R4, cube_faces\nJAL R31, h\nJR R31"):
            with self.subTest(other=other):
                self.assertFalse(self.hoisted(other))

    def test_an_address_in_a_data_table_makes_it_escape(self):
        self.assertFalse(self.hoisted(data="table:\n.word cube_faces"))

    def test_a_volatile_symbol_is_never_hoisted_not_even_with_the_option(self):
        facts = "; @miniopt volatile cube_faces\n"
        self.assertFalse(self.hoisted(facts=facts))
        self.assertFalse(self.hoisted(facts=facts, noalias=True))

    def test_a_symbol_that_foreign_code_names_is_not_provable(self):
        self.assertFalse(self.hoisted(external=("cube_faces",)))

    def test_the_option_assumes_what_the_analysis_cannot_prove(self):
        other = ".globl g\ng:\nLI R1, cube_faces\nJR R31"
        self.assertFalse(self.hoisted(other))
        self.assertTrue(self.hoisted(other, noalias=True))
        self.assertTrue(self.hoisted(external=("cube_faces",), noalias=True))

    def test_the_command_line_takes_the_files_that_are_assembled_apart(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            source, foreign = Path(folder, "k.s"), Path(folder, "crt.s")
            source.write_text(PROVED_UNIT.format(facts="", other="", data=""), encoding="utf-8")
            foreign.write_text("start:\nLI R1, cube_faces\nJR R31\n", encoding="utf-8")
            for refs, hoisted in (([], True), (["--extern-refs", str(foreign)], False)):
                with self.subTest(refs=refs):
                    target = Path(folder, "out.s")
                    try:
                        self.assertEqual(optimize_main([str(source), "-o", str(target), "--passes", "licm", *refs]), 0)
                    finally:
                        licm_module.EXTERNAL = frozenset()
                    out = lines_of(target.read_text(encoding="utf-8"))
                    self.assertEqual("LOAD R12, R7, 4" not in out[out.index("L.1:"):out.index("EXIT")], hoisted)

    def test_the_fact_comment_does_not_reach_the_output(self):
        source = PROVED_UNIT.format(facts="; @miniopt volatile cube_faces\n", other="", data="")
        self.assertNotIn("@miniopt", optimize(source, ["licm"]))


class CopyPropTest(unittest.TestCase):
    def run_pass(self, body: str):
        stats = {}
        source = ".text\n.globl f\nf:\n" + body + "\nJR R31\n"
        return lines_of(optimize(source, ["copyprop", "dce"], stats=stats)), stats

    def test_a_use_reads_the_original_and_the_copy_disappears(self):
        out, stats = self.run_pass("ADD R13, R28, R0\nBGEU R13, R6, L.1\nL.1:")
        self.assertIn("BGEU R28, R6, L.1", out)
        self.assertNotIn("ADD R13, R28, R0", out)
        self.assertEqual(stats["dce.removed"], 1)

    def test_if_the_original_changes_in_between_the_copy_stays(self):
        out, _ = self.run_pass("ADD R13, R28, R0\nADDI R28, R28, 1\nSTORE R13, R1, 0")
        self.assertIn("ADD R13, R28, R0", out)
        self.assertIn("STORE R13, R1, 0", out)

    def test_a_copy_that_does_not_reach_by_every_path_is_not_used(self):
        body = "BEQ R1, R0, L.2\nADD R13, R28, R0\nL.2:\nSTORE R13, R2, 0"
        out, _ = self.run_pass(body)
        self.assertIn("STORE R13, R2, 0", out)

    def test_a_call_cuts_the_copies_of_temporaries(self):
        out, _ = self.run_pass("ADD R13, R7, R0\nJAL R31, g\nSTORE R13, R2, 0")
        self.assertIn("STORE R13, R2, 0", out)

    def test_a_copy_that_ends_up_copying_a_register_to_itself_goes(self):
        out, stats = self.run_pass("ADD R31, R14, R0\nADD R14, R31, R0\nSTORE R14, R1, 0")
        self.assertNotIn("ADD R14, R14, R0", out)
        self.assertIn("STORE R14, R1, 0", out)
        self.assertEqual(stats["copyprop.removed"], 1)

    def test_dead_pure_code_goes_but_a_load_stays(self):
        out, _ = self.run_pass("MOVI R8, 5\nLOAD R9, R1, 0")
        self.assertNotIn("MOVI R8, 5", out)
        self.assertIn("LOAD R9, R1, 0", out)

    def test_the_value_returned_is_not_dead(self):
        out, _ = self.run_pass("ADD R1, R7, R0")
        self.assertIn("ADD R1, R7, R0", out)


class ConstPropTest(unittest.TestCase):
    def run_pass(self, body: str):
        stats = {}
        source = ".text\n.globl f\nf:\n" + body + "\nJR R31\n"
        return lines_of(optimize(source, ["constprop", "dce"], stats=stats)), stats

    def test_a_subtraction_of_a_constant_becomes_an_addi(self):
        out, stats = self.run_pass("MOVI R7, 256\nSUB R13, R28, R7\nSTORE R13, R1, 0")
        self.assertIn("ADDI R13, R28, -256", out)
        self.assertNotIn("MOVI R7, 256", out)                    # y la constante ya no se lee
        self.assertEqual(stats["constprop.folded"], 1)

    def test_and_or_xor_take_the_unsigned_immediate(self):
        out, _ = self.run_pass("MOVI R7, 252\nAND R13, R28, R7\nOR R14, R7, R28\nSTORE R13, R1, 0\nSTORE R14, R1, 4")
        self.assertIn("ANDI R13, R28, 252", out)
        self.assertIn("ORI R14, R28, 252", out)

    def test_a_shift_by_one_is_an_add(self):
        out, _ = self.run_pass("MOVI R9, 1\nSHL R14, R14, R9\nSTORE R14, R1, 0")
        self.assertIn("ADD R14, R14, R14", out)
        self.assertNotIn("MOVI R9, 1", out)

    def test_a_constant_that_does_not_fit_stays_in_its_register(self):
        out, _ = self.run_pass("LI R7, 100000\nADD R13, R28, R7\nSTORE R13, R1, 0")
        self.assertIn("ADD R13, R28, R7", out)

    def test_a_register_that_is_a_constant_on_one_path_only_is_not_folded(self):
        body = "MOVI R7, 5\nBEQ R1, R0, L.2\nMOVI R7, 6\nL.2:\nSUB R13, R28, R7\nSTORE R13, R2, 0"
        out, _ = self.run_pass(body)
        self.assertIn("SUB R13, R28, R7", out)

    def test_a_copy_from_r0_is_left_as_a_copy(self):
        out, stats = self.run_pass("ADD R13, R28, R0\nSTORE R13, R1, 0")
        self.assertIn("ADD R13, R28, R0", out)
        self.assertNotIn("constprop.identities", stats)            # una copia ya es la forma canonica

    # -- cargas que ya estan hechas --------------------------------------------------------------

    def test_a_constant_load_that_is_already_there_goes(self):
        body = "MOVI R5, 3\nSHL R21, R14, R5\nMOVI R5, 3\nSHL R20, R15, R5\nSTORE R21, R1, 0\nSTORE R20, R1, 4"
        out, stats = self.run_pass(body)
        self.assertEqual(out.count("MOVI R5, 3"), 1)
        self.assertEqual(stats["constprop.redundant"], 1)

    def test_a_constant_load_stays_if_the_value_differs_on_one_path(self):
        body = "MOVI R5, 3\nBEQ R1, R0, L.2\nMOVI R5, 4\nL.2:\nMOVI R5, 3\nSHL R21, R14, R5\nSTORE R21, R2, 0"
        out, _ = self.run_pass(body)
        self.assertIn("MOVI R5, 3", out[out.index("L.2:"):])

    def test_a_call_makes_the_caller_saved_constants_unknown(self):
        out, _ = self.run_pass("MOVI R5, 3\nJAL R31, g\nMOVI R5, 3\nSHL R21, R14, R5\nSTORE R21, R2, 0")
        self.assertIn("MOVI R5, 3", out[out.index("JAL R31, g"):])

    # -- los dos operandos son constantes --------------------------------------------------------

    def test_an_operation_on_two_constants_is_done_here(self):
        cases = [("MUL", 6, 7, "MOVI R9, 42"),
                 ("MUL", 300, 300, "LI R9, 90000"),                    # no cabe en 16 bits: LI
                 ("SUB", 0, 1, "MOVI R9, -1"),
                 ("ADD", 0x7FFFFFFF, 1, "LI R9, -2147483648"),           # se da la vuelta, como en la maquina
                 ("AND", 0xFF00, 0x0FF0, "MOVI R9, 3840"),
                 ("SHR", -1, 28, "MOVI R9, 15"),                       # logico
                 ("SAR", -16, 2, "MOVI R9, -4"),                       # aritmetico
                 ("SHL", 1, 33, "MOVI R9, 2"),                         # la cantidad usa 5 bits
                 ("SLT", -1, 1, "MOVI R9, 1"),
                 ("SLTU", -1, 1, "MOVI R9, 0")]
        for op, a, b, expected in cases:
            with self.subTest(op=op, a=a, b=b):
                stats = {}
                out, stats = self.run_pass(f"LI R7, {a}\nLI R8, {b}\n{op} R9, R7, R8\nSTORE R9, R1, 0")
                self.assertIn(expected, out)
                self.assertFalse(any(l.startswith(op) for l in out), out)
                self.assertEqual(stats["constprop.evaluated"], 1)

    def test_an_immediate_operation_on_a_constant_is_done_here(self):
        cases = [("ADDI R9, R7, 5", "MOVI R9, 15"), ("ADDI R9, R7, -20", "MOVI R9, -10"),
                 ("ANDI R9, R7, 6", "MOVI R9, 2"), ("SHLI R9, R7, 4", "MOVI R9, 160"),
                 ("XORI R9, R7, 0xFFFF", "LI R9, 65525")]
        for instruction, expected in cases:
            with self.subTest(instruction=instruction):
                out, _ = self.run_pass(f"MOVI R7, 10\n{instruction}\nSTORE R9, R1, 0")
                self.assertIn(expected, out)

    def test_the_logic_immediate_is_zero_extended(self):
        out, _ = self.run_pass("MOVI R7, -1\nANDI R9, R7, 255\nSTORE R9, R1, 0")
        self.assertIn("MOVI R9, 255", out)

    def test_a_copy_of_a_constant_is_a_constant_for_the_uses_but_stays(self):
        out, stats = self.run_pass("MOVI R7, 8\nADD R9, R7, R0\nADD R14, R14, R9\nSTORE R14, R1, 0")
        self.assertIn("ADDI R14, R14, 8", out)
        self.assertNotIn("ADD R9, R7, R0", out)                  # nadie la lee ya: se va con el codigo muerto
        out, _ = self.run_pass("ADD R9, R0, R0\nADD R14, R14, R9\nSTORE R14, R1, 0\nSTORE R9, R1, 4")
        self.assertIn("ADD R9, R0, R0", out)                     # un cero copiado de R0 sigue siendo esa copia
        self.assertNotIn("ADD R14, R14, R9", out)                # y su uso ya no hace falta

    def test_a_copy_is_left_for_copyprop_even_if_its_source_is_a_constant(self):
        """lcc escribe un cero como `ADD d, R0, R0` y copia un cero con `ADD d, s, R0`: convertirlos en
        `MOVI d, 0` le quita a `copyprop` los usos que ya podian leer R0 (diverge.c perdia 5 instrucciones)."""
        out, stats = self.run_pass("ADD R28, R0, R0\nMOVI R15, 0\nADD R4, R15, R0\nSTORE R28, R1, 0\nSTORE R4, R1, 4")
        self.assertIn("ADD R28, R0, R0", out)
        self.assertIn("ADD R4, R15, R0", out)
        self.assertNotIn("constprop.evaluated", stats)

    def test_an_operation_with_one_unknown_operand_is_not_evaluated(self):
        out, stats = self.run_pass("MOVI R7, 6\nMUL R9, R7, R28\nSTORE R9, R1, 0")
        self.assertIn("MUL R9, R7, R28", out)
        self.assertNotIn("constprop.evaluated", stats)

    # -- identidades -----------------------------------------------------------------------------

    def test_an_identity_becomes_a_copy_and_a_zero_a_zero(self):
        cases = [("MOVI R7, 0", "ADD R9, R28, R7", "ADD R9, R28, R0"),
                 ("MOVI R7, 0", "SUB R9, R28, R7", "ADD R9, R28, R0"),
                 ("MOVI R7, 0", "OR R9, R7, R28", "ADD R9, R28, R0"),
                 ("MOVI R7, 0", "XOR R9, R28, R7", "ADD R9, R28, R0"),
                 ("MOVI R7, 1", "MUL R9, R28, R7", "ADD R9, R28, R0"),
                 ("MOVI R7, 1", "MUL R9, R7, R28", "ADD R9, R28, R0"),
                 ("MOVI R7, 32", "SHL R9, R28, R7", "ADD R9, R28, R0"),         # 32 son 0 bits
                 ("MOVI R7, -1", "AND R9, R28, R7", "ADD R9, R28, R0"),
                 ("", "ADDI R9, R28, 0", "ADD R9, R28, R0"),
                 ("", "ORI R9, R28, 0", "ADD R9, R28, R0"),
                 ("", "SHLI R9, R28, 0", "ADD R9, R28, R0"),
                 ("MOVI R7, 0", "MUL R9, R28, R7", "MOVI R9, 0"),
                 ("MOVI R7, 0", "AND R9, R7, R28", "MOVI R9, 0"),
                 ("", "SUB R9, R28, R28", "MOVI R9, 0"),
                 ("", "XOR R9, R28, R28", "MOVI R9, 0"),
                 ("", "ANDI R9, R28, 0", "MOVI R9, 0")]
        for setup, instruction, expected in cases:
            with self.subTest(instruction=instruction, setup=setup):
                out, stats = self.run_pass(f"{setup}\n{instruction}\nSTORE R9, R1, 0")
                self.assertIn(expected, out)
                self.assertNotIn(instruction, out)
                self.assertEqual(stats["constprop.identities"], 1)

    def test_an_identity_that_copies_a_register_to_itself_disappears(self):
        for instruction in ("ADD R28, R28, R7", "ADDI R28, R28, 0", "SHL R28, R28, R7"):
            with self.subTest(instruction=instruction):
                out, _ = self.run_pass(f"MOVI R7, 0\n{instruction}\nSTORE R28, R1, 0")
                self.assertEqual([l for l in out if l.startswith(("ADD", "SHL"))], [])

    def test_a_value_that_is_not_the_identity_is_left_alone(self):
        for setup, instruction in (("MOVI R7, 2", "MUL R9, R28, R7"), ("MOVI R7, 1", "SUB R9, R7, R28"),
                                   ("MOVI R7, 1", "SHL R9, R7, R28"), ("MOVI R7, 255", "AND R9, R28, R7")):
            with self.subTest(instruction=instruction):
                out, stats = self.run_pass(f"{setup}\n{instruction}\nSTORE R9, R1, 0")
                self.assertNotIn("constprop.identities", stats)
                self.assertNotIn("constprop.evaluated", stats)

    # -- MUL por una constante seguido de SHL por otra -------------------------------------------

    MUL_SHL = "MOVI R11, 320\nMUL R14, R11, R14\nMOVI R5, 2\nSHL R14, R14, R5\nADD R14, R14, R1\nSTORE R14, R2, 0"

    def test_a_mul_followed_by_a_shift_multiplies_by_the_shifted_constant(self):
        out, stats = self.run_pass(self.MUL_SHL)
        self.assertEqual(out[out.index("f:") + 1:],
                         ["MOVI R11, 1280", "MUL R14, R11, R14", "ADD R14, R14, R1", "STORE R14, R2, 0", "JR R31"])
        self.assertEqual(stats["constprop.fused"], 1)

    def test_it_also_works_with_the_constant_as_the_first_operand(self):
        out, _ = self.run_pass(self.MUL_SHL.replace("MUL R14, R11, R14", "MUL R14, R14, R11"))
        self.assertIn("MOVI R11, 1280", out)
        self.assertIn("MUL R14, R14, R11", out)
        self.assertFalse(any(l.startswith("SHL") for l in out))

    def test_the_constant_is_wrapped_to_32_bits(self):
        out, _ = self.run_pass(self.MUL_SHL.replace("MOVI R11, 320", "MOVI R11, 3").replace("MOVI R5, 2", "MOVI R5, 31"))
        self.assertIn("LI R11, -2147483648", out)                         # 3 << 31 = 0x80000000

    def test_the_mul_is_not_touched_if_the_constant_is_read_afterwards(self):
        out, stats = self.run_pass(self.MUL_SHL + "\nSTORE R11, R2, 4")
        self.assertIn("MOVI R11, 320", out)
        self.assertIn("SHL R14, R14, R5", out)
        self.assertNotIn("constprop.fused", stats)

    def test_the_mul_is_not_touched_if_its_result_is_read_before_the_shift(self):
        body = "MOVI R11, 320\nMUL R14, R11, R14\nSTORE R14, R2, 8\nMOVI R5, 2\nSHL R14, R14, R5\nSTORE R14, R2, 0"
        out, stats = self.run_pass(body)
        self.assertIn("SHL R14, R14, R5", out)
        self.assertNotIn("constprop.fused", stats)

    def test_the_mul_is_not_touched_if_the_shift_amount_is_unknown(self):
        out, stats = self.run_pass(self.MUL_SHL.replace("MOVI R5, 2\n", "").replace("SHL R14, R14, R5", "SHL R14, R14, R6"))
        self.assertIn("SHL R14, R14, R6", out)
        self.assertNotIn("constprop.fused", stats)

    def test_the_shift_of_another_register_is_not_fused(self):
        body = "MOVI R11, 320\nMUL R14, R11, R14\nMOVI R5, 2\nSHL R15, R14, R5\nSTORE R15, R2, 0\nSTORE R14, R2, 4"
        out, stats = self.run_pass(body)
        self.assertNotIn("constprop.fused", stats)
        self.assertIn("MOVI R11, 320", out)


class HandwrittenAsmTest(unittest.TestCase):
    """Trozos del ensamblador a mano (`t.tests/cases-cpu-gpu/race/cube/cube.inc`, con etiquetas `L.n` para que el
    filtro los trate como una sola funcion). Lo que ya esta bien escrito no debe cambiar, y las
    formas que lcc no genera pero a mano se escriben tienen que entenderse."""

    def run_pass(self, body: str):
        stats = {}
        source = ".text\n.globl f\nf:\n" + body + "\nJR R31\n"
        out = lines_of(optimize(source, ["constprop"], stats=stats))
        return out[out.index("f:") + 1:], stats                   # solo la funcion, sin la cabecera

    def test_constants_multiplied_by_a_shared_register_are_left_alone(self):
        body = ("MOVI R31, 8\nLOAD R13, R6, 12\nMUL R13, R13, R31\nLOAD R14, R6, 16\nMUL R14, R14, R31\n"
                "STORE R13, R2, 0\nSTORE R14, R2, 4")
        out, stats = self.run_pass(body)
        self.assertEqual(out[:-1], lines_of(body))
        self.assertEqual({k: v for k, v in stats.items() if v}, {})

    def test_a_row_address_with_the_shift_already_folded_is_left_alone(self):
        body = "MOVI R28, 1280\nMUL R23, R25, R28\nADD R23, R23, R5\nADD R23, R23, R2\nSTORE R23, R1, 0"
        out, stats = self.run_pass(body)
        self.assertEqual(out[:-1], lines_of(body))
        self.assertEqual({k: v for k, v in stats.items() if v}, {})

    def test_the_hand_written_cell_loop_is_left_alone(self):
        body = """MOVI R27, 5
MOVI R22, 8704
MOVI R24, 20
L.1:
BGEU R7, R22, L.2
BGEU R8, R22, L.2
ADDI R28, R8, -256
ADD R28, R28, R28
ANDI R28, R28, 0x3F00
ADDI R29, R7, -256
SHR R29, R29, R27
ANDI R29, R29, 0xFC
ADD R28, R28, R29
ADD R28, R28, R19
LOAD R29, R28, 0
STORE R29, R23, 0
L.2:
ADDI R23, R23, 32
ADDI R24, R24, -1
BNE R24, R0, L.1"""
        out, stats = self.run_pass(body)
        self.assertEqual(out[:-1], lines_of(body))
        self.assertEqual({k: v for k, v in stats.items() if v}, {})

    def test_addi_with_a_zero_is_a_copy(self):
        out, _ = self.run_pass("ADDI R29, R30, 0\nSTORE R29, R1, 0")
        self.assertIn("ADD R29, R30, R0", out)


class SharebaseTest(unittest.TestCase):
    def run_pass(self, body: str, name: str = "f"):
        stats = {}
        source = f".text\n.globl {name}\n{name}:\n" + body + ("\nEXIT\n" if name.startswith("__kernel_") else "\nJR R31\n")
        out = lines_of(optimize(source, ["sharebase"], stats=stats))
        return out[out.index(f"{name}:") + 1:], stats

    PAIRS = ("LI R12, cube_faces+4\nLOAD R12, R12, 0\nLI R11, cube_faces+20\nLOAD R11, R11, 0\n"
             "MUL R11, R12, R11\nLI R12, cube_faces+12\nLOAD R12, R12, 0\nADD R11, R11, R12\nSTORE R11, R1, 0")

    def test_the_loads_of_one_table_share_a_base_and_add_the_offset_themselves(self):
        out, stats = self.run_pass(self.PAIRS)
        self.assertEqual(out, ["LI R5, cube_faces", "LOAD R12, R5, 4", "LOAD R11, R5, 20", "MUL R11, R12, R11",
                               "LOAD R12, R5, 12", "ADD R11, R11, R12", "STORE R11, R1, 0", "JR R31"])
        self.assertEqual(stats["sharebase.groups"], 1)
        self.assertEqual(stats["sharebase.removed"], 3)

    def test_a_single_address_is_left_alone(self):
        out, stats = self.run_pass("LI R12, cube_faces+4\nLOAD R12, R12, 0\nSTORE R12, R1, 0")
        self.assertIn("LI R12, cube_faces+4", out)
        self.assertNotIn("sharebase.groups", stats)

    def test_the_existing_offset_of_the_access_is_added(self):
        body = "LI R12, t+4\nLOAD R9, R12, 8\nLI R11, t+16\nLOAD R10, R11, 0\nSTORE R9, R1, 0\nSTORE R10, R1, 4"
        out, _ = self.run_pass(body)
        self.assertIn("LOAD R9, R5, 12", out)
        self.assertIn("LOAD R10, R5, 16", out)

    def test_a_store_through_the_address_is_rewritten_too(self):
        out, _ = self.run_pass("LI R12, t+4\nSTORE R9, R12, 0\nLI R11, t+8\nSTORE R9, R11, 0")
        self.assertIn("STORE R9, R5, 4", out)
        self.assertIn("STORE R9, R5, 8", out)

    def test_two_tables_get_a_base_each(self):
        body = ("LI R12, a+4\nLOAD R9, R12, 0\nLI R11, b+4\nLOAD R10, R11, 0\n"
                "LI R12, a+8\nLOAD R13, R12, 0\nLI R11, b+8\nLOAD R14, R11, 0\n"
                "ADD R9, R9, R10\nADD R13, R13, R14\nSTORE R9, R1, 0\nSTORE R13, R1, 4")
        out, stats = self.run_pass(body)
        self.assertEqual(stats["sharebase.groups"], 2)
        self.assertEqual(sum(l.startswith("LI") for l in out), 2)

    def test_an_address_that_is_used_for_anything_else_stays(self):
        for use in ("ADD R9, R12, R1", "STORE R12, R1, 0", "STORE R12, R12, 0", "JAL R31, g"):
            with self.subTest(use=use):
                body = f"LI R12, t+4\n{use}\nLI R11, t+8\nLOAD R10, R11, 0\nSTORE R10, R1, 4"
                out, stats = self.run_pass(body)
                self.assertIn("LI R12, t+4", out)
                self.assertNotIn("sharebase.groups", stats)

    def test_an_address_that_is_still_live_at_the_end_of_the_block_stays(self):
        body = "LI R12, t+4\nLOAD R9, R12, 0\nLI R11, t+8\nLOAD R10, R11, 0\nBEQ R1, R0, L.2\nL.2:\nSTORE R12, R2, 0"
        out, stats = self.run_pass(body)
        self.assertIn("LI R12, t+4", out)
        self.assertNotIn("sharebase.groups", stats)

    def test_a_number_or_an_offset_that_does_not_fit_is_not_an_address(self):
        body = "LI R12, 100000\nLOAD R9, R12, 0\nLI R11, t+40000\nLOAD R10, R11, 0\nLI R8, t+4\nLOAD R7, R8, 0"
        out, stats = self.run_pass(body)
        self.assertIn("LI R12, 100000", out)
        self.assertIn("LI R11, t+40000", out)
        self.assertNotIn("sharebase.groups", stats)

    def test_without_a_free_register_in_the_stretch_nothing_changes(self):
        busy = "\n".join(f"ADD R{a}, R{a}, R{b}" for a, b in ((1, 2), (3, 4), (5, 6), (7, 8), (9, 10), (13, 14), (15, 15)))
        body = f"LI R12, t+4\nLOAD R12, R12, 0\n{busy}\nLI R11, t+8\nLOAD R11, R11, 0\nSTORE R11, R2, 0\nSTORE R12, R2, 4"
        out, stats = self.run_pass(body)
        self.assertIn("LI R12, t+4", out)
        self.assertNotIn("sharebase.groups", stats)

    def test_the_base_register_is_not_one_that_is_alive_around_the_stretch(self):
        out, _ = self.run_pass("MOVI R5, 7\n" + self.PAIRS + "\nSTORE R5, R2, 0")
        self.assertIn("LI R6, cube_faces", out)                 # R5 vale 7 y se lee despues

    def test_a_kernel_may_use_its_unused_preserved_registers(self):
        body = "GETTID R16\n" + self.PAIRS + "\nSTORE R16, R2, 0"
        out, stats = self.run_pass(body, name="__kernel_k")
        self.assertEqual(stats["sharebase.groups"], 1)

    def test_a_table_loaded_once_by_hand_is_left_alone(self):
        body = "LI R6, cube_faces\nLOAD R19, R6, 0\nLOAD R20, R6, 32\nLOAD R13, R6, 12\nSTORE R13, R2, 0"
        out, stats = self.run_pass(body)
        self.assertEqual(out[:-1], lines_of(body))
        self.assertNotIn("sharebase.groups", stats)


KERNEL_STACK = """GETTID R5
MOVI R6, 512
MUL R5, R5, R6
LI R30, __gpu_stack+512
ADD R30, R30, R5
ADDI R30, R30, -16
GETLWARP R14
STORE R14, R30, -4+16
BRA L.2
L.1:
LOAD R14, R30, -4+16
STORE R14, R1, 0
ADDI R14, R14, 1
STORE R14, R30, -4+16
L.2:
LOAD R14, R30, -4+16
MOVI R13, 100
BLT R14, R13, L.1
ADDI R30, R30, 16"""

LEAF_STACK = """ADDI R30, R30, -16
MOVI R14, 0
STORE R14, R30, -4+16
BRA L.2
L.1:
LOAD R14, R30, -4+16
ADDI R14, R14, 1
STORE R14, R30, -4+16
L.2:
LOAD R14, R30, -4+16
MOVI R13, 100
BLT R14, R13, L.1
LOAD R1, R30, -4+16
ADDI R30, R30, 16"""


class StackSlotsTest(unittest.TestCase):
    def run_pass(self, body: str, name: str = "f"):
        stats = {}
        end = "\nEXIT\n" if name.startswith("__kernel_") else "\nJR R31\n"
        # con `dce` detras, como en el pipeline: el pase deja las copias y la preparacion de pila que ya no se leen
        out = lines_of(optimize(f".text\n.globl {name}\n{name}:\n" + body + end, ["stackslots", "dce"], stats=stats))
        return out[out.index(f"{name}:") + 1:], stats

    def test_a_kernel_loop_counter_goes_to_a_register_and_the_stack_setup_disappears(self):
        out, stats = self.run_pass(KERNEL_STACK, "__kernel_k")
        self.assertFalse(any("R30" in l for l in out), out)                      # ni accesos ni preparacion
        self.assertFalse(any(l.startswith(("GETTID", "MUL")) for l in out), out)
        self.assertIn("ADD R31, R14, R0", out)                                   # el STORE de la fila
        self.assertIn("ADD R14, R31, R0", out)
        self.assertEqual((stats["stackslots.slots"], stats["stackslots.frames"]), (1, 1))

    def test_a_normal_function_uses_a_caller_saved_register_and_loses_only_the_frame_adjusts(self):
        out, stats = self.run_pass(LEAF_STACK)
        self.assertFalse(any("R30" in l for l in out), out)
        self.assertIn("ADD R4, R14, R0", out)                                    # R4: el primer libre
        self.assertEqual(stats["stackslots.frames"], 1)

    def test_the_whole_pipeline_cleans_up_the_copies(self):
        out = lines_of(optimize(f".text\n.globl __kernel_k\n__kernel_k:\n{KERNEL_STACK}\nEXIT\n"))
        loop = out[out.index("L.1:"):]
        self.assertFalse(any("R30" in l for l in loop), loop)
        copies = [l for l in loop if l.startswith("ADD") and l.endswith("R0")]
        self.assertEqual(copies, [], loop)       # ni la del contador: la segunda ronda de `copyprop` (tras `inline`) la quita

    def test_the_row_variables_of_the_cube_kernel_as_old_lcc_left_them(self):
        # Forma del `__kernel_cube_good` cuando lcc dejaba `y`, `cstart` y `rstep` en la pila porque las 14
        # variables del bucle interno se quedaban R16-R29. lcc ya las pone en temporales (mini.md:local), asi
        # que este .s es lo unico que mantiene probado el pase para ese patron si lcc deja de hacerlo.
        inner = "\n".join(f"ADDI R{r}, R{r}, 1" for r in range(16, 30))
        body = f"""GETTID R5
MOVI R6, 512
MUL R5, R5, R6
LI R30, __gpu_stack+512
ADD R30, R30, R5
ADDI R30, R30, -80
LI R14, __gpu_lane
LOAD R14, R14, 0
STORE R14, R30, -8+80
MOVI R14, 8
STORE R14, R30, -12+80
GETLWARP R14
STORE R14, R30, -4+80
BRA L.130
L.127:
LOAD R14, R30, -4+80
LOAD R13, R30, -8+80
ADD R26, R13, R0
BRA L.164
L.161:
{inner}
L.162:
ADDI R26, R26, 8
L.164:
MOVI R14, 160
BLT R26, R14, L.161
LOAD R14, R30, -4+80
LOAD R13, R30, -12+80
ADD R14, R14, R13
STORE R14, R30, -4+80
L.130:
LOAD R14, R30, -4+80
MOVI R13, 104
BLT R14, R13, L.127
ADDI R30, R30, 80"""
        out, stats = self.run_pass(body, "__kernel_cube_good")
        self.assertFalse(any("R30" in l for l in out), out)
        self.assertEqual((stats["stackslots.slots"], stats["stackslots.frames"]), (3, 1))
        self.assertEqual(stats["stackslots.accesses"], 9)

    def test_a_slot_that_is_only_touched_outside_loops_stays_if_it_does_not_fit_with_the_others(self):
        busy = "\n".join(f"ADDI R{r}, R{r}, 0" for r in (3, *range(5, 13), 15))
        body = ("ADDI R30, R30, -16\nSTORE R9, R30, -8+16\n" + busy + "\nMOVI R14, 0\nSTORE R14, R30, -4+16\nBRA L.2\n"
                "L.1:\nLOAD R14, R30, -4+16\nADDI R14, R14, 1\nSTORE R14, R30, -4+16\nL.2:\nLOAD R14, R30, -4+16\n"
                "MOVI R13, 100\nBLT R14, R13, L.1\nLOAD R1, R30, -8+16\nADDI R30, R30, 16")
        out, stats = self.run_pass(body)
        self.assertEqual(stats["stackslots.slots"], 1)                          # solo el del bucle: R4 es el unico libre
        self.assertIn("STORE R9, R30, -8+16", out)
        self.assertNotIn("stackslots.frames", stats)

    def test_the_hotter_slot_gets_the_only_free_register(self):
        busy = "\n".join(f"ADDI R{r}, R{r}, 0" for r in (3, *range(5, 13), 15))
        body = ("ADDI R30, R30, -16\nSTORE R9, R30, -8+16\nSTORE R9, R30, -4+16\n" + busy + "\nBRA L.2\nL.1:\n"
                "LOAD R14, R30, -4+16\nLOAD R12, R30, -4+16\nADD R14, R14, R12\nSTORE R14, R30, -4+16\n"
                "LOAD R13, R30, -8+16\nL.2:\nLOAD R14, R30, -4+16\nMOVI R13, 100\nBLT R14, R13, L.1\n"
                "LOAD R1, R30, -8+16\nADDI R30, R30, 16")
        out, stats = self.run_pass(body)
        self.assertEqual(stats["stackslots.slots"], 1)
        self.assertIn("ADD R4, R14, R0", out)                                    # la de -4: 5 accesos en el bucle contra 1
        self.assertIn("LOAD R13, R30, -8+16", out)

    def test_nothing_changes_if_the_address_of_a_slot_is_taken(self):
        for use in ("ADDI R7, R30, -4+16", "LOADB R7, R30, -3+16", "STORE R30, R1, 0", "LOAD R7, R30, -3+16"):
            with self.subTest(use=use):
                out, stats = self.run_pass(KERNEL_STACK.replace("ADDI R14, R14, 1", f"{use}\nADDI R14, R14, 1"), "__kernel_k")
                self.assertTrue(any("R30" in l for l in out), out)
                self.assertNotIn("stackslots.slots", stats)

    def test_nothing_changes_if_there_is_no_register_left(self):
        busy = "\n".join(f"ADDI R{r}, R{r}, 0" for r in (*range(1, 16), *range(16, 30), 31))
        out, stats = self.run_pass(busy + "\n" + KERNEL_STACK, "__kernel_k")
        self.assertNotIn("stackslots.slots", stats)

    def test_a_function_with_calls_is_left_alone(self):
        out, stats = self.run_pass(LEAF_STACK.replace("ADDI R14, R14, 1", "JAL R31, g\nADDI R14, R14, 1"))
        self.assertNotIn("stackslots.slots", stats)

    def test_two_paths_that_disagree_on_the_frame_leave_the_function_alone(self):
        body = ("BEQ R1, R0, L.3\nADDI R30, R30, -8\nL.3:\n" + LEAF_STACK)
        out, stats = self.run_pass(body)
        self.assertNotIn("stackslots.slots", stats)

    def test_a_slot_outside_loops_goes_too_if_everything_fits_and_the_frame_vanishes(self):
        body = LEAF_STACK.replace("ADDI R30, R30, 16", "STORE R9, R30, -8+16\nLOAD R2, R30, -8+16\nADDI R30, R30, 16")
        body = body.replace("MOVI R14, 0", "MOVI R14, 0\nSTORE R9, R30, -8+16")
        out, stats = self.run_pass(body)
        self.assertEqual(stats["stackslots.slots"], 2)
        self.assertFalse(any("R30" in l for l in out), out)

    def test_an_unused_preserved_register_can_hold_a_slot_in_a_kernel(self):
        busy = "\n".join(f"ADDI R{r}, R{r}, 0" for r in (*range(1, 16), 31, *range(17, 30)))
        out, stats = self.run_pass(busy + "\n" + KERNEL_STACK, "__kernel_k")          # solo R16 queda
        self.assertIn("ADD R16, R14, R0", out)

    def test_a_function_without_a_stack_is_untouched(self):
        out, stats = self.run_pass("ADD R9, R1, R2\nSTORE R9, R1, 0")
        self.assertEqual(out, ["ADD R9, R1, R2", "STORE R9, R1, 0", "JR R31"])
        self.assertNotIn("stackslots.slots", stats)

    def test_the_fifth_argument_is_not_a_private_stack_slot(self):
        out, stats = self.run_pass("LOAD R10, R30, 16\nADD R1, R1, R10")
        self.assertIn("LOAD R10, R30, 16", out)
        self.assertNotIn("stackslots.slots", stats)

    def test_a_fifth_argument_after_allocating_a_frame_is_not_promoted(self):
        body = "ADDI R30, R30, -32\nLOAD R10, R30, 48\nADD R1, R1, R10\nADDI R30, R30, 32"
        out, stats = self.run_pass(body)
        self.assertIn("LOAD R10, R30, 48", out)
        self.assertNotIn("stackslots.slots", stats)


def stack_program(rng: random.Random) -> str:
    """Un bucle que lleva un contador y varios acumuladores en la pila (a veces tambien uno fuera del bucle),
    con registros ocupados al azar para variar cuantos huecos caben. Los resultados quedan en R16..R20."""
    slots = rng.randint(1, 4)
    lines = ["ADDI R30, R30, -32"]
    lines += [f"MOVI R5, {rng.randint(0, 50)}\nSTORE R5, R30, {4 * s}" for s in range(slots)]
    lines += [f"MOVI R{r}, 0" for r in range(17, 21)]
    lines += [f"ADDI R{r}, R{r}, 0" for r in rng.sample(range(7, 16), rng.randint(0, 9))]     # ocupa registros
    lines += ["BRA L.2", "L.1:"]
    for s in range(1, slots):
        lines += [f"LOAD R6, R30, {4 * s}", f"ADDI R6, R6, {rng.randint(1, 5)}", f"STORE R6, R30, {4 * s}",
                  f"LOAD R6, R30, {4 * s}", f"ADD R{16 + s}, R{16 + s}, R6"]
    lines += ["LOAD R5, R30, 0", "ADDI R5, R5, 1", "STORE R5, R30, 0", "L.2:", "LOAD R5, R30, 0",
              f"MOVI R8, {rng.randint(1, 20)}", "BLT R5, R8, L.1"]
    lines += [f"LOAD R{16 + s}, R30, {4 * s}" if s == 0 else f"LOAD R20, R30, {4 * s}" for s in range(slots)]
    lines += ["ADDI R30, R30, 32", "HALT"]
    return ".text\n.globl f\nf:\n" + "\n".join(lines) + "\n"


class StackSlotsSemanticsTest(unittest.TestCase):
    def test_programs_give_the_same_registers_before_and_after(self):
        promoted = 0
        for seed in range(200):
            source = stack_program(random.Random(seed))
            stats: dict = {}
            alone = optimize(source, ["stackslots"], stats=stats)
            promoted += stats.get("stackslots.slots", 0)
            expected = final_registers(source, 0)
            with self.subTest(seed=seed):
                self.assertEqual(final_registers(alone, 0), expected, source + "\n---\n" + alone)
                everything = optimize(source)
                self.assertEqual(final_registers(everything, 0), expected, source + "\n---\n" + everything)
        self.assertGreater(promoted, 0, "el generador nunca ejercita el pase")


def table_program(rng: random.Random) -> str:
    """Cargas desde una tabla (`L.9`, tras el `HALT`) por direcciones `L.9+K` repartidas con calculos en
    medio. Los resultados quedan en R16..R25."""
    lines = []
    for n in range(10):
        address, base = rng.randrange(0, 15) * 4, rng.choice((8, 9, 10, 11, 12, 13))
        lines += [f"LI R{base}, L.9+{address}", f"LOAD R{16 + n}, R{base}, {rng.choice((0, 4, 8))}"]
        if rng.random() < 0.4:
            lines.append(f"ADD R{16 + n}, R{16 + n}, R{rng.choice((16, 17, 18))}")
        if rng.random() < 0.2:
            lines.append(f"MOVI R{rng.choice((5, 6, 7))}, {rng.randint(0, 99)}")
    table = ", ".join(str(rng.randint(0, 1000)) for _ in range(32))
    return ".text\n.globl f\nf:\n" + "\n".join(lines) + f"\nHALT\nL.9:\n.word {table}\n"


class SharebaseSemanticsTest(unittest.TestCase):
    def test_programs_read_the_same_values_before_and_after(self):
        groups = 0
        for seed in range(200):
            source = table_program(random.Random(seed))
            stats: dict = {}
            optimized = optimize(source, ["sharebase"], stats=stats)
            groups += stats.get("sharebase.groups", 0)
            with self.subTest(seed=seed):
                self.assertEqual(final_registers(optimized, 0), final_registers(source, 0), source + "\n---\n" + optimized)
        self.assertGreater(groups, 0, "el generador nunca ejercita el pase")


POOL = [0, 1, 2, 3, 7, 31, 32, 33, 255, 256, 320, 1280, 32767, -32768, 65535, 65536, 100000,
        -1, -2, 2**31 - 1, -2**31]
R3_OPS = ["ADD", "SUB", "MUL", "AND", "OR", "XOR", "SHL", "SHR", "SAR", "SLT", "SLTU"]


def random_program(rng: random.Random) -> str:
    """Instrucciones de calculo al azar entre constantes (R5..R7), un registro desconocido (R1) y R0.
    Los resultados quedan en R16..R25, que `HALT` da por leidos."""
    values = {r: rng.choice(POOL) for r in (5, 6, 7)}
    lines = [f"LI R{r}, {value}" for r, value in values.items()]
    sources = ["R0", "R1", "R1", "R5", "R6", "R7"]
    for n in range(10):
        dest = f"R{16 + n}"
        kind = rng.random()
        if kind < 0.10:
            r = rng.choice((5, 6, 7))                        # recarga una constante, a veces la misma
            values[r] = values[r] if rng.random() < 0.5 else rng.choice(POOL)
            lines.append(f"LI R{r}, {values[r]}")
        if kind < 0.20:
            k, s = rng.choice((5, 6, 7)), rng.choice((5, 6, 7))
            lines += [f"MUL {dest}, {rng.choice([x for x in sources if x != dest])}, R{k}", f"SHL {dest}, {dest}, R{s}"]
        elif kind < 0.65:
            lines.append(f"{rng.choice(R3_OPS)} {dest}, {rng.choice(sources)}, {rng.choice(sources)}")
        else:
            op = rng.choice(["ADDI", "ANDI", "ORI", "XORI", "SHLI", "SHRI", "SARI"])
            imm = {"ADDI": rng.randint(-32768, 32767), "ANDI": rng.randint(0, 65535),
                   "ORI": rng.choice((0, rng.randint(0, 65535))), "XORI": rng.randint(0, 65535)}.get(op, rng.choice((0, rng.randint(0, 31))))
            lines.append(f"{op} {dest}, {rng.choice(sources)}, {imm}")
        sources.append(dest)
    return ".text\n.globl f\nf:\n" + "\n".join(lines) + "\nHALT\n"


def final_registers(source: str, r1: int) -> list[int]:
    cpu = CPU(memory_size=1 << 16)
    cpu.load_program(assemble_bytes(source))
    cpu.regs[1] = r1 & 0xFFFFFFFF
    cpu.regs[30] = 0x8000                                  # la pila, para los programas que la usan
    cpu.run(10_000)
    return cpu.regs[16:26]


class ConstPropSemanticsTest(unittest.TestCase):
    def test_programs_give_the_same_registers_before_and_after(self):
        """Programas de calculo al azar, ejecutados en el simulador de la CPU con y sin el pase: el
        resultado de la maquina, no el texto."""
        totals: dict[str, int] = {}
        for seed in range(400):
            rng = random.Random(seed)
            source = random_program(rng)
            stats: dict = {}
            optimized = optimize(source, ["constprop"], stats=stats)
            for key, value in stats.items():
                totals[key] = totals.get(key, 0) + value
            r1 = rng.choice(POOL)
            with self.subTest(seed=seed):
                self.assertEqual(final_registers(optimized, r1), final_registers(source, r1), source + "\n---\n" + optimized)
        for key in ("constprop.evaluated", "constprop.identities", "constprop.fused", "constprop.redundant"):
            self.assertGreater(totals.get(key, 0), 0, f"el generador nunca ejercita {key}: {totals}")


class DceTest(unittest.TestCase):
    def test_it_is_an_independent_pass_and_keeps_effects_and_the_return_value(self):
        source = ".text\n.globl f\nf:\nMOVI R8, 5\nLOAD R9, R2, 0\nADD R1, R7, R0\nJR R31\n"
        stats = {}
        out = lines_of(optimize(source, ["dce"], stats=stats))
        self.assertNotIn("MOVI R8, 5", out)
        self.assertIn("LOAD R9, R2, 0", out)
        self.assertIn("ADD R1, R7, R0", out)
        self.assertEqual(stats["dce.removed"], 1)

    def test_a_write_to_a_preserved_register_is_dead_before_exit_but_not_before_a_return_or_halt(self):
        # el hilo de un kernel desaparece en EXIT: nadie lee R16..R29 despues (la copia a `texel` de la rotacion)
        for end, kept in (("EXIT", False), ("JR R31", True), ("HALT", True)):
            with self.subTest(end=end):
                source = f".text\n.globl f\nf:\nLOAD R11, R2, 0\nADD R28, R11, R0\nSTORE R11, R3, 0\n{end}\n"
                out = lines_of(optimize(source, ["dce"]))
                self.assertEqual("ADD R28, R11, R0" in out, kept, out)

    def test_halt_keeps_the_result_in_r1_and_r2(self):
        # el arranque de los tests de u.lcc (`_start`, en el mismo .s): `inline` expande `main` y su
        # `MOVI R1, 7` llega justo antes del HALT. Quien para la CPU lee el resultado en R1 (R1:R2 si es de
        # 64 bits); sin contarlos como leidos, dce lo borraba y los tests daban 0
        source = ".text\n.globl f\nf:\nMOVI R1, 7\nMOVI R2, 1\nMOVI R3, 9\nHALT\n"
        out = lines_of(optimize(source, ["dce"]))
        self.assertIn("MOVI R1, 7", out)
        self.assertIn("MOVI R2, 1", out)
        self.assertNotIn("MOVI R3, 9", out)

    def test_exit_keeps_the_stack_pointer_alive(self):
        source = ".text\n.globl f\nf:\nADDI R30, R30, -16\nEXIT\n"
        self.assertIn("ADDI R30, R30, -16", lines_of(optimize(source, ["dce"])))


class LeafCallTest(unittest.TestCase):
    """`; @miniopt leafcall NOMBRE`: el runtime de float escrito a mano (u.lcc/runtime/softfloat_mini.s) solo
    toca R1-R6, y mini-lcc deja vivos sus temporales R7-R15 a traves de la llamada. Sin el hecho, un `JAL` los
    destruye y lo que se calculo antes en ellos estaria muerto. Cada prueba usa su nombre: los hechos son
    globales (el runtime es uno para todas las unidades)."""

    CALLER = ".text\n.globl f\nf:\nADDI R9, R2, 5\nJAL R31, {name}\nADD R1, R1, R9\nJR R31\n"

    def test_a_temporary_lives_across_a_leaf_call(self):
        source = "; @miniopt leafcall __leaf_kept\n" + self.CALLER.format(name="__leaf_kept")
        self.assertIn("ADDI R9, R2, 5", lines_of(optimize(source, ["dce"])))

    def test_without_the_fact_a_call_destroys_the_temporaries(self):
        source = self.CALLER.format(name="__not_declared")
        self.assertNotIn("ADDI R9, R2, 5", lines_of(optimize(source, ["dce"])))

    def test_the_hand_written_routine_is_left_alone(self):
        # Etiquetas internas `__sfa.*` (de bloque, no funciones), un valor en R5 que cruza un salto y una entrada
        # que solo prepara R6 y salta a otro bloque: el modelo C borraria el ADDI R6 y partiria la funcion.
        hand = ("ADDI R5, R0, 3\n__sfa.t.loop:\nSHLI R1, R1, 1\nADDI R5, R5, -1\nBNE R5, R0, __sfa.t.loop\n"
                "ADD R1, R1, R6\nJR R31")
        source = ("; @miniopt leafcall __hand_t\n; @miniopt leafcall __hand_entry\n"
                  ".text\n.globl __hand_entry\n__hand_entry:\nADDI R6, R0, 2\nBRA __hand_t\n"
                  ".text\n.globl __hand_t\n__hand_t:\n" + hand + "\n")
        out = lines_of(optimize(source, list(DEFAULT_PASSES)))
        start = out.index("__hand_t:") + 1
        self.assertEqual(out[start:start + len(lines_of(hand))], lines_of(hand))
        self.assertIn("ADDI R6, R0, 2", out)


class BranchesTest(unittest.TestCase):
    def run_pass(self, body: str):
        stats = {}
        source = ".text\n.globl f\nf:\n" + body + "\nJR R31\n"
        return lines_of(optimize(source, ["branches"], stats=stats)), stats

    def test_identical_operands_make_the_result_known(self):
        out, stats = self.run_pass("BEQ R7, R7, L.1\nL.1:\nBNE R8, R8, L.2\nL.2:")
        self.assertIn("BRA L.1", out)
        self.assertNotIn("BNE R8, R8, L.2", out)
        self.assertEqual(stats["branches.taken"], 1)
        self.assertEqual(stats["branches.removed"], 1)

    def test_signed_and_unsigned_comparisons_are_distinct(self):
        out, stats = self.run_pass(
            "MOVI R7, -1\nMOVI R8, 1\nBLT R7, R8, L.1\nL.1:\nBLTU R7, R8, L.2\nL.2:"
        )
        self.assertIn("BRA L.1", out)
        self.assertNotIn("BLTU R7, R8, L.2", out)
        self.assertEqual(stats["branches.taken"], 1)
        self.assertEqual(stats["branches.removed"], 1)


class InvertTest(unittest.TestCase):
    def run_pass(self, body: str, pass_name: str = "invert"):
        stats: dict = {}
        source = ".text\n.globl f\nf:\n" + body + "\nJR R31\n"
        return lines_of(optimize(source, [pass_name], stats=stats)), stats

    def test_a_branch_over_a_jump_becomes_the_opposite_branch(self):
        for op, opposite in (("BEQ", "BNE"), ("BNE", "BEQ"), ("BLT", "BGE"),
                             ("BGE", "BLT"), ("BLTU", "BGEU"), ("BGEU", "BLTU")):
            with self.subTest(op=op):
                out, stats = self.run_pass(f"{op} R7, R8, L.1\nBRA L.2\nL.1:\nMOVI R1, 1\nL.2:")
                self.assertIn(f"{opposite} R7, R8, L.2", out)
                self.assertNotIn("BRA L.2", out)
                self.assertNotIn(f"{op} R7, R8, L.1", out)
                self.assertEqual(stats["invert.inverted"], 1)

    def test_the_skipped_label_stays_for_other_references(self):
        out, _ = self.run_pass("BEQ R7, R8, L.1\nBRA L.2\nL.1:\nMOVI R1, 1\nBNE R9, R0, L.1\nL.2:")
        self.assertIn("L.1:", out)
        self.assertIn("BNE R9, R0, L.1", out)

    def test_other_labels_between_are_fine_as_long_as_the_skipped_one_follows_the_jump(self):
        out, stats = self.run_pass("BEQ R7, R8, L.1\nBRA L.2\nL.3:\nL.1:\nMOVI R1, 1\nL.2:")
        self.assertIn("BNE R7, R8, L.2", out)
        self.assertEqual(stats["invert.inverted"], 1)

    def test_a_label_between_the_branch_and_the_jump_makes_the_jump_reachable_on_its_own(self):
        out, stats = self.run_pass("BEQ R7, R8, L.1\nL.3:\nBRA L.2\nL.1:\nMOVI R1, 1\nL.2:")
        self.assertIn("BRA L.2", out)
        self.assertNotIn("invert.inverted", stats)

    def test_a_branch_that_does_not_skip_the_jump_is_left_alone(self):
        out, stats = self.run_pass("BEQ R7, R8, L.4\nBRA L.2\nL.1:\nMOVI R1, 1\nL.2:\nL.4:")
        self.assertIn("BEQ R7, R8, L.4", out)
        self.assertNotIn("invert.inverted", stats)

    def test_a_jump_to_where_it_falls_is_left_to_the_jumps_pass(self):
        out, stats = self.run_pass("BEQ R7, R8, L.1\nBRA L.1\nL.1:\nMOVI R1, 1")
        self.assertIn("BEQ R7, R8, L.1", out)
        self.assertNotIn("invert.inverted", stats)

    def test_a_target_outside_the_function_is_not_inverted(self):
        out, stats = self.run_pass("BEQ R7, R8, L.1\nBRA elsewhere\nL.1:\nMOVI R1, 1")
        self.assertIn("BRA elsewhere", out)
        self.assertNotIn("invert.inverted", stats)

    def test_a_function_too_big_for_a_16_bit_branch_is_not_inverted(self):
        body = "BEQ R7, R8, L.1\nBRA L.2\nL.1:\n" + "ADDI R1, R1, 1\n" * 33000 + "L.2:"
        out, stats = self.run_pass(body)
        self.assertIn("BRA L.2", out)
        self.assertNotIn("invert.inverted", stats)

    def test_it_runs_by_default_and_before_ssy(self):
        from tools.mini_opt import DEFAULT_PASSES
        self.assertIn("invert", DEFAULT_PASSES)
        self.assertLess(DEFAULT_PASSES.index("invert"), DEFAULT_PASSES.index("ssy"))

    def test_programs_give_the_same_registers_before_and_after(self):
        """Ramas sobre un `BRA` entre valores al azar, ejecutadas en el simulador con y sin el pase."""
        inverted = 0
        for seed in range(200):
            rng = random.Random(seed)
            lines = []
            for n in range(6):
                op = rng.choice(sorted(("BEQ", "BNE", "BLT", "BGE", "BLTU", "BGEU")))
                a, b = rng.choice((0, 5, 6, 7)), rng.choice((0, 5, 6, 7))
                lines += [f"{op} R{a}, R{b}, L.{2 * n + 1}", f"BRA L.{2 * n + 2}", f"L.{2 * n + 1}:",
                          f"ADDI R{16 + n}, R{16 + n}, {rng.randint(1, 9)}", f"L.{2 * n + 2}:",
                          f"ADDI R{16 + n}, R{16 + n}, {rng.randint(10, 99)}"]
            init = [f"LI R{r}, {rng.choice(POOL)}" for r in (5, 6, 7)]
            source = ".text\n.globl f\nf:\n" + "\n".join(init + lines) + "\nHALT\n"
            stats: dict = {}
            optimized = optimize(source, ["invert"], stats=stats)
            inverted += stats.get("invert.inverted", 0)
            with self.subTest(seed=seed):
                self.assertEqual(final_registers(optimized, 0), final_registers(source, 0), source + "\n---\n" + optimized)
        self.assertGreater(inverted, 0, "el generador nunca ejercita el pase")


def boolean_block(op: str, a: str, b: str, dest: str, first: int, second: int, base: int = 1,
                  zero: str = "ADD {d}, R0, R0") -> str:
    """`Bcc a,b,Lf ; MOVI dest,first ; BRA Le ; Lf: ; dest = second ; Le:` como lo escribe lcc."""
    def load(value: int) -> str:
        return zero.format(d=dest) if value == 0 else f"MOVI {dest}, {value}"
    return (f"{op} {a}, {b}, L.{base}\n{load(first)}\nBRA L.{base + 1}\nL.{base}:\n{load(second)}\nL.{base + 1}:")


class BooleanTest(unittest.TestCase):
    def run_pass(self, body: str):
        stats: dict = {}
        source = ".text\n.globl f\nf:\n" + body + "\nJR R31\n"
        return lines_of(optimize(source, ["boolean"], stats=stats)), stats

    def test_each_comparison_becomes_the_shortest_sequence(self):
        slt, sltu, xori = "SLT R7, R8, R9", "SLTU R7, R8, R9", "XORI R7, R7, 1"
        ne = ["SUB R7, R8, R9", "SLTU R7, R0, R7"]               # a != b
        cases = {                                                 # (rama, valor que carga al tomarse)
            ("BLT", 1): [slt], ("BLT", 0): [slt, xori],
            ("BGE", 1): [slt, xori], ("BGE", 0): [slt],
            ("BLTU", 1): [sltu], ("BLTU", 0): [sltu, xori],
            ("BGEU", 1): [sltu, xori], ("BGEU", 0): [sltu],
            ("BNE", 1): ne, ("BNE", 0): ne + [xori],
            ("BEQ", 1): ne + [xori], ("BEQ", 0): ne,
        }
        for (op, taken), expected in cases.items():
            with self.subTest(op=op, taken=taken):
                out, stats = self.run_pass(boolean_block(op, "R8", "R9", "R7", 1 - taken, taken))
                out = out[3:]                                     # sin `.text`, `.globl` ni `f:`
                self.assertEqual(out[:len(expected)], expected)
                self.assertEqual(stats["boolean.converted"], 1)
                self.assertNotIn("BRA L.2", out)
                self.assertNotIn("L.1:", out)
                self.assertIn("L.2:", out)

    def test_a_gpu_kernel_is_left_alone_because_the_gpu_has_no_compare_extension(self):
        source = (".text\n.globl __kernel_k\n__kernel_k:\n" + boolean_block("BNE", "R8", "R9", "R7", 0, 1)
                  + "\nJR R31\n")
        stats: dict = {}
        out = optimize(source, ["boolean"], stats=stats)
        self.assertEqual(out, source)
        self.assertEqual(stats.get("boolean.converted", 0), 0)

    def test_a_zero_operand_skips_the_subtraction(self):
        out, _ = self.run_pass(boolean_block("BNE", "R8", "R0", "R7", 0, 1))
        self.assertEqual(out[3], "SLTU R7, R0, R8")
        self.assertNotIn("SUB R7, R8, R0", out)

    def test_the_other_ways_of_writing_a_zero_are_accepted(self):
        for zero in ("MOVI {d}, 0", "ADDI {d}, R0, 0"):
            with self.subTest(zero=zero):
                out, stats = self.run_pass(boolean_block("BLT", "R8", "R9", "R7", 1, 0, zero=zero))
                self.assertEqual(stats["boolean.converted"], 1)
                self.assertEqual(out[3], "SLT R7, R8, R9")

    def test_it_is_left_alone_when_something_else_jumps_to_the_false_label(self):
        out, stats = self.run_pass(boolean_block("BLT", "R8", "R9", "R7", 1, 0) + "\nBEQ R3, R4, L.1")
        self.assertNotIn("boolean.converted", stats)
        self.assertIn("BLT R8, R9, L.1", out)

    def test_other_jumps_to_the_end_label_are_fine(self):
        out, stats = self.run_pass("BEQ R3, R4, L.2\n" + boolean_block("BLT", "R8", "R9", "R7", 1, 0))
        self.assertEqual(stats["boolean.converted"], 1)
        self.assertIn("BEQ R3, R4, L.2", out)
        self.assertIn("L.2:", out)

    def test_it_needs_two_different_values_in_the_same_register(self):
        for first, second, dest_second in ((1, 1, "R7"), (0, 0, "R7"), (1, 0, "R10")):
            with self.subTest(first=first, second=second, dest=dest_second):
                body = (f"BLT R8, R9, L.1\nMOVI R7, {first}\nBRA L.2\nL.1:\n"
                        f"MOVI {dest_second}, {second}\nL.2:")
                _, stats = self.run_pass(body)
                self.assertNotIn("boolean.converted", stats)

    def test_other_values_than_zero_and_one_are_left_alone(self):
        _, stats = self.run_pass("BLT R8, R9, L.1\nMOVI R7, 5\nBRA L.2\nL.1:\nMOVI R7, 0\nL.2:")
        self.assertNotIn("boolean.converted", stats)

    def test_it_runs_by_default_before_constprop(self):
        from tools.mini_opt import DEFAULT_PASSES
        self.assertLess(DEFAULT_PASSES.index("boolean"), DEFAULT_PASSES.index("constprop"))

    def test_programs_give_the_same_registers_before_and_after(self):
        """Todas las comparaciones, con el destino a veces igual a un operando, en el simulador."""
        converted = 0
        for seed in range(300):
            rng = random.Random(seed)
            lines = [f"LI R{r}, {rng.choice(POOL)}" for r in range(16, 20)]
            for n in range(6):
                dest = f"R{rng.randrange(16, 24)}"
                operands = [f"R{rng.randrange(16, 20)}" for _ in range(2)]
                if rng.random() < 0.2:
                    operands[rng.randrange(2)] = "R0"
                first = rng.randrange(2)
                lines.append(boolean_block(rng.choice(("BEQ", "BNE", "BLT", "BGE", "BLTU", "BGEU")),
                                           operands[0], operands[1], dest, first, 1 - first, base=2 * n + 1))
            source = ".text\n.globl f\nf:\n" + "\n".join(lines) + "\nHALT\n"
            stats: dict = {}
            optimized = optimize(source, ["boolean"], stats=stats)
            converted += stats.get("boolean.converted", 0)
            with self.subTest(seed=seed):
                self.assertEqual(final_registers(optimized, 0), final_registers(source, 0), source + "\n---\n" + optimized)
        self.assertGreater(converted, 0, "el generador nunca ejercita el pase")


class DeadSavesTest(unittest.TestCase):
    PROLOGUE = "ADDI R30, R30, -32\nSTORE R27, R30, 16\nSTORE R28, R30, 20\nSTORE R31, R30, 28\n"
    EPILOGUE = "LOAD R27, R30, 16\nLOAD R28, R30, 20\nLOAD R31, R30, 28\nADDI R30, R30, 32\nJR R31\n"

    def run_pass(self, body: str, prologue: str = PROLOGUE, epilogue: str = EPILOGUE, name: str = "f"):
        stats: dict = {}
        source = f".text\n.globl {name}\n{name}:\n" + prologue + body + "\n" + epilogue
        return lines_of(optimize(source, ["deadsaves"], stats=stats)), stats

    def test_a_register_the_function_never_touches_loses_its_save_and_restore(self):
        out, stats = self.run_pass("ADDI R27, R1, 1\nADD R1, R27, R0")       # R28 no se usa
        self.assertNotIn("STORE R28, R30, 20", out)
        self.assertNotIn("LOAD R28, R30, 20", out)
        self.assertIn("STORE R27, R30, 16", out)
        self.assertIn("LOAD R27, R30, 16", out)
        self.assertEqual(stats["deadsaves.registers"], 1)

    def test_every_restore_goes_when_there_are_several_epilogues(self):
        body = "BEQ R1, R0, L.1\nADDI R27, R1, 1\n" + self.EPILOGUE + "L.1:\nADDI R27, R1, 2"
        out, _ = self.run_pass(body)
        self.assertNotIn("LOAD R28, R30, 20", out)
        self.assertEqual(out.count("LOAD R27, R30, 16"), 2)

    def test_a_register_that_is_written_or_read_keeps_its_save(self):
        for use in ("ADDI R28, R1, 1", "ADD R1, R28, R0", "STORE R28, R2, 0", "BEQ R28, R0, L.1\nL.1:",
                    "JALR R31, R28"):
            with self.subTest(use=use):
                out, stats = self.run_pass("ADDI R27, R1, 1\n" + use)
                self.assertIn("STORE R28, R30, 20", out)
                self.assertIn("LOAD R28, R30, 20", out)

    def test_returning_reads_the_register_by_convention_and_does_not_count_as_a_use(self):
        out, stats = self.run_pass("ADDI R27, R1, 1")
        self.assertNotIn("STORE R28, R30, 20", out)

    def test_a_call_does_not_make_a_preserved_register_used(self):
        out, stats = self.run_pass("ADDI R27, R1, 1\nJAL R31, g")
        self.assertNotIn("STORE R28, R30, 20", out)

    def test_the_link_register_and_the_frame_adjust_are_left_alone(self):
        out, _ = self.run_pass("ADDI R27, R1, 1")
        self.assertIn("STORE R31, R30, 28", out)
        self.assertIn("LOAD R31, R30, 28", out)
        self.assertIn("ADDI R30, R30, -32", out)
        self.assertIn("ADDI R30, R30, 32", out)

    def test_a_slot_reused_for_something_else_or_addressed_is_kept(self):
        for body in ("LOAD R5, R30, 20", "STORE R5, R30, 20", "ADDI R5, R30, 20"):
            with self.subTest(body=body):
                out, _ = self.run_pass("ADDI R27, R1, 1\n" + body)
                self.assertIn("STORE R28, R30, 20", out)

    def test_a_symbolic_stack_offset_makes_the_function_untouched(self):
        out, _ = self.run_pass("ADDI R27, R1, 1\nLOAD R5, R30, here")
        self.assertIn("STORE R28, R30, 20", out)

    def test_private_abi_helpers_are_not_touched(self):
        out, _ = self.run_pass("ADDI R27, R1, 1", name="__mini_helper")
        self.assertIn("STORE R28, R30, 20", out)

    def test_it_runs_by_default_before_tailcalls(self):
        from tools.mini_opt import DEFAULT_PASSES
        self.assertLess(DEFAULT_PASSES.index("deadsaves"), DEFAULT_PASSES.index("tailcalls"))

    def test_the_callers_register_survives_the_call(self):
        """El llamador guarda un valor en R20; `f` salvaba R20 sin usarlo. Sin guardado, R20 sigue intacto,
        y R21, que `f` si usa, se restaura."""
        source = (".text\n.globl main\nmain:\nLI R20, 77\nLI R21, 5\nJAL R31, f\n"
                  "ADD R16, R20, R0\nADD R17, R21, R0\nADD R18, R22, R0\nHALT\n"
                  ".globl f\nf:\nADDI R30, R30, -16\nSTORE R20, R30, 0\nSTORE R21, R30, 4\nSTORE R22, R30, 8\n"
                  "STORE R31, R30, 12\nMOVI R21, 9\nADD R1, R21, R0\n"
                  "LOAD R20, R30, 0\nLOAD R21, R30, 4\nLOAD R22, R30, 8\nLOAD R31, R30, 12\n"
                  "ADDI R30, R30, 16\nJR R31\n")
        stats: dict = {}
        optimized = optimize(source, ["deadsaves"], stats=stats)
        self.assertEqual(stats["deadsaves.registers"], 2)                    # R20 y R22
        self.assertEqual(final_registers(optimized, 0), final_registers(source, 0), optimized)
        self.assertEqual(final_registers(optimized, 0)[:3], [77, 5, 0])      # R16, R17, R18

    def test_programs_give_the_same_registers_before_and_after(self):
        """Funciones al azar que usan algunos de R16..R25 y llaman a otras: los valores del llamador sobreviven."""
        removed = 0
        for seed in range(200):
            rng = random.Random(seed)
            registers = list(range(16, 26))
            callee_uses = rng.sample(registers, rng.randrange(0, 5))
            saves = rng.sample(registers, rng.randrange(1, 7))
            lines = [f"LI R{r}, {rng.randrange(1, 1000)}" for r in registers]
            lines += ["JAL R31, f", "HALT", ".globl f", "f:", f"ADDI R30, R30, {-4 * (len(saves) + 1)}"]
            lines += [f"STORE R{r}, R30, {4 * n}" for n, r in enumerate(saves)]
            lines += [f"STORE R31, R30, {4 * len(saves)}"]
            lines += [f"ADDI R{r}, R{r}, {rng.randrange(1, 9)}" for r in callee_uses if r in saves]
            lines += [f"LOAD R{r}, R30, {4 * n}" for n, r in enumerate(saves)]
            lines += [f"LOAD R31, R30, {4 * len(saves)}", f"ADDI R30, R30, {4 * (len(saves) + 1)}", "JR R31"]
            source = ".text\n.globl main\nmain:\n" + "\n".join(lines) + "\n"
            stats: dict = {}
            optimized = optimize(source, ["deadsaves"], stats=stats)
            removed += stats.get("deadsaves.registers", 0)
            with self.subTest(seed=seed):
                self.assertEqual(final_registers(optimized, 0), final_registers(source, 0), source + "\n---\n" + optimized)
        self.assertGreater(removed, 0, "el generador nunca ejercita el pase")


def stack_run(source: str):
    """Registros R16..R25 y los 128 bytes de la pila al terminar: lo que ve el programa, no el texto."""
    cpu = CPU(memory_size=1 << 16)
    cpu.load_program(assemble_bytes(source))
    cpu.regs[30] = 0x8000
    cpu.run(10_000)
    return cpu.regs[16:26], bytes(cpu.memory[0x8000:0x8080])


class ForwardTest(unittest.TestCase):
    def run_pass(self, body: str, name: str = "f", frame: int = 32):
        stats: dict = {}
        source = (f".text\n.globl {name}\n{name}:\nADDI R30, R30, -{frame}\n" + body
                  + f"\nADDI R30, R30, {frame}\nJR R31\n")
        return lines_of(optimize(source, ["forward"], stats=stats))[3:], stats

    def test_a_reload_of_the_register_just_stored_is_removed(self):
        out, stats = self.run_pass("STORE R1, R30, 40\nLOAD R1, R30, 40\nADDI R2, R1, 1")
        self.assertEqual(out[:3], ["ADDI R30, R30, -32", "STORE R1, R30, 40", "ADDI R2, R1, 1"])
        self.assertEqual(stats["forward.removed"], 1)

    def test_a_load_into_another_register_becomes_a_copy(self):
        out, stats = self.run_pass("STORE R1, R30, 40\nLOAD R5, R30, 40")
        self.assertIn("ADD R5, R1, R0", out)
        self.assertNotIn("LOAD R5, R30, 40", out)
        self.assertEqual(stats["forward.copied"], 1)

    def test_storing_zero_gives_a_zero_copy(self):
        out, _ = self.run_pass("STORE R0, R30, 40\nLOAD R5, R30, 40")
        self.assertIn("ADD R5, R0, R0", out)

    def test_a_second_load_of_the_same_slot_copies_the_first(self):
        out, _ = self.run_pass("LOAD R5, R30, 40\nLOAD R6, R30, 40")
        self.assertIn("LOAD R5, R30, 40", out)
        self.assertIn("ADD R6, R5, R0", out)

    def test_an_offset_written_as_an_expression_is_understood(self):
        out, _ = self.run_pass("STORE R1, R30, 8+32\nLOAD R5, R30, 40")
        self.assertIn("ADD R5, R1, R0", out)

    def test_it_is_left_alone_when_the_register_was_rewritten_in_between(self):
        for rewrite in ("ADDI R1, R1, 1", "MOVI R1, 7", "LOAD R1, R2, 0"):
            with self.subTest(rewrite=rewrite):
                out, stats = self.run_pass(f"STORE R1, R30, 40\n{rewrite}\nLOAD R5, R30, 40")
                self.assertIn("LOAD R5, R30, 40", out)
                self.assertNotIn("forward.copied", stats)

    def test_a_call_in_between_makes_it_forget_everything(self):
        out, _ = self.run_pass("STORE R20, R30, 40\nJAL R31, g\nLOAD R5, R30, 40")
        self.assertIn("LOAD R5, R30, 40", out)

    def test_a_newer_store_replaces_the_register_that_holds_the_slot(self):
        out, _ = self.run_pass("STORE R1, R30, 40\nSTORE R2, R30, 40\nLOAD R5, R30, 40")
        self.assertIn("ADD R5, R2, R0", out)

    def test_a_narrow_store_over_the_word_makes_it_forget(self):
        for store in ("STOREB R2, R30, 41", "STOREH R2, R30, 42"):
            with self.subTest(store=store):
                out, _ = self.run_pass(f"STORE R1, R30, 40\n{store}\nLOAD R5, R30, 40")
                self.assertIn("LOAD R5, R30, 40", out)

    def test_a_store_to_another_slot_does_not_matter(self):
        out, _ = self.run_pass("STORE R1, R30, 40\nSTORE R2, R30, 44\nLOAD R5, R30, 40")
        self.assertIn("ADD R5, R1, R0", out)

    def test_a_symbolic_stack_offset_makes_it_forget(self):
        out, _ = self.run_pass("STORE R1, R30, 40\nSTORE R2, R30, here\nLOAD R5, R30, 40")
        self.assertIn("LOAD R5, R30, 40", out)

    def test_a_pointer_store_only_forgets_slots_at_or_above_the_lowest_frame_address(self):
        body = ("ADDI R9, R30, 24\nSTORE R1, R30, 16\nSTORE R2, R30, 40\nSTORE R3, R9, 0\n"
                "LOAD R5, R30, 16\nLOAD R6, R30, 40")
        out, _ = self.run_pass(body)
        self.assertIn("ADD R5, R1, R0", out)                  # por debajo de 24: nadie lo alcanza
        self.assertIn("LOAD R6, R30, 40", out)                # por encima: puede haberse pisado

    def test_a_pointer_store_is_harmless_when_no_frame_address_is_computed(self):
        out, _ = self.run_pass("STORE R1, R30, 40\nSTORE R3, R9, 0\nLOAD R5, R30, 40")
        self.assertIn("ADD R5, R1, R0", out)

    def test_using_the_stack_pointer_in_an_unfollowed_way_forgets_on_pointer_stores(self):
        out, _ = self.run_pass("STORE R1, R30, 40\nADD R9, R30, R4\nSTORE R3, R9, 0\nLOAD R5, R30, 40")
        self.assertIn("LOAD R5, R30, 40", out)

    def test_at_a_join_the_slot_must_be_held_by_the_same_register_on_both_paths(self):
        same = "BEQ R4, R0, L.1\nSTORE R1, R30, 40\nBRA L.2\nL.1:\nSTORE R1, R30, 40\nL.2:\nLOAD R5, R30, 40"
        out, _ = self.run_pass(same)
        self.assertIn("ADD R5, R1, R0", out)
        different = "BEQ R4, R0, L.1\nSTORE R1, R30, 40\nBRA L.2\nL.1:\nSTORE R2, R30, 40\nL.2:\nLOAD R5, R30, 40"
        out, _ = self.run_pass(different)
        self.assertIn("LOAD R5, R30, 40", out)
        one_side = "BEQ R4, R0, L.1\nSTORE R1, R30, 40\nL.1:\nLOAD R5, R30, 40"
        out, _ = self.run_pass(one_side)
        self.assertIn("LOAD R5, R30, 40", out)

    def test_changing_the_stack_pointer_forgets(self):
        out, _ = self.run_pass("STORE R1, R30, 40\nADDI R30, R30, -16\nLOAD R5, R30, 40")
        self.assertIn("LOAD R5, R30, 40", out)

    def test_loads_of_other_widths_are_not_touched(self):
        out, _ = self.run_pass("STORE R1, R30, 40\nLOADB R5, R30, 40\nLOADUH R6, R30, 40")
        self.assertIn("LOADB R5, R30, 40", out)
        self.assertIn("LOADUH R6, R30, 40", out)

    def test_private_abi_helpers_are_not_touched(self):
        out, _ = self.run_pass("STORE R1, R30, 40\nLOAD R5, R30, 40", name="__mini_helper")
        self.assertIn("LOAD R5, R30, 40", out)

    def test_it_runs_by_default_before_constprop_and_copyprop(self):
        from tools.mini_opt import DEFAULT_PASSES
        self.assertLess(DEFAULT_PASSES.index("forward"), DEFAULT_PASSES.index("constprop"))
        self.assertLess(DEFAULT_PASSES.index("forward"), DEFAULT_PASSES.index("copyprop"))

    def test_programs_leave_the_same_registers_and_stack_before_and_after(self):
        """Programas al azar con stores y loads de pila de varios anchos, stores por un puntero al marco,
        llamadas y saltos: el simulador da los mismos registros y la misma memoria con y sin el pase."""
        removed = copied = 0
        for seed in range(400):
            rng = random.Random(seed)
            regs = [f"R{r}" for r in range(16, 26)]
            slots = list(range(0, 64, 4))
            lines = [f"LI {r}, {rng.randrange(1, 1000)}" for r in regs]
            if rng.random() < 0.7:
                lines.append("ADDI R9, R30, 24")                       # direccion de marco: floor = 24
            label = 0
            for _ in range(rng.randrange(8, 40)):
                kind = rng.random()
                r, s = rng.choice(regs), rng.choice(regs)
                off = rng.choice(slots)
                if kind < 0.28:
                    lines.append(f"STORE {r}, R30, {off}")
                elif kind < 0.55:
                    lines.append(f"LOAD {r}, R30, {off}")
                elif kind < 0.65:
                    lines.append(f"ADDI {r}, {r}, {rng.randrange(1, 50)}")
                elif kind < 0.72:
                    lines.append(f"ADD {r}, {s}, R0")
                elif kind < 0.78:
                    lines.append(rng.choice((f"STOREB {r}, R30, {off + rng.randrange(0, 4)}",
                                            f"STOREH {r}, R30, {off + rng.choice((0, 2))}")))
                elif kind < 0.84 and any(l == "ADDI R9, R30, 24" for l in lines):
                    lines.append(f"STORE {r}, R9, {rng.choice(range(0, 40, 4))}")
                elif kind < 0.90:
                    lines.append("JAL R31, g")
                else:
                    label += 1
                    lines += [f"BEQ {r}, {s}, L.{label}", f"STORE {s}, R30, {off}", f"LOAD {r}, R30, {rng.choice(slots)}",
                              f"L.{label}:"]
            lines += [f"LOAD {r}, R30, {off}" for r, off in zip(regs[:4], rng.sample(slots, 4))]
            source = (".text\n.globl main\nmain:\n" + "\n".join(lines) + "\nHALT\n"
                      ".globl g\ng:\nADDI R5, R5, 1\nSTORE R5, R30, 8\nJR R31\n")      # g pisa el area de argumentos
            stats: dict = {}
            optimized = optimize(source, ["forward"], stats=stats)
            removed += stats.get("forward.removed", 0)
            copied += stats.get("forward.copied", 0)
            with self.subTest(seed=seed):
                self.assertEqual(stack_run(optimized), stack_run(source), source + "\n---\n" + optimized)
        self.assertGreater(removed, 0, "el generador nunca ejercita el borrado")
        self.assertGreater(copied, 0, "el generador nunca ejercita la copia")


class DeadStoresTest(unittest.TestCase):
    def run_pass(self, body: str, name: str = "f", frame: int = 32, prologue: bool = True):
        stats: dict = {}
        head = f"ADDI R30, R30, -{frame}\n" if prologue else ""
        tail = f"\nADDI R30, R30, {frame}" if prologue else ""
        source = f".text\n.globl {name}\n{name}:\n{head}{body}{tail}\nJR R31\n"
        return lines_of(optimize(source, ["deadstores"], stats=stats))[3:], stats

    def test_stores_to_unread_incoming_slots_are_removed(self):
        out, stats = self.run_pass("STORE R1, R30, 32\nSTORE R2, R30, 36\nADD R5, R1, R2")
        self.assertNotIn("STORE R1, R30, 32", out)
        self.assertNotIn("STORE R2, R30, 36", out)
        self.assertEqual(stats["deadstores.removed"], 2)

    def test_a_slot_that_is_read_keeps_its_store(self):
        for load in ("LOAD R5, R30, 36", "LOADB R5, R30, 37", "LOADUH R5, R30, 38", "LOAD R5, R30, 4+32"):
            with self.subTest(load=load):
                out, stats = self.run_pass(f"STORE R1, R30, 32\nSTORE R2, R30, 36\n{load}")
                self.assertIn("STORE R2, R30, 36", out)
                self.assertNotIn("STORE R1, R30, 32", out)
                self.assertEqual(stats["deadstores.removed"], 1)

    def test_nothing_below_the_frame_is_touched(self):
        out, stats = self.run_pass("STORE R1, R30, 0\nSTORE R2, R30, 16\nSTORE R3, R30, 28")
        self.assertEqual([l for l in out if l.startswith("STORE")],
                         ["STORE R1, R30, 0", "STORE R2, R30, 16", "STORE R3, R30, 28"])
        self.assertNotIn("deadstores.removed", stats)

    def test_taking_the_address_of_a_parameter_keeps_it_and_the_ones_above(self):
        body = "ADDI R5, R30, 40\nSTORE R1, R30, 32\nSTORE R2, R30, 36\nSTORE R3, R30, 40\nSTORE R4, R30, 44"
        out, stats = self.run_pass(body)
        self.assertNotIn("STORE R1, R30, 32", out)
        self.assertNotIn("STORE R2, R30, 36", out)
        self.assertIn("STORE R3, R30, 40", out)
        self.assertIn("STORE R4, R30, 44", out)
        self.assertEqual(stats["deadstores.removed"], 2)

    def test_the_address_of_a_local_does_not_matter(self):
        out, _ = self.run_pass("ADDI R5, R30, 24\nSTORE R1, R30, 32")
        self.assertNotIn("STORE R1, R30, 32", out)

    def test_using_the_stack_pointer_in_an_unfollowed_way_leaves_the_function_alone(self):
        for use in ("ADD R5, R30, R4", "STORE R30, R6, 0", "LOAD R5, R30, here", "STORE R4, R30, here"):
            with self.subTest(use=use):
                out, stats = self.run_pass(f"STORE R1, R30, 32\n{use}")
                self.assertIn("STORE R1, R30, 32", out)
                self.assertNotIn("deadstores.removed", stats)

    def test_another_change_of_the_stack_pointer_leaves_the_function_alone(self):
        out, stats = self.run_pass("STORE R1, R30, 32\nADDI R30, R30, -16\nADDI R30, R30, 16")
        self.assertIn("STORE R1, R30, 32", out)

    def test_a_function_without_a_frame_owns_the_slots_from_zero(self):
        out, stats = self.run_pass("STORE R1, R30, 0\nSTORE R2, R30, 4\nLOAD R5, R30, 4", prologue=False, frame=0)
        self.assertNotIn("STORE R1, R30, 0", out)
        self.assertIn("STORE R2, R30, 4", out)

    def test_narrow_stores_and_other_registers_are_left_alone(self):
        out, _ = self.run_pass("STOREB R1, R30, 32\nSTOREH R2, R30, 36")
        self.assertIn("STOREB R1, R30, 32", out)
        self.assertIn("STOREH R2, R30, 36", out)

    def test_private_abi_helpers_are_not_touched(self):
        out, _ = self.run_pass("STORE R1, R30, 32", name="__mini_helper")
        self.assertIn("STORE R1, R30, 32", out)

    def test_it_runs_by_default_after_forward_and_before_the_cleanups(self):
        from tools.mini_opt import DEFAULT_PASSES
        self.assertLess(DEFAULT_PASSES.index("forward"), DEFAULT_PASSES.index("deadstores"))
        self.assertLess(DEFAULT_PASSES.index("deadstores"), DEFAULT_PASSES.index("copyprop"))

    def test_with_forward_the_arguments_spilled_and_reloaded_leave_no_memory_traffic(self):
        source = (".text\n.globl f\nf:\nADDI R30, R30, -32\nSTORE R1, R30, 32\nSTORE R2, R30, 36\n"
                  "LOAD R1, R30, 32\nLOAD R2, R30, 36\nADD R1, R1, R2\nADDI R30, R30, 32\nJR R31\n")
        out = lines_of(optimize(source, ["forward", "deadstores"]))
        self.assertEqual([l for l in out if l.split()[0] in ("LOAD", "STORE")], [])

    def test_programs_give_the_same_registers_before_and_after(self):
        """Funciones al azar que vuelcan sus argumentos a los huecos entrantes, leen algunos y los usan en
        calculos; las llaman varios llamadores con valores distintos. La memoria de esos huecos puede cambiar
        (es el punto), los registros no."""
        removed = 0
        for seed in range(300):
            rng = random.Random(seed)
            frame = rng.choice((0, 16, 32))
            regs = ["R1", "R2", "R3", "R4"]
            body = []
            stored = [r for r in regs if rng.random() < 0.8]
            for n, r in enumerate(regs):
                if r in stored:
                    body.append(f"STORE {r}, R30, {frame + 4 * n}")
            if rng.random() < 0.3:
                body.append(f"ADDI R9, R30, {frame + 4 * rng.randrange(0, 4)}")     # dir. de un parametro
                body.append("STORE R5, R9, 0")
                body += [f"LOAD R8, R9, {4 * rng.randrange(0, 4)}", "ADD R6, R6, R8"]      # lee por el puntero
            for _ in range(rng.randrange(2, 8)):
                n = rng.randrange(0, 4)
                body.append(rng.choice((f"LOAD R{5 + rng.randrange(0, 3)}, R30, {frame + 4 * n}",
                                        f"ADDI R{1 + rng.randrange(0, 4)}, R{1 + rng.randrange(0, 4)}, {rng.randrange(1, 9)}",
                                        f"ADD R6, R{1 + rng.randrange(0, 4)}, R{5 + rng.randrange(0, 3)}")))
            adjust = f"ADDI R30, R30, -{frame}\n" if frame else ""
            restore = f"\nADDI R30, R30, {frame}" if frame else ""
            callee = (f".globl f\nf:\n{adjust}" + "\n".join(body) + f"{restore}\nADD R1, R6, R7\nJR R31\n")
            caller = "".join(f"LI R{1 + k}, {rng.randrange(1, 100)}\n" for k in range(4)) + "LI R5, 77\nLI R7, 3\n"
            source = (".text\n.globl main\nmain:\n" + caller + "JAL R31, f\nADD R16, R1, R0\nADD R17, R5, R0\n"
                      "ADD R18, R6, R0\nADD R19, R7, R0\nHALT\n" + callee)
            stats: dict = {}
            optimized = optimize(source, ["deadstores"], stats=stats)
            removed += stats.get("deadstores.removed", 0)
            with self.subTest(seed=seed):
                self.assertEqual(final_registers(optimized, 0), final_registers(source, 0), source + "\n---\n" + optimized)
        self.assertGreater(removed, 0, "el generador nunca ejercita el pase")


class StrengthTest(unittest.TestCase):
    # un bucle `for (i = 0; i < n; i++)` con tres vecinas de la fila `row`: row + i - 1, row + i, row + i + 1
    NEIGHBOURS = """\
.text
.globl f
f:
LI R10, L.9
MOVI R12, 8
MOVI R13, 6
MOVI R14, 0
MOVI R16, 0
L.1:
ADDI R5, R14, -1
ADD R5, R5, R12
SHLI R5, R5, 2
ADD R5, R5, R10
LOAD R6, R5, 0
ADD R16, R16, R6
ADD R5, R14, R12
SHLI R5, R5, 2
ADD R5, R5, R10
LOAD R6, R5, 0
ADD R16, R16, R6
ADDI R5, R14, 1
ADD R5, R5, R12
SHLI R5, R5, 2
ADD R5, R5, R10
LOAD R6, R5, 0
ADD R16, R16, R6
ADDI R14, R14, 1
BLT R14, R13, L.1
HALT
L.9:
.word 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28
"""

    def loop_of(self, text: str) -> list[str]:
        out = lines_of(text)
        return out[out.index("L.1:") + 1:out.index("BLT R14, R13, L.1") + 1]

    def test_neighbours_share_one_pointer_that_advances(self):
        stats: dict = {}
        out = self.loop_of(optimize(self.NEIGHBOURS, ["strength"], stats=stats))
        loads = [l for l in out if l.startswith("LOAD")]
        self.assertEqual(len(loads), 3)
        pointers = {l.split(", ")[1] for l in loads}
        self.assertEqual(len(pointers), 1)
        self.assertEqual(sorted(int(l.split(", ")[2]) for l in loads), [0, 4, 8])
        self.assertFalse([l for l in out if l.startswith("SHLI")])
        self.assertEqual(stats["strength.pointers"], 1)
        # ADDI del puntero (4 bytes por vuelta) y la del contador, dos LOAD... : 3 LOAD + 3 ADD + 2 ADDI + BLT
        self.assertEqual(len(out), 3 + 3 + 2 + 1)

    def test_the_pointer_is_set_up_in_the_preheader(self):
        text = optimize(self.NEIGHBOURS, ["strength"])
        before = lines_of(text)[:lines_of(text).index("L.1:")]
        self.assertGreater(len(before), len(lines_of(self.NEIGHBOURS)[:lines_of(self.NEIGHBOURS).index("L.1:")]))

    def test_the_result_is_the_same(self):
        optimized = optimize(self.NEIGHBOURS, ["strength"])
        self.assertEqual(final_registers(optimized, 0), final_registers(self.NEIGHBOURS, 0))
        self.assertNotEqual(final_registers(self.NEIGHBOURS, 0)[0], 0)

    def test_running_twice_does_nothing_more(self):
        once = optimize(self.NEIGHBOURS, ["strength"])
        stats: dict = {}
        self.assertEqual(optimize(once, ["strength"], stats=stats), once)
        self.assertEqual(stats.get("strength.pointers", 0), 0)

    def test_a_loop_with_a_call_is_left_alone(self):
        source = self.NEIGHBOURS.replace("ADDI R14, R14, 1\nBLT", "JAL R31, g\nADDI R14, R14, 1\nBLT") + "g:\nJR R31\n"
        stats: dict = {}
        optimize(source, ["strength"], stats=stats)
        self.assertEqual(stats.get("strength.pointers", 0), 0)

    def register_step(self, step: int) -> str:
        return (self.NEIGHBOURS.replace("ADDI R14, R14, 1\nBLT", "ADD R14, R14, R15\nBLT")
                .replace("MOVI R16, 0\nL.1:", f"MOVI R16, 0\nMOVI R15, {step}\nL.1:"))

    def test_an_induction_variable_stepped_by_a_register_advances_the_pointer_by_that_register(self):
        for step in (1, 2, 3):
            with self.subTest(step=step):
                source = self.register_step(step)
                stats: dict = {}
                optimized = optimize(source, ["strength"], stats=stats)
                self.assertEqual(stats["strength.pointers"], 1)
                self.assertFalse([l for l in self.loop_of(optimized) if l.startswith("SHLI")])
                self.assertEqual(final_registers(optimized, 0), final_registers(source, 0))

    def test_a_step_register_that_the_loop_writes_is_left_alone(self):
        source = self.register_step(1).replace("ADD R14, R14, R15\nBLT", "ADDI R15, R15, 0\nADD R14, R14, R15\nBLT")
        stats: dict = {}
        optimize(source, ["strength"], stats=stats)
        self.assertEqual(stats.get("strength.pointers", 0), 0)

    def test_an_index_that_comes_from_memory_is_left_alone(self):
        source = self.NEIGHBOURS.replace("ADDI R5, R14, 1\nADD R5, R5, R12", "LOAD R5, R10, 0\nADD R5, R5, R12")
        stats: dict = {}
        optimize(source, ["strength"], stats=stats)
        self.assertEqual(stats.get("strength.pointers", 0), 1)         # las dos vecinas que quedan afines
        optimized = optimize(source, ["strength"])
        self.assertEqual(final_registers(optimized, 0), final_registers(source, 0))

    def test_a_use_after_the_induction_update_is_still_exact(self):
        # el contador se actualiza antes del ultimo acceso del bloque: ese acceso ve i + 1
        source = self.NEIGHBOURS.replace(
            "ADDI R14, R14, 1\nBLT",
            "ADDI R14, R14, 1\nADD R5, R14, R12\nSHLI R5, R5, 2\nADD R5, R5, R10\nLOAD R6, R5, 0\nADD R16, R16, R6\nBLT")
        optimized = optimize(source, ["strength"])
        self.assertEqual(final_registers(optimized, 0), final_registers(source, 0))


class ArgBlockTest(unittest.TestCase):
    """Contrato de los kernels: el bloque de argumentos (`GETARG`) no se escribe mientras corre el kernel, asi que
    leerlo es invariante aunque el bucle haga stores por punteros."""

    LOOP = """\
.text
.globl {name}
{name}:
MOVI R10, 0
MOVI R11, 8
BRA L.2
L.1:
GETARG R5
LOAD R6, R5, 4
STORE R6, R12, 0
ADD R10, R10, R6
L.2:
BLT R10, R11, L.1
{end}
"""

    def split(self, text: str):
        out = lines_of(text)
        return out[:out.index("L.1:")], out[out.index("L.1:") + 1:out.index("L.2:")]

    def test_a_kernel_reads_the_block_once_before_the_loop_even_with_stores_inside(self):
        stats: dict = {}
        before, inside = self.split(optimize(self.LOOP.format(name="__kernel_k", end="EXIT"), ["argblock"], stats=stats))
        self.assertTrue([l for l in before if l.startswith("GETARG")])
        self.assertTrue([l for l in before if l.startswith("LOAD")])
        self.assertFalse([l for l in inside if l.startswith(("GETARG", "LOAD"))])
        self.assertEqual(stats["licm.removed"], 2)

    def test_the_store_is_kept_in_the_loop(self):
        _, inside = self.split(optimize(self.LOOP.format(name="__kernel_k", end="EXIT"), ["argblock"]))
        self.assertEqual([l.split()[0] for l in inside], ["STORE", "ADD"])

    def test_a_normal_function_is_left_alone(self):
        source = self.LOOP.format(name="f", end="JR R31")
        self.assertEqual(optimize(source, ["argblock"]), source)
        _, inside = self.split(optimize(source, ["licm"]))       # ni `licm`: el contrato es de los kernels
        self.assertTrue([l for l in inside if l.startswith("LOAD")])

    def test_only_the_block_is_hoisted_not_other_invariants(self):
        source = self.LOOP.format(name="__kernel_k", end="EXIT").replace("ADD R10, R10, R6", "MOVI R7, 3\nADD R10, R10, R7")
        _, inside = self.split(optimize(source, ["argblock"]))
        self.assertIn("MOVI R7, 3", inside)                      # eso es cosa de `licm`

    def test_two_pointers_with_the_same_register_step_share_the_scaled_step(self):
        source = """\
.text
.globl f
f:
LI R13, 4096
LI R14, 8192
MOVI R6, 2
MOVI R10, 0
MOVI R11, 40
MOVI R12, 0
BRA L.2
L.1:
SHLI R7, R10, 2
ADD R7, R7, R13
LOAD R8, R7, 0
SHLI R9, R10, 2
ADD R9, R9, R14
LOAD R15, R9, 0
ADD R12, R12, R8
ADD R12, R12, R15
ADD R10, R10, R6
L.2:
BLT R10, R11, L.1
JR R31
"""
        stats: dict = {}
        out = lines_of(optimize(source, ["strength"], stats=stats))
        self.assertEqual(stats["strength.pointers"], 2)
        before = out[:out.index("L.1:")]
        doubled = [l for l in before if re.fullmatch(r"ADD R(\d+), R6, R6", l)]
        self.assertEqual(len(doubled), 1, before)                # un solo `2 * paso`, compartido

    def test_default_pipeline_turns_a_register_step_into_a_pointer_for_a_kernel(self):
        # for (x = lane; x < n; x += nlanes) sum += a[x]: el paso sale del bloque, que `argblock` ya saco
        source = """\
.text
.globl __kernel_k
__kernel_k:
GETLANE R10
MOVI R11, 100
MOVI R12, 0
LI R13, 4096
BRA L.2
L.1:
GETARG R5
LOAD R6, R5, 4
SHLI R7, R10, 2
ADD R7, R7, R13
LOAD R8, R7, 0
ADD R12, R12, R8
ADD R10, R10, R6
L.2:
BLT R10, R11, L.1
EXIT
"""
        stats: dict = {}
        out = optimize(source, ["argblock", "dce", "strength", "dce"], stats=stats)
        self.assertEqual(stats["strength.pointers"], 1)
        _, inside = self.split(out)
        self.assertFalse([l for l in inside if l.startswith(("GETARG", "SHLI"))])


def loop_program(rng: random.Random) -> str:
    """Un bucle con accesos indexados al azar: `base + ((fila + i * paso + k) << 2)` (o `i * c` con MUL), cargas y
    stores, y despues una suma de la zona escrita. Los resultados quedan en R16..R19."""
    step = rng.choice((1, 1, 2, 3))
    count = rng.randint(1, 6)
    by_register = rng.random() < 0.4                        # `ADD i, i, R15` en vez de `ADDI i, i, paso`
    lines = ["LI R10, L.9", "LI R11, 8192", f"MOVI R12, {rng.randint(0, 12)}", f"MOVI R13, {count * step}",
             "MOVI R14, 0", "MOVI R16, 0", f"MOVI R15, {step}"]
    body = []
    for n in range(rng.randint(1, 5)):
        form = rng.choice(("add", "mul", "sub", "mulk"))
        k = rng.randint(0, 3)
        if form == "add":
            body += [f"ADDI R5, R14, {k}", "ADD R5, R5, R12"]
        elif form == "mulk":                                # (i + k) * c: la constante tambien se multiplica
            body += [f"ADDI R5, R14, {k}", f"MOVI R7, {rng.randint(1, 3)}", "MUL R5, R5, R7"]
        elif form == "sub":
            body += ["SUB R5, R12, R14", f"ADDI R5, R5, {k + 24}"]
        else:
            body += [f"MOVI R7, {rng.randint(1, 3)}", "MUL R5, R14, R7", f"ADDI R5, R5, {k}"]
        shift = rng.choice(("SHLI R5, R5, 2", "MOVI R8, 2\nSHL R5, R5, R8"))
        if rng.random() < 0.5:
            body += [shift, "ADD R5, R5, R10", f"LOAD R6, R5, {rng.choice((0, 4))}", "ADD R16, R16, R6"]
        else:
            body += [shift, "ADD R5, R5, R11", f"STORE R16, R5, {rng.choice((0, 4))}"]
    lines += ["L.1:"] + body
    update = "ADD R14, R14, R15" if by_register else f"ADDI R14, R14, {step}"
    if rng.random() < 0.3:                                  # un acceso despues de la actualizacion del contador
        lines += [update, "ADD R5, R14, R12", "SHLI R5, R5, 2", "ADD R5, R5, R10",
                  "LOAD R6, R5, 0", "ADD R16, R16, R6"]
    else:
        lines.append(update)
    lines += ["BLT R14, R13, L.1", "MOVI R17, 0", "MOVI R5, 0", "L.2:", "SHLI R6, R5, 2", "ADD R6, R6, R11",
              "LOAD R6, R6, 0", "ADD R17, R17, R6", "ADDI R5, R5, 1", "MOVI R7, 160", "BLT R5, R7, L.2"]
    table = ", ".join(str(rng.randint(0, 1000)) for _ in range(80))
    return ".text\n.globl f\nf:\n" + "\n".join(lines) + f"\nHALT\nL.9:\n.word {table}\n"


class StrengthSemanticsTest(unittest.TestCase):
    def test_programs_give_the_same_registers_before_and_after(self):
        pointers = 0
        for seed in range(300):
            source = loop_program(random.Random(seed))
            stats: dict = {}
            optimized = optimize(source, ["strength"], stats=stats)
            pointers += stats.get("strength.pointers", 0)
            with self.subTest(seed=seed):
                self.assertEqual(final_registers(optimized, 0), final_registers(source, 0), source + "\n---\n" + optimized)
        self.assertGreater(pointers, 100, "el generador apenas ejercita el pase")


class UnreachableTest(unittest.TestCase):
    def test_blocks_after_an_unconditional_jump_are_removed(self):
        source = (".text\n.globl f\nf:\nBRA L.2\nL.1:\nMOVI R1, 99\nJR R31\n"
                  "L.2:\nMOVI R1, 7\nJR R31\n")
        stats = {}
        out = lines_of(optimize(source, ["unreachable"], stats=stats))
        self.assertNotIn("MOVI R1, 99", out)
        self.assertIn("MOVI R1, 7", out)
        self.assertEqual(stats["unreachable.blocks"], 1)

    def test_it_consumes_a_branch_simplified_by_the_previous_pass(self):
        source = (".text\n.globl f\nf:\nBEQ R5, R5, L.2\nMOVI R1, 99\nJR R31\n"
                  "L.2:\nMOVI R1, 7\nJR R31\n")
        out = lines_of(optimize(source, ["branches", "unreachable"]))
        self.assertIn("BRA L.2", out)
        self.assertNotIn("MOVI R1, 99", out)


class DeadFuncsTest(unittest.TestCase):
    """`deadfuncs`: con `--whole-program`, borra lo que no se alcanza desde fuera de las funciones de la unidad."""

    # Como lo emite lcc: el `.globl main` cae en `.data`, antes del `.text` de main.
    UNIT = (".text\n.globl unused\n.align 4\nunused:\nJR R31\n"
            ".globl leaf\n.align 4\nleaf:\nJR R31\n"
            ".globl caller\n.align 4\ncaller:\nJAL R31, leaf\nJR R31\n"
            ".globl ping\n.align 4\nping:\nJAL R31, pong\nJR R31\n"
            ".globl pong\n.align 4\npong:\nJAL R31, ping\nJR R31\n"
            ".globl in_table\n.align 4\nin_table:\nJR R31\n"
            ".data\n.globl table\n.align 4\ntable:\n.word in_table\n.globl main\n"
            ".text\n.align 4\nmain:\nJAL R31, used\nJR R31\n"
            ".globl used\n.align 4\nused:\nJR R31\n")

    def run_pass(self, external=("main",), whole=True, source=None):
        stats = {}
        deadfuncs_module.WHOLE_PROGRAM, deadfuncs_module.EXTERNAL = whole, frozenset(external)
        try:
            out = lines_of(optimize(source or self.UNIT, ["deadfuncs"], stats=stats))
        finally:
            deadfuncs_module.WHOLE_PROGRAM, deadfuncs_module.EXTERNAL = False, frozenset()
        return out, stats

    @staticmethod
    def functions(out):
        return [line[:-1] for line in out if line.endswith(":") and not line.startswith("L.")]

    def test_without_the_whole_program_nothing_is_removed(self):
        out, _ = self.run_pass(whole=False)
        self.assertEqual(self.functions(out),
                         ["unused", "leaf", "caller", "ping", "pong", "in_table", "table", "main", "used"])

    def test_what_is_not_reached_from_outside_is_removed_with_its_globl(self):
        out, stats = self.run_pass()
        self.assertEqual(self.functions(out), ["in_table", "table", "main", "used"])
        self.assertEqual(stats["deadfuncs.removed"], 5)
        for name in ("unused", "leaf", "caller", "ping", "pong"):
            self.assertNotIn(f".globl {name}", out)
        self.assertIn(".globl main", out)

    def test_a_chain_and_a_cycle_that_nobody_reaches_go_together(self):
        out, _ = self.run_pass(external=("main", "caller"))
        self.assertIn("leaf", self.functions(out))
        out, _ = self.run_pass(external=("main", "ping"))
        self.assertIn("pong", self.functions(out))

    def test_a_function_named_only_by_a_data_table_stays(self):
        out, _ = self.run_pass(external=())
        self.assertEqual(self.functions(out), ["in_table", "table"])

    def test_a_kernel_is_an_entry_point_even_if_nobody_launches_it_here(self):
        source = ".text\n.globl __kernel_fill\n__kernel_fill:\nJR R31\n.globl helper\nhelper:\nJR R31\n"
        out, _ = self.run_pass(external=(), source=source)
        self.assertEqual(self.functions(out), ["__kernel_fill"])

    def test_the_section_of_the_next_function_survives(self):
        source = (".data\nx:\n.word 0\n.text\n.globl dead\ndead:\nJR R31\n.globl main\nmain:\nJR R31\n")
        out, _ = self.run_pass(source=source)
        self.assertNotIn("dead:", out)
        self.assertLess(out.index(".text"), out.index("main:"))

    def test_comments_of_foreign_files_are_not_uses(self):
        self.assertEqual(deadfuncs_module.external_names("JAL R31, main ; no llama a unused\n"),
                         {"JAL", "R31", "main"})

    def test_the_command_line_needs_the_rest_of_the_program(self):
        with tempfile.TemporaryDirectory() as folder:
            source, crt, target = Path(folder, "u.s"), Path(folder, "crt0.s"), Path(folder, "out.s")
            source.write_text(self.UNIT, encoding="utf-8")
            crt.write_text("_start:\nJAL R31, main ; unused no\nHALT\n", encoding="utf-8")
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                optimize_main([str(source), "-o", str(target), "--whole-program"])
            try:
                self.assertEqual(optimize_main([str(source), "-o", str(target), "--passes", "deadfuncs",
                                                "--whole-program", "--extern-refs", str(crt)]), 0)
            finally:
                deadfuncs_module.WHOLE_PROGRAM, deadfuncs_module.EXTERNAL = False, frozenset()
                licm_module.EXTERNAL = frozenset()
            self.assertEqual(self.functions(lines_of(target.read_text(encoding="utf-8"))),
                             ["in_table", "table", "main", "used"])
            self.assertEqual(optimize_main([str(source), "-o", str(target), "--passes", "deadfuncs",
                                            "--extern-refs", str(crt)]), 0)
            licm_module.EXTERNAL = frozenset()
            self.assertIn("unused:", lines_of(target.read_text(encoding="utf-8")))


class TailCallsTest(unittest.TestCase):
    CALLEE = ".globl g\ng:\nADDI R1, R1, 1\nJR R31\n"

    def optimize_wrapper(self, before_call: str = "MOVI R1, 7", target: str = "g",
                         after_call: str = "") -> tuple[list[str], dict]:
        source = (".text\n" + self.CALLEE + ".globl f\nf:\nADDI R30, R30, -32\n"
                  "STORE R28, R30, 0\nSTORE R31, R30, 16\n" + before_call + "\n"
                  f"JAL R31, {target}\n" + after_call + "L.1:\nLOAD R28, R30, 0\n"
                  "LOAD R31, R30, 16\nADDI R30, R30, 32\nJR R31\n")
        stats = {}
        return lines_of(optimize(source, ["tailcalls", "unreachable"], stats=stats)), stats

    def test_direct_final_call_restores_the_frame_and_becomes_a_jump(self):
        out, stats = self.optimize_wrapper()
        start = out.index("f:")
        tail = out[start:]
        self.assertNotIn("JAL R31, g", tail)
        self.assertNotIn("JR R31", tail)
        self.assertLess(tail.index("LOAD R28, R30, 0"), tail.index("ADDI R30, R30, 32"))
        self.assertLess(tail.index("LOAD R31, R30, 16"), tail.index("ADDI R30, R30, 32"))
        self.assertLess(tail.index("ADDI R30, R30, 32"), tail.index("BRA g"))
        self.assertEqual(stats["tailcalls"], 1)

    def test_a_real_operation_after_the_call_prevents_it(self):
        out, stats = self.optimize_wrapper(after_call="ADDI R1, R1, 2\n")
        self.assertIn("JAL R31, g", out)
        self.assertNotIn("tailcalls", stats)

    def test_an_external_or_private_target_is_not_assumed_safe(self):
        for target in ("external", "__mini_helper"):
            out, stats = self.optimize_wrapper(target=target)
            self.assertIn(f"JAL R31, {target}", out)
            self.assertNotIn("tailcalls", stats)

    def test_a_callee_with_stack_arguments_is_rejected(self):
        source = (".text\n.globl g\ng:\nLOAD R5, R30, 16\nADD R1, R1, R5\nJR R31\n"
                  ".globl f\nf:\nADDI R30, R30, -32\nSTORE R31, R30, 16\n"
                  "JAL R31, g\nLOAD R31, R30, 16\nADDI R30, R30, 32\nJR R31\n")
        stats = {}
        out = lines_of(optimize(source, ["tailcalls"], stats=stats))
        self.assertIn("JAL R31, g", out)
        self.assertNotIn("tailcalls", stats)

    def test_a_callee_that_takes_a_frame_address_is_rejected(self):
        source = (".text\n.globl g\ng:\nADDI R7, R30, 20\nLOAD R1, R7, 0\nJR R31\n"
                  ".globl f\nf:\nADDI R30, R30, -32\nSTORE R31, R30, 16\n"
                  "JAL R31, g\nLOAD R31, R30, 16\nADDI R30, R30, 32\nJR R31\n")
        stats = {}
        out = lines_of(optimize(source, ["tailcalls"], stats=stats))
        self.assertIn("JAL R31, g", out)
        self.assertNotIn("tailcalls", stats)

    def test_a_pointer_into_the_current_frame_is_not_passed_after_releasing_it(self):
        out, stats = self.optimize_wrapper(before_call="ADDI R1, R30, 12")
        self.assertIn("JAL R31, g", out)
        self.assertNotIn("tailcalls", stats)

    def test_a_caller_that_takes_any_frame_address_is_rejected_even_if_it_does_not_pass_it(self):
        for before in ("ADDI R14, R30, 8\nSTORE R14, R15, 0\nMOVI R1, 7",      # la guarda en memoria
                       "ADD R14, R30, R9\nSTORE R14, R15, 0\nMOVI R1, 7",      # offset variable
                       "STORE R30, R15, 0\nMOVI R1, 7"):                       # guarda el propio R30
            with self.subTest(before=before):
                out, stats = self.optimize_wrapper(before_call=before)
                self.assertIn("JAL R31, g", out)
                self.assertNotIn("tailcalls", stats)

    def test_a_local_whose_address_went_to_memory_survives_a_call_to_a_callee_that_overlaps_it(self):
        """f guarda &a en una global y llama a g; g guarda R31 justo donde esta `a` si f ya cerro su frame
        y lee `*gp`. El resultado tiene que ser 5, no la direccion de retorno."""
        source = (".text\n.globl main\nmain:\nMOVI R30, 0x4000\nJAL R31, f\nHALT\n"
                  ".globl g\ng:\nADDI R30, R30, -48\nSTORE R31, R30, 24\nLI R14, gp\nLOAD R14, R14, 0\n"
                  "LOAD R1, R14, 0\nL.1:\nLOAD R31, R30, 24\nADDI R30, R30, 48\nJR R31\n"
                  ".globl f\nf:\nADDI R30, R30, -32\nSTORE R31, R30, 16\nMOVI R15, 5\nSTORE R15, R30, 8\n"
                  "LI R15, gp\nADDI R14, R30, 8\nSTORE R14, R15, 0\nJAL R31, g\n"
                  "L.2:\nLOAD R31, R30, 16\nADDI R30, R30, 32\nJR R31\n.comm gp,4\n")
        stats = {}
        optimized = optimize(source, ["tailcalls", "unreachable"], stats=stats)

        def result(text):
            cpu = CPU(memory_size=1 << 16)
            cpu.load_program(assemble_bytes(text))
            cpu.run(10_000)
            return cpu.regs[1]

        self.assertEqual(result(source), 5)
        self.assertEqual(result(optimized), 5)
        self.assertNotIn("tailcalls", stats)

    def test_a_shared_epilogue_is_kept_for_its_other_predecessor(self):
        out, stats = self.optimize_wrapper(before_call="BEQ R2, R0, L.1\nMOVI R1, 7")
        tail = out[out.index("f:"):]
        self.assertIn("BRA g", tail)
        self.assertIn("JR R31", tail)
        self.assertEqual(tail.count("ADDI R30, R30, 32"), 2)
        self.assertEqual(stats["tailcalls"], 1)


FREE_REGISTERS_LOOP = """.text
.globl f
f:
{prologue}
MOVI R16, 0
BRA L.2
L.1:
ADD R1, R1, R2
ADD R3, R3, R4
ADD R5, R5, R6
ADD R7, R7, R8
MOVI R9, 77
ADD R10, R10, R9
ADD R11, R11, R12
ADD R13, R13, R14
ADD R15, R15, R16
ADDI R16, R16, 1
L.2:
MOVI R17, 10
BLT R16, R17, L.1
{epilogue}
JR R31
"""


class LicmFreeRegistersTest(unittest.TestCase):
    def run_pass(self, prologue: str = "", epilogue: str = ""):
        source = FREE_REGISTERS_LOOP.format(prologue=prologue, epilogue=epilogue)
        return lines_of(optimize(source, ["licm"]))

    def test_r31_is_not_used_while_the_function_still_has_to_return_through_it(self):
        out = self.run_pass()
        self.assertIn("MOVI R9, 77", out[out.index("L.1:"):])             # no hay donde ponerla

    def test_r31_is_free_in_a_loop_that_comes_between_its_save_and_its_restore(self):
        out = self.run_pass("STORE R31, R30, 0", "LOAD R31, R30, 0")
        self.assertIn("MOVI R31, 77", out[:out.index("BRA L.2")])
        self.assertIn("ADD R10, R10, R31", out[out.index("L.1:"):])

    def test_argument_registers_are_used_when_nobody_reads_them(self):
        source = FREE_REGISTERS_LOOP.format(prologue="", epilogue="").replace("ADD R1, R1, R2\nADD R3, R3, R4\n", "")
        out = lines_of(optimize(source, ["licm"]))
        self.assertTrue(any(l in ("MOVI R1, 77", "MOVI R2, 77", "MOVI R3, 77", "MOVI R4, 77")
                            for l in out[:out.index("BRA L.2")]), out)


class SsyMergeTest(unittest.TestCase):
    def test_a_second_branch_with_the_same_join_shares_the_first_region(self):
        source = (".text\n.globl __kernel_k\n__kernel_k:\nGETTID R16\nANDI R7, R16, 1\nBEQ R7, R0, L.2\n"
                  "ANDI R8, R16, 2\nBEQ R8, R0, L.2\nSTORE R16, R1, 0\nL.2:\nEXIT\n")
        stats = {}
        out = lines_of(optimize(source, ["ssy"], stats=stats))
        self.assertEqual(sum(l.startswith("SSY") for l in out), 1)
        self.assertEqual(stats["ssy.merged"], 1)


class FilterTest(unittest.TestCase):
    def test_optimize_applies_the_default_pass(self):
        stats = {}
        text = optimize(KERNELS, stats=stats)
        self.assertEqual(stats["intrinsics"], 1)
        self.assertRegex(text, r"\nGETTID R\d+\n")          # el registro lo decide `leafregs` (R29 sin el)

    def test_no_passes_leaves_the_text_alone(self):
        text = optimize(KERNELS, passes=[])
        self.assertIn("LI R12, __gpu_tid", text)

    def test_unknown_pass_is_an_error(self):
        with self.assertRaisesRegex(OptError, "desconocido"):
            optimize(KERNELS, passes=["no-existe"])

    def test_output_assembles_with_crt0_and_a_host_that_reuses_the_labels(self):
        """crt0 + anfitrion + kernels, por `.include`: sin `_start` ni `.comm` repetidos
        y con las mismas `L.n` en los dos ficheros."""
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            (temp / "host.s").write_text(HOST, encoding="utf-8")
            (temp / "kernels.s").write_text(optimize(KERNELS), encoding="utf-8")
            source = '.include "crt0.s"\n.include "host.s"\n.include "kernels.s"\n'
            image = assemble_bytes(source, temp, "prog.asm", (RUNTIME,))
        self.assertGreater(len(image), 0)

    def test_command_line_writes_the_output_file(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            (temp / "k.s").write_text(KERNELS, encoding="utf-8")
            done = subprocess.run([sys.executable, str(ROOT / "tools" / "mini-opt"), str(temp / "k.s"),
                                   "-o", str(temp / "k.opt.s"), "--stats"],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertRegex((temp / "k.opt.s").read_text(encoding="utf-8"), r"\nGETTID R\d+\n")
            self.assertIn("intrinsics", done.stderr)

    def test_dump_saves_a_function_after_each_pass_that_changes_it(self):
        source = ".text\nf:\n  ADDI R7, R0, 1\n  ADD R1, R4, R0\n  JR R31\n"
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            (temp / "f.s").write_text(source, encoding="utf-8")
            (temp / "dump" / "f").mkdir(parents=True)
            (temp / "dump" / "f" / "07-viejo.s").write_text("", encoding="utf-8")
            status = optimize_main([str(temp / "f.s"), "-o", str(temp / "out.s"),
                                    "--passes", "copyprop,dce,dce", "--dump", "f,no_existe"])
            self.assertEqual(status, 0)
            files = sorted(path.name for path in (temp / "dump" / "f").iterdir())
            self.assertEqual(files, ["00-entrada.s", "02-dce.s"])
            self.assertNotIn("R7", (temp / "dump" / "f" / "02-dce.s").read_text(encoding="utf-8"))
            self.assertFalse((temp / "dump" / "no_existe").exists())


class MergeTest(unittest.TestCase):
    """Varios `.s` de entrada salen como uno solo."""

    def test_one_source_is_returned_unchanged(self):
        self.assertEqual(merge_sources([("k.s", KERNELS)]), KERNELS)

    def test_compiler_labels_of_the_second_unit_do_not_clash_with_the_first(self):
        merged = merge_sources([("host.s", HOST), ("kernels.s", KERNELS)])
        labels = [line.name for line in parse_unit(merged).lines() if line.kind == "label"]
        self.assertEqual(len(labels), len(set(labels)))

    def test_merged_image_equals_the_units_included_one_after_the_other(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            passes = ["intrinsics"]         # sin el, `__gpu_tid` queda sin definir
            (temp / "host.s").write_text(optimize(HOST, passes), encoding="utf-8")
            (temp / "kernels.s").write_text(optimize(KERNELS, passes), encoding="utf-8")
            (temp / "all.s").write_text(
                optimize(merge_sources([("host.s", HOST), ("kernels.s", KERNELS)]), passes), encoding="utf-8")
            separate = assemble_bytes('.include "crt0.s"\n.include "host.s"\n.include "kernels.s"\n',
                                      temp, "a.asm", (RUNTIME,))
            together = assemble_bytes('.include "crt0.s"\n.include "all.s"\n', temp, "b.asm", (RUNTIME,))
        self.assertEqual(separate, together)

    def test_numbers_inside_strings_are_left_alone(self):
        first = '.text\nmain:\nBRA L.1\nL.1:\nJR R31\n'
        second = '.text\nf:\nBRA L.1\nL.1:\nJR R31\n.data\ns:\n.asciz "L.1 y __sf.2"\n'
        merged = merge_sources([("a.s", first), ("b.s", second)])
        self.assertIn('"L.1 y __sf.2"', merged)
        self.assertIn("BRA L.2", merged)

    def test_a_symbol_defined_in_two_units_is_an_error(self):
        unit = ".text\nf:\nJR R31\n"
        with self.assertRaisesRegex(OptError, "'f' definido en a.s y en b.s"):
            merge_sources([("a.s", unit), ("b.s", unit)])

    def test_command_line_merges_several_inputs(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            (temp / "host.s").write_text(HOST, encoding="utf-8")
            (temp / "kernels.s").write_text(KERNELS, encoding="utf-8")
            self.assertEqual(optimize_main([str(temp / "host.s"), str(temp / "kernels.s"),
                                            "-o", str(temp / "all.s")]), 0)
            text = (temp / "all.s").read_text(encoding="utf-8")
        self.assertRegex(text, r"\nGETTID R\d+\n")      # el pipeline completo puede cambiar de registro (leafregs)
        self.assertEqual(text.count("main:"), 1)


# Hojas como las deja el pipeline antes de `inline` (sin marco: `deadsaves` cambio el guardado de R29 por una copia).
INLINE_LEAVES = """\
.text
.align 4
min2:
ADD R4, R29, R0
BGE R1, R2, L.8
ADD R29, R1, R0
BRA L.9
L.8:
ADD R29, R2, R0
L.9:
ADD R1, R29, R0
ADD R29, R4, R0
JR R31
.align 4
abs2:
BGE R1, R0, L.16
SUB R1, R0, R1
JR R31
L.16:
JR R31
"""


class InlineTest(unittest.TestCase):
    """`inline`: las llamadas a hojas pequenas de la unidad pasan a ser su cuerpo."""

    def run_pass(self, source):
        stats = {}
        return lines_of(optimize(source, ["inline"], stats=stats)), stats

    def test_a_small_leaf_is_copied_with_new_labels_and_the_returns_jump_behind_the_call(self):
        out, stats = self.run_pass(INLINE_LEAVES + ".globl f\n.align 4\nf:\nJAL R31, abs2\nJAL R31, abs2\nHALT\n")
        body = out[out.index("f:") + 1:]
        self.assertEqual(stats["inline.expanded"], 2)
        self.assertNotIn("JAL R31, abs2", body)
        self.assertNotIn("JR R31", body)
        labels = [line for line in body if line.endswith(":")]
        self.assertEqual(len(labels), len(set(labels)), body)                  # cada copia con las suyas
        self.assertNotIn("L.16:", body)
        # el JR del medio salta detras de la llamada; el ultimo cae ahi
        first_after = labels[1]
        self.assertIn(f"BRA {first_after[:-1]}", body)

    def test_what_cannot_be_copied_is_still_called(self):
        cases = {
            "calls": "g:\nJAL R31, min2\nJR R31\n",
            "frame": "g:\nADDI R30, R30, -16\nADDI R30, R30, 16\nJR R31\n",
            "link": "g:\nADD R5, R31, R0\nJR R5\n",
            "big": "g:\n" + "ADDI R1, R1, 1\n" * 9 + "JR R31\n",
            "falls": "g:\nADDI R1, R1, 1\n",
            "foreign label": "g:\nBRA min2\n",
            "opaque": "__mini_g:\nJR R31\n",
        }
        for name, callee in cases.items():
            target = callee.split(":", 1)[0]
            with self.subTest(name):
                out, stats = self.run_pass(INLINE_LEAVES + ".align 4\n" + callee
                                           + f".align 4\nf:\nJAL R31, {target}\nHALT\n")
                self.assertIn(f"JAL R31, {target}", out[out.index("f:"):])
        out, _ = self.run_pass(".text\nf:\nJAL R31, elsewhere\nHALT\n")       # de otra unidad
        self.assertIn("JAL R31, elsewhere", out)

    def test_programs_give_the_same_registers_with_and_without_the_pass(self):
        """Cadenas de llamadas a `min2`/`abs2` con valores al azar, en el simulador de la CPU: el resultado de la
        maquina, no el texto. R29 lo pisa `min2` por dentro y tiene que volver como estaba."""
        for seed in range(100):
            rng = random.Random(seed)
            lines = ["LI R29, 1234"]
            for n in range(9):
                lines += [f"LI R1, {rng.choice(POOL)}", f"LI R2, {rng.choice(POOL)}",
                          f"JAL R31, {rng.choice(('min2', 'abs2'))}", f"ADD R{16 + n}, R1, R0"]
            source = ".text\n.globl f\nf:\n" + "\n".join(lines) + "\nADD R25, R29, R0\nHALT\n" + INLINE_LEAVES
            optimized = optimize(source, ["inline"])
            with self.subTest(seed=seed):
                self.assertNotIn("JAL", optimized)
                self.assertEqual(final_registers(optimized, 0), final_registers(source, 0), optimized)


def leaf_program(rng: random.Random, frame: bool) -> str:
    """`main` llama a una hoja `f` que usa preservados (de R17..R25) y los guarda en la pila o en copias, como los
    deja lcc y `stackslots`. Tras la llamada, R16 es el resultado y R17..R25 tienen que seguir como estaban."""
    kept = rng.sample(range(17, 26), rng.randint(1, 4))
    main = [f"LI R{r}, {rng.choice(POOL)}" for r in range(17, 26)]
    main += [f"LI R1, {rng.choice(POOL)}", f"LI R2, {rng.choice(POOL)}", "JAL R31, f", "ADD R16, R1, R0", "HALT"]
    if frame:
        enter = ["ADDI R30, R30, -48", *(f"STORE R{r}, R30, {4 * i}" for i, r in enumerate(kept)),
                 f"STORE R31, R30, {4 * len(kept)}"]
        leave = [*(f"LOAD R{r}, R30, {4 * i}" for i, r in enumerate(kept)), f"LOAD R31, R30, {4 * len(kept)}",
                 "ADDI R30, R30, 48"]
    else:
        enter = [f"ADD R{5 + i}, R{r}, R0" for i, r in enumerate(kept)]
        leave = [f"ADD R{r}, R{5 + i}, R0" for i, r in enumerate(kept)]
    body = [f"{rng.choice(('ADD', 'SUB', 'XOR'))} R{r}, R{rng.choice((1, 2))}, R{rng.choice((1, 2))}" for r in kept]
    sources = [1, 2, *kept]
    for _ in range(8):
        dest = rng.choice([*kept, 11, 12, 13])
        body.append(f"{rng.choice(R3_OPS)} R{dest}, R{rng.choice(sources)}, R{rng.choice(sources)}")
        sources.append(dest)
    body += [f"BEQ R{kept[0]}, R0, L.1", f"ADD R1, R{rng.choice(sources)}, R{rng.choice(sources)}", "BRA L.2",
             "L.1:", f"SUB R1, R{rng.choice(sources)}, R{rng.choice(sources)}", "L.2:"]
    return ".text\nmain:\n" + "\n".join(main) + "\nf:\n" + "\n".join(enter + body + leave) + "\nJR R31\n"


class KernelCallsTest(unittest.TestCase):
    """`kernelcalls`: en un kernel, cada JAL pasa a ser el cuerpo entero de la funcion (la GPU no tiene JAL)."""

    HELPERS = """\
.text
leaf:
ADDI R1, R1, 1
JR R31
framed:
ADDI R30, R30, -16
STORE R31, R30, 8
STORE R29, R30, 0
ADD R29, R1, R0
JAL R31, leaf
ADD R1, R1, R29
LOAD R29, R30, 0
LOAD R31, R30, 8
ADDI R30, R30, 16
JR R31
"""

    def run_pass(self, kernel_body, helpers=HELPERS):
        stats = {}
        source = helpers + f".globl __kernel_k\n__kernel_k:\n{kernel_body}\nJR R31\n"
        unit = parse_unit(source, "k.s")
        PASSES["kernelcalls"][0](unit, stats)
        kernel = next(f for f in unit.functions() if f.name == "__kernel_k")
        return [line.render() for line in kernel.body], stats

    def test_nested_calls_with_frames_are_expanded_and_the_link_saves_go(self):
        body, stats = self.run_pass("JAL R31, framed\nJAL R31, leaf")
        self.assertFalse([line for line in body if line.startswith("JAL")], body)
        self.assertFalse([line for line in body if "R31" in line and line != "JR R31"], body)   # sin guardados de R31
        self.assertIn("STORE R29, R30, 0", body)                                  # los de R29, si
        self.assertEqual(stats["kernelcalls.expanded"], 3)                       # framed, su leaf y la otra leaf

    def test_what_cannot_be_expanded_is_an_error_with_the_name(self):
        cases = {
            "otra unidad": ("JAL R31, memcpy", "", "memcpy: no esta en la unidad"),
            "recursion": ("JAL R31, ping", "ping:\nJAL R31, pong\nJR R31\npong:\nJAL R31, ping\nJR R31\n",
                          "recursiva \\(ping -> pong -> ping\\)"),
            "puntero": ("JAL R31, f", "f:\nJALR R31, R5, 0\nJR R31\n", "llama por un puntero"),
            "helper privado": ("JAL R31, __mini_f", "__mini_f:\nJR R31\n", "ABI privada"),
        }
        for name, (call, helpers, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(OptError, message):
                self.run_pass(call, ".text\n" + helpers)

    def test_functions_that_are_not_kernels_keep_their_calls(self):
        unit = parse_unit(self.HELPERS, "k.s")
        PASSES["kernelcalls"][0](unit, {})
        self.assertIn("JAL R31, leaf", [line.render() for line in unit.lines()])


class LaneStackTest(unittest.TestCase):
    """`lanestack`: un kernel no puede salirse de los 512 bytes de pila de su lane."""

    def run_pass(self, body: str) -> dict:
        source = (".text\n.globl __kernel_k\n__kernel_k:\nGETTID R5\nMOVI R6, 512\nMUL R5, R5, R6\n"
                  f"LI R30, __gpu_stack+496\nADD R30, R30, R5\n{body}\nEXIT\n")
        stats = {}
        PASSES["lanestack"][0](parse_unit(source, "k.s"), stats)
        return stats

    def test_frames_that_fit_pass(self):
        self.run_pass("ADDI R30, R30, -480\nSTORE R1, R30, 0\nSTORE R2, R30, 480+12\nADDI R30, R30, 480")

    def test_a_frame_deeper_than_the_lane_stack_is_an_error(self):
        with self.assertRaisesRegex(OptError, "los marcos llegan a 600 bytes de pila y cada lane tiene 496"):
            self.run_pass("ADDI R30, R30, -200\nADDI R30, R30, -400\nSTORE R1, R30, 0\nADDI R30, R30, 600")

    def test_an_access_above_the_home_area_is_an_error(self):
        with self.assertRaisesRegex(OptError, "STORE R1, R30, 16 cae fuera de la pila de la lane"):
            self.run_pass("STORE R1, R30, 16")

    def test_unknown_stack_is_counted_not_checked(self):
        stats = self.run_pass("BEQ R1, R0, L.1\nADDI R30, R30, -8\nL.1:\nSTORE R1, R30, 0")
        self.assertEqual(stats["lanestack.unknown"], 1)


class MarksTest(unittest.TestCase):
    """`marks`: etiquetas `__inl$...` donde cambia la funcion expandida en linea, para el perfil."""

    def marked(self, kernel_body):
        source = KernelCallsTest.HELPERS + f".globl __kernel_k\n__kernel_k:\n{kernel_body}\nJR R31\n"
        unit = parse_unit(source, "dir/k-1.s")
        PASSES["kernelcalls"][0](unit, {})
        return unit, next(f for f in unit.functions() if f.name == "__kernel_k")

    def run_marks(self, unit, kernel):
        PASSES["marks"][0](unit, {})
        return [line.render() for line in kernel.body]

    def test_each_change_of_expanded_function_gets_a_label_with_its_path(self):
        unit, kernel = self.marked("ADDI R1, R1, 2\nJAL R31, framed\nADDI R1, R1, 3")
        body = self.run_marks(unit, kernel)
        marks = [line for line in body if line.startswith("__inl$")]
        self.assertEqual(marks, ["__inl$k_1$__kernel_k$1$framed:",            # la unidad, sin caracteres raros
                                 "__inl$k_1$__kernel_k$2$framed$leaf:",
                                 "__inl$k_1$__kernel_k$3$framed:",
                                 "__inl$k_1$__kernel_k$4:"])                   # de vuelta en el kernel
        self.assertLess(body.index("ADDI R1, R1, 2"), body.index(marks[0]))
        self.assertGreater(body.index("ADDI R1, R1, 3"), body.index(marks[3]))
        self.assertEqual(body[body.index(marks[1]) + 1], "ADDI R1, R1, 1")    # el cuerpo de leaf

    def test_a_line_a_pass_creates_takes_its_neighbours_origin_only_if_they_agree(self):
        unit, kernel = self.marked("JAL R31, leaf\nJAL R31, leaf")
        first = next(i for i, line in enumerate(kernel.body) if line.kind == "instr" and line.origin == ("leaf",))
        kernel.body.insert(first + 1, instr("ADDI", "R2", "R2", "1"))         # nueva (sin origen), dentro de leaf
        body = self.run_marks(unit, kernel)
        # Las dos leaf van seguidas (sin nada del kernel entre ellas): una marca para las dos y otra a la vuelta.
        self.assertEqual(sum(line.startswith("__inl$") for line in body), 2)
        added = body.index("ADDI R2, R2, 1")
        self.assertTrue(body[added - 2].startswith("__inl$") and body[added - 2].endswith("$leaf:"))
        # Entre dos expansiones de leaf, una linea del propio kernel sigue siendo del kernel.
        unit, kernel = self.marked("JAL R31, leaf\nADDI R3, R3, 1\nJAL R31, leaf")
        body = self.run_marks(unit, kernel)
        own = body.index("ADDI R3, R3, 1")
        self.assertTrue(re.fullmatch(r"__inl\$k_1\$__kernel_k\$\d+:", next(
            line for line in reversed(body[:own]) if line.startswith("__inl$"))))

    def test_functions_without_expanded_code_are_left_alone(self):
        unit = parse_unit(KernelCallsTest.HELPERS, "k.s")
        before = [line.render() for line in unit.lines()]
        PASSES["marks"][0](unit, {})
        self.assertEqual([line.render() for line in unit.lines()], before)

    def test_rereading_the_output_keeps_the_marks_inside_their_function(self):
        unit, kernel = self.marked("JAL R31, framed")
        self.run_marks(unit, kernel)
        names = [function.name for function in parse_unit(render_unit(unit), "k.s").functions()]
        self.assertEqual(names, ["leaf", "framed", "__kernel_k"])

    def test_the_marks_assemble_and_are_the_last_pass(self):
        unit, kernel = self.marked("JAL R31, framed")
        self.run_marks(unit, kernel)
        assemble_bytes(render_unit(unit).replace("JAL R31, leaf", "ADDI R1, R1, 1"))
        self.assertEqual(DEFAULT_PASSES[-1], "marks")


class LeafRegsTest(unittest.TestCase):
    """`leafregs`: en una funcion sin llamadas, los preservados que guarda pasan a registros libres."""

    def run_pass(self, source):
        stats = {}
        return lines_of(optimize(source, ["leafregs"], stats=stats)), stats

    def test_a_register_saved_in_a_copy_becomes_the_copy(self):
        out, stats = self.run_pass(".text\nf:\nADD R5, R29, R0\nADD R29, R1, R2\nADD R1, R29, R29\n"
                                   "ADD R29, R5, R0\nJR R31\n")
        self.assertEqual(out[out.index("f:") + 1:], ["ADD R5, R1, R2", "ADD R1, R5, R5", "JR R31"])
        self.assertEqual(stats["leafregs.registers"], 1)

    def test_registers_saved_on_the_stack_move_to_free_ones_and_the_frame_goes(self):
        out, stats = self.run_pass(".text\nf:\nADDI R30, R30, -16\nSTORE R28, R30, 0\nSTORE R29, R30, 4\n"
                                   "STORE R31, R30, 8\nADD R29, R1, R2\nADD R28, R29, R1\nADD R1, R28, R29\n"
                                   "LOAD R28, R30, 0\nLOAD R29, R30, 4\nLOAD R31, R30, 8\nADDI R30, R30, 16\nJR R31\n")
        self.assertFalse(any(re.search(r"R(2[89]|30)\b", line) for line in out), out)
        self.assertEqual(stats["leafregs.registers"], 3)                       # R28, R29 y R31

    def test_what_is_left_alone(self):
        cases = {
            "calls": "ADD R5, R29, R0\nADD R29, R1, R0\nJAL R31, g\nADD R1, R29, R0\nADD R29, R5, R0\nJR R31\n",
            "reads the incoming value": "ADD R5, R29, R0\nADD R1, R29, R1\nADD R29, R5, R0\nJR R31\n",
            "holder used elsewhere": "ADD R5, R29, R0\nADD R29, R1, R0\nADD R1, R5, R29\nADD R29, R5, R0\nJR R31\n",
            "slot address": "ADDI R30, R30, -16\nSTORE R29, R30, 0\nADDI R1, R30, 0\nADD R29, R1, R0\n"
                            "LOAD R29, R30, 0\nADDI R30, R30, 16\nJR R31\n",
        }
        for name, body in cases.items():
            with self.subTest(name):
                out, stats = self.run_pass(f".text\nf:\n{body}")
                self.assertIn("R29", " ".join(out))
                self.assertNotIn("leafregs.registers", stats)
        out, stats = self.run_pass(".text\n__kernel_k:\nADD R5, R29, R0\nADD R29, R1, R0\nADD R29, R5, R0\nEXIT\n")
        self.assertNotIn("leafregs.registers", stats)

    def test_programs_give_the_same_result_and_keep_the_preserved_registers(self):
        """En el simulador de la CPU: el resultado (R16) y los preservados (R17..R25) tras la llamada."""
        renamed = 0
        for seed in range(200):
            rng = random.Random(seed)
            source = leaf_program(rng, frame=seed % 2 == 0)
            stats: dict = {}
            optimized = optimize(source, ["leafregs"], stats=stats)
            renamed += stats.get("leafregs.registers", 0)
            with self.subTest(seed=seed):
                self.assertEqual(final_registers(optimized, 0), final_registers(source, 0), source + "\n---\n" + optimized)
        self.assertGreater(renamed, 200)

TUI = ROOT / "v.tui"
RCC = ROOT / "u.lcc" / "build" / ("rcc.exe" if sys.platform == "win32" else "rcc")


@unittest.skipUnless((TUI / "tui_unity_mini.c").exists() and RCC.exists()
                     and (shutil.which("cl") or sys.platform != "win32"),
                     "hace falta el submodulo v.tui, u.lcc/build/rcc y un preprocesador de C (cl en el PATH)")
class TuiDemoTest(unittest.TestCase):
    """La demo de v.tui (unas 12.000 instrucciones de C que nadie escribio para `mini-opt`) compilada con
    y sin los pases: tiene que dibujar la misma pantalla, ocupar menos y ejecutar menos."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        temp = Path(cls.temp.name)
        (temp / "keys.bin").write_bytes(b"\x1b")
        cls.runs = {}
        cls.run_tool("mini-lcc", "tui_unity_mini.c", "-o", str(temp / "raw.s"), cwd=TUI)
        cls.run_tool("mini-opt", str(temp / "raw.s"), "-o", str(temp / "opt.s"))
        for name in ("raw", "opt"):
            cls.run_tool("mini-asm", str(temp / f"{name}.s"), "-o", str(temp / f"{name}.bin"))
            done = cls.run_tool("minicpu", str(temp / f"{name}.bin"), "--serial-input", str(temp / "keys.bin"),
                                "--console-output", str(temp / f"{name}.txt"), "--run-limit", "50000000")
            cls.runs[name] = (int(re.search(r"HALT tras (\d+) instrucciones", done.stdout).group(1)),
                              (temp / f"{name}.txt").read_text(encoding="utf-8"),
                              (temp / f"{name}.bin").stat().st_size)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def run_tool(cls, tool: str, *args: str, cwd: Path = ROOT):
        script = ROOT / "2.cpu-sim-func" / "minicpu_sim.py" if tool == "minicpu" else ROOT / "tools" / tool
        done = subprocess.run([sys.executable, str(script), *args], cwd=cwd, capture_output=True, text=True)
        if done.returncode != 0:
            raise AssertionError(f"{tool} {' '.join(args)}\n{done.stdout}\n{done.stderr}")
        return done

    def test_the_screen_is_the_same_with_and_without_the_passes(self):
        raw, optimized = self.runs["raw"][1], self.runs["opt"][1]
        self.assertIn("File", raw.splitlines()[0])
        self.assertIn("F1 Help", raw.splitlines()[29])
        self.assertEqual(optimized, raw)

    def test_it_executes_clearly_fewer_instructions(self):
        raw, optimized = self.runs["raw"][0], self.runs["opt"][0]
        self.assertLess(optimized, raw * 0.95, f"{raw} -> {optimized}")      # medido: -16,0 %

    def test_the_binary_is_smaller(self):
        raw, optimized = self.runs["raw"][2], self.runs["opt"][2]
        self.assertLess(optimized, raw * 0.98, f"{raw} -> {optimized}")       # medido: -5,6 %


class RetargetTest(unittest.TestCase):
    def run_pass(self, body: str, ret32: bool = True):
        stats = {}
        source = ".text\n.globl f\nf:\n" + ("; @miniopt ret32\n" if ret32 else "") + body + "\nJR R31\n"
        return lines_of(optimize(source, ["retarget", "dce"], stats=stats)), stats

    def test_an_intrinsic_result_goes_straight_to_its_copy(self):
        out, stats = self.run_pass("ADD R2, R25, R0\nMIN R1, R20, R25\nADD R20, R1, R0\nADDI R1, R20, 1")
        self.assertIn("MIN R20, R20, R25", out)
        self.assertNotIn("ADD R20, R1, R0", out)
        self.assertNotIn("ADD R2, R25, R0", out)          # ret32: el JR no lee R2
        self.assertEqual(stats["retarget.rewritten"], 1)

    def test_without_ret32_r2_may_be_returned(self):
        out, _ = self.run_pass("ADD R2, R25, R0\nMIN R1, R20, R25\nADD R20, R1, R0\nADDI R1, R20, 1",
                               ret32=False)
        self.assertIn("ADD R2, R25, R0", out)

    def test_the_source_still_read_later_keeps_the_copy(self):
        out, _ = self.run_pass("CLZ R1, R7\nADD R20, R1, R0\nADD R1, R1, R20")
        self.assertIn("CLZ R1, R7", out)
        self.assertIn("ADD R20, R1, R0", out)

    def test_the_destination_read_in_between_keeps_the_copy(self):
        out, _ = self.run_pass("MAX R1, R7, R8\nSTORE R20, R30, 0\nADD R20, R1, R0\nADD R1, R20, R0")
        self.assertIn("MAX R1, R7, R8", out)

    def test_a_label_in_between_keeps_the_copy(self):
        out, _ = self.run_pass("MAX R9, R7, R8\nL.3:\nADD R20, R9, R0\nADD R1, R20, R0")
        self.assertIn("MAX R9, R7, R8", out)

    def test_a_call_is_not_retargeted(self):
        out, _ = self.run_pass("JAL R31, g\nADD R20, R1, R0\nADD R1, R20, R0")
        self.assertIn("ADD R20, R1, R0", out)

    def test_same_results_in_the_simulator(self):
        source = """.text
.globl f
f:
LI R7, -5
MOVI R8, 7
MIN R1, R7, R8
ADD R20, R1, R0
CLZ R9, R8
ADD R21, R9, R0
MAX R1, R20, R21
ADD R22, R1, R0
HALT
"""
        self.assertEqual(final_registers(optimize(source), 0), final_registers(source, 0))


class FP32SemanticsTest(unittest.TestCase):
    def test_optimizer_preserves_fp_dependencies(self):
        source = """.text
.globl f
f:
LI R1, 0x3fc00000
LI R2, 0x40100000
FADD R16, R1, R2
FSUB R17, R16, R1
FMUL R18, R17, R1
FDIV R19, R18, R1
FDIV R20, R1, R0
HALT
"""
        expected = final_registers(source, 0)
        self.assertEqual(expected[:5], [0x40700000, 0x40100000, 0x40580000,
                                       0x40100000, 0x7f800000])
        self.assertEqual(final_registers(optimize(source), 0), expected)


class ForceInlineTest(unittest.TestCase):
    """`#pragma miniopt inline f` (rcc lo deja como `; @miniopt inline f`): cada `JAL` a f pasa a ser su cuerpo."""

    PROGRAM = """\
.text
; @miniopt inline add5
.globl main
.align 4
main:
ADDI R30, R30, -32
STORE R31, R30, 20
MOVI R1, 1
MOVI R2, 2
MOVI R3, 3
MOVI R4, 4
MOVI R15, 5
STORE R15, R30, 16
JAL R31, add5
ADD R16, R1, R0
LOAD R31, R30, 20
ADDI R30, R30, 32
HALT
.align 4
add5:
ADDI R30, R30, -16
LOAD R15, R30, 16+16
ADD R1, R1, R2
ADD R1, R1, R3
ADD R1, R1, R4
ADD R1, R1, R15
ADDI R30, R30, 16
JR R31
"""

    def test_marked_function_is_expanded_without_its_unused_frame(self):
        unit = parse_unit(self.PROGRAM, "p.s")
        stats = {}
        PASSES["forceinline"][0](unit, stats)
        main = render_unit(unit).split("main:")[1].split("add5:")[0]
        self.assertEqual(stats["forceinline.expanded"], 1)
        self.assertNotIn("JAL", main)
        self.assertNotIn("ADDI R30, R30, -16", main)
        self.assertIn("LOAD R15, R30, 16", main)     # el quinto argumento, sin el marco del llamado

    def test_leaf_loses_its_saved_registers(self):
        # add5 guardando R16, como sale de lcc: en la copia pasa a un temporal y no queda ni guardado ni marco
        program = self.PROGRAM.replace("""ADDI R30, R30, -16
LOAD R15, R30, 16+16
""", """ADDI R30, R30, -16
STORE R16, R30, 0
LOAD R15, R30, 16+16
ADD R16, R15, R0
ADD R15, R16, R0
""").replace("""ADD R1, R1, R15
ADDI R30, R30, 16
""", """ADD R1, R1, R15
LOAD R16, R30, 0
ADDI R30, R30, 16
""")
        unit = parse_unit(program, "p.s")
        PASSES["forceinline"][0](unit, {})
        main, callee = render_unit(unit).split("main:")[1].split("add5:")
        self.assertNotIn("STORE R16", main)
        self.assertNotIn("ADDI R30, R30, -16", main)
        self.assertIn("STORE R16, R30, 0", callee)      # la original no se toca
        self.assertEqual(final_registers(program, 0)[0], 15)
        self.assertEqual(final_registers(optimize(program), 0)[0], 15)

    def test_result_is_the_same(self):
        self.assertEqual(final_registers(self.PROGRAM, 0)[0], 15)
        self.assertEqual(final_registers(optimize(self.PROGRAM), 0)[0], 15)

    def test_unknown_name_is_an_error(self):
        unit = parse_unit(self.PROGRAM.replace("inline add5", "inline add6"), "p.s")
        with self.assertRaises(OptError):
            PASSES["forceinline"][0](unit, {})


class DeadLocalStoreTest(unittest.TestCase):
    """`deadstores` borra la escritura de un local que nadie lee, y solo esa."""

    def stores(self, body):
        unit = parse_unit(".text\nf:\nADDI R30, R30, -32\n" + body + "\nADDI R30, R30, 32\nJR R31\n", "s.s")
        PASSES["deadstores"][0](unit, {})
        return [line for line in render_unit(unit).splitlines() if line.startswith("STORE")]

    def test_unread_local_is_removed(self):
        self.assertEqual(self.stores("; @miniopt alias local:f.x\nSTORE R1, R30, 8"), [])

    def test_read_local_stays(self):
        body = "; @miniopt alias local:f.x\nSTORE R1, R30, 8\nLOAD R2, R30, 8"
        self.assertEqual(self.stores(body), ["STORE R1, R30, 8"])

    def test_volatile_local_stays(self):
        self.assertEqual(self.stores("; @miniopt alias local:f.x volatile\nSTORE R1, R30, 8"), ["STORE R1, R30, 8"])

    def test_store_through_another_register_stays(self):
        # MMIO: una direccion constante en un registro que no es R30
        body = "LI R5, 2149580800\nSTORE R1, R5, 0\n; @miniopt alias unknown\nSTORE R1, R5, 4"
        self.assertEqual(len(self.stores(body)), 2)

    def test_untagged_store_stays(self):
        self.assertEqual(self.stores("STORE R1, R30, 0"), ["STORE R1, R30, 0"])      # un argumento saliente

    def test_local_whose_address_is_taken_stays(self):
        body = "; @miniopt alias local:f.a\nSTORE R1, R30, 12\nADDI R1, R30, 8"
        self.assertEqual(self.stores(body), ["STORE R1, R30, 12"])


class PromoteTest(unittest.TestCase):
    """`promote`: las variables de pila de un bucle, a temporales libres, guardadas alrededor de las llamadas."""

    # i y total viven en la pila; la llamada (una de cada vez que i == 2) pisa todos los temporales
    PROGRAM = """\
.text
.globl main
.align 4
main:
ADDI R30, R30, -32
STORE R31, R30, 28
; @miniopt alias local:main.i
STORE R0, R30, 16
; @miniopt alias local:main.total
STORE R0, R30, 20
MOVI R16, 5
L.1:
; @miniopt alias local:main.total
LOAD R15, R30, 20
; @miniopt alias local:main.i
LOAD R14, R30, 16
ADD R15, R15, R14
; @miniopt alias local:main.total
STORE R15, R30, 20
MOVI R13, 2
BNE R14, R13, L.2
JAL R31, trash
L.2:
; @miniopt alias local:main.i
LOAD R14, R30, 16
ADDI R14, R14, 1
; @miniopt alias local:main.i
STORE R14, R30, 16
BLT R14, R16, L.1
L.3:
; @miniopt alias local:main.total
LOAD R16, R30, 20
LOAD R31, R30, 28
ADDI R30, R30, 32
HALT
.align 4
trash:
MOVI R5, 99
MOVI R6, 99
MOVI R7, 99
MOVI R8, 99
JR R31
"""

    def promoted(self, source):
        unit = parse_unit(source, "p.s")
        stats = {}
        PASSES["promote"][0](unit, stats)
        return render_unit(unit), stats

    def test_a_dead_preserved_register_needs_no_save_around_the_call(self):
        # la funcion vuelve con `JR` y salva R27, que no usa: ahi cabe una variable y la llamada no la pisa
        source = self.PROGRAM.replace("STORE R31, R30, 28\n", "STORE R31, R30, 28\nSTORE R27, R30, 24\n", 1)
        source = source.replace("LOAD R31, R30, 28\n", "LOAD R31, R30, 28\nLOAD R27, R30, 24\n", 1)
        source = source.replace("HALT\n", "JR R31\n", 1)
        text, stats = self.promoted(source)
        self.assertEqual(stats["promote.preserved"], 1)
        before, after = text.split("JAL R31, trash")[0], text.split("JAL R31, trash")[1]
        self.assertIn("R27", text.split("L.1:")[1])
        self.assertNotIn("STORE R27", before.split("L.1:")[1])
        self.assertNotIn("LOAD R27", after.split("L.3:")[0])

    def test_an_unused_preserved_register_gets_saved_and_holds_a_variable(self):
        # la funcion vuelve con `JR` y no salva R17..R29: se les pone guardado para poder usarlos
        source = self.PROGRAM.replace("HALT\n", "JR R31\n", 1).replace("ADDI R30, R30, -32", "ADDI R30, R30, -48").replace(
            "ADDI R30, R30, 32", "ADDI R30, R30, 48")
        text, stats = self.promoted(source)
        self.assertEqual(stats["promote.preserved"], 2)
        head, rest = text.split("L.1:")
        saves = [line for line in head.splitlines() if line.startswith("STORE R") and line.split(",")[0] == "STORE R17"]
        self.assertEqual(len(saves), 1)
        slot = saves[0].split(", ")[2]
        self.assertNotIn(int(slot), (16, 20, 28))                       # un hueco que nadie usa
        self.assertIn(f"LOAD R17, R30, {slot}\n", rest.split("JR R31")[0])
        loop = rest.split("BLT")[0]
        self.assertNotIn("LOAD", loop)                                  # ni alrededor de la llamada
        self.assertNotIn("STORE", loop)

    def test_an_unused_preserved_register_is_left_alone_without_a_free_word(self):
        source = self.PROGRAM.replace("HALT\n", "JR R31\n", 1).replace(
            "STORE R31, R30, 28\n", "STORE R31, R30, 28\nSTORE R0, R30, 24\n", 1)
        _, stats = self.promoted(source)
        self.assertEqual(stats["promote.preserved"], 0)

    def test_a_register_that_only_mirrors_a_variable_is_merged_with_it(self):
        # R8 guarda una copia de `total` (como la que deja `cse` para no releerlo): sobra en cuanto `total` sube
        source = self.PROGRAM.replace("STORE R15, R30, 20\nMOVI R13, 2",
                                      "STORE R15, R30, 20\nADD R8, R15, R0\nADD R9, R8, R0\nMOVI R13, 2")
        text, stats = self.promoted(source)
        self.assertEqual(stats["promote.mirrors"], 2)
        self.assertNotIn("ADD R8, R15, R0", text)
        self.assertEqual(final_registers(text, 0)[0], 10)

    def test_loop_slots_move_to_registers_and_survive_the_call(self):
        text, stats = self.promoted(self.PROGRAM)
        self.assertEqual(stats["promote.slots"], 2)
        loop = text.split("L.1:")[1].split("BLT")[0]
        before, after = loop.split("JAL R31, trash")
        self.assertEqual(before.count("LOAD"), 0)               # el camino normal ya no toca la pila
        self.assertEqual(before.count("STORE"), 2)              # se guardan para la llamada
        self.assertEqual(after.split("L.2:")[0].count("LOAD"), 2)
        for source in (self.PROGRAM, text):
            self.assertEqual(final_registers(source, 0)[0], 10)     # 0 + 1 + 2 + 3 + 4

    def test_cold_path_keeps_memory_and_lends_its_registers(self):
        # la rama de la llamada, marcada como rara: ahi se usan R5..R15 como temporales y las variables van a memoria
        source = self.PROGRAM.replace("JAL R31, trash", "COLD\n"
            "; @miniopt alias local:main.total\nLOAD R5, R30, 20\n"
            + "".join(f"MOVI R{r}, 7\n" for r in range(6, 13))
            + "; @miniopt alias local:main.total\nSTORE R5, R30, 20\nJAL R31, trash")
        text, stats = self.promoted(source)
        self.assertEqual(stats["promote.slots"], 2)
        cold = text.split("COLD")[1].split("L.2:")[0]
        self.assertIn("LOAD R5, R30, 20", cold)                 # el tramo raro sigue leyendo la pila
        self.assertEqual(cold.count("JAL"), 1)
        clean = [line for line in text.splitlines() if line != "COLD"]
        self.assertEqual(final_registers("\n".join(clean), 0)[0], 10)

    def test_cold_mark_becomes_an_instruction_and_disappears_at_the_end(self):
        source = (".text\n.globl main\nmain:\nLI R5, __cold_mark\nSTORE R0, R5, 0\nHALT\n"
                  ".extern __cold_mark 4\n")
        unit = parse_unit(source, "c.s")
        PASSES["intrinsics"][0](unit, {})
        self.assertIn("COLD", render_unit(unit))
        self.assertNotIn("COLD", optimize(source))

    def test_volatile_slot_stays_in_memory(self):
        text, _ = self.promoted(self.PROGRAM.replace("local:main.total", "local:main.total volatile"))
        self.assertIn("LOAD R15, R30, 20", text)

    def test_slot_whose_address_is_taken_stays_in_memory(self):
        source = self.PROGRAM.replace("MOVI R16, 5", "ADDI R5, R30, 20\nMOVI R16, 5")
        text, _ = self.promoted(source)
        self.assertIn("LOAD R15, R30, 20", text)


if __name__ == "__main__":
    unittest.main()
