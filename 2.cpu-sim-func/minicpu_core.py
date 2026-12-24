"""Núcleo de la MiniCPU: estado y ejecución, sin la línea de órdenes.

`minicpu_sim.py` explica el modelo, añade la CLI y lo reexporta: quien use el
simulador sigue importando `minicpu_sim`. Este módulo lo compila además el
backend Codon de `sim-sys`, así que no usa `sys.path`, `argparse` ni
`from __future__` (tools/codon/LIMITACIONES.md, l14 y l15); necesita la raíz del
repositorio en `sys.path`, que pone quien lo importa.
"""
from tools.sysid_device import (
    BIT_DIV, BIT_MUL, BIT_SUBWORD, SysIdDevice, declared_devices,
)
# Lo que Codon no trae (struct, from_bytes...): ver tools/codon/LIMITACIONES.md.
from tools.codon_compat import load_le, load_u32, store_le, store_u32
from tools.mmio_device import MmioDevice
from tools.fp32 import fp32_binary, fp32_compare, fp32_to_int, int_to_fp32
from tools.sim_devices import InputDevice, SerialDevice, VideoDevice
from tools.sim_irq import InterruptController, TimerDevice
from tools.sim_sd import SDCardDevice
from rop import Rop

# Qué sabe ejecutar ESTE modelo, no la placa que modela.
#
# El bit SIMT queda a CERO, y no por descuido: `SSY` y `BAR` se decodifican aquí
# --tienen que hacerlo, para que el mismo binario corra en CPU y en GPU-- pero
# son `pass`. En una máquina de un solo hilo no hay divergencia que reconverger
# ni nadie con quien sincronizar. Declararlo sería prometer semántica SIMT que
# este modelo no tiene, que es justo lo que `ISA_PROFILE` existe para evitar.
#
# Un test contrasta este valor contra los opcodes que el modelo ejecuta de
# verdad, igual que se hace con el RTL.
SIMULATOR_ISA_PROFILE = BIT_MUL | BIT_DIV | BIT_SUBWORD

MASK32 = 0xFFFFFFFF
ERROR_NONE = 0x00
ERROR_INVALID_OPCODE = 0x01
ERROR_MEMORY_ACCESS = 0x02
ERROR_EXPLICIT_TRAP = 0x03
ERROR_DIVISION_BY_ZERO = 0x04
ERROR_INVALID_ENCODING = 0x05
ERROR_ROP = 0x07
ERROR_BREAK = 0x08

# Registros de sistema (isa.md, familia 0x3E; 48.fpga-cpu-exceptions/cpu_csr.v).
CSR_STATUS = 0
CSR_EPC = 1
CSR_CAUSE = 2
CSR_TVEC = 3
CSR_BADADDR = 4
CSR_IRQ_MASK = 5
CSR_SCRATCH = 6
CSR_COUNT = 7
CAUSE_IRQ = 0x80000000


# Los conjuntos de opcodes van como tuplas o constantes del módulo y no como
# `{...}` en la condición: Python convierte ese literal en una constante, pero
# Codon lo construye en cada llamada (tools/codon/LIMITACIONES.md, l22).
def valid_system_encoding(instr: int) -> bool:
    """Campos reservados de la familia 0x3E, segun su tipo en [15:12].

    Es la misma tabla que `id_encoding_valid` de cpu.v: TRAP (tipo 0) exige
    todo a cero, BREAK y ERET (1, 2) solo llevan el tipo, CSRR no tiene Ra,
    CSRW no tiene Rd y CSRRW usa los dos. Un tipo mayor que 5 esta reservado.
    """
    kind = (instr >> 12) & 0xF
    if kind == 0:
        return (instr & 0x03FFFFFF) == 0
    if kind == 1 or kind == 2:
        return (instr & 0x03FF0FFF) == 0
    if kind == 3:
        return ((instr >> 16) & 0x1F) == 0
    if kind == 4:
        return ((instr >> 21) & 0x1F) == 0
    return kind == 5


def valid_encoding(instr: int, opcode: int) -> bool:
    """Comprueba los campos reservados de instrucciones conocidas."""
    if opcode == 0x3E:  # familia de sistema: TRAP, BREAK, ERET, CSRR/W/RW
        return valid_system_encoding(instr)
    if opcode in (0x00, 0x32, 0x3F):  # NOP, BAR, HALT
        return (instr & 0x03FFFFFF) == 0
    if opcode in (0x07, 0x08, 0x09):  # SHL/SHR/SAR
        # El bit 10 es significativo: dice que la cantidad es inmediata
        # (isa.md §3, desplazamientos inmediatos). El campo reservado de estos tres
        # opcodes es por tanto `extra[9:0]`, no `extra` entero.
        return (instr & 0x3FF) == 0
    if opcode in (0x01, 0x02, 0x03, 0x04, 0x05, 0x06,
                  0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F,
                  0x26, 0x27, 0x38, 0x39, 0x3A, 0x3B):
        return (instr & 0x7FF) == 0
    if opcode == 0x1E:  # EXT: Rc = 0 en MIN/MAX/MINU/MAXU; Rb = Rc = 0 en CLZ
        func6 = instr & 0x3F
        if func6 <= 0x03:
            return (instr & 0x7C0) == 0
        if func6 == 0x09:
            return (instr & 0xFFC0) == 0
        return True  # función reservada: ERROR_INVALID_OPCODE al ejecutarla
    if opcode == 0x3C:  # FEQ/FLT/FLE: el selector en extra[1:0]
        return (instr & 0x7FC) == 0
    if opcode == 0x3D:  # FTOI/ITOF: Rb = 0, operación en extra[6:5], fbits en extra[4:0]
        return (instr & 0xF780) == 0
    if opcode in (0x10, 0x17):  # MOVI/MOVHI require Y=0
        return ((instr >> 16) & 0x1F) == 0
    if opcode == 0x30:  # GETTID requires Y=0 and imm16=0
        return (instr & 0x1FFFFF) == 0
    if opcode == 0x2C:  # JAL no tiene registro fuente
        return ((instr >> 16) & 0x1F) == 0
    if opcode == 0x2E:  # JR no tiene ni destino ni inmediato
        return ((instr >> 21) & 0x1F) == 0 and (instr & 0xFFFF) == 0
    return True


def u32(x: int) -> int:
    """Conserva únicamente los 32 bits bajos."""
    return x & MASK32


def s32(x: int) -> int:
    """Interpreta un patrón de 32 bits como entero signed."""
    x &= MASK32
    return x - (1 << 32) if x & 0x80000000 else x


def sign_extend(value: int, bits: int) -> int:
    """Extiende el signo de un entero codificado con 'bits' bits."""
    sign = 1 << (bits - 1)
    mask = (1 << bits) - 1
    value &= mask
    return value - (1 << bits) if value & sign else value


def signed_divide(a: int, b: int) -> int:
    """Divide enteros signed truncando el resultado hacia cero."""
    if b == 0:
        raise RuntimeError("división por cero")

    # Evitamos int(a / b): pasaría por float y podría perder precisión.
    quotient = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        quotient = -quotient
    return quotient


class InstructionLimitExceeded(RuntimeError):
    """`run` llegó al límite de instrucciones sin que el programa parara."""


class CPU:
    """Estado y ejecución secuencial de una MiniCPU escalar."""

    # Declarados porque `cpu_gpu_core._SystemCpu` hereda de esta clase, y Codon no
    # admite heredar de una clase con los campos inferidos
    # (tools/codon/LIMITACIONES.md, l19).
    regs: list[int]
    pc: int
    memory: bytearray
    halted: bool
    error: bool
    error_code: int
    error_pc: int
    instructions_executed: int
    video: VideoDevice | None
    serial: SerialDevice | None
    input: InputDevice | None
    sd: SDCardDevice | None
    sysid: SysIdDevice
    rop: Rop
    # Registros de sistema. IE/PIE/EE/IN_EXC son los cuatro bits de STATUS y
    # van como enteros 0/1. `fault_address` es la direccion del acceso que
    # acaba de fallar; solo cuenta si el fallo es un acceso a memoria.
    csr_ie: int
    csr_pie: int
    csr_ee: int
    csr_in_exc: int
    csr_epc: int
    csr_cause: int
    csr_tvec: int
    csr_badaddr: int
    csr_irq_mask: int
    csr_scratch: int
    fault_address: int
    # Linea de interrupcion hacia la CPU. Con controlador la pone el, tras cada
    # instruccion; sin el la pone quien use el simulador (los tests).
    irq: bool
    timer: TimerDevice | None
    intc: InterruptController | None
    # Eventos que el controlador recoge tras la instruccion: fin de frame y
    # flanco de subida del error pegajoso de la ROP.
    vblank_event: bool
    rop_error_seen: bool

    def __init__(self, memory_size: int = 32 * 1024 * 1024,
                 video: VideoDevice | None = None,
                 serial: SerialDevice | None = None,
                 sysid: SysIdDevice | None = None,
                 input_device: InputDevice | None = None,
                 sd: SDCardDevice | None = None,
                 timer: TimerDevice | None = None,
                 intc: InterruptController | None = None):
        self.regs = [0] * 32
        self.pc = 0
        self.memory = bytearray(memory_size)
        self.halted = False
        self.error = False
        self.error_code = ERROR_NONE
        self.error_pc = 0
        self.instructions_executed = 0
        # Sin dispositivo de vídeo, 0x80000000 sigue siendo memoria fuera de
        # rango y da error, que es lo que hacían los casos de siempre.
        self.video = video
        # Igual que el video: sin dispositivo, 0x80000200 sigue siendo memoria
        # fuera de rango y da error.
        self.serial = serial
        # Teclado y ratón (§25). Igual que vídeo y serie: sin dispositivo,
        # 0x80600000 es memoria fuera de rango y da error.
        self.input = input_device
        # La microSD (45.fpga-cpu-sd). Sin imagen, 0x80800000 no existe.
        self.sd = sd
        # Temporizador y controlador de interrupciones (48.fpga-cpu-exceptions).
        # Sin ellos, 0x80300000 y 0x80400000 son memoria fuera de rango.
        self.timer = timer
        self.intc = intc
        self.vblank_event = False
        self.rop_error_seen = False
        # El bloque de identificacion. A diferencia de los otros dos, este se
        # construye SIEMPRE si no se pasa: es el unico dispositivo que toda
        # carpeta con juego de comandos tiene, asi que un programa que se
        # identifique tiene que poder probarse aqui sin montar nada.
        # MEM_BASE/MEM_SIZE dicen lo que hay de verdad, como en la placa: crt0.s mira MEM_SIZE
        # para saber si cabe el mini-shell residente en el ultimo MB (runtime/src/crt0.s).
        self.sysid = sysid if sysid is not None else SysIdDevice(
            folder=2, isa_profile=SIMULATOR_ISA_PROFILE,
            mem_base=0, mem_size=memory_size,
            devices=declared_devices(serial=serial is not None,
                                     video=video is not None,
                                     input=input_device is not None,
                                     sd=sd is not None,
                                     timer=timer is not None,
                                     intc=intc is not None))
        self.rop = Rop()
        self.reset_csrs()
        self.irq = False

    def reset_csrs(self) -> None:
        """Estado de reset de los registros de sistema: EE=0, todo a cero.

        Con EE=0 un fallo para la CPU con su error, como en el 45; el software
        activa las excepciones escribiendo STATUS.
        """
        self.csr_ie = 0
        self.csr_pie = 0
        self.csr_ee = 0
        self.csr_in_exc = 0
        self.csr_epc = 0
        self.csr_cause = 0
        self.csr_tvec = 0
        self.csr_badaddr = 0
        self.csr_irq_mask = 0
        self.csr_scratch = 0
        self.fault_address = 0

    def csr_read(self, number: int) -> int:
        """Valor del registro de sistema `number` (0 si no existe)."""
        if number == CSR_STATUS:
            return (self.csr_ie | (self.csr_pie << 1) | (self.csr_ee << 2)
                    | (self.csr_in_exc << 3))
        if number == CSR_EPC:
            return self.csr_epc
        if number == CSR_CAUSE:
            return self.csr_cause
        if number == CSR_TVEC:
            return self.csr_tvec
        if number == CSR_BADADDR:
            return self.csr_badaddr
        if number == CSR_IRQ_MASK:
            return self.csr_irq_mask
        if number == CSR_SCRATCH:
            return self.csr_scratch
        return 0

    def csr_write(self, number: int, value: int) -> None:
        """Escribe un registro de sistema, con las mascaras de cpu_csr.v."""
        value = u32(value)
        if number == CSR_STATUS:
            self.csr_ie = value & 1
            self.csr_pie = (value >> 1) & 1
            self.csr_ee = (value >> 2) & 1
            self.csr_in_exc = (value >> 3) & 1
        elif number == CSR_EPC:
            self.csr_epc = value & 0xFFFFFFFC
        elif number == CSR_CAUSE:
            self.csr_cause = value
        elif number == CSR_TVEC:
            self.csr_tvec = value & 0xFFFFFFFC
        elif number == CSR_BADADDR:
            self.csr_badaddr = value
        elif number == CSR_IRQ_MASK:
            self.csr_irq_mask = value
        elif number == CSR_SCRATCH:
            self.csr_scratch = value

    def take_exception(self, cause: int, epc: int) -> None:
        """Entra al manejador: guarda EPC y CAUSE, cierra IE y salta a TVEC."""
        self.csr_epc = u32(epc) & 0xFFFFFFFC
        self.csr_cause = cause
        self.csr_pie = self.csr_ie
        self.csr_ie = 0
        self.csr_in_exc = 1
        self.pc = self.csr_tvec

    def _device(self, address: int) -> MmioDevice | None:
        """Que dispositivo MMIO, si alguno, responde a esta direccion.

        El reparto por ventanas es el de `mmio_decoder.v`: cada dispositivo
        ocupa 256 bytes dentro de 0x80000000-0x80000FFF. Uno por uno y no con
        un bucle sobre una tupla: son clases distintas, y Codon solo admite
        devolverlas como su base común (tools/codon/LIMITACIONES.md, l11).
        """
        if self.video is not None and self.video.contains(address):
            return self.video
        if self.serial is not None and self.serial.contains(address):
            return self.serial
        if self.input is not None and self.input.contains(address):
            return self.input
        if self.sd is not None and self.sd.contains(address):
            return self.sd
        if self.timer is not None and self.timer.contains(address):
            return self.timer
        if self.intc is not None and self.intc.contains(address):
            return self.intc
        if self.sysid is not None and self.sysid.contains(address):
            return self.sysid
        return None

    def reset(self) -> None:
        """Reinicia PC, registros y contadores sin borrar la memoria."""
        self.regs = [0] * 32
        self.pc = 0
        self.halted = False
        self.error = False
        self.error_code = ERROR_NONE
        self.error_pc = 0
        self.instructions_executed = 0
        self.rop.reset()
        self.reset_csrs()
        if self.timer is not None:
            self.timer.reset()
        if self.intc is not None:
            self.intc.reset()
            self.irq = False
        self.vblank_event = False
        self.rop_error_seen = False

    def set_register(self, index: int, value: int) -> None:
        """Escribe un registro. R0 está cableado a cero y descarta la escritura.

        Es el único sitio del simulador que escribe el banco, igual que en el
        RTL la condición vive dentro de `register_file.v`. Las lecturas no se
        tocan: como nadie escribe la entrada 0 y el reset la deja a cero, leer
        R0 devuelve cero por construcción.
        """
        if index == 0:
            return
        self.regs[index] = value

    def load_program(self, data: bytes, address: int = 0) -> None:
        """Copia un binario alineado y coloca el PC en su dirección inicial."""
        if address & 3:
            raise ValueError("dirección de carga no alineada")
        if len(data) & 3:
            raise ValueError("el programa no contiene instrucciones completas")

        end = address + len(data)
        if address < 0 or end > len(self.memory):
            raise ValueError("programa demasiado grande para la memoria")

        self.memory[address:end] = data
        self.pc = address
        self.halted = False

    def read_u32(self, address: int) -> int:
        """Lee una palabra little-endian alineada dentro de la memoria."""
        device = self._device(address)
        if device is not None:
            if address & 3:
                raise RuntimeError(f"lectura no alineada: 0x{address:08X}")
            return device.read(address - device.BASE)
        if address < 0 or address + 4 > len(self.memory):
            raise RuntimeError(f"lectura fuera de memoria: 0x{address:08X}")
        if address & 3:
            raise RuntimeError(f"lectura no alineada: 0x{address:08X}")
        return load_u32(self.memory, address)

    def write_u32(self, address: int, value: int) -> None:
        """Escribe los 32 bits bajos en una dirección alineada de memoria."""
        device = self._device(address)
        if device is not None:
            if address & 3:
                raise RuntimeError(f"escritura no alineada: 0x{address:08X}")
            device.write(address - device.BASE, u32(value))
            return
        if address < 0 or address + 4 > len(self.memory):
            raise RuntimeError(f"escritura fuera de memoria: 0x{address:08X}")
        if address & 3:
            raise RuntimeError(f"escritura no alineada: 0x{address:08X}")
        store_u32(self.memory, address, u32(value))

    def read_sub(self, address: int, size: int) -> int:
        """Lee 1 o 2 bytes little-endian. Las medias palabras exigen par."""
        if size == 2 and address & 1:
            raise RuntimeError(f"lectura no alineada: 0x{address:08X}")
        if self._device(address) is not None:
            # El espacio MMIO son registros de 32 bits: no admite accesos
            # parciales, igual que el mmio_mux del hardware.
            raise RuntimeError(f"acceso sub-palabra a MMIO: 0x{address:08X}")
        if address < 0 or address + size > len(self.memory):
            raise RuntimeError(f"lectura fuera de memoria: 0x{address:08X}")
        return load_le(self.memory, address, size)

    def write_sub(self, address: int, size: int, value: int) -> None:
        """Escribe los 8 o 16 bits bajos de 'value' sin tocar el resto."""
        if size == 2 and address & 1:
            raise RuntimeError(f"escritura no alineada: 0x{address:08X}")
        if self._device(address) is not None:
            raise RuntimeError(f"acceso sub-palabra a MMIO: 0x{address:08X}")
        if address < 0 or address + size > len(self.memory):
            raise RuntimeError(f"escritura fuera de memoria: 0x{address:08X}")
        masked = value & ((1 << (8 * size)) - 1)
        store_le(self.memory, address, size, masked)

    def fetch(self) -> int:
        """Obtiene la instrucción situada en el PC actual."""
        return self.read_u32(self.pc)

    def stop_with_error(self, code: int, pc: int) -> None:
        """Un fallo de la instruccion en `pc`: manejador si lo hay, parada si no.

        Con EE=1, fuera de un manejador y salvo el error de la ROP (que es
        asincrono y nunca se vectoriza), la excepcion es precisa: EPC apunta
        a la instruccion que fallo, que no llego a escribir nada. En cualquier
        otro caso la CPU para con su error, como antes de las excepciones.
        """
        if (self.csr_ee == 1 and self.csr_in_exc == 0
                and code != ERROR_ROP):
            if code == ERROR_MEMORY_ACCESS:
                self.csr_badaddr = u32(self.fault_address)
            self.take_exception(code, pc)
            return
        self.halted = True
        self.error = True
        self.error_code = code
        self.error_pc = u32(pc)
        self.pc = u32(pc)

    def step(self) -> None:
        """Ejecuta y contabiliza una instrucción, salvo si la CPU está parada."""
        if self.halted:
            return

        if self.video is not None:
            # El reloj de frames avanza ANTES de ejecutar, para que la parada
            # por HALT_AT ocurra en el mismo sitio que en el hardware: al
            # completarse el intercambio, no una instruccion despues.
            frames_before = self.video.frame_count
            self.video.tick()
            if self.video.frame_count != frames_before:
                self.vblank_event = True
            if self.video.halt_request:
                self.video.halt_request = False
                self.halted = True
                return

        try:
            instr = self.fetch()
        except RuntimeError:
            self.fault_address = self.pc
            self.stop_with_error(ERROR_MEMORY_ACCESS, self.pc)
            return
        opcode = (instr >> 26) & 0x3F

        # Avanzamos PC por defecto. Como los branches suman su offset después,
        # su dirección base es PC+4.
        instr_pc = self.pc
        self.pc = u32(self.pc + 4)

        if not valid_encoding(instr, opcode):
            self.stop_with_error(ERROR_INVALID_ENCODING, instr_pc)
            return

        if opcode == 0x00:  # NOP
            pass

        elif opcode == 0x10:  # MOVI
            rd = (instr >> 21) & 0x1F
            imm16 = instr & 0xFFFF
            self.set_register(rd, u32(sign_extend(imm16, 16)))

        elif opcode == 0x17:  # MOVHI
            rd = (instr >> 21) & 0x1F
            imm16 = instr & 0xFFFF
            self.set_register(rd, u32(imm16 << 16))

        elif opcode == 0x13:  # ORI
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            imm16 = instr & 0xFFFF
            self.set_register(rd, u32(self.regs[ra] | imm16))

        elif opcode == 0x01:  # ADD
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F
            self.set_register(rd, u32(self.regs[ra] + self.regs[rb]))

        elif opcode == 0x11:  # ADDI
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)
            self.set_register(rd, u32(self.regs[ra] + imm16))

        elif opcode == 0x02:  # SUB
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F
            self.set_register(rd, u32(self.regs[ra] - self.regs[rb]))

        elif opcode == 0x04:  # AND
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F
            self.set_register(rd, self.regs[ra] & self.regs[rb])

        elif opcode == 0x05:  # OR
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F
            self.set_register(rd, self.regs[ra] | self.regs[rb])

        elif opcode == 0x06:  # XOR
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F
            self.set_register(rd, self.regs[ra] ^ self.regs[rb])

        elif opcode in (0x07, 0x08, 0x09):  # SHL / SHR / SAR
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F
            # Formato vigente de isa.md §3: el bit 10 dice que la cantidad
            # es inmediata y viaja en el propio campo Rb. MiniISA usa siempre
            # cinco bits de cantidad, así que con inmediato el campo entra tal
            # cual y con registro se enmascara.
            amount = rb if (instr >> 10) & 1 else self.regs[rb] & 0x1F
            if opcode == 0x07:
                self.set_register(rd, u32(self.regs[ra] << amount))
            elif opcode == 0x08:
                self.set_register(rd, self.regs[ra] >> amount)
            else:
                self.set_register(rd, u32(s32(self.regs[ra]) >> amount))

        elif opcode == 0x0A:  # MUL
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F

            # Producto 32 x 32; conservamos los 32 bits bajos.
            self.set_register(rd, u32(self.regs[ra] * self.regs[rb]))

        elif opcode == 0x03:  # MULFX signed Q16.16
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F

            # Q16.16 x Q16.16 produce Q32.32. El desplazamiento aritmético
            # restaura la escala Q16.16 antes del wrap final a 32 bits.
            product = s32(self.regs[ra]) * s32(self.regs[rb])
            self.set_register(rd, u32(product >> 16))

        elif opcode == 0x0B:  # MULHI, parte alta SIGNED
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F

            # Decisión documentada en 1.isa/isa.md §3: MULHI es con signo, como
            # MULH de RISC-V. `MUL` da los 32 bits bajos y `MULHI` los altos del
            # MISMO producto signed de 64 bits.
            product = s32(self.regs[ra]) * s32(self.regs[rb])
            self.set_register(rd, u32(product >> 32))

        elif opcode in (0x0C, 0x0D, 0x0E, 0x0F):  # DIV / DIVU / REM / REMU
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F

            is_signed = opcode in (0x0C, 0x0E)
            dividend = s32(self.regs[ra]) if is_signed else self.regs[ra]
            divisor = s32(self.regs[rb]) if is_signed else self.regs[rb]
            if divisor == 0:
                self.stop_with_error(ERROR_DIVISION_BY_ZERO, instr_pc)
                return

            if opcode in (0x0C, 0x0D):
                quotient = (signed_divide(dividend, divisor) if is_signed
                            else dividend // divisor)
                self.set_register(rd, u32(quotient))
            else:
                # El resto acompaña a una división truncada hacia cero, así que
                # toma el signo del DIVIDENDO: rem = a - (a/b)*b.
                if is_signed:
                    remainder = dividend - signed_divide(dividend, divisor) * divisor
                else:
                    remainder = dividend % divisor
                self.set_register(rd, u32(remainder))

        elif opcode in (0x38, 0x39, 0x3A, 0x3B):  # FADD / FSUB / FMUL / FDIV
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F
            self.set_register(rd, fp32_binary(opcode & 3, self.regs[ra], self.regs[rb]))

        elif opcode == 0x1E:  # EXT: MIN / MAX / MINU / MAXU / CLZ
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F
            func6 = instr & 0x3F
            a = self.regs[ra]
            b = self.regs[rb]
            if func6 == 0x00:
                self.set_register(rd, a if s32(a) <= s32(b) else b)
            elif func6 == 0x01:
                self.set_register(rd, a if s32(a) >= s32(b) else b)
            elif func6 == 0x02:
                self.set_register(rd, a if a <= b else b)
            elif func6 == 0x03:
                self.set_register(rd, a if a >= b else b)
            elif func6 == 0x09:
                zeros = 0
                while zeros < 32 and not (a >> (31 - zeros)) & 1:
                    zeros += 1
                self.set_register(rd, zeros)
            else:
                self.stop_with_error(ERROR_INVALID_OPCODE, instr_pc)
                return

        elif opcode == 0x3C:  # FEQ / FLT / FLE
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F
            if (instr & 3) == 3:
                self.stop_with_error(ERROR_INVALID_OPCODE, instr_pc)
                return
            self.set_register(rd, fp32_compare(instr & 3, self.regs[ra], self.regs[rb]))

        elif opcode == 0x3D:  # FTOI / ITOF
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            conversion = (instr >> 5) & 3
            if conversion == 0:
                self.set_register(rd, fp32_to_int(self.regs[ra], instr & 0x1F))
            elif conversion == 1:
                self.set_register(rd, int_to_fp32(self.regs[ra], instr & 0x1F))
            else:
                self.stop_with_error(ERROR_INVALID_OPCODE, instr_pc)
                return

        elif opcode == 0x12:  # ANDI
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            # Los inmediatos lógicos se extienden con ceros, no con signo.
            imm16 = instr & 0xFFFF
            self.set_register(rd, self.regs[ra] & imm16)

        elif opcode == 0x14:  # XORI
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            imm16 = instr & 0xFFFF
            self.set_register(rd, self.regs[ra] ^ imm16)

        elif opcode == 0x15:  # LOAD
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)

            address = u32(self.regs[ra] + imm16)
            try:
                self.set_register(rd, self.read_u32(address))
            except RuntimeError:
                self.fault_address = address
                self.stop_with_error(ERROR_MEMORY_ACCESS, instr_pc)
                return

        elif opcode == 0x16:  # STORE
            # En STORE, el campo Rd contiene el registro fuente.
            source = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)

            address = u32(self.regs[ra] + imm16)
            try:
                self.write_u32(address, self.regs[source])
            except RuntimeError:
                self.fault_address = address
                self.stop_with_error(ERROR_MEMORY_ACCESS, instr_pc)
                return

        elif opcode in (0x18, 0x19, 0x1B, 0x1C):  # LOADB/LOADUB/LOADH/LOADUH
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)
            size = 1 if opcode in (0x18, 0x19) else 2
            is_signed = opcode in (0x18, 0x1B)

            address = u32(self.regs[ra] + imm16)
            try:
                raw = self.read_sub(address, size)
            except RuntimeError:
                self.fault_address = address
                self.stop_with_error(ERROR_MEMORY_ACCESS, instr_pc)
                return
            self.set_register(rd, u32(sign_extend(raw, 8 * size)) if is_signed else raw)

        elif opcode in (0x1A, 0x1D):  # STOREB / STOREH
            # Como en STORE, el campo Rd contiene el registro fuente.
            source = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)
            size = 1 if opcode == 0x1A else 2

            address = u32(self.regs[ra] + imm16)
            try:
                self.write_sub(address, size, self.regs[source])
            except RuntimeError:
                self.fault_address = address
                self.stop_with_error(ERROR_MEMORY_ACCESS, instr_pc)
                return

        elif opcode == 0x20:  # BEQ
            ra = (instr >> 21) & 0x1F
            rb = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)
            if self.regs[ra] == self.regs[rb]:
                self.pc = u32(self.pc + (imm16 << 2))

        elif opcode == 0x21:  # BNE
            ra = (instr >> 21) & 0x1F
            rb = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)
            if self.regs[ra] != self.regs[rb]:
                self.pc = u32(self.pc + (imm16 << 2))

        elif opcode == 0x22:  # BLT signed
            ra = (instr >> 21) & 0x1F
            rb = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)
            if s32(self.regs[ra]) < s32(self.regs[rb]):
                self.pc = u32(self.pc + (imm16 << 2))

        elif opcode == 0x23:  # BGE signed
            ra = (instr >> 21) & 0x1F
            rb = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)
            if s32(self.regs[ra]) >= s32(self.regs[rb]):
                self.pc = u32(self.pc + (imm16 << 2))

        elif opcode == 0x24:  # BLTU unsigned
            ra = (instr >> 21) & 0x1F
            rb = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)
            if self.regs[ra] < self.regs[rb]:
                self.pc = u32(self.pc + (imm16 << 2))

        elif opcode == 0x25:  # BGEU unsigned
            ra = (instr >> 21) & 0x1F
            rb = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)
            if self.regs[ra] >= self.regs[rb]:
                self.pc = u32(self.pc + (imm16 << 2))

        elif opcode == 0x26:  # SLT, comparacion materializada con signo
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F
            self.set_register(rd, 1 if s32(self.regs[ra]) < s32(self.regs[rb]) else 0)

        elif opcode == 0x27:  # SLTU, comparacion materializada sin signo
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            rb = (instr >> 11) & 0x1F
            self.set_register(rd, 1 if self.regs[ra] < self.regs[rb] else 0)

        elif opcode == 0x2C:  # JAL
            # El enlace es PC+4, que ya está en self.pc: el fetch lo adelantó.
            # El offset, como el de los branches, cuenta palabras.
            rd = (instr >> 21) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)
            link = self.pc
            self.pc = u32(self.pc + (imm16 << 2))
            self.set_register(rd, link)

        elif opcode == 0x2D:  # JALR
            # El destino sale de un registro, así que puede venir desalineado.
            # Se descartan los dos bits bajos, igual que hace el RTL: no hay
            # ruta de error para esto.
            rd = (instr >> 21) & 0x1F
            ra = (instr >> 16) & 0x1F
            imm16 = sign_extend(instr & 0xFFFF, 16)
            link = self.pc
            self.pc = u32(self.regs[ra] + (imm16 << 2)) & ~3
            self.set_register(rd, link)

        elif opcode == 0x2E:  # JR
            # Sin enlace. R0 sigue siendo un registro general en esta ISA, así
            # que JR no puede ser el alias `JALR R0, Ra, 0` que propone v0.3.
            ra = (instr >> 16) & 0x1F
            self.pc = u32(self.regs[ra]) & ~3

        elif opcode == 0x2F:  # BRA
            # BRA dispone de un offset signed de 26 bits porque no usa
            # registros. El offset también está expresado en instrucciones.
            offset26 = sign_extend(instr & 0x03FFFFFF, 26)
            self.pc = u32(self.pc + (offset26 << 2))

        elif opcode == 0x30:  # GETTID
            rd = (instr >> 21) & 0x1F
            # La MiniCPU es escalar; el ID solo variará en la futura MiniGPU.
            self.set_register(rd, 0)

        elif opcode in (0x31, 0x32):  # SSY, BAR
            # Existen para que el MISMO binario corra en CPU y en GPU. En una
            # máquina de un solo hilo no significan nada: no hay divergencia que
            # reconverger ni nadie con quien sincronizar. No se pueden quitar del
            # fuente compartido porque en la GPU un salto divergente sin SSY
            # delante para el SM con ERROR_SIMT. Mismo criterio que GETTID.
            pass

        elif opcode == 0x37:  # ROP (§7.5)
            sub = (instr >> 12) & 15
            x, y = (instr >> 21) & 31, (instr >> 16) & 31
            valid_index = lambda index: index <= 10 or index == 15
            if sub == 0:
                ia, ib = (instr >> 8) & 15, (instr >> 4) & 15
                if (instr & 15) or not valid_index(ia) or not valid_index(ib) or (ia == ib and ia != 15) or (ia == 15 and x) or (ib == 15 and y):
                    self.stop_with_error(ERROR_INVALID_ENCODING, instr_pc); return
                self.rop.set_pair(ia, self.regs[x], ib, self.regs[y])
            elif sub == 1:
                op, fence = (instr >> 9) & 7, (instr >> 8) & 1
                ia, ib = (instr >> 4) & 15, instr & 15
                if op >= 6 or op == 4 or not valid_index(ia) or not valid_index(ib) or (ia == ib and ia != 15) or (ia == 15 and x) or (ib == 15 and y):
                    self.stop_with_error(ERROR_INVALID_ENCODING, instr_pc); return
                # La memoria funcional no tiene stores pendientes: F no añade espera.
                self.rop.submit(op, ia, self.regs[x], ib, self.regs[y])
            elif sub == 2:
                if x or y or (instr & 0xffe):
                    self.stop_with_error(ERROR_INVALID_ENCODING, instr_pc); return
                self.rop.drain(self)
                if self.rop.sticky_error:
                    self.stop_with_error(ERROR_ROP, instr_pc); return
            elif sub == 3:
                if y or (instr & 0xffe):
                    self.stop_with_error(ERROR_INVALID_ENCODING, instr_pc); return
                self.set_register(x, self.rop.status())
                if instr & 1: self.rop.sticky_error = False
            else:
                self.stop_with_error(ERROR_INVALID_OPCODE, instr_pc); return

        elif opcode == 0x3F:  # HALT
            self.halted = True

        elif opcode == 0x3E:  # familia de sistema: TRAP, BREAK, ERET, CSRR/W/RW
            kind = (instr >> 12) & 0xF
            if kind == 0:
                self.stop_with_error(ERROR_EXPLICIT_TRAP, instr_pc)
                return
            if kind == 1:
                self.stop_with_error(ERROR_BREAK, instr_pc)
                return
            if kind == 2:  # ERET: vuelve al EPC y restaura IE desde PIE
                self.pc = self.csr_epc
                self.csr_ie = self.csr_pie
                self.csr_in_exc = 0
            else:
                rd = (instr >> 21) & 0x1F
                ra = (instr >> 16) & 0x1F
                number = instr & 0xFFF
                if number >= CSR_COUNT:
                    self.stop_with_error(ERROR_INVALID_ENCODING, instr_pc)
                    return
                old = self.csr_read(number)
                if kind == 3:  # CSRR Rd, csr
                    self.set_register(rd, old)
                elif kind == 4:  # CSRW csr, Ra: el campo X no se usa
                    self.csr_write(number, self.regs[ra])
                else:  # CSRRW Rd, csr, Ra: lee el valor viejo y escribe el nuevo
                    self.csr_write(number, self.regs[ra])
                    self.set_register(rd, old)

        else:
            self.stop_with_error(ERROR_INVALID_OPCODE, instr_pc)
            return

        self.instructions_executed += 1
        self.rop.tick(self)
        if self.serial is not None:
            self.serial.tick()
        if self.input is not None:
            self.input.tick()
        self.tick_interrupts()
        self.accept_interrupt(instr, opcode)

    def tick_interrupts(self) -> None:
        """Un paso del temporizador y del controlador, tras cada instruccion.

        El controlador recoge el disparo del temporizador, el fin de frame de
        vídeo y el flanco de subida del error pegajoso de la ROP (el unico
        maestro con error que este modelo conoce: no hay DMA de audio ni
        errores de la malla de video). Su salida pasa a ser la linea `irq`.
        """
        timer_event = False
        if self.timer is not None:
            timer_event = self.timer.advance()
        if self.intc is None:
            return
        master_error = 0
        rop_error = self.rop.sticky_error
        if rop_error and not self.rop_error_seen:
            master_error = 4
        self.rop_error_seen = rop_error
        # Fuentes de nivel: su bit refleja al periferico, sin captura. Donde no
        # hay periferico se deja lo que haya puesto quien use el simulador.
        if self.serial is not None:
            self.intc.lvl_serial_rx = len(self.serial.rx) > 0
        if self.input is not None:
            self.intc.lvl_input = len(self.input.fifo) > 0
        self.intc.tick(timer_event, self.vblank_event, master_error)
        self.vblank_event = False
        self.irq = self.intc.irq

    def accept_interrupt(self, instr: int, opcode: int) -> None:
        """Toma la interrupcion pendiente en la frontera entre instrucciones.

        Misma regla que `ctl_irq` de cpu.v: IE, linea activa, IRQ_MASK[0] y no
        estar ya en un manejador. No se toma tras ERET, CSRW/CSRRW ni HALT:
        la instruccion siguiente se ejecuta antes, para que quien escribe IE
        no sea interrumpido a medio cambiar el estado. EPC es la instruccion
        que aun no se ha ejecutado, y CAUSE el bit 31 de las interrupciones.
        """
        if self.halted:
            return
        if (self.csr_ie == 0 or not self.irq or (self.csr_irq_mask & 1) == 0
                or self.csr_in_exc == 1):
            return
        if opcode == 0x3E:
            kind = (instr >> 12) & 0xF
            if kind == 2 or kind == 4 or kind == 5:
                return
        self.take_exception(CAUSE_IRQ, self.pc)

    def run(self, max_instructions: int = 100_000_000) -> None:
        """Ejecuta hasta HALT respetando un límite de seguridad.

        Con --profile, `minicpu_sim.run_profiled` hace lo mismo contando cada
        instrucción: el perfil es un objeto Python que el núcleo compilado con
        Codon no puede tener (tools/codon/LIMITACIONES.md).
        """
        while not self.halted:
            self.check_limit(max_instructions)
            self.step()

    def check_limit(self, max_instructions: int) -> None:
        """InstructionLimitExceeded si ya se han ejecutado `max_instructions`."""
        if self.instructions_executed >= max_instructions:
            raise InstructionLimitExceeded(
                f"límite de instrucciones alcanzado "
                f"en PC=0x{self.pc:08X}"
            )

    def dump_memory(self, address: int, size: int, filename) -> None:
        """Guarda una región de memoria exactamente como una secuencia de bytes.

        `filename` es un `Path` (sin anotar: el núcleo no importa pathlib).
        """
        if address < 0 or size < 0 or address + size > len(self.memory):
            raise ValueError(
                f"volcado fuera de memoria: dirección=0x{address:08X}, "
                f"tamaño={size}"
            )

        filename.write_bytes(self.memory[address:address + size])
