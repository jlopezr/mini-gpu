import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from minigpu_sim import (
    ERROR_DIVISION_BY_ZERO,
    ERROR_EXPLICIT_TRAP,
    ERROR_INVALID_ENCODING,
    ERROR_INVALID_OPCODE,
    ERROR_MEMORY_ACCESS,
    Fault,
    InstructionLimitExceeded,
    System,
    VideoDevice,
    ERROR_SIMT,
)

HALT = 0x3F << 26
TRAP = 0x3E << 26


def imm(op, rd=0, ra=0, value=0):
    return op << 26 | rd << 21 | ra << 16 | (value & 0xFFFF)


def reg(op, rd, ra, rb):
    return op << 26 | rd << 21 | ra << 16 | rb << 11


def program(*words):
    return struct.pack('<' + 'I' * len(words), *words)


class MiniGpuTest(unittest.TestCase):
    def test_config_launches_selected_warps_at_independent_pcs(self):
        gpu = System(128, 8, 4)
        gpu.load_program(program(imm(0x10, 1, value=7), HALT,
                                 imm(0x10, 1, value=9), HALT), launch=False)
        self.assertTrue(gpu.halted)
        gpu.configure_warps({'warp_size': 4, 'warps': [
            {'id': 0, 'pc': '0x0', 'active_mask': '0x5'},
            {'id': 7, 'pc': 8, 'active_mask': 2},
            {'id': 1, 'enabled': False},
        ]})
        gpu.run(4)
        warps = gpu.streaming_multiprocessor.warps
        self.assertEqual([c.regs[1] for c in warps[0].processors], [7, 0, 7, 0])
        self.assertEqual([c.regs[1] for c in warps[7].processors], [0, 9, 0, 0])
        self.assertEqual([w.instructions_executed for w in warps], [2, 0, 0, 0, 0, 0, 0, 2])

    def test_config_resuelve_los_marcadores_de_lanes(self):
        """`$ALL_LANES_MASK` es (1<<warp_size)-1 y `$NUM_LANES` es warp_size."""
        for lanes in (1, 4, 8):
            with self.subTest(lanes=lanes):
                gpu = System(128, 8, lanes)
                gpu.load_program(program(HALT), launch=False)
                gpu.configure_warps({'warp_size': lanes, 'warps': [
                    {'id': 0, 'active_mask': '$ALL_LANES_MASK', 'arg': '$NUM_LANES'}]})
                warp = gpu.streaming_multiprocessor.warps[0]
                self.assertEqual(warp.active_mask, (1 << lanes) - 1)
                self.assertEqual(warp.arg, lanes)
    def test_config_rejects_invalid_input_without_changing_state(self):
        gpu = self.make(HALT, lanes=8)
        invalid = [{'warps': [], 'typo': 1},
                   {'warp_size': 4, 'warps': []}, {'warp_size': True, 'warps': []}]
        for entry in ({}, {'id': True}, {'id': -1}, {'id': 8}, {'id': 0.0},
                      {'id': 0, 'enabled': 'false'}, {'id': 0, 'pc': 2},
                      {'id': 0, 'pc': 128}, {'id': 0, 'pc': -4},
                      {'id': 0, 'active_mask': 256}, {'id': 0, 'active_mask': 0},
                      {'id': 0, 'active_mask': -1}, {'id': 0, 'pc': 'oops'},
                      {'id': 0, 'active_mask': True}, {'id': 0, 'mask': 1}):
            invalid.append({'warps': [entry]})
        invalid.append({'warps': [{'id': 0}, {'id': 0}]})
        before = bytes(gpu.memory)
        warp = gpu.streaming_multiprocessor.warps[0]
        for config in invalid:
            with self.subTest(config=config), self.assertRaises(ValueError):
                gpu.configure_warps(config)
            self.assertEqual((warp.pc, warp.active_mask), (0, 255))
            self.assertEqual(bytes(gpu.memory), before)

    def test_config_rejects_wrong_container_types_without_changing_state(self):
        gpu = self.make(HALT, lanes=8)
        warp = gpu.streaming_multiprocessor.warps[0]
        before = bytes(gpu.memory)
        for config in (None, [], {}, {'warps': {}}, {'warps': None},
                       {'warps': [None]}, {'warps': [[]]}):
            with self.subTest(config=config), self.assertRaises(TypeError):
                gpu.configure_warps(config)
            self.assertEqual((warp.pc, warp.active_mask), (0, 255))
            self.assertEqual(bytes(gpu.memory), before)

    def test_config_defaults_empty_and_relaunch(self):
        gpu = self.make(TRAP, lanes=8)
        gpu.run()
        self.assertTrue(gpu.error)
        gpu.configure_warps({'warps': []})
        self.assertTrue(gpu.halted)
        self.assertFalse(gpu.error)
        gpu.run(0)
        gpu.configure_warps({'warps': [{'id': 0}]})
        self.assertFalse(gpu.halted)
        self.assertEqual(gpu.streaming_multiprocessor.warps[0].active_mask, 255)
        self.assertEqual(gpu.instructions_executed, 0)
        self.assertEqual(gpu.memory[:4], program(TRAP))

    def test_profile_cli_counts_warp_instructions_per_function(self):
        import re
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'p.asm'
            source.write_text('start:\nGETTID R1\nBRA work\nwork:\nADDI R2, R1, 1\nHALT\n', encoding='utf-8')
            command = [sys.executable, str(Path(__file__).with_name('minigpu_sim.py')), str(source), '--profile']
            for extra in ([], ['--trace-limit', '1']):        # con traza, el perfil sigue contando
                with self.subTest(extra=extra):
                    result = subprocess.run(command + extra, capture_output=True, text=True, timeout=30, check=False)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    rows = dict(re.findall(r'^  (\w+) +(\d+) ', result.stdout, re.M))
                    self.assertEqual(rows, {'start': '16', 'work': '16'})     # 8 warps x 2 instrucciones
                    if extra:
                        self.assertIn('FIN: HALT', result.stderr)

    def test_config_cli(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / 'memory.bin'
            config = Path(folder) / 'launch.json'
            binary.write_bytes(program(TRAP, HALT))
            command = [sys.executable, str(Path(__file__).with_name('minigpu_sim.py')),
                       str(binary), '--config', str(config), '--memory-size', '64', '--run-limit', '1']
            config.write_text(json.dumps({'warp_size': 4, 'warps': [
                {'id': 7, 'pc': '0x4', 'active_mask': '0x3'}]}), encoding='utf-8')
            result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('HALT tras 1', result.stdout)
            result = subprocess.run(command + ['--warp-size', '8'], capture_output=True, text=True, timeout=10, check=False)
            self.assertEqual(result.returncode, 2)
            for content in ('{', 'null', '{"warps": [{"id": 8}]}',
                            '{"warps": {}}', '{"warps": [null]}'):
                config.write_text(content, encoding='utf-8')
                result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn('Traceback', result.stderr)

    def make(self, *words, warps=1, lanes=2, address=0):
        gpu = System(128, warps, lanes)
        gpu.load_program(program(*words), address)
        return gpu

    def test_halt_counted_once_per_warp_and_terminal(self):
        gpu = self.make(imm(0x10, 1, value=7), HALT, warps=3, lanes=4)
        gpu.run(6)
        self.assertTrue(gpu.halted)
        self.assertFalse(gpu.error)
        self.assertEqual(gpu.instructions_executed, 6)
        for warp in gpu.streaming_multiprocessor.warps:
            self.assertEqual((warp.pc, warp.instructions_executed, warp.active_mask), (8, 2, 0))
            self.assertTrue(all(c.regs[1] == 7 for c in warp.processors))
            self.assertFalse(warp.step(gpu))
        self.assertFalse(gpu.step())

    def test_exact_limit_across_warps_and_resume(self):
        gpu = self.make(0, HALT, warps=3)
        with self.assertRaises(InstructionLimitExceeded):
            gpu.run(4)
        self.assertEqual(gpu.instructions_executed, 4)
        self.assertFalse(gpu.error)
        gpu.run(6)
        self.assertTrue(gpu.halted)

    def test_loop_and_zero_budget(self):
        gpu = self.make((0x2F << 26) | 0x3FFFFFF)
        for limit in (0, 5):
            with self.assertRaises(InstructionLimitExceeded):
                gpu.run(limit)
            self.assertEqual(gpu.instructions_executed, limit)
        self.assertEqual(gpu.streaming_multiprocessor.warps[0].pc, 0)

    def test_errors_stop_before_other_warps_and_preserve_first_fault(self):
        for word, code in ((TRAP, ERROR_EXPLICIT_TRAP),
                           (0x3D << 26, ERROR_INVALID_OPCODE),
                           (HALT | 1, ERROR_INVALID_ENCODING),
                           (reg(0x0C, 3, 1, 2), ERROR_DIVISION_BY_ZERO)):
            with self.subTest(code=code):
                gpu = self.make(word, HALT, warps=2, address=16)
                gpu.run(10)
                self.assertTrue(gpu.halted)
                self.assertEqual((gpu.error_code, gpu.error_pc), (code, 16))
                self.assertEqual(gpu.fault.warp_id, 0)
                self.assertEqual(gpu.instructions_executed, 0)
                first = gpu.fault
                gpu.stop_with_error(Fault(99, 99, 1, 1))
                self.assertIs(gpu.fault, first)
                self.assertFalse(gpu.streaming_multiprocessor.warps[1].step(gpu))
                self.assertEqual(gpu.streaming_multiprocessor.warps[1].pc, 16)

    def test_late_lane_division_fault_is_atomic(self):
        gpu = self.make(reg(0x0C, 3, 1, 2), HALT)
        lanes = gpu.streaming_multiprocessor.warps[0].processors
        for lane in lanes:
            lane.regs[1], lane.regs[3] = 12, 99
        lanes[0].regs[2] = 3
        gpu.run()
        self.assertEqual(gpu.fault.core_id, 1)
        self.assertEqual([c.regs[3] for c in lanes], [99, 99])

    def test_memory_faults_are_atomic_and_record_address(self):
        for op in (0x15, 0x16):
            for bad_address in (65, 128, 0xFFFFFFFC):
                with self.subTest(op=op, address=bad_address):
                    gpu = self.make(imm(op, 2, 1), HALT)
                    lanes = gpu.streaming_multiprocessor.warps[0].processors
                    lanes[0].regs[1], lanes[1].regs[1] = 64, bad_address
                    for lane in lanes:
                        lane.regs[2] = 42
                    before = bytes(gpu.memory)
                    gpu.run()
                    self.assertEqual(gpu.error_code, ERROR_MEMORY_ACCESS)
                    self.assertEqual(gpu.fault.address, bad_address)
                    self.assertEqual(gpu.fault.core_id, 1)
                    self.assertEqual(bytes(gpu.memory), before)
                    self.assertEqual([c.regs[2] for c in lanes], [42, 42])

    def test_fetch_fault_has_no_lane(self):
        for pc in (2, 128):
            gpu = self.make(HALT)
            gpu.streaming_multiprocessor.warps[0].pc = pc
            gpu.run()
            self.assertEqual(gpu.fault, Fault(ERROR_MEMORY_ACCESS, pc, 0, None, pc))

    def test_reset_preserves_memory_identity_and_reload(self):
        gpu = self.make(TRAP)
        memory = gpu.memory
        lane = gpu.streaming_multiprocessor.warps[0].processors[0]
        lane.regs[1] = 123
        gpu.run()
        gpu.reset()
        self.assertIs(gpu.memory, memory)
        self.assertIs(lane.memory, memory)
        self.assertEqual(bytes(memory), bytes(128))
        self.assertEqual(lane.regs, [0] * 32)
        self.assertFalse(gpu.error)
        self.assertTrue(gpu.halted)
        gpu.load_program(program(HALT), 32)
        gpu.run(1)
        self.assertEqual(gpu.streaming_multiprocessor.warps[0].pc, 36)

    def test_gettid_unique_and_store_load(self):
        gpu = self.make(imm(0x30, 1), reg(0x07, 2, 1, 3),
                        imm(0x11, 2, 2, 64), imm(0x16, 1, 2),
                        imm(0x15, 4, 2), HALT, warps=2, lanes=3)
        for warp in gpu.streaming_multiprocessor.warps:
            for lane in warp.processors:
                lane.regs[3] = 2
        gpu.run(12)
        self.assertEqual(struct.unpack_from('<6I', gpu.memory, 64), tuple(range(6)))
        self.assertEqual([c.regs[4] for w in gpu.streaming_multiprocessor.warps
                          for c in w.processors], list(range(6)))

    def test_uniform_branch_and_divergence(self):
        gpu = self.make(imm(0x20, 1, 2, 1), TRAP, HALT)
        gpu.run(2)
        self.assertFalse(gpu.error)
        gpu = self.make(imm(0x20, 1, 2, 1), TRAP, HALT)
        warp = gpu.streaming_multiprocessor.warps[0]
        warp.processors[1].regs[1] = 1
        gpu.step()
        self.assertEqual((warp.pc, gpu.instructions_executed), (0, 0))
        self.assertEqual(gpu.error_code, ERROR_SIMT)

    def test_inactive_lane_does_not_fault(self):
        gpu = self.make(reg(0x0C, 3, 1, 2), HALT)
        warp = gpu.streaming_multiprocessor.warps[0]
        warp.active_mask = warp.live_mask = 1
        warp.processors[0].regs[2] = 1
        gpu.run(2)
        self.assertFalse(gpu.error)
        self.assertTrue(gpu.halted)

    def test_alu_regression(self):
        cases = [(0x01, 0x80000022), (0x02, 0x7FFFFFE0),
                 (0x04, 1), (0x05, 0x80000021), (0x06, 0x80000020),
                 (0x07, 2), (0x08, 0x40000000), (0x09, 0xC0000000),
                 (0x0A, 0x80000021), (0x0C, 0xFC1F07C2)]
        for op, expected in cases:
            with self.subTest(op=op):
                gpu = self.make(reg(op, 3, 1, 2), HALT)
                lanes = gpu.streaming_multiprocessor.warps[0].processors
                for lane in lanes:
                    lane.regs[1], lane.regs[2] = 0x80000001, 33
                gpu.run(2)
                self.assertEqual([c.regs[3] for c in lanes], [expected] * 2)

    def test_invalid_configuration_and_load(self):
        for args in ((0, 1, 1), (64, 0, 1), (64, 1, 0)):
            with self.assertRaises(ValueError):
                System(*args)
        gpu = System(64, 1, 1)
        for data, address in ((b'', 0), (b'x', 0), (program(HALT), 2),
                              (program(HALT), -4), (program(HALT), 64)):
            with self.assertRaises(ValueError):
                gpu.load_program(data, address)

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / 'program.bin'
            for word, limit, code, message in ((HALT, 1, 0, 'HALT'),
                                               (TRAP, 1, 1, 'ERROR'),
                                               (0, 0, 2, 'Simulador:')):
                binary.write_bytes(program(word))
                result = subprocess.run(
                    [sys.executable, str(Path(__file__).with_name('minigpu_sim.py')),
                     str(binary), '--num-warps', '1', '--warp-size', '2',
                     '--memory-size', '64', '--run-limit', str(limit)],
                    capture_output=True, text=True, timeout=10, check=False,
                )
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn(message, result.stdout + result.stderr)


class CallsTest(unittest.TestCase):
    """JAL, JALR y JR, como en la CPU y en la GPU de la 37: JALR y JR con destinos distintos por lane paran el
    warp con ERROR_SIMT."""

    JAL, JALR, JR, ADDI, BEQ = 0x2C, 0x2D, 0x2E, 0x11, 0x20

    def make(self, *words, lanes=4):
        gpu = System(256, 1, lanes)
        gpu.load_program(program(*words), 0)
        return gpu

    def lanes(self, gpu):
        return gpu.streaming_multiprocessor.warps[0].processors

    def test_a_call_returns_with_the_link_in_every_lane(self):
        gpu = self.make(
            imm(self.JAL, 31, 0, 2),        # 0: llama a 12, enlace 4
            imm(self.ADDI, 2, 1, 100),      # 4: tras volver
            HALT,                           # 8
            imm(self.ADDI, 1, 1, 7),        # 12: la funcion
            reg(self.JR, 0, 31, 0))         # 16: vuelve
        gpu.run()
        self.assertFalse(gpu.error, gpu.fault)
        for lane in self.lanes(gpu):
            self.assertEqual((lane.regs[31], lane.regs[1], lane.regs[2]), (4, 7, 107))

    def test_jalr_reads_its_register_before_writing_the_link(self):
        gpu = self.make(
            imm(self.JALR, 5, 5, 1),        # 0: a R5 + 4, enlace en el mismo R5
            HALT,                           # 4
            HALT,                           # 8
            imm(self.ADDI, 6, 0, 1),        # 12
            HALT)
        for lane in self.lanes(gpu):
            lane.regs[5] = 8                # destino 8 + 4 = 12
        gpu.run()
        self.assertFalse(gpu.error, gpu.fault)
        self.assertEqual([(lane.regs[5], lane.regs[6]) for lane in self.lanes(gpu)], [(4, 1)] * 4)

    def test_a_call_inside_a_divergent_region_only_touches_the_active_lanes(self):
        SSY = 0x31
        gpu = self.make(
            SSY << 26 | 5,                  # 0: region hasta 24
            imm(self.BEQ, 1, 0, 2),         # 4: las lanes con R1 == 0 saltan a 16
            imm(self.JAL, 31, 0, 3),        # 8: las demas llaman a 24 + ... (la funcion en 24)
            0x2F << 26 | 1,                 # 12: BRA 20
            imm(self.ADDI, 3, 0, 9),        # 16: las que saltaron
            0x2F << 26 | 2,                 # 20: BRA 32 (fin)
            imm(self.ADDI, 2, 0, 5),        # 24: la funcion
            reg(self.JR, 0, 31, 0),         # 28
            HALT)                           # 32
        for number, lane in enumerate(self.lanes(gpu)):
            lane.regs[1] = number & 1
        gpu.run()
        self.assertFalse(gpu.error, gpu.fault)
        self.assertEqual([(lane.regs[2], lane.regs[3], lane.regs[31]) for lane in self.lanes(gpu)],
                         [(0, 9, 0), (5, 0, 12), (0, 9, 0), (5, 0, 12)])

    def test_indirect_jumps_to_different_places_stop_with_simt(self):
        for word in (reg(self.JR, 0, 5, 0), imm(self.JALR, 31, 5, 0)):
            with self.subTest(hex(word)):
                gpu = self.make(word, HALT, HALT, HALT)
                for number, lane in enumerate(self.lanes(gpu)):
                    lane.regs[5] = 4 + 4 * (number & 1)
                gpu.run()
                self.assertEqual(gpu.error_code, ERROR_SIMT)
                self.assertEqual(self.lanes(gpu)[0].regs[31], 0)       # sin efectos parciales

    def test_reserved_fields_are_encoding_errors(self):
        for word in (imm(self.JAL, 31, 1, 1), reg(self.JR, 1, 31, 0), imm(self.JR, 0, 31, 1)):
            with self.subTest(hex(word)):
                gpu = self.make(word, HALT)
                gpu.run()
                self.assertEqual(gpu.error_code, ERROR_INVALID_ENCODING)


class VideoDeviceTest(unittest.TestCase):
    """La ventana de video, y sobre todo en que se aparta de la de la CPU.

    Los offsets son los mismos a proposito --es el contrato compartido de
    docs/unificacion-mmio.md-- asi que lo que hay que fijar aqui es donde el
    hardware NO coincide: si algun dia alguien "unifica" tambien estas tres
    cosas, el simulador dejaria de parecerse a `gpu_video_regs.v`.
    """

    def test_sin_dispositivo_el_mmio_sigue_siendo_memoria_fuera_de_rango(self):
        gpu = System(64, 1, 1)
        self.assertIsNone(gpu.device_for(VideoDevice.BASE))
        # LOAD de la base de VIDEO: sin dispositivo es un acceso fuera de
        # memoria, que es lo que hacian los casos de siempre.
        #
        # Antes de MMIO v2 esto usaba 0x80000000, y ahora ahi vive el bloque
        # SYSTEM --que el System SIEMPRE instancia--, asi que la lectura tenia
        # exito y el caso fallaba diciendo que no habia error. El caso no habla
        # de una direccion concreta sino de "MMIO sin dispositivo detras", asi
        # que la direccion se saca de la clase ausente en vez de escribirla.
        gpu.load_program(program(imm(0x17, 1, value=VideoDevice.BASE >> 16),
                                 imm(0x15, 2, 1, 0),             # LOAD R2,(R1)
                                 HALT), launch=True)
        gpu.run(8)
        self.assertEqual(gpu.error_code, ERROR_MEMORY_ACCESS)

    def test_alineamiento_compartido_y_halt_at(self):
        """Los simuladores comparten contrato funcional, no el scanout GPU RTL."""
        video = VideoDevice(frame_instructions=1)
        # v2 §9.2: desalinear es error, no se trunca. Y el alineamiento es de
        # dieciseis bytes en las dos familias, que era justo lo que antes no
        # coincidia --cuatro en CPU, dieciseis en GPU--.
        with self.assertRaises(RuntimeError):
            video.write(video.FB_BACK, 0x0102580F)
        video.write(video.FB_BACK, 0x01025800)
        self.assertEqual(video.fb_back, 0x01025800)

        # La alarma cuenta INTERCAMBIOS (§9.6) y hay que decirle a quien para:
        # con HALT_TARGET a cero se consume sin detener nada. Un VideoDevice
        # suelto es de CPU por defecto; el de GPU se prueba mas abajo.
        video.write(video.HALT_AT, 1)
        video.write(video.HALT_TARGET, VideoDevice.HALT_TARGET_CPU)
        video.write(video.SWAP, 1)
        video.tick()
        self.assertEqual(video.swap_count, 1)
        self.assertEqual(video.read(video.FRAME_COUNT), 1)
        self.assertTrue(video.halt_request)

    def test_en_la_gpu_para_el_bit_de_gpu_y_el_de_cpu_no_hace_nada(self):
        """El registro significa lo mismo en las dos familias (§9.6).

        Colgado de una GPU, el bit que detiene es el de GPU; el de CPU se acepta
        y se consume sin parar a nadie, como el de GPU en la CPU.
        """
        for bit, para in ((VideoDevice.HALT_TARGET_GPU, True),
                          (VideoDevice.HALT_TARGET_CPU, False)):
            with self.subTest(bit=bit):
                video = VideoDevice(frame_instructions=1)
                System(64, 1, 1, video=video)
                video.write(video.HALT_AT, 1)
                video.write(video.HALT_TARGET, bit)
                video.write(video.SWAP, 1)
                video.tick()
                self.assertEqual(video.halt_request, para)
                self.assertFalse(video.halt_armed, "se consume igualmente")

    def test_halt_at_sin_halt_target_no_para_a_nadie(self):
        """La trampa al portar un programa de v1: HALT_AT ya no basta."""
        video = VideoDevice(frame_instructions=1)
        video.write(video.HALT_AT, 1)
        video.tick()
        self.assertFalse(video.halt_request)

    def test_video_ctrl_existe_y_arranca_en_pattern(self):
        """No en SCANOUT, y no es un descuido.

        La SDRAM recien encendida contiene basura: arrancar en SCANOUT seria
        elegir un valor por defecto cuya salida es indefinida. Con PATTERN, ver
        el patron demuestra que HDMI, PLL, cable y monitor funcionan, y no verlo
        senala aguas arriba.
        """
        video = VideoDevice()
        self.assertEqual(video.read(VideoDevice.VIDEO_CTRL),
                         VideoDevice.MODE_PATTERN)
        video.write(VideoDevice.VIDEO_CTRL, VideoDevice.MODE_SCANOUT)
        self.assertEqual(video.read(VideoDevice.VIDEO_CTRL),
                         VideoDevice.MODE_SCANOUT)

    def test_el_intercambio_espera_al_frame(self):
        video = VideoDevice(fb_front=0x10, fb_back=0x20, frame_instructions=3)
        video.write(VideoDevice.SWAP, 1)
        self.assertEqual(video.read(VideoDevice.SWAP), 1)
        video.tick()
        video.tick()
        # Todavia no: el intercambio se aplica en la frontera de frame, igual
        # que en el hardware lo hace el vsync.
        self.assertEqual(video.read(VideoDevice.FB_FRONT), 0x10)
        video.tick()
        self.assertEqual(video.read(VideoDevice.FB_FRONT), 0x20)
        self.assertEqual(video.read(VideoDevice.FB_BACK), 0x10)
        self.assertEqual(video.read(VideoDevice.SWAP_COUNT), 1)
        self.assertEqual(video.read(VideoDevice.SWAP), 0)

    def test_los_frames_salen_de_frame_count_y_status_solo_lleva_estado(self):
        """v2 saco los frames de STATUS y les dio registro propio (§9.5).

        En v1 vivian en STATUS[31:16] y daban la vuelta a los 65536 frames,
        unos dieciocho minutos. Aqui se comprueban las dos mitades: que
        FRAME_COUNT cuenta, y que STATUS ya NO los lleva --si alguien los
        dejase tambien arriba "por compatibilidad", un programa nuevo leeria
        un numero que el hardware no promete--.
        """
        video = VideoDevice(frame_instructions=1)
        video.tick()
        video.tick()
        video.write(VideoDevice.SWAP, 1)
        self.assertEqual(video.read(VideoDevice.FRAME_COUNT), 2)
        estado = video.read(VideoDevice.STATUS)
        self.assertEqual(estado >> 16, 0)
        self.assertEqual(estado & 0b11, 0b10)   # pendiente si, underflow no

    def test_un_kernel_escribe_y_lee_los_registros(self):
        """El camino completo: LOAD y STORE de un lane contra el dispositivo."""
        gpu = System(256, 1, 1, video=VideoDevice(fb_front=0x10, fb_back=0x20))
        gpu.load_program(program(
            # La base de VIDEO en v2, 0x80200000, no 0x80000000: ahi esta
            # SYSTEM. Sale de la clase para que no se quede vieja otra vez.
            imm(0x17, 20, value=VideoDevice.BASE >> 16),
            imm(0x10, 21, value=0x40),        # MOVI  R21, 0x40
            # FB_BACK esta en +8, no en +4: v2 devolvio CTRL al +0 y empujo
            # las dos bases una palabra.
            imm(0x16, 21, 20, VideoDevice.FB_BACK),
            imm(0x15, 1, 20, VideoDevice.FB_BACK),
            HALT), launch=True)
        gpu.run(16)
        self.assertFalse(gpu.error, gpu.fault)
        self.assertEqual(gpu.video.fb_back, 0x40)
        self.assertEqual(gpu.streaming_multiprocessor.warps[0].processors[0].regs[1],
                         0x40)


class SubwordMemoryTest(unittest.TestCase):
    """LOADB/LOADUB/STOREB/LOADH/LOADUH/STOREH, retroportados de la MiniCPU.

    Los modelos de la CPU y de ciclos de la 25 ya los tenían; el RTL de las GPU
    todavía no, así que este modelo va por delante de la placa.
    """

    LOADB, LOADUB, STOREB, LOADH, LOADUH, STOREH = 0x18, 0x19, 0x1A, 0x1B, 0x1C, 0x1D

    def make(self, *words, lanes=1, memory=128):
        gpu = System(memory, 1, lanes)
        gpu.load_program(program(*words), 0)
        return gpu

    def lanes(self, gpu):
        return gpu.streaming_multiprocessor.warps[0].processors

    def test_profile_declares_subword_and_matches_the_cpu_model(self):
        from tools.sysid_device import BIT_SUBWORD
        from minigpu_sim import SIMULATOR_ISA_PROFILE
        self.assertTrue(SIMULATOR_ISA_PROFILE & BIT_SUBWORD)
        self.assertEqual(System(64, 1, 1).sysid.isa_profile, SIMULATOR_ISA_PROFILE)

    def test_store_and_load_each_size_with_sign_and_zero_extension(self):
        gpu = self.make(
            imm(self.STOREB, 2, 1, 0),      # mem[64] = 0xF0
            imm(self.LOADB, 3, 1, 0),       # con signo
            imm(self.LOADUB, 4, 1, 0),      # con ceros
            imm(self.STOREH, 2, 1, 2),      # mem[66..67] = F0 80
            imm(self.LOADH, 5, 1, 2),
            imm(self.LOADUH, 6, 1, 2),
            HALT)
        lane = self.lanes(gpu)[0]
        lane.regs[1], lane.regs[2] = 64, 0xFFFF80F0
        gpu.run()
        self.assertFalse(gpu.error, gpu.fault)
        self.assertEqual(bytes(gpu.memory[64:68]), bytes([0xF0, 0x00, 0xF0, 0x80]))
        self.assertEqual(lane.regs[3:7], [0xFFFFFFF0, 0xF0, 0xFFFF80F0, 0x80F0])

    def test_a_store_only_touches_its_own_bytes(self):
        gpu = self.make(imm(self.STOREB, 2, 1, 1), imm(self.STOREH, 3, 1, 2), HALT)
        gpu.memory[64:68] = bytes([0xAA, 0xBB, 0xCC, 0xDD])
        lane = self.lanes(gpu)[0]
        lane.regs[1], lane.regs[2], lane.regs[3] = 64, 0x11, 0x12342233
        gpu.run()
        self.assertEqual(bytes(gpu.memory[64:68]), bytes([0xAA, 0x11, 0x33, 0x22]))

    def test_lanes_writing_different_bytes_of_one_word_both_land(self):
        """Lo que hace el `wstrb` en el fabric: no se pisan entre sí."""
        gpu = self.make(imm(0x30, 1), imm(0x11, 2, 1, 64), imm(0x11, 3, 1, 1),
                        imm(self.STOREB, 3, 2, 0), HALT, lanes=4)
        gpu.run()
        self.assertFalse(gpu.error, gpu.fault)
        self.assertEqual(bytes(gpu.memory[64:68]), bytes([1, 2, 3, 4]))
        self.assertEqual(struct.unpack_from('<I', gpu.memory, 64)[0], 0x04030201)

    def test_bytes_may_be_unaligned_but_halfwords_may_not(self):
        for op in (self.LOADB, self.LOADUB, self.STOREB):
            with self.subTest(op=op):
                gpu = self.make(imm(op, 2, 1, 0), HALT)
                self.lanes(gpu)[0].regs[1] = 65
                gpu.run()
                self.assertFalse(gpu.error, gpu.fault)
        for op in (self.LOADH, self.LOADUH, self.STOREH):
            with self.subTest(op=op):
                gpu = self.make(imm(op, 2, 1, 0), HALT)
                self.lanes(gpu)[0].regs[1] = 65
                gpu.run()
                self.assertEqual(gpu.error_code, ERROR_MEMORY_ACCESS)
                self.assertEqual(gpu.fault.address, 65)

    def test_faults_are_atomic_across_lanes(self):
        """Una lane que falla impide que ninguna otra escriba, como con STORE."""
        for op, bad in ((self.STOREB, 128), (self.STOREH, 65), (self.STOREH, 128),
                        (self.LOADB, 128), (self.LOADH, 127)):
            with self.subTest(op=op, address=bad):
                gpu = self.make(imm(op, 2, 1, 0), HALT, lanes=2)
                lanes = self.lanes(gpu)
                lanes[0].regs[1], lanes[1].regs[1] = 64, bad
                for lane in lanes:
                    lane.regs[2] = 0x77
                before = bytes(gpu.memory)
                gpu.run()
                self.assertEqual(gpu.error_code, ERROR_MEMORY_ACCESS)
                self.assertEqual(gpu.fault.address, bad)
                self.assertEqual(gpu.fault.core_id, 1)
                self.assertEqual(bytes(gpu.memory), before)
                self.assertEqual([c.regs[2] for c in lanes], [0x77, 0x77])

    def test_the_last_bytes_of_memory_are_reachable(self):
        gpu = self.make(imm(self.LOADUB, 2, 1, 127), imm(self.LOADUH, 3, 1, 126), HALT)
        gpu.memory[126:128] = bytes([0x34, 0x12])
        gpu.run()
        lane = self.lanes(gpu)[0]
        self.assertFalse(gpu.error, gpu.fault)
        self.assertEqual((lane.regs[2], lane.regs[3]), (0x12, 0x1234))

    def test_subword_access_to_mmio_is_a_fault_but_a_word_access_works(self):
        """§4.1: el MMIO solo admite palabras de 32 bits alineadas."""
        base = 0x8000          # SYSTEM, que el System siempre instancia
        for op in (self.LOADB, self.LOADUB, self.STOREB,
                   self.LOADH, self.LOADUH, self.STOREH):
            with self.subTest(op=op):
                gpu = self.make(imm(0x17, 1, value=base), imm(op, 2, 1, 0), HALT)
                gpu.run()
                self.assertEqual(gpu.error_code, ERROR_MEMORY_ACCESS)
                self.assertEqual(gpu.fault.address, base << 16)
        gpu = self.make(imm(0x17, 1, value=base), imm(0x15, 2, 1, 0), HALT)
        gpu.run()
        self.assertFalse(gpu.error, gpu.fault)

    def test_r0_stays_zero_and_stores_zero(self):
        gpu = self.make(imm(self.LOADB, 0, 1, 0), imm(self.STOREB, 0, 1, 1), HALT)
        gpu.memory[64:66] = bytes([0x55, 0x66])
        lane = self.lanes(gpu)[0]
        lane.regs[1] = 64
        gpu.run()
        self.assertEqual(lane.regs[0], 0)
        self.assertEqual(bytes(gpu.memory[64:66]), bytes([0x55, 0x00]))

    def test_detailed_trace_shows_the_bytes_that_move(self):
        import io
        from gpu_trace import TextTrace
        gpu = self.make(imm(self.STOREH, 2, 1, 2), imm(self.LOADB, 3, 1, 2), HALT)
        lane = self.lanes(gpu)[0]
        lane.regs[1], lane.regs[2] = 64, 0xABCD80F0
        stream = io.StringIO()
        gpu.trace = TextTrace(stream, detail=True)
        gpu.run()
        text = stream.getvalue()
        self.assertIn('STOREH', text)
        self.assertIn('WRITE [0x00000042] = 0x000080F0', text)
        self.assertIn('READ [0x00000042] = 0xFFFFFFF0', text)


class GetIdTest(unittest.TestCase):
    """La familia GETID (opcode 0x30): el campo Y es el `type`.

    0 GETTID, 1 GETLANE, 2 GETWARP, 3 GETLWARP (LOGICAL_WARP_ID), 4 GETARG
    (WARP_ARG). El 5 en adelante está reservado.
    """

    def getid(self, type_, rd=1):
        return imm(0x30, rd, type_)

    def system(self, warps=2, lanes=4, *words, config=None):
        gpu = System(128, warps, lanes)
        gpu.load_program(program(*words), 0, launch=config is None)
        if config is not None:
            gpu.configure_warps(config)
        return gpu

    def test_each_type_returns_its_value_per_lane(self):
        gpu = self.system(
            2, 4,
            self.getid(0, 5), self.getid(1, 1), self.getid(2, 2),
            self.getid(3, 3), self.getid(4, 4), HALT,
            config={'warp_size': 4, 'warps': [
                {'id': 0, 'logical_warp_id': 10, 'arg': 0x1000},
                {'id': 1, 'logical_warp_id': 11, 'arg': '0x2000'}]})
        gpu.run()
        self.assertFalse(gpu.error, gpu.fault)
        for warp_id, warp in enumerate(gpu.streaming_multiprocessor.warps):
            for lane_id, lane in enumerate(warp.processors):
                with self.subTest(warp=warp_id, lane=lane_id):
                    # R1 GETLANE, R2 GETWARP, R3 GETLWARP, R4 GETARG, R5 GETTID
                    self.assertEqual(lane.regs[5], warp_id * 4 + lane_id)
                    self.assertEqual(lane.regs[1], lane_id)
                    self.assertEqual(lane.regs[2], warp_id)
                    self.assertEqual(lane.regs[3], 10 + warp_id)
                    self.assertEqual(lane.regs[4], 0x1000 * (warp_id + 1))

    def test_logical_id_is_independent_of_the_physical_slot(self):
        """Dos warps físicos con el mismo id lógico: lo que identifica es el id."""
        gpu = self.system(2, 2, self.getid(2, 1), self.getid(3, 2), HALT,
                          config={'warp_size': 2, 'warps': [
                              {'id': 0, 'logical_warp_id': 7},
                              {'id': 1, 'logical_warp_id': 7}]})
        gpu.run()
        warps = gpu.streaming_multiprocessor.warps
        self.assertEqual([w.processors[0].regs[1] for w in warps], [0, 1])
        self.assertEqual([w.processors[0].regs[2] for w in warps], [7, 7])

    def test_logical_id_and_arg_default_to_zero(self):
        gpu = self.system(1, 2, self.getid(3, 1), self.getid(4, 2), HALT)
        gpu.run()
        lane = gpu.streaming_multiprocessor.warps[0].processors[0]
        self.assertEqual((lane.regs[1], lane.regs[2]), (0, 0))

    def test_full_32_bit_values(self):
        gpu = self.system(1, 1, self.getid(3, 1), self.getid(4, 2), HALT,
                          config={'warp_size': 1, 'warps': [
                              {'id': 0, 'logical_warp_id': 0xFFFFFFFF, 'arg': 0x80000000}]})
        gpu.run()
        lane = gpu.streaming_multiprocessor.warps[0].processors[0]
        self.assertEqual((lane.regs[1], lane.regs[2]), (0xFFFFFFFF, 0x80000000))

    def test_writing_r0_is_discarded(self):
        gpu = self.system(1, 1, self.getid(4, 0), HALT,
                          config={'warp_size': 1, 'warps': [{'id': 0, 'arg': 99}]})
        gpu.run()
        self.assertFalse(gpu.error, gpu.fault)
        self.assertEqual(gpu.streaming_multiprocessor.warps[0].processors[0].regs[0], 0)

    def test_reserved_types_and_nonzero_imm16_are_invalid_encodings(self):
        words = [self.getid(t) for t in (5, 6, 17, 31)]
        words.append(imm(0x30, 1, 1, 7))            # imm16 distinto de cero
        for word in words:
            with self.subTest(word=f'{word:#010x}'):
                gpu = self.system(1, 1, word, HALT)
                gpu.run()
                self.assertEqual(gpu.error_code, ERROR_INVALID_ENCODING)
                self.assertEqual(gpu.error_pc, 0)

    def test_config_values_are_validated(self):
        for entry in ({'id': 0, 'logical_warp_id': -1}, {'id': 0, 'arg': 1 << 32},
                      {'id': 0, 'arg': True}, {'id': 0, 'logical_warp_id': 'x'}):
            with self.subTest(entry=entry):
                gpu = System(128, 1, 1)
                gpu.load_program(program(HALT), 0, launch=False)
                with self.assertRaises(ValueError):
                    gpu.configure_warps({'warp_size': 1, 'warps': [entry]})

    def test_reset_clears_them_like_the_rest_of_the_warp_state(self):
        gpu = self.system(1, 1, HALT,
                          config={'warp_size': 1, 'warps': [
                              {'id': 0, 'logical_warp_id': 5, 'arg': 6}]})
        gpu.streaming_multiprocessor.reset()
        warp = gpu.streaming_multiprocessor.warps[0]
        self.assertEqual((warp.logical_warp_id, warp.arg), (0, 0))

    def test_trace_names_the_whole_family(self):
        from gpu_trace import instruction_text
        for type_, name in enumerate(('GETTID', 'GETLANE', 'GETWARP', 'GETLWARP', 'GETARG')):
            self.assertEqual(instruction_text(self.getid(type_, 3)), f'{name} R3')
        self.assertTrue(instruction_text(self.getid(5)).startswith('.word'))


if __name__ == '__main__':
    unittest.main()
