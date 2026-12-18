"""Hardware backend contract and suite selection, without a connected board."""
import io
import struct
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import run_tests as runner
from backends import fpga_gpu
from backends.sim_gpu import SimGpuBackend


# MMIO v2 (1.isa/mmio.md §14). Las tres bases viajan como argumento y no
# cableadas por la misma razón de siempre: leerlas de la base equivocada no
# daría un error, daría observaciones de OTRO registro, que es peor.
WARPS = 0x8201_0000     # §14.2, descriptores de 16 B
SIMT = 0x8202_0000      # §14.3, depuración
PERF = 0x8203_0000      # §14.4, contadores


class SnapshotClient:
    def __init__(self, fault=0, config_base=WARPS):
        self.fault = fault
        self.config_base = config_base
        self.selected = (0, 0)
        self.reads = []

    def select_context(self, warp, lane):
        self.selected = warp, lane

    def read_register(self, register):
        self.reads.append((*self.selected, register))
        return self.selected[0] * 10000 + self.selected[1] * 100 + register

    def read_memory(self, address, size):
        if self.config_base <= address < self.config_base + 0x80:
            warp = (address - self.config_base) // 16
            return struct.pack('<4I', warp * 4, 0xff00 | warp, 0, 0)
        # OJO al mapa: el contador GLOBAL de retiros está en PERF+0x04, y los
        # tres de SIMT bajaron cuatro bytes al irse él del bloque. En v1 eran
        # 0x108/0x10c/0x110/0x114, todos seguidos.
        value = {PERF + 0x04: 123,       # RETIRED, global
                 SIMT + 0x08: self.fault,       # FIRST_ERROR
                 SIMT + 0x0c: 44,               # FIRST_ERROR_PC
                 SIMT + 0x10: self.selected[0] + 10}[address]  # WARP_RETIRED
        return value.to_bytes(4, 'little')


class GpuFpgaTest(unittest.TestCase):
    def test_read_actual_warp_state_and_only_requested_registers(self):
        client = SnapshotClient()
        fields = {'warp[3].lane[5].R7', 'warp[0].lane[2].R1', 'warp[3].lane[5].R9'}
        got = fpga_gpu.read_observations(
            client, SimpleNamespace(error=False), fields, WARPS, SIMT, PERF)
        self.assertEqual(got['instructions_executed'], 123)
        self.assertFalse(got['fault.present'])
        self.assertEqual(got['warp[3].pc'], 12)
        self.assertEqual(got['warp[3].active_mask'], 3)
        self.assertEqual(got['warp[3].instructions_executed'], 13)
        self.assertEqual(got['warp[3].lane[5].R7'], 30507)
        self.assertEqual(client.reads, [(0, 2, 1), (3, 5, 7), (3, 5, 9)])

    def test_warp_state_se_lee_de_la_base_que_declara_el_prototipo(self):
        """Leer los descriptores de la base equivocada no daria un error:
        daria observaciones de otra ventana, que es peor. Por eso la base viaja
        como argumento y no cableada. Se comprueba con una base inventada, no
        con la de v1: un caso anclado a «la base vieja» caduca cuando la base
        vieja deja de existir, y eso ya paso al cerrar v2."""
        inventada = 0x8209_0000
        client = SnapshotClient(config_base=inventada)
        got = fpga_gpu.read_observations(
            client, SimpleNamespace(error=False), set(), inventada, SIMT, PERF)
        self.assertEqual(got['warp[3].pc'], 12)
        self.assertEqual(got['warp[3].active_mask'], 3)

    def test_las_tres_bases_salen_del_monitor_del_prototipo(self):
        declarado = SimpleNamespace(WARP_CONFIG_BASE=0x8209_0000,
                                    SIMT_DEBUG_BASE=0x820a_0000,
                                    GPU_PERF_BASE=0x820b_0000)
        self.assertEqual(fpga_gpu.warp_config_base(declarado), 0x8209_0000)
        self.assertEqual(fpga_gpu.simt_debug_base(declarado), 0x820a_0000)
        self.assertEqual(fpga_gpu.gpu_perf_base(declarado), 0x820b_0000)
        # Un monitor que no las declare cae en las de v2, no en las de v1: si
        # un prototipo nuevo se olvida, que falle apuntando al mapa vigente.
        vacio = SimpleNamespace()
        self.assertEqual(fpga_gpu.warp_config_base(vacio), WARPS)
        self.assertEqual(fpga_gpu.simt_debug_base(vacio), SIMT)
        self.assertEqual(fpga_gpu.gpu_perf_base(vacio), PERF)

    def test_fault_lane_valid_and_unavailable_memory_address(self):
        for code, valid in [(4, True), (6, False), (2, True)]:
            with self.subTest(code=code):
                client = SnapshotClient((0x40 if valid else 0) | (3 << 3) | 5)
                got = fpga_gpu.read_observations(
                    client, SimpleNamespace(error=True, error_code=code),
                    set(), WARPS, SIMT, PERF)
                self.assertEqual(got['fault.pc'], 44)
                self.assertEqual(got['fault.warp_id'], 3)
                self.assertEqual(got['fault.core_id'], 5 if valid else None)
                if code == 2:
                    self.assertNotIn('fault.address', got)
                else:
                    self.assertIsNone(got['fault.address'])

    def test_default_suite_filters_capabilities_and_bram(self):
        skipped = {}
        accepted = []
        for path in (runner.ROOT / 'cases-gpu').rglob('test.json'):
            case = runner.load_case(path)
            reason = fpga_gpu.incompatibility(case)
            if reason:
                skipped[case['name']] = reason
            else:
                accepted.append(case['name'])
        self.assertEqual(len(accepted), 59)
        self.assertEqual(len(skipped), 21)  # +2: las variantes -lanes (mandelbrot, warp-lane-bands) piden gpu_ids
        # La version por defecto (BRAM, sin GETID ni accesos pequenos) los omite:
        # sin la capacidad pararia con 0x05 o 0x01, que es lo que produce un
        # ensamblador roto.
        self.assertIn('gpu_ids', skipped['gpu-ids-getid-family-conformance'])
        self.assertIn('gpu_ids', skipped['gpu-ids-getid-8warps'])
        self.assertIn('subword_memory', skipped['subword-lane-bytes-halves'])
        # Pinta 320x240 en 0x01000000: fuera de la memoria de la versión por
        # defecto (BRAM), pero dentro de la de las tres GPU con SDRAM.
        self.assertIn('outside memory map', skipped['demo-warp-lane-bands'])
        bands = runner.load_case(
            runner.ROOT / 'cases-gpu/demos/warp-lane-bands/test.json')
        for version in ('sdram', 'lsu2', 'smpipe'):
            with self.subTest(version=version):
                self.assertIsNone(fpga_gpu.incompatibility(bands, version))
        # Las demos de vídeo se omiten por lo que les falta a la placa, no por
        # accidente: sin ventana de vídeo, o sin captura de frame.
        self.assertIn('video', skipped['demo-mmio-selftest'])
        self.assertIn('perf_counters', skipped['demo-mmio-selftest'])
        self.assertIn('missing frame_capture', skipped['demo-plasma'])
        # plasma-nommio pinta 320x240 en memoria: sin SDRAM, la placa pararia con
        # ERROR_MEMORY_ACCESS, que es lo que le pasaba a la 12.
        self.assertIn('missing large_memory', skipped['demo-plasma-nommio'])
        self.assertIn('demo-bench', accepted)
        self.assertIn('outside memory map', skipped['gpu-mandelbrot'])
        self.assertIn('outside memory map', skipped['gpu-load-out-of-bounds'])
        self.assertIn('missing atomic_warp_faults', skipped['gpu-division-by-zero'])
        self.assertIn('gpu-mandelbrot-packed', accepted)
        self.assertIn('ssy-all-paths', accepted)

    def test_la_29_declara_getid_y_accesos_pequenos_y_ejecuta_sus_casos(self):
        """`gpu_ids` y `subword_memory` salen del RTL de la 29, y solo de el:
        ninguna otra GPU los tiene todavia."""
        self.assertLessEqual({'gpu_ids', 'subword_memory'},
                             fpga_gpu.capabilities('smpipe'))
        for version in ('bram', 'sdram', 'lsu2'):
            with self.subTest(version=version):
                self.assertFalse({'gpu_ids', 'subword_memory'} &
                                 fpga_gpu.capabilities(version))
        for nombre in ('gpu-ids/getid-8warps', 'gpu-ids/getid-reserved-type',
                       'subword/lane-bytes-halves'):
            case = runner.load_case(
                runner.ROOT / f'cases-gpu/extensions/{nombre}/test.json')
            with self.subTest(case=nombre):
                self.assertIsNone(fpga_gpu.incompatibility(case, 'smpipe'))
        # getid-family lanza warps de 4 lanes y el RTL tiene 8: solo simulador.
        familia = runner.load_case(
            runner.ROOT / 'cases-gpu/extensions/gpu-ids/getid-family/test.json')
        self.assertIn('warp_size', fpga_gpu.incompatibility(familia, 'smpipe'))
        # Los dos de fallo de memoria declaran la direccion, y el monitor no la
        # expone: se omiten por eso, no por una capacidad que falte.
        for nombre in ('subword/misaligned-halfword', 'subword/mmio-byte'):
            case = runner.load_case(
                runner.ROOT / f'cases-gpu/extensions/{nombre}/test.json')
            with self.subTest(case=nombre):
                self.assertIn('unobservable fault.address', fpga_gpu.incompatibility(case, 'smpipe'))

    def test_explicit_incompatible_case_rejected_before_hardware(self):
        path = runner.ROOT / 'cases-gpu/programs/mandelbrot/test.json'
        with patch('sys.argv', ['runner', '--backend', 'fpga-gpu', str(path)]), patch.object(runner, 'FpgaGpuBackend') as factory, patch('sys.stderr'):
            self.assertEqual(runner.main(), 2)
            factory.assert_not_called()

    def test_gpu_both_compares_gpu_keys_and_detects_mismatch(self):
        path = runner.ROOT / 'cases-gpu/scheduling/independent-pcs/test.json'
        model = SimGpuBackend(runner.REPOSITORY)
        def execute(**kwargs):
            fields = kwargs.pop('observation_fields')
            self.assertIn('warp[3].lane[7].R1', fields)
            return model.run(**kwargs)
        for broken in (False, True):
            def execute_variant(**kwargs):
                result = execute(**kwargs)
                if broken:  # noqa: B023 (se usa dentro de la misma iteracion)
                    result['observations']['warp[3].lane[7].R1'] = 0
                return result
            with self.subTest(broken=broken), patch('sys.argv', ['runner', '--backend', 'gpu-both', '--port', 'COM3', str(path)]), patch.object(runner, 'FpgaGpuBackend') as factory, redirect_stdout(io.StringIO()) as output:
                factory.return_value.run.side_effect = execute_variant
                self.assertEqual(runner.main(), 1 if broken else 0)
                self.assertNotIn('ERROR', output.getvalue())
                self.assertEqual('diferencial GPU' in output.getvalue(), broken)

    def test_monitor_revision_requires_update_from_20(self):
        from backends import board
        from unit.backends.test_board import fake_monitor
        expected = fpga_gpu.VERSIONS['bram']['monitor_version']
        monitor = fake_monitor([(2, 0), expected])
        with patch.object(board, 'upload') as upload:
            board.ensure_bitstream(monitor, 'COM3', 1, expected, runner.REPOSITORY / '12.fpga-gpu', 'fpga-gpu', 'bram', board.UploadPolicy(assume_yes=True))
        upload.assert_called_once()


if __name__ == '__main__':
    unittest.main()
