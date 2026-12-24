"""Excepciones precisas, registros de sistema e interrupciones del simulador.

Son los mismos programas que `cpu_exception_tb.v` y `cpu_interrupt_tb.v` de
48.fpga-cpu-exceptions, para que simulador y RTL se contrasten con los mismos
casos. La familia 0x3E esta en isa.md y en 1.isa/excepciones-interrupciones.md.
"""
import unittest

from minicpu_sim import CPU
from minicpu_core import (
    CAUSE_IRQ, CSR_BADADDR, CSR_CAUSE, CSR_EPC, CSR_IRQ_MASK, CSR_SCRATCH,
    CSR_STATUS, CSR_TVEC, ERROR_BREAK, ERROR_DIVISION_BY_ZERO,
    ERROR_EXPLICIT_TRAP, ERROR_INVALID_ENCODING, ERROR_MEMORY_ACCESS,
)

HALT = 0xFC000000
NOP = 0
HANDLER = 0x40
STATUS_EE = 0x4
STATUS_IE = 0x1


def encode_r(opcode: int, rd: int, ra: int, rb: int) -> int:
    return (opcode << 26) | (rd << 21) | (ra << 16) | (rb << 11)


def encode_i(opcode: int, rd: int, ra: int, immediate: int) -> int:
    return (opcode << 26) | (rd << 21) | (ra << 16) | (immediate & 0xFFFF)


def sys_word(kind: int, x: int = 0, y: int = 0, csr: int = 0) -> int:
    return (0x3E << 26) | (x << 21) | (y << 16) | (kind << 12) | csr


def trap() -> int:
    return sys_word(0)


def brk() -> int:
    return sys_word(1)


def eret() -> int:
    return sys_word(2)


def csrr(rd: int, csr: int) -> int:
    return sys_word(3, x=rd, csr=csr)


def csrw(csr: int, ra: int) -> int:
    return sys_word(4, y=ra, csr=csr)


def csrrw(rd: int, csr: int, ra: int) -> int:
    return sys_word(5, x=rd, y=ra, csr=csr)


def movi(rd: int, value: int) -> int:
    return encode_i(0x10, rd, 0, value)


def addi(rd: int, ra: int, value: int) -> int:
    return encode_i(0x11, rd, ra, value)


def make_cpu(main: list[int], handler: list[int] | None = None,
             handler_at: int = HANDLER) -> CPU:
    cpu = CPU(memory_size=0x200)
    words = list(main) + [NOP] * (handler_at // 4 - len(main))
    assert len(words) == handler_at // 4, "el programa principal no cabe"
    words += handler or []
    cpu.load_program(b"".join(w.to_bytes(4, "little") for w in words))
    return cpu


def enable(tvec: int = HANDLER, status: int = STATUS_EE) -> list[int]:
    """Prologo: TVEC=tvec y STATUS=status. Usa R1 y R2."""
    return [movi(1, tvec), csrw(CSR_TVEC, 1),
            movi(2, status), csrw(CSR_STATUS, 2)]


class SystemRegistersTest(unittest.TestCase):
    def test_reset_deja_las_excepciones_apagadas(self) -> None:
        cpu = CPU(memory_size=64)
        for number in range(7):
            self.assertEqual(cpu.csr_read(number), 0)

    def test_csrw_y_csrr_hacen_ida_y_vuelta(self) -> None:
        cpu = make_cpu([
            movi(1, 0x1234), csrw(CSR_SCRATCH, 1), csrr(3, CSR_SCRATCH),
            movi(2, 0x77), csrw(CSR_IRQ_MASK, 2), csrr(4, CSR_IRQ_MASK),
            HALT])
        cpu.run(max_instructions=50)
        self.assertEqual(cpu.regs[3], 0x1234)
        self.assertEqual(cpu.regs[4], 0x77)

    def test_tvec_y_epc_ignoran_los_dos_bits_bajos(self) -> None:
        cpu = make_cpu([
            movi(1, 0x4F), csrw(CSR_TVEC, 1), csrr(3, CSR_TVEC),
            csrw(CSR_EPC, 1), csrr(4, CSR_EPC), HALT])
        cpu.run(max_instructions=50)
        self.assertEqual(cpu.regs[3], 0x4C)
        self.assertEqual(cpu.regs[4], 0x4C)

    def test_csrrw_devuelve_el_valor_viejo_y_escribe_el_nuevo(self) -> None:
        cpu = make_cpu([
            movi(1, 5), csrw(CSR_SCRATCH, 1),
            movi(2, 9), csrrw(3, CSR_SCRATCH, 2),
            csrr(4, CSR_SCRATCH), HALT])
        cpu.run(max_instructions=50)
        self.assertEqual(cpu.regs[3], 5)
        self.assertEqual(cpu.regs[4], 9)

    def test_status_empaqueta_ie_pie_ee_in_exc(self) -> None:
        cpu = make_cpu([movi(1, 0xF), csrw(CSR_STATUS, 1),
                        csrr(2, CSR_STATUS), HALT])
        cpu.run(max_instructions=50)
        self.assertEqual(cpu.regs[2], 0xF)
        self.assertEqual((cpu.csr_ie, cpu.csr_pie, cpu.csr_ee, cpu.csr_in_exc),
                         (1, 1, 1, 1))


class EncodingTest(unittest.TestCase):
    def run_one(self, word: int) -> CPU:
        cpu = make_cpu([word, HALT])
        cpu.run(max_instructions=10)
        return cpu

    def test_el_trap_de_siempre_sigue_siendo_un_trap(self) -> None:
        cpu = self.run_one(0xF8000000)
        self.assertEqual(cpu.error_code, ERROR_EXPLICIT_TRAP)
        self.assertEqual(cpu.error_pc, 0)

    def test_tipos_reservados_son_codificacion_invalida(self) -> None:
        for kind in (6, 7, 8, 15):
            with self.subTest(kind=kind):
                cpu = self.run_one(sys_word(kind))
                self.assertEqual(cpu.error_code, ERROR_INVALID_ENCODING)

    def test_campos_reservados_de_cada_tipo(self) -> None:
        casos = (
            sys_word(0, x=1),            # TRAP exige todo a cero
            sys_word(0, csr=1),
            sys_word(1, y=1),            # BREAK
            sys_word(2, csr=3),          # ERET
            sys_word(3, y=1, csr=1),     # CSRR no tiene Ra
            sys_word(4, x=1, csr=1),     # CSRW no tiene Rd
        )
        for word in casos:
            with self.subTest(word=hex(word)):
                cpu = self.run_one(word)
                self.assertEqual(cpu.error_code, ERROR_INVALID_ENCODING)

    def test_csr_inexistente_es_codificacion_invalida(self) -> None:
        for word in (csrr(1, 7), csrw(0xFFF, 1), csrrw(1, 8, 2)):
            with self.subTest(word=hex(word)):
                cpu = self.run_one(word)
                self.assertEqual(cpu.error_code, ERROR_INVALID_ENCODING)
                self.assertEqual(cpu.error_pc, 0)


class PreciseExceptionTest(unittest.TestCase):
    def test_sin_ee_el_fallo_para_la_cpu_como_siempre(self) -> None:
        cpu = make_cpu([movi(3, 7), encode_r(0x0C, 4, 3, 0), HALT])
        cpu.run(max_instructions=20)
        self.assertTrue(cpu.error)
        self.assertEqual(cpu.error_code, ERROR_DIVISION_BY_ZERO)
        self.assertEqual(cpu.error_pc, 4)
        self.assertEqual(cpu.csr_epc, 0)
        self.assertEqual(cpu.csr_cause, 0)

    def test_con_ee_el_manejador_ve_el_pc_del_fallo(self) -> None:
        main = enable() + [movi(3, 7),
                           encode_r(0x0C, 4, 3, 0),   # DIV R4, R3, R0: 0x14
                           movi(5, 1), HALT]
        handler = [csrr(6, CSR_CAUSE), csrr(7, CSR_EPC),
                   addi(7, 7, 4), csrw(CSR_EPC, 7), eret()]
        cpu = make_cpu(main, handler)
        cpu.run(max_instructions=100)
        self.assertFalse(cpu.error)
        self.assertEqual(cpu.regs[6], ERROR_DIVISION_BY_ZERO)
        self.assertEqual(cpu.regs[7], 0x18)
        self.assertEqual(cpu.regs[4], 0)       # la instruccion que fallo no escribio
        self.assertEqual(cpu.regs[5], 1)       # se retomo tras ella
        self.assertEqual(cpu.csr_in_exc, 0)

    def test_entrar_cierra_ie_y_eret_lo_restaura(self) -> None:
        main = enable(status=STATUS_EE | STATUS_IE) + [
            movi(3, 7), encode_r(0x0C, 4, 3, 0), HALT]
        handler = [csrr(6, CSR_STATUS), csrr(7, CSR_EPC),
                   addi(7, 7, 4), csrw(CSR_EPC, 7), eret()]
        cpu = make_cpu(main, handler)
        cpu.run(max_instructions=100)
        self.assertEqual(cpu.regs[6], STATUS_EE | 0x2 | 0x8)  # IE=0, PIE=1, IN_EXC=1
        self.assertEqual(cpu.csr_ie, 1)
        self.assertEqual(cpu.csr_in_exc, 0)

    def test_fallo_dentro_del_manejador_para_con_el_error(self) -> None:
        main = enable() + [movi(3, 7), encode_r(0x0C, 4, 3, 0), HALT]
        handler = [encode_r(0x0C, 5, 3, 0), HALT]       # divide por cero otra vez
        cpu = make_cpu(main, handler)
        cpu.run(max_instructions=100)
        self.assertTrue(cpu.error)
        self.assertEqual(cpu.error_code, ERROR_DIVISION_BY_ZERO)
        self.assertEqual(cpu.error_pc, HANDLER)

    def test_acceso_a_memoria_deja_la_direccion_en_badaddr(self) -> None:
        main = enable() + [encode_i(0x17, 2, 0, 0x0010),   # MOVHI R2, 0x10
                           encode_i(0x15, 3, 2, 0),        # LOAD R3, [R2]
                           HALT]
        handler = [csrr(6, CSR_CAUSE), csrr(7, CSR_BADADDR), HALT]
        cpu = make_cpu(main, handler)
        cpu.run(max_instructions=100)
        self.assertFalse(cpu.error)
        self.assertEqual(cpu.regs[6], ERROR_MEMORY_ACCESS)
        self.assertEqual(cpu.regs[7], 0x00100000)

    def test_store_desalineado_tambien_es_preciso(self) -> None:
        main = enable() + [movi(2, 0x81),
                           encode_i(0x16, 3, 2, 0),        # STORE R3, [0x81]
                           HALT]
        handler = [csrr(6, CSR_BADADDR), csrr(7, CSR_EPC), HALT]
        cpu = make_cpu(main, handler)
        cpu.run(max_instructions=100)
        self.assertEqual(cpu.regs[6], 0x81)
        self.assertEqual(cpu.regs[7], 0x14)     # el STORE: prologo (16) + MOVI

    def test_break_y_trap_se_vectorizan_con_su_causa(self) -> None:
        for word, cause in ((brk(), ERROR_BREAK), (trap(), ERROR_EXPLICIT_TRAP)):
            with self.subTest(cause=cause):
                main = enable() + [word, HALT]
                handler = [csrr(6, CSR_CAUSE), csrr(7, CSR_EPC), HALT]
                cpu = make_cpu(main, handler)
                cpu.run(max_instructions=100)
                self.assertFalse(cpu.error)
                self.assertEqual(cpu.regs[6], cause)
                self.assertEqual(cpu.regs[7], 0x10)

    def test_codificacion_invalida_tambien_se_vectoriza(self) -> None:
        main = enable() + [sys_word(6), HALT]
        handler = [csrr(6, CSR_CAUSE), HALT]
        cpu = make_cpu(main, handler)
        cpu.run(max_instructions=100)
        self.assertFalse(cpu.error)
        self.assertEqual(cpu.regs[6], ERROR_INVALID_ENCODING)

    def test_break_sin_avanzar_epc_se_repite(self) -> None:
        """EPC apunta al BREAK: un ERET sin tocarlo lo vuelve a ejecutar."""
        main = enable() + [brk(), HALT]
        handler = [addi(9, 9, 1), movi(10, 3), encode_r(0x02, 11, 9, 10),
                   encode_i(0x20, 11, 0, 1),     # BEQ R11, R0, +1: a la tercera salta el ERET
                   eret(), csrr(7, CSR_EPC), addi(7, 7, 4),
                   csrw(CSR_EPC, 7), eret()]
        cpu = make_cpu(main, handler)
        cpu.run(max_instructions=200)
        self.assertFalse(cpu.error)
        self.assertEqual(cpu.regs[9], 3)


class InterruptTest(unittest.TestCase):
    def interrupt_program(self) -> CPU:
        main = [movi(1, HANDLER), csrw(CSR_TVEC, 1),
                movi(2, 1), csrw(CSR_IRQ_MASK, 2),
                movi(3, STATUS_IE), csrw(CSR_STATUS, 3),
                addi(8, 8, 1),        # 0x18: la primera tras activar IE
                addi(8, 8, 1),        # 0x1C
                HALT]
        handler = [csrr(6, CSR_CAUSE), csrr(7, CSR_EPC), eret()]
        return make_cpu(main, handler)

    def test_tras_activar_ie_se_ejecuta_una_instruccion_antes_de_entrar(self) -> None:
        cpu = self.interrupt_program()
        cpu.irq = True
        for _ in range(200):
            if cpu.halted:
                break
            if cpu.pc == HANDLER + 8:       # el ERET: baja la linea antes de volver
                cpu.irq = False
            cpu.step()
        self.assertFalse(cpu.error)
        self.assertEqual(cpu.regs[6], CAUSE_IRQ)
        self.assertEqual(cpu.regs[7], 0x1C)  # la que aun no se habia ejecutado
        self.assertEqual(cpu.regs[8], 2)     # ninguna se perdio ni se repitio

    def test_la_mascara_o_ie_a_cero_impiden_la_interrupcion(self) -> None:
        for mascara, status in ((0, STATUS_IE), (1, 0)):
            with self.subTest(mascara=mascara, status=status):
                main = [movi(2, mascara), csrw(CSR_IRQ_MASK, 2),
                        movi(3, status), csrw(CSR_STATUS, 3),
                        addi(8, 8, 1), addi(8, 8, 1), HALT]
                cpu = make_cpu(main, [movi(9, 1), HALT])
                cpu.irq = True
                cpu.run(max_instructions=50)
                self.assertEqual(cpu.regs[8], 2)
                self.assertEqual(cpu.regs[9], 0)

    def test_no_se_interrumpe_dentro_de_un_manejador(self) -> None:
        main = [movi(1, HANDLER), csrw(CSR_TVEC, 1),
                movi(2, 1), csrw(CSR_IRQ_MASK, 2),
                movi(3, STATUS_IE | STATUS_EE), csrw(CSR_STATUS, 3),
                NOP, NOP, HALT]
        handler = [addi(9, 9, 1), csrr(7, CSR_EPC), eret()]
        cpu = make_cpu(main, handler)
        cpu.irq = True
        for _ in range(30):
            if cpu.halted:
                break
            if cpu.pc == HANDLER + 8:       # el ERET: baja la linea antes de volver
                cpu.irq = False
            cpu.step()
        self.assertEqual(cpu.regs[9], 1)     # una sola entrada al manejador


if __name__ == "__main__":
    unittest.main()
