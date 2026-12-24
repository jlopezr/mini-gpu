"""Temporizador y controlador de interrupciones del simulador (tools/sim_irq.py).

Los casos de cada dispositivo siguen a `timer_intc_tb.v`, y el de integracion a
`cpu_interrupt_tb.v`, de 48.fpga-cpu-exceptions.
"""
import unittest

from minicpu_sim import CPU
from minicpu_core import CAUSE_IRQ, CSR_IRQ_MASK, CSR_STATUS, CSR_TVEC, CSR_EPC
from tools.sim_irq import (
    INTC_ACTIVE, INTC_CLAIM, INTC_ENABLE, INTC_MASTER_ERR, INTC_PENDING,
    InterruptController, NO_SOURCE, TIMER_COMPARE_HI, TIMER_COMPARE_LO,
    TIMER_CTRL, TIMER_HZ, TIMER_PERIOD, TIMER_TIME_HI, TIMER_TIME_LO,
    TimerDevice,
)
from tools.mmio_map import MMIO_INTC_BASE, MMIO_TIMER_BASE
from test_minicpu_exceptions import (
    HALT, HANDLER, NOP, addi, csrw, encode_i, encode_r, eret, make_cpu, movi,
)


def fire_times(timer: TimerDevice, steps: int) -> list[int]:
    """En que pasos (desde 0) dispara el temporizador."""
    return [step for step in range(steps) if timer.advance()]


class TimerTest(unittest.TestCase):
    def test_reset_y_registros(self) -> None:
        timer = TimerDevice(hz=1234)
        self.assertEqual(timer.read(TIMER_HZ), 1234)
        for offset in (TIMER_TIME_LO, TIMER_TIME_HI, TIMER_COMPARE_LO,
                       TIMER_COMPARE_HI, TIMER_CTRL, TIMER_PERIOD):
            self.assertEqual(timer.read(offset), 0)

    def test_el_tiempo_cuenta_y_time_hi_se_congela_al_leer_time_lo(self) -> None:
        timer = TimerDevice()
        timer.time = (5 << 32) | 0xFFFFFFFE
        low = timer.read(TIMER_TIME_LO)
        timer.advance()
        timer.advance()                      # la parte alta real ya es 6
        self.assertEqual(low, 0xFFFFFFFE)
        self.assertEqual(timer.read(TIMER_TIME_HI), 5)
        self.assertEqual(timer.time >> 32, 6)

    def test_accesos_no_admitidos_dan_error(self) -> None:
        timer = TimerDevice()
        for offset in (TIMER_TIME_LO, TIMER_TIME_HI, TIMER_HZ):
            with self.subTest(offset=offset), self.assertRaises(RuntimeError):
                timer.write(offset, 1)
        for offset in (0x1C, 0x100, 0x02):
            with self.subTest(offset=offset), self.assertRaises(RuntimeError):
                timer.read(offset)
        with self.assertRaises(RuntimeError):
            timer.write(TIMER_CTRL, 4)       # bit reservado

    def test_un_disparo_y_se_desarma(self) -> None:
        timer = TimerDevice()
        timer.write(TIMER_COMPARE_LO, 5)
        timer.write(TIMER_CTRL, 1)
        self.assertEqual(fire_times(timer, 20), [5])
        self.assertEqual(timer.read(TIMER_CTRL), 0)

    def test_periodico_suma_period_a_compare(self) -> None:
        timer = TimerDevice()
        timer.write(TIMER_COMPARE_LO, 3)
        timer.write(TIMER_PERIOD, 4)
        timer.write(TIMER_CTRL, 3)
        self.assertEqual(fire_times(timer, 16), [3, 7, 11, 15])
        self.assertEqual(timer.read(TIMER_CTRL), 3)

    def test_periodico_con_period_cero_se_desarma(self) -> None:
        timer = TimerDevice()
        timer.write(TIMER_COMPARE_LO, 2)
        timer.write(TIMER_CTRL, 3)
        self.assertEqual(fire_times(timer, 10), [2])
        self.assertEqual(timer.read(TIMER_CTRL) & 1, 0)

    def test_un_compare_pasado_dispara_al_paso_siguiente(self) -> None:
        timer = TimerDevice()
        fire_times(timer, 10)
        timer.write(TIMER_COMPARE_LO, 1)
        timer.write(TIMER_CTRL, 1)
        self.assertEqual(fire_times(timer, 3), [0])

    def test_compare_de_64_bits(self) -> None:
        timer = TimerDevice()
        timer.write(TIMER_COMPARE_HI, 1)
        timer.write(TIMER_COMPARE_LO, 0)
        timer.write(TIMER_CTRL, 1)
        self.assertEqual(timer.read(TIMER_COMPARE_HI), 1)
        self.assertEqual(fire_times(timer, 10), [])      # 2**32 queda lejos
        timer.time = (1 << 32) - 1
        self.assertEqual(fire_times(timer, 3), [1])


class InterruptControllerTest(unittest.TestCase):
    def test_un_evento_se_captura_aunque_este_deshabilitado(self) -> None:
        intc = InterruptController()
        intc.tick(True, False, 0)
        self.assertEqual(intc.read(INTC_PENDING), 1)
        self.assertEqual(intc.read(INTC_ACTIVE), 0)
        self.assertFalse(intc.irq)
        self.assertEqual(intc.read(INTC_CLAIM), NO_SOURCE)

    def test_habilitar_activa_la_linea_y_claim_da_la_menor(self) -> None:
        intc = InterruptController()
        intc.tick(True, True, 0)
        intc.write(INTC_ENABLE, 0b110)
        intc.tick(False, False, 0)
        self.assertTrue(intc.irq)
        self.assertEqual(intc.read(INTC_ACTIVE), 0b010)
        self.assertEqual(intc.read(INTC_CLAIM), 1)
        intc.write(INTC_ENABLE, 0b111)
        self.assertEqual(intc.read(INTC_CLAIM), 0)

    def test_escribir_un_uno_borra_el_evento_y_baja_la_linea(self) -> None:
        intc = InterruptController()
        intc.write(INTC_ENABLE, 1)
        intc.tick(True, False, 0)
        self.assertTrue(intc.irq)
        intc.write(INTC_PENDING, 1)
        intc.tick(False, False, 0)
        self.assertEqual(intc.read(INTC_PENDING), 0)
        self.assertFalse(intc.irq)

    def test_si_llega_un_evento_tras_el_borrado_gana_la_captura(self) -> None:
        intc = InterruptController()
        intc.tick(True, False, 0)
        intc.write(INTC_PENDING, 1)
        intc.tick(True, False, 0)
        self.assertEqual(intc.read(INTC_PENDING), 1)

    def test_los_niveles_reflejan_la_senal_y_no_se_borran(self) -> None:
        intc = InterruptController()
        intc.write(INTC_ENABLE, 0x38)
        intc.lvl_input = True
        intc.tick(False, False, 0)
        self.assertEqual(intc.read(INTC_PENDING), 0x10)
        intc.write(INTC_PENDING, 0xFFFFFFFF)
        self.assertEqual(intc.read(INTC_PENDING), 0x10)
        self.assertEqual(intc.read(INTC_CLAIM), 4)
        intc.lvl_input = False
        self.assertEqual(intc.read(INTC_PENDING), 0)

    def test_master_err_apunta_quien_fallo_y_levanta_la_fuente_2(self) -> None:
        intc = InterruptController()
        intc.write(INTC_ENABLE, 4)
        intc.tick(False, False, 4)
        intc.tick(False, False, 1)
        self.assertEqual(intc.read(INTC_MASTER_ERR), 5)
        self.assertEqual(intc.read(INTC_PENDING), 4)
        self.assertEqual(intc.read(INTC_CLAIM), 2)
        intc.write(INTC_MASTER_ERR, 4)
        self.assertEqual(intc.read(INTC_MASTER_ERR), 1)

    def test_registros_de_solo_lectura_y_fuera_de_rango(self) -> None:
        intc = InterruptController()
        for offset in (INTC_ACTIVE, INTC_CLAIM):
            with self.subTest(offset=offset), self.assertRaises(RuntimeError):
                intc.write(offset, 1)
        for offset in (0x14, 0x100, 0x01):
            with self.subTest(offset=offset), self.assertRaises(RuntimeError):
                intc.read(offset)


HANDLER_AT = 0x80       # el programa principal ocupa mas de 16 palabras


class IntegrationTest(unittest.TestCase):
    def sim(self, main: list[int], handler: list[int]) -> CPU:
        cpu = make_cpu(main, handler, handler_at=HANDLER_AT)
        cpu.timer = TimerDevice()
        cpu.intc = InterruptController()
        return cpu

    def program(self) -> CPU:
        load = lambda rd, ra, imm: encode_i(0x15, rd, ra, imm)
        store = lambda rs, ra, imm: encode_i(0x16, rs, ra, imm)
        main = [
            movi(1, HANDLER_AT), csrw(CSR_TVEC, 1),
            movi(2, 1), csrw(CSR_IRQ_MASK, 2),
            encode_i(0x17, 10, 0, MMIO_INTC_BASE >> 16),     # R10 = controlador
            movi(3, 1), store(3, 10, INTC_ENABLE),           # habilita el timer
            encode_i(0x17, 11, 0, MMIO_TIMER_BASE >> 16),    # R11 = temporizador
            movi(3, 20), store(3, 11, TIMER_COMPARE_LO),
            movi(3, 1), store(3, 11, TIMER_CTRL),
            movi(3, 5), csrw(CSR_STATUS, 3),                 # EE | IE
            # bucle: 60 vueltas de 4 instrucciones
            addi(8, 8, 1), movi(5, 60), encode_r(0x02, 6, 8, 5),
            encode_i(0x21, 6, 0, -4),                        # BNE R6, R0, bucle
            HALT]
        handler = [
            load(7, 10, INTC_CLAIM),                         # R7 = fuente
            movi(12, 1), store(12, 10, INTC_PENDING),        # borra el evento
            addi(13, 13, 1),
            eret()]
        return self.sim(main, handler)

    def test_el_timer_interrumpe_el_bucle_una_sola_vez(self) -> None:
        cpu = self.program()
        cpu.run(max_instructions=2000)
        self.assertFalse(cpu.error)
        self.assertEqual(cpu.regs[13], 1)       # el manejador entro una vez
        self.assertEqual(cpu.regs[7], 0)        # y la fuente era el temporizador
        self.assertEqual(cpu.regs[8], 60)       # el bucle no perdio ninguna vuelta
        self.assertEqual(cpu.csr_in_exc, 0)
        self.assertFalse(cpu.irq)

    def test_la_causa_y_el_epc_son_los_de_una_interrupcion(self) -> None:
        cpu = self.program()
        seen = []
        while not cpu.halted and cpu.instructions_executed < 2000:
            cpu.step()
            if cpu.pc == HANDLER_AT and not seen:
                seen.append((cpu.csr_cause, cpu.csr_epc))
        cause, epc = seen[0]
        self.assertEqual(cause, CAUSE_IRQ)
        self.assertGreaterEqual(epc, 0x30)        # dentro del bucle
        self.assertEqual(epc & 3, 0)

    def test_sin_habilitar_la_fuente_no_hay_interrupcion(self) -> None:
        cpu = self.program()
        cpu.memory[4 * 6:4 * 6 + 4] = NOP.to_bytes(4, "little")   # quita el STORE a ENABLE
        cpu.run(max_instructions=2000)
        self.assertEqual(cpu.regs[13], 0)
        self.assertEqual(cpu.regs[8], 60)
        self.assertEqual(cpu.intc.read(INTC_PENDING), 1)    # capturado, pero nadie lo atiende

    def test_el_serie_con_datos_levanta_la_fuente_3_hasta_vaciar_la_cola(self) -> None:
        from tools.sim_devices import SerialDevice
        cpu = CPU(memory_size=64, serial=SerialDevice(stdin=b"ab"),
                  timer=TimerDevice(), intc=InterruptController())
        cpu.intc.write(INTC_ENABLE, 1 << 3)
        cpu.step()
        self.assertEqual(cpu.intc.read(INTC_PENDING), 1 << 3)
        self.assertEqual(cpu.intc.read(INTC_CLAIM), 3)
        self.assertTrue(cpu.irq)
        cpu.serial.rx.clear()           # el manejador quita la causa: lee la cola
        cpu.step()
        self.assertEqual(cpu.intc.read(INTC_PENDING), 0)
        self.assertFalse(cpu.irq)

    def test_la_entrada_con_eventos_levanta_la_fuente_4(self) -> None:
        from tools.sim_devices import InputDevice
        cpu = CPU(memory_size=64, input_device=InputDevice(),
                  timer=TimerDevice(), intc=InterruptController())
        cpu.intc.write(INTC_ENABLE, 1 << 4)
        cpu.step()
        self.assertFalse(cpu.irq)
        cpu.input.fifo.append(0x1234)
        cpu.step()
        self.assertEqual(cpu.intc.read(INTC_CLAIM), 4)
        self.assertTrue(cpu.irq)
        cpu.input.fifo.clear()
        cpu.step()
        self.assertFalse(cpu.irq)

    def test_sysid_declara_timer_e_intc_solo_si_estan(self) -> None:
        sin = CPU(memory_size=64)
        con = CPU(memory_size=64, timer=TimerDevice(), intc=InterruptController())
        devices = lambda cpu: cpu.sysid.read(0x0C)
        self.assertEqual(devices(sin) & 0xC0, 0)
        self.assertEqual(devices(con) & 0xC0, 0xC0)

    def test_sin_dispositivos_esas_direcciones_son_memoria_fuera_de_rango(self) -> None:
        cpu = CPU(memory_size=64)
        with self.assertRaises(RuntimeError):
            cpu.read_u32(MMIO_TIMER_BASE)
        with self.assertRaises(RuntimeError):
            cpu.read_u32(MMIO_INTC_BASE)

    def test_reset_devuelve_los_dispositivos_a_su_estado_inicial(self) -> None:
        cpu = CPU(memory_size=64, timer=TimerDevice(), intc=InterruptController())
        cpu.timer.write(TIMER_COMPARE_LO, 9)
        cpu.intc.write(INTC_ENABLE, 3)
        cpu.irq = True
        cpu.reset()
        self.assertEqual(cpu.timer.read(TIMER_COMPARE_LO), 0)
        self.assertEqual(cpu.intc.read(INTC_ENABLE), 0)
        self.assertFalse(cpu.irq)


if __name__ == "__main__":
    unittest.main()
