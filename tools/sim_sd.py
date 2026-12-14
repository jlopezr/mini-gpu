"""La microSD de los simuladores: el bloque `sd_spi.v` y una tarjeta detras.

Los registros son los de 45.fpga-cpu-sd/sd_spi.v. Cada byte se transfiere en el
acto, asi que BUSY nunca se ve a 1. La tarjeta es una SDHC en modo SPI y es
estricta a proposito con lo que una real tambien exige: 74 pulsos de arranque
con CS alto y reloj de 400 kHz como mucho hasta que esta inicializada. Un driver
que se salte eso no recibe respuesta.
"""

from tools.mmio_device import MmioDevice
from tools.mmio_map import (
    MMIO_BLOCK_SIZE, MMIO_SD_BASE, MMIO_SD_CAPS_OFF, MMIO_SD_CTRL_OFF,
    MMIO_SD_DATA_OFF, MMIO_SD_ID_OFF, MMIO_SD_STATUS_OFF,
)

SECTOR = 512
ID_VALUE = 0x53445331
CAPS_VALUE = 1
# Con f_clk = 50 MHz, DIV >= 62 es f_sck <= 400 kHz.
SLOW_DIVIDER = 62


class SDCardDevice(MmioDevice):
    image: bytearray
    dirty: bool

    def __init__(self, image: bytes, ocr: bool = True):
        """Con `ocr` a False rechaza CMD58, como alguna tarjeta real."""
        super().__init__(MMIO_SD_BASE, MMIO_BLOCK_SIZE)
        self.ocr = ocr
        if len(image) == 0 or len(image) % SECTOR:
            raise ValueError("la imagen SD debe ser un multiplo de 512 bytes")
        self.image = bytearray(image)
        self.dirty = False
        self.cs = 0
        self.div = 255
        self.done = 0
        self.rx = 0
        self._power_clocks = 0
        self._spi_mode = False
        self._ready = False
        self._app = False
        self._acmd41_polls = 0
        self._frame: list[int] = []
        self._reply: list[int] = []
        self._write_sector = -1
        self._write_data: list[int] = []
        self._collecting = False

    # ---- registros ---------------------------------------------------------

    def validate(self, offset: int, writing: bool = False) -> None:
        if offset == MMIO_SD_CTRL_OFF or offset == MMIO_SD_DATA_OFF:
            return
        if not writing and (offset == MMIO_SD_ID_OFF or offset == MMIO_SD_CAPS_OFF
                            or offset == MMIO_SD_STATUS_OFF):
            return
        raise RuntimeError(f"acceso SD no admitido: {self.BASE + offset:#010x}")

    def read(self, offset: int) -> int:
        self.validate(offset)
        if offset == MMIO_SD_ID_OFF:
            return ID_VALUE
        if offset == MMIO_SD_CAPS_OFF:
            return CAPS_VALUE
        if offset == MMIO_SD_CTRL_OFF:
            return (self.div << 8) | self.cs
        if offset == MMIO_SD_STATUS_OFF:
            return self.done << 1
        return self.rx

    def write(self, offset: int, value: int) -> None:
        self.validate(offset, writing=True)
        if offset == MMIO_SD_CTRL_OFF:
            if value & 0xFFFF00FE:
                raise RuntimeError(f"bits reservados en SD CTRL: {value:#010x}")
            if self.cs and not value & 1:
                self._frame = []
                self._reply = []
                self._collecting = False
                self._write_sector = -1
            self.cs = value & 1
            self.div = value >> 8
            return
        if value > 0xFF:
            raise RuntimeError(f"SD DATA es de 8 bits: {value:#010x}")
        self.rx = self._exchange(value)
        self.done = 1

    # ---- tarjeta -----------------------------------------------------------

    def _exchange(self, mosi: int) -> int:
        if not self._ready and self.div < SLOW_DIVIDER:
            return 0xFF
        if not self.cs:
            if mosi == 0xFF:
                self._power_clocks += 8
            return 0xFF
        if self._reply:
            miso = self._reply.pop(0)
        else:
            miso = 0xFF
        if self._write_sector >= 0:
            self._receive_data(mosi)
        elif self._frame or (mosi & 0xC0) == 0x40:
            self._frame.append(mosi)
            if len(self._frame) == 6:
                frame, self._frame = self._frame, []
                self._command(frame)
        return miso

    def _receive_data(self, mosi: int) -> None:
        if not self._collecting:
            if mosi == 0xFE:
                self._collecting = True
                self._write_data = []
            return
        self._write_data.append(mosi)
        if len(self._write_data) == SECTOR + 2:          # datos y CRC
            start = self._write_sector * SECTOR
            self.image[start:start + SECTOR] = bytes(self._write_data[:SECTOR])
            self.dirty = True
            # Aceptado, y dos bytes ocupada.
            self._reply = [0x05, 0x00, 0x00]
            self._write_sector = -1
            self._collecting = False

    def _command(self, frame: list[int]) -> None:
        index = frame[0] & 0x3F
        argument = (frame[1] << 24) | (frame[2] << 16) | (frame[3] << 8) | frame[4]
        app, self._app = self._app, False
        idle = 0 if self._ready else 1
        sectors = len(self.image) // SECTOR

        if index == 0:
            if self._power_clocks < 74 or frame[5] != 0x95:
                return
            self._spi_mode = True
            self._ready = False
            self._acmd41_polls = 0
            self._reply = [0xFF, 0x01]
        elif not self._spi_mode:
            return
        elif index == 8 and frame[5] == 0x87:
            self._reply = [0xFF, idle, 0, 0, (argument >> 8) & 0xF, argument & 0xFF]
        elif index == 55:
            self._app = True
            self._reply = [0xFF, idle]
        elif index == 41 and app:
            self._acmd41_polls += 1
            if self._acmd41_polls >= 3 and argument & 0x40000000:
                self._ready = True
            self._reply = [0xFF, 0 if self._ready else 1]
        elif index == 58 and self.ocr:
            self._reply = [0xFF, idle, 0xC0, 0xFF, 0x80, 0x00]     # CCS = 1
        elif index == 9 and self._ready:
            # CSD 2.0; el tamano va en unidades de 1024 sectores.
            size = max(sectors // 1024 - 1, 0)
            csd = [0x40, 0x0E, 0x00, 0x32, 0x5B, 0x59, 0x00,
                   size >> 16, (size >> 8) & 0xFF, size & 0xFF,
                   0x7F, 0x80, 0x0A, 0x40, 0x00, 0x01]
            self._reply = [0xFF, 0x00, 0xFF, 0xFE] + csd + [0, 0]
        elif index in (17, 24) and self._ready:
            if argument >= sectors:
                self._reply = [0xFF, 0x40]                         # parametro
            elif index == 17:
                start = argument * SECTOR
                self._reply = ([0xFF, 0x00, 0xFF, 0xFF, 0xFE]
                               + list(self.image[start:start + SECTOR]) + [0, 0])
            else:
                self._reply = [0xFF, 0x00]
                self._write_sector = argument
        elif index == 13 and self._ready:
            self._reply = [0xFF, 0x00, 0x00]
        else:
            self._reply = [0xFF, 0x04 | idle]                      # ilegal
