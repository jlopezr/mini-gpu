"""El marcador `$NUM_LANES` de `warps.json`.

Un kernel de GPU no puede saber cuantas lanes tiene el warp, pero GETARG le da el `arg`
de su warp. Un caso independiente de N pone `"arg": "$NUM_LANES"` y el runner lo
sustituye: los simuladores y la GPU sola con el `warp_size` del caso, la placa con el
NUM_LANES de GPU_CAPS (eso lo hace `fpga_sys` al ejecutar, y aqui solo se comprueba
que el runner se lo deja intacto).
"""

import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_tests  # noqa: E402
from tools.lane_markers import ALL_LANES_MARKER, LANES_MARKER, resolve_lanes  # noqa: E402

MANDELBROT_PACKED = ROOT / "cases-gpu" / "programs" / "mandelbrot-packed-lanes" / "test.json"


class ResolveLanesTest(unittest.TestCase):
    def test_sustituye_en_todos_los_niveles(self):
        config = {"warp_size": 8, "warps": [
            {"id": 0, "arg": LANES_MARKER},
            {"id": 1, "arg": LANES_MARKER, "extra": [LANES_MARKER, {"x": LANES_MARKER}]},
        ]}
        resuelto = resolve_lanes(config, 4)
        self.assertEqual(resuelto["warps"][0]["arg"], 4)
        self.assertEqual(resuelto["warps"][1]["arg"], 4)
        self.assertEqual(resuelto["warps"][1]["extra"], [4, {"x": 4}])

    def test_el_valor_es_un_entero(self):
        self.assertIs(type(resolve_lanes({"arg": LANES_MARKER}, 8)["arg"]), int)

    def test_no_modifica_el_original(self):
        config = {"warps": [{"id": 0, "arg": LANES_MARKER}]}
        antes = copy.deepcopy(config)
        resolve_lanes(config, 4)
        self.assertEqual(config, antes)

    def test_solo_cambia_el_marcador_exacto(self):
        config = {"warps": [{"id": 0, "arg": "0x1000", "name": f"x{LANES_MARKER}"}]}
        self.assertEqual(resolve_lanes(config, 4), config)

    def test_la_mascara_de_todas_las_lanes_es_uno_menos_que_la_potencia(self):
        config = {"warps": [{"id": 0, "active_mask": ALL_LANES_MARKER}]}
        for lanes, mascara in ((1, 0x1), (4, 0xF), (5, 0x1F), (8, 0xFF)):
            with self.subTest(lanes=lanes):
                resuelto = resolve_lanes(config, lanes)
                self.assertEqual(resuelto["warps"][0]["active_mask"], mascara)
                self.assertIs(type(resuelto["warps"][0]["active_mask"]), int)

    def test_los_dos_marcadores_conviven_y_no_se_mezclan(self):
        config = {"warps": [{"arg": LANES_MARKER, "active_mask": ALL_LANES_MARKER}]}
        self.assertEqual(resolve_lanes(config, 4)["warps"][0],
                         {"arg": 4, "active_mask": 0xF})

    def test_sin_marcador_no_cambia_nada(self):
        config = {"warp_size": 8, "warps": [{"id": 0, "pc": 0, "active_mask": 255}]}
        self.assertEqual(resolve_lanes(config, 4), config)


class BackendArgumentsTest(unittest.TestCase):
    """Que cada backend recibe el `warp_config` que le toca."""

    @classmethod
    def setUpClass(cls):
        cls.caso = run_tests.load_case(MANDELBROT_PACKED, "gpu")
        cls.args = type("Args", (), dict(trace=False, trace_detail=False,
                                         trace_limit=None, trace_file=None))()

    def _args_para(self, backend, caso=None):
        return run_tests.backend_arguments(caso or self.caso, backend, self.args)

    def test_el_caso_declara_el_marcador_y_gpu_ids(self):
        self.assertIn("gpu_ids", self.caso["requires"])
        self.assertTrue(all(w["arg"] == LANES_MARKER
                            for w in self.caso["warp_config"]["warps"]))

    def test_un_simulador_recibe_el_warp_size_del_caso(self):
        for backend in ("sim-gpu", "sim-gpu-cycle", "fpga-gpu"):
            with self.subTest(backend=backend):
                warps = self._args_para(backend)["warp_config"]["warps"]
                self.assertEqual({w["arg"] for w in warps}, {8})

    def test_un_warp_size_distinto_se_respeta(self):
        caso = copy.deepcopy(self.caso)
        caso["warp_config"]["warp_size"] = 4
        warps = self._args_para("sim-gpu", caso)["warp_config"]["warps"]
        self.assertEqual({w["arg"] for w in warps}, {4})

    def test_la_placa_con_fpga_sys_recibe_el_marcador_sin_resolver(self):
        warps = self._args_para("fpga-sys")["warp_config"]["warps"]
        self.assertEqual({w["arg"] for w in warps}, {LANES_MARKER})

    def test_el_caso_cargado_no_se_modifica(self):
        antes = copy.deepcopy(self.caso["warp_config"])
        self._args_para("sim-gpu")
        self.assertEqual(self.caso["warp_config"], antes)

class EsperadoPorLanesTest(unittest.TestCase):
    """`"file": "expected-{lanes}.bin"`: un esperado por cada N que el caso soporta."""

    @classmethod
    def setUpClass(cls):
        cls.ruta = ROOT / "cases-gpu" / "demos" / "warp-lane-bands-lanes" / "test.json"
        cls.caso = run_tests.load_case(cls.ruta, "gpu")
        (cls.rango, cls.variantes), = cls.caso["expected"]["memory_by_lanes"].items()

    def test_carga_una_variante_por_cada_n_soportado(self):
        self.assertEqual(sorted(self.variantes), [1, 2, 4, 5, 8])
        self.assertEqual(len({len(datos) for datos in self.variantes.values()}), 1)

    def test_las_variantes_son_distintas_entre_si(self):
        self.assertEqual(len(set(self.variantes.values())), len(self.variantes))

    def test_memory_lleva_la_del_warp_size_del_caso(self):
        self.assertEqual(self.caso["expected"]["memory"][self.rango], self.variantes[8])

    def test_con_n_igual_a_8_es_el_esperado_del_original(self):
        original = (ROOT / "cases-gpu" / "demos" / "warp-lane-bands" / "expected.bin").read_bytes()
        self.assertEqual(self.variantes[8], original)

    def _resultado(self, memoria, **extra):
        return {"halted": True, "error": False, "error_code": 0, "pc": 0,
                "registers": {}, "memory": {self.rango: memoria}, "observations": {}, **extra}

    def test_compara_con_las_lanes_que_informa_el_backend(self):
        resultado = self._resultado(self.variantes[4], lanes=4)
        self.assertEqual(run_tests.compare_result(self.caso, resultado, "fpga-sys"), [])

    def test_si_el_backend_no_informa_se_usa_el_warp_size_del_caso(self):
        resultado = self._resultado(self.variantes[8])
        self.assertEqual(run_tests.compare_result(self.caso, resultado, "sim-gpu"), [])

    def test_una_imagen_de_otro_n_falla(self):
        resultado = self._resultado(self.variantes[8], lanes=4)
        errores = run_tests.compare_result(self.caso, resultado, "fpga-sys")
        self.assertTrue(any("memoria" in e for e in errores), errores)

    def test_un_n_sin_esperado_se_dice_y_no_revienta(self):
        resultado = self._resultado(self.variantes[8], lanes=3)
        errores = run_tests.compare_result(self.caso, resultado, "fpga-sys")
        self.assertTrue(any("no tiene esperado para 3 lanes" in e for e in errores), errores)


if __name__ == "__main__":
    unittest.main()
