"""Temporizador y controlador de interrupciones de los simuladores.

Son los bloques `timer_mmio.v` y `intc_mmio.v` de 48.fpga-cpu-exceptions, con
los mismos registros y las mismas reglas; el diseno esta en
1.isa/excepciones-interrupciones.md §6.

Una diferencia con el RTL, inevitable en un modelo funcional: el reloj. El
temporizador cuenta INSTRUCCIONES retiradas, no ciclos de `clk`, y se mueve
solo mientras la CPU corre (la placa lo mueve siempre). Un programa que lea
`HZ` para convertir TIME en segundos obtiene la cifra de la placa, asi que el
tiempo que ve el simulador es el de una CPU a un ciclo por instruccion: mas
corto que el real, nunca mas largo. Quien necesite otra escala pasa `hz`.
"""

from tools.mmio_device import MmioDevice
from tools.mmio_map import MMIO_BLOCK_SIZE, MMIO_INTC_BASE, MMIO_TIMER_BASE

MASK32 = 0xFFFFFFFF
MASK64 = 0xFFFFFFFFFFFFFFFF

# Registros del temporizador (offsets en bytes).
TIMER_TIME_LO = 0x00
TIMER_TIME_HI = 0x04
TIMER_COMPARE_LO = 0x08
TIMER_COMPARE_HI = 0x0C
TIMER_CTRL = 0x10
TIMER_PERIOD = 0x14
TIMER_HZ = 0x18
TIMER_CTRL_ENABLE = 1
TIMER_CTRL_PERIODIC = 2

# Registros del controlador.
INTC_PENDING = 0x00
INTC_ENABLE = 0x04
INTC_ACTIVE = 0x08
INTC_CLAIM = 0x0C
INTC_MASTER_ERR = 0x10

# Fuentes: 0-2 son eventos (se capturan y se borran con un 1), 3-5 son niveles.
SRC_TIMER = 0
SRC_VBLANK = 1
SRC_MASTER_ERROR = 2
SRC_SERIAL_RX = 3
SRC_INPUT = 4
SRC_AUDIO_LOW = 5

# Bits de MASTER_ERR: quien ha recibido un error de la malla de memoria.
MASTER_VIDEO = 1
MASTER_AUDIO = 2
MASTER_ROP = 4

NO_SOURCE = 0xFFFFFFFF


class TimerDevice(MmioDevice):
    """Reloj de pared: TIME contra COMPARE, un solo disparo o periodico."""

    time: int
    time_hi_latch: int
    compare: int
    period: int
    enable: bool
    periodic: bool
    hz: int

    def __init__(self, hz: int = 50_000_000):
        super().__init__(MMIO_TIMER_BASE, MMIO_BLOCK_SIZE)
        self.hz = hz & MASK32
        self.time = 0
        self.time_hi_latch = 0
        self.compare = 0
        self.period = 0
        self.enable = False
        self.periodic = False

    def reset(self) -> None:
        """Estado de reset de timer_mmio.v: todo a cero y desarmado."""
        self.time = 0
        self.time_hi_latch = 0
        self.compare = 0
        self.period = 0
        self.enable = False
        self.periodic = False

    def advance(self) -> bool:
        """Un paso de reloj. True si el temporizador dispara en este paso.

        Como en el RTL: se compara con el valor ANTERIOR al incremento, y un
        COMPARE que ya paso dispara en el paso siguiente. En modo periodico se
        suma PERIOD a COMPARE al disparar; sin periodico, o con PERIOD = 0 (que
        no daria avance), se desarma.
        """
        fired = False
        if self.enable and self.time >= self.compare:
            fired = True
            if self.periodic and self.period != 0:
                self.compare = (self.compare + self.period) & MASK64
            else:
                self.enable = False
        self.time = (self.time + 1) & MASK64
        return fired

    def validate(self, offset: int, writing: bool = False) -> None:
        if offset < 0 or offset > TIMER_HZ or (offset & 3):
            raise RuntimeError(f"acceso al temporizador no admitido: {self.BASE + offset:#010x}")
        if writing and (offset == TIMER_TIME_LO or offset == TIMER_TIME_HI
                        or offset == TIMER_HZ):
            raise RuntimeError(f"registro de solo lectura: {self.BASE + offset:#010x}")

    def read(self, offset: int) -> int:
        self.validate(offset)
        if offset == TIMER_TIME_LO:
            # Leer la parte baja congela la alta, para que dos lecturas
            # seguidas den un valor de 64 bits coherente.
            self.time_hi_latch = (self.time >> 32) & MASK32
            return self.time & MASK32
        if offset == TIMER_TIME_HI:
            return self.time_hi_latch
        if offset == TIMER_COMPARE_LO:
            return self.compare & MASK32
        if offset == TIMER_COMPARE_HI:
            return (self.compare >> 32) & MASK32
        if offset == TIMER_CTRL:
            return ((2 if self.periodic else 0) | (1 if self.enable else 0))
        if offset == TIMER_PERIOD:
            return self.period
        return self.hz

    def write(self, offset: int, value: int) -> None:
        self.validate(offset, writing=True)
        value &= MASK32
        if offset == TIMER_COMPARE_LO:
            self.compare = (self.compare & ~MASK32 & MASK64) | value
        elif offset == TIMER_COMPARE_HI:
            self.compare = (self.compare & MASK32) | (value << 32)
        elif offset == TIMER_CTRL:
            if value >> 2:
                raise RuntimeError("bits reservados de CTRL del temporizador")
            self.enable = bool(value & TIMER_CTRL_ENABLE)
            self.periodic = bool(value & TIMER_CTRL_PERIODIC)
        elif offset == TIMER_PERIOD:
            self.period = value


class InterruptController(MmioDevice):
    """32 fuentes y una linea hacia la CPU, con PENDING, ENABLE y CLAIM."""

    pending_ev: int
    master_err: int
    enable: int
    irq: bool
    # Las fuentes de nivel reflejan la senal del periferico. En el RTL del 48
    # estan sin cablear, asi que valen cero; un test las pone a mano.
    lvl_serial_rx: bool
    lvl_input: bool
    lvl_audio_low: bool

    def __init__(self):
        super().__init__(MMIO_INTC_BASE, MMIO_BLOCK_SIZE)
        self.pending_ev = 0
        self.master_err = 0
        self.enable = 0
        self.irq = False
        self.lvl_serial_rx = False
        self.lvl_input = False
        self.lvl_audio_low = False

    def reset(self) -> None:
        """Estado de reset de intc_mmio.v. Los niveles son del periferico."""
        self.pending_ev = 0
        self.master_err = 0
        self.enable = 0
        self.irq = False

    def pending(self) -> int:
        bits = self.pending_ev & 7
        if self.lvl_serial_rx:
            bits |= 1 << SRC_SERIAL_RX
        if self.lvl_input:
            bits |= 1 << SRC_INPUT
        if self.lvl_audio_low:
            bits |= 1 << SRC_AUDIO_LOW
        return bits

    def active(self) -> int:
        return self.pending() & self.enable

    def claim(self) -> int:
        """La fuente activa de menor indice, o 0xFFFFFFFF si no hay ninguna."""
        active = self.active()
        for source in range(6):
            if (active >> source) & 1:
                return source
        return NO_SOURCE

    def tick(self, timer_event: bool, vblank: bool, master_error: int) -> None:
        """Captura los eventos del paso y recalcula la linea hacia la CPU.

        Los eventos llegan despues de los accesos MMIO de la instruccion, asi
        que uno que coincide con un borrado de su bit se queda capturado, como
        en el RTL ("gana la captura").
        """
        if timer_event:
            self.pending_ev |= 1 << SRC_TIMER
        if vblank:
            self.pending_ev |= 1 << SRC_VBLANK
        if master_error != 0:
            self.pending_ev |= 1 << SRC_MASTER_ERROR
            self.master_err |= master_error & 7
        self.irq = self.active() != 0

    def validate(self, offset: int, writing: bool = False) -> None:
        if offset < 0 or offset > INTC_MASTER_ERR or (offset & 3):
            raise RuntimeError(f"acceso al controlador no admitido: {self.BASE + offset:#010x}")
        if writing and (offset == INTC_ACTIVE or offset == INTC_CLAIM):
            raise RuntimeError(f"registro de solo lectura: {self.BASE + offset:#010x}")

    def read(self, offset: int) -> int:
        self.validate(offset)
        if offset == INTC_PENDING:
            return self.pending()
        if offset == INTC_ENABLE:
            return self.enable
        if offset == INTC_ACTIVE:
            return self.active()
        if offset == INTC_CLAIM:
            return self.claim()
        return self.master_err & 7

    def write(self, offset: int, value: int) -> None:
        self.validate(offset, writing=True)
        value &= MASK32
        if offset == INTC_PENDING:
            # W1C solo en los eventos; los niveles los quita el periferico.
            self.pending_ev &= ~(value & 7)
        elif offset == INTC_ENABLE:
            self.enable = value
        elif offset == INTC_MASTER_ERR:
            self.master_err &= ~(value & 7)
