"""Primera prueba de la microSD desde el PC, a traves del monitor.

Necesita un bitstream con el bloque SD (45.fpga-cpu-sd/sd_spi.v). No usa la
CPU: mueve los registros por READ_WORD y WRITE_WORD, byte a byte. Es lento,
pero el reloj SPI solo corre mientras se envia un byte, asi que la tarjeta no
lo nota.

Hace CMD0 y CMD8, que no escriben nada en la tarjeta.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.mmio_map import (  # noqa: E402
    MMIO_DEV_SD_BIT, MMIO_SD_BASE, MMIO_SD_CTRL_OFF, MMIO_SD_DATA_OFF,
    MMIO_SD_ID_OFF, MMIO_SD_STATUS_OFF, MMIO_SYSTEM_BASE,
    MMIO_SYSTEM_DEVICES_OFF,
)
from tools.monitor_protocol import MonitorClient, MonitorError  # noqa: E402

BAUDRATE = 3_000_000
CPU_HZ = 50_000_000
SD_ID = 0x5344_5331
INIT_HZ = 400_000


def divider_for(hertz: int) -> int:
    """El DIV mas pequeno que no pasa de `hertz`: f_sck = f_clk / (2*(DIV+1))."""
    return max(0, -(-CPU_HZ // (2 * hertz)) - 1)


class SdError(RuntimeError):
    pass


class SdSpi:
    def __init__(self, client) -> None:
        self.client = client
        self.div = divider_for(INIT_HZ)

    def _write(self, offset: int, value: int) -> None:
        self.client.write_word(MMIO_SD_BASE + offset, value)

    def _read(self, offset: int) -> int:
        return self.client.read_word(MMIO_SD_BASE + offset)

    def check_present(self) -> None:
        devices = self.client.read_word(MMIO_SYSTEM_BASE + MMIO_SYSTEM_DEVICES_OFF)
        if not devices & (1 << MMIO_DEV_SD_BIT):
            raise SdError(f"este bitstream no tiene bloque SD (DEVICES=0x{devices:08x})")
        identifier = self._read(MMIO_SD_ID_OFF)
        if identifier != SD_ID:
            raise SdError(f"ID del bloque SD inesperado: 0x{identifier:08x}")

    def select(self, active: bool) -> None:
        self._write(MMIO_SD_CTRL_OFF, (self.div << 8) | int(active))

    def transfer(self, byte: int) -> int:
        self._write(MMIO_SD_DATA_OFF, byte)
        # Un byte a 400 kHz son 20 us y una consulta por serie tarda cien veces
        # mas, asi que la primera lectura ya deberia verlo terminado.
        for _ in range(100):
            if not self._read(MMIO_SD_STATUS_OFF) & 1:
                return self._read(MMIO_SD_DATA_OFF)
        raise SdError("el bloque SPI no termina (BUSY no baja)")

    def command(self, index: int, argument: int, crc: int, extra: int = 0):
        """Envia un comando y devuelve (R1, los `extra` bytes que le siguen).

        Deja CS alto al salir. R1 = 0xFF significa que nadie ha contestado.
        """
        self.select(True)
        try:
            for byte in (0x40 | index, *argument.to_bytes(4, "big"), crc):
                self.transfer(byte)
            r1 = 0xFF
            for _ in range(8):
                r1 = self.transfer(0xFF)
                if not r1 & 0x80:
                    break
            tail = bytes(self.transfer(0xFF) for _ in range(extra)) \
                if not r1 & 0x80 else b""
            return r1, tail
        finally:
            self.select(False)
            self.transfer(0xFF)          # la tarjeta suelta MISO

    def power_up(self) -> None:
        """Al menos 74 pulsos de reloj con CS alto y MOSI a 1."""
        self.select(False)
        for _ in range(10):
            self.transfer(0xFF)


def explain_cmd0(r1: int) -> str:
    if r1 == 0x01:
        return "la tarjeta responde y esta en modo SPI"
    if r1 == 0xFF:
        return "nadie contesta: sin tarjeta, pines equivocados o sin alimentacion"
    if r1 == 0x00:
        return "MISO a 0: pin equivocado u otro dispositivo en el bus (el ESP32)"
    return "respuesta rara: reloj, fase SPI o ruido"


def probe(sd: SdSpi, out=print) -> bool:
    sd.check_present()
    sd.power_up()

    r1 = 0xFF
    for attempt in range(1, 6):
        r1, _ = sd.command(0, 0, 0x95)
        if r1 == 0x01:
            break
    out(f"CMD0  R1=0x{r1:02x} (intento {attempt}): {explain_cmd0(r1)}")
    if r1 != 0x01:
        return False

    r1, tail = sd.command(8, 0x1AA, 0x87, extra=4)
    if r1 & 0x04:
        out(f"CMD8  R1=0x{r1:02x}: comando no admitido, tarjeta SD 1.x o MMC")
        return True
    ok = r1 == 0x01 and tail[2:] == b"\x01\xaa"
    out(f"CMD8  R1=0x{r1:02x} {tail.hex(' ')}: "
        + ("tarjeta SD 2.0 o posterior, voltaje aceptado" if ok
           else "respuesta inesperada"))
    return ok


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="sd-probe", description=__doc__.splitlines()[0])
    parser.add_argument("--port", help="puerto serie; por defecto, el FTDI detectado")
    parser.add_argument("--serial-timeout", type=float, default=1.0)
    args = parser.parse_args(argv)

    import serial

    from tools.serial_ports import PortError, available_ports, detect_port

    try:
        with serial.Serial(
            port=args.port if args.port is not None else detect_port(),
            baudrate=BAUDRATE, timeout=args.serial_timeout,
            write_timeout=args.serial_timeout,
        ) as connection:
            return 0 if probe(SdSpi(MonitorClient(connection))) else 1
    except (MonitorError, PortError, SdError, OSError, serial.SerialException) as error:
        print(f"Error: {error}", file=sys.stderr)
        print(available_ports(), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
