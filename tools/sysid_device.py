"""El bloque de identificación, para los simuladores funcionales.

Gemelo en Python de [`sysid.v`](../22.fpga-gpu-bl8/sysid.v), que es copia
idéntica en las diez carpetas con juego de comandos. Cuatro palabras de sólo
lectura en `0x80000F00`:

      +0x00  SYS_ID        magic 4D47 ("MG") + número de carpeta
      +0x04  CONTRACT      versión del contrato de mapa de memoria
      +0x08  DEV_BITMAP    un bit por dispositivo presente (fase 4b, hoy cero)
      +0x0C  ISA_PROFILE   qué sabe ejecutar el núcleo

Por qué los simuladores también lo llevan
-----------------------------------------
Porque un programa que se identifica —leer `SYS_ID`, mirar `ISA_PROFILE` y
decidir— tiene que poder probarse **sin placa**. Sin esto, el único sitio donde
ese programa corre es el hardware, que es exactamente al revés de como se
trabaja aquí: el caso se escribe contra el simulador y la placa confirma.

Y hay una segunda razón, menos obvia: el simulador es el sitio donde un
`ISA_PROFILE` mentiroso se detecta barato. En el RTL hay un test que contrasta
el perfil declarado contra los opcodes que el núcleo decodifica; aquí se puede
hacer lo mismo contra los opcodes que el modelo ejecuta.

Qué número de carpeta llevan
----------------------------
El suyo: 2 y 11. No fingen ser la placa que modelan, porque no lo son —el
simulador de CPU no tiene un mapa de memoria concreto ni un juego de
dispositivos fijo— y hacerles decir «soy la 21» convertiría `SYS_ID` en una
mentira útil, que es la peor clase.

Los bits de `ISA_PROFILE`, en cambio, sí describen lo que el modelo ejecuta de
verdad, y un test lo contrasta.
"""

# El bloque SYSTEM de MMIO v2 (1.isa/mmio.md §5). Antes eran cuatro palabras
# en 0x80000F00 con el magic 0x4D47 en los bits 31:16 de SYS_ID; ahora son
# siete en 0x80000000 y el magic es una palabra entera con otro valor, para
# que un host no confunda los dos mapas (§5.1).
#
# §17 exige que el simulador implemente el MISMO contrato que el RTL: mismas
# direcciones, mismos registros, mismos errores. Este fichero y `sysid.v`
# tienen que decir lo mismo, y `test_sysid_device.py` lo contrasta.
MAGIC = 0x4D47_4155

VERSION_MAJOR = 2
VERSION_MINOR = 0

BASE = 0x8000_0000
SIZE = 0x1_0000         # bloque de 64 KiB

# Relativo: Codon resuelve `tools.x` desde la carpeta de este fichero (l18).
from .mmio_device import MmioDevice  # noqa: E402

MAGIC_OFF = 0x00
MMIO_VERSION = 0x04
SYSTEM_ID = 0x08
DEVICES = 0x0C
MEM_BASE = 0x10
MEM_SIZE = 0x14
MONITOR_VERSION = 0x18

# Los mismos bits que el RTL.
BIT_MUL = 1 << 0
BIT_DIV = 1 << 1
BIT_SUBWORD = 1 << 2
BIT_SIMT = 1 << 3


# Los bits de DEVICES (mmio.md §5.4) que un simulador puede declarar por lo que
# lleva conectado. Los mismos que `tools/generate_sysid.py` deriva del RTL; la
# memoria (SDRAM, EBR, FABRIC) no se declara aquí porque un simulador no tiene
# esa distinción.
DEV_SYSTEM = 1 << 0
DEV_SERIAL = 1 << 4
DEV_VIDEO = 1 << 5
DEV_TIMER = 1 << 6
DEV_INTC = 1 << 7
DEV_CPU = 1 << 9
DEV_INPUT = 1 << 11
DEV_SD = 1 << 13


def declared_devices(*, serial: bool = False, video: bool = False,
                     input: bool = False, sd: bool = False,
                     timer: bool = False, intc: bool = False) -> int:
    """El bitmap de DEVICES de una CPU simulada con esos dispositivos.

    Antes todos los simuladores contestaban 0, o sea «sin declarar», aunque
    llevaran teclado y ratón: un programa que mira el bit INPUT para decidir si
    leer `0x80600000` funcionaba en la placa y se paraba con error en el
    simulador (§17: mismo contrato).
    """
    bits = DEV_SYSTEM | DEV_CPU
    if serial:
        bits |= DEV_SERIAL
    if video:
        bits |= DEV_VIDEO
    if input:
        bits |= DEV_INPUT
    if sd:
        bits |= DEV_SD
    if timer:
        bits |= DEV_TIMER
    if intc:
        bits |= DEV_INTC
    return bits


class SysIdDevice(MmioDevice):
    """Siete palabras de solo lectura; el resto del bloque da error."""

    MAGIC_OFF = MAGIC_OFF
    MMIO_VERSION = MMIO_VERSION
    SYSTEM_ID = SYSTEM_ID
    DEVICES = DEVICES
    MEM_BASE = MEM_BASE
    MEM_SIZE = MEM_SIZE
    MONITOR_VERSION = MONITOR_VERSION

    _REGISTROS = (MAGIC_OFF, MMIO_VERSION, SYSTEM_ID, DEVICES, MEM_BASE,
                  MEM_SIZE, MONITOR_VERSION)

    # Con constantes en la clase, Codon no infiere los campos del constructor:
    # hay que declararlos (tools/codon/LIMITACIONES.md, l09).
    folder: int
    isa_profile: int
    contract: int
    devices: int
    mem_base: int
    mem_size: int
    monitor_version: int

    def __init__(self, folder: int, isa_profile: int, contract: int = 1,
                 devices: int = 0, mem_base: int = 0, mem_size: int = 0,
                 monitor_version: int = 0):
        if not 0 <= folder <= 0xFF:
            raise ValueError("el número de carpeta son ocho bits")
        super().__init__(BASE, SIZE)
        self.folder = folder
        # ISA_PROFILE ya no se expone por este bloque --la identidad del
        # núcleo es de CPU CORE (§13.1)-- pero se conserva el atributo porque
        # `test_sysid_device.py` lo contrasta contra lo que el modelo ejecuta.
        self.isa_profile = isa_profile
        self.contract = contract
        self.devices = devices
        self.mem_base = mem_base
        self.mem_size = mem_size
        self.monitor_version = monitor_version

    def validate(self, offset: int, writing: bool = False) -> None:
        # Las siete son de SOLO LECTURA y el resto del bloque no es alias:
        # da error, no cero (§5). Que un offset reservado devolviera cero
        # haría indistinguible «no existe» de «vale cero».
        if writing or offset not in self._REGISTROS:
            raise RuntimeError(
                f"acceso invalido a SYSTEM: {self.BASE + offset:#010x}")

    def read(self, offset: int) -> int:
        self.validate(offset)
        if offset == self.MAGIC_OFF:
            return MAGIC
        if offset == self.MMIO_VERSION:
            return (VERSION_MAJOR << 8) | VERSION_MINOR
        if offset == self.SYSTEM_ID:
            return self.folder
        if offset == self.DEVICES:
            return self.devices
        if offset == self.MEM_BASE:
            return self.mem_base
        if offset == self.MEM_SIZE:
            return self.mem_size
        if offset == self.MONITOR_VERSION:
            return self.monitor_version

    def write(self, offset: int, value: int) -> None:
        self.validate(offset, writing=True)

    def tick(self) -> None:
        """No tiene estado que avanzar; existe para encajar con los demás."""
