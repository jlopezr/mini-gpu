#!/usr/bin/env python3
"""El protocolo del monitor UART, una sola vez.

Por qué existe
--------------
Los diez `monitor.py` con juego de comandos tenían **20 de los 21 métodos de
`MonitorClient` byte a byte idénticos**. El único que difería, `read_word`,
difería sólo en el docstring. O sea que no eran diez clientes: era uno, copiado
diez veces, y cada arreglo del protocolo había que hacerlo diez veces y
acordarse de las diez.

El precedente es `tools/serial_ports.py`, que se extrajo de los trece monitores
exactamente por esto. La detección de puerto estaba copiada palabra por palabra
y falló de la peor manera posible —cogía el primer puerto del sistema, que con
la placa desenchufada es un enlace Bluetooth— en todas a la vez.

Ojo: esto NO es lo que se decidió para `monitor.v`. Allí se eligió copia y no
fichero compartido, para que cada carpeta siga siendo un prototipo que se lee
entero sin salir de él. La diferencia es que el RTL de una carpeta *es* la
lección de esa carpeta, y este cliente es herramienta de PC: nadie estudia la
progresión leyendo diez veces el mismo `_read_exact`.

Qué se queda fuera, y por qué
-----------------------------
Aquí vive lo que es el PROTOCOLO. Lo que describe a un prototipo concreto
—baudrate, `MAX_ADDRESS`, las regiones de memoria, qué comandos opcionales
tiene su hardware— se queda en su `monitor.py`, porque es justamente lo que lo
distingue. Los mixins de abajo existen para que eso siga siendo verdad: una
carpeta compone su cliente con lo que su hardware sabe hacer, y no hereda
métodos que la placa va a rechazar.

`ARCHITECTURAL_REGIONS` y `MONITOR_REGIONS` además tienen que seguir siendo
asignaciones literales en cada `monitor.py`: `tools/prototype_report.py` las
lee del TEXTO sin importar el módulo.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TextIO

import serial

MAX_BLOCK_SIZE = 256
# READ_BLOCK usa una BRAM de 256 bytes en el monitor. WRITE_BLOCK, en cambio,
# escribe el flujo UART directamente a memoria y desde protocolo 6 acepta el
# máximo que cabe en su longitud de 16 bits.
# WRITE_BLOCK del protocolo 6 admite hasta 65535 bytes. La FIFO RX de la 42
# absorbe pausas del bus, pero el escritor SDRAM tiene un rendimiento sostenido
# inferior a la UART; 2 KiB mantiene el desfase de cada paquete por debajo de
# la capacidad de la FIFO sin reintroducir el coste de ACK de los 256 B.
MAX_WRITE_BLOCK_SIZE = 2048


class TransferProgress:
    """Progreso compacto para una transferencia larga por el monitor UART.

    El protocolo no escribe nada por sí mismo: el cliente decide si quiere
    mostrarlo pasando esta instancia a :meth:`MonitorClient.write_memory`.
    Se limita a cuatro refrescos por segundo para no convertir una carga de
    muchos bloques pequeños en otro cuello de botella.
    """

    def __init__(self, total: int, *, stream: TextIO) -> None:
        self.total = total
        self.stream = stream
        self.started = time.monotonic()
        self.last_update = self.started

    def __call__(self, completed: int, total: int) -> None:
        now = time.monotonic()
        if completed != total and now - self.last_update < 0.25:
            return
        self.last_update = now
        elapsed = max(now - self.started, 0.001)
        rate = completed / elapsed
        percent = 100 * completed / total if total else 100
        remaining = (total - completed) / rate if rate else 0
        print(
            f"\r== loading {completed:,}/{total:,} bytes ({percent:5.1f}%) "
            f"{rate / 1024:.1f} KiB/s, ETA {remaining:.0f}s",
            end="\n" if completed == total else "",
            file=self.stream,
            flush=True,
        )

CMD_PING = b"\x01"
CMD_GET_VERSION = b"\x02"
CMD_WRITE_BYTE = 0x10
CMD_READ_BYTE = 0x11
CMD_READ_WORD = 0x12
CMD_WRITE_WORD = 0x13
CMD_WRITE_BLOCK = 0x20
CMD_READ_BLOCK = 0x21
CMD_RUN = 0x30
CMD_HALT = 0x31
CMD_STEP = 0x32
CMD_GET_STATUS = 0x33
CMD_READ_REGISTER = 0x34
CMD_RESET_CPU = 0x35
# Opcionales: sólo los tiene el hardware que declara el dispositivo. Ver los
# mixins.
CMD_SEND_BYTES = 0x38
CMD_RECV_BYTES = 0x39
CMD_SELECT_CONTEXT = 0x3A
CMD_INPUT_EVENTS = 0x3B
CMD_INPUT_PRESENCE = 0x3C

RSP_PONG = b"\x81"
RSP_VERSION = 0x82
RSP_WRITE_BYTE = b"\x90"
RSP_READ_BYTE = 0x91
RSP_READ_WORD = 0x92
RSP_WRITE_WORD = 0x93
RSP_WRITE_BLOCK = b"\xa0"
RSP_READ_BLOCK = 0xA1
RSP_RUN = b"\xb0"
RSP_HALT = b"\xb1"
RSP_STEP = b"\xb2"
RSP_STATUS = 0xB3
RSP_READ_REGISTER = 0xB4
RSP_RESET_CPU = b"\xb5"
RSP_SEND_BYTES = 0xB8
RSP_RECV_BYTES = 0xB9
RSP_SELECT_CONTEXT = 0xBA
RSP_INPUT_EVENTS = 0xBB
RSP_INPUT_PRESENCE = 0xBC
RSP_ERROR = 0xFF

# Contadores de rendimiento de CPU, en el MMIO y no en un comando propio: el
# bloque CPU PERFORMANCE de MMIO v2 (mmio.md §13.2). Estaban en `0x8000_0300`, que
# era donde vivian en v1; en v2 ese offset del bloque SYSTEM da error, asi que
# `monitor.py perf` decia «The FPGA rejected the command» en todas las carpetas.
from tools.mmio_map import (  # noqa: E402
    MMIO_CPU_PERF_BASE,
    MMIO_PERF_CYCLES_OFF,
    MMIO_PERF_RETIRED_OFF,
)

PERF_CYCLES = MMIO_CPU_PERF_BASE + MMIO_PERF_CYCLES_OFF
PERF_RETIRED = MMIO_CPU_PERF_BASE + MMIO_PERF_RETIRED_OFF


class MonitorError(Exception):
    """Raised when communication with the FPGA monitor fails."""


class CommandRejected(MonitorError):
    """Rechazo explicito ff; distinto de timeout o respuesta malformada."""


@dataclass(frozen=True)
class Version:
    major: int
    minor: int

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}"


@dataclass(frozen=True)
class CpuStatus:
    halted: bool
    error: bool
    error_code: int
    pc: int


def validate_block(address: int, length: int, regions, maximum: int = MAX_BLOCK_SIZE) -> None:
    if not 1 <= length <= maximum:
        raise MonitorError(f"Block length must be between 1 and {maximum}")
    if not any(start <= address and address + length <= end
               for start, end in regions):
        raise MonitorError("Block is outside the currently implemented memory regions")


def validate_transfer(address: int, length: int, regions) -> None:
    if length < 1:
        raise MonitorError("Transfer must contain at least one byte")
    if not any(start <= address and address + length <= end
               for start, end in regions):
        raise MonitorError("Transfer is outside the currently implemented memory regions")


def parse_integer(value: str, maximum: int, description: str) -> int:
    try:
        result = int(value, 0)
    except ValueError as error:
        raise MonitorError(f"Invalid {description}: {value}") from error

    if not 0 <= result <= maximum:
        raise MonitorError(
            f"{description.capitalize()} must be between 0 and 0x{maximum:x}"
        )
    return result


class MonitorClient:
    """El juego de comandos BASE, el que tiene todo hardware con monitor.

    Las regiones son un atributo de clase y no un argumento porque
    `backends/board.py` construye el cliente con la conexión y nada más. Cada
    prototipo declara las suyas al heredar.
    """

    # Lo pone cada prototipo. Vacío significa que ningún bloque valida, que es
    # un fallo ruidoso y no uno silencioso.
    MEMORY_REGIONS: tuple = ()
    MAX_BLOCK_SIZE = MAX_BLOCK_SIZE
    # Se eleva a MAX_WRITE_BLOCK_SIZE después de negociar GET_VERSION >= 6.
    MAX_WRITE_BLOCK_SIZE = MAX_BLOCK_SIZE

    def __init__(self, connection: serial.Serial) -> None:
        self.connection = connection

    def _send(self, command: bytes) -> None:
        self.connection.reset_input_buffer()
        self.connection.write(command)
        self.connection.flush()

    def _read_exact(self, response_size: int) -> bytes:
        response = self.connection.read(response_size)
        if len(response) != response_size:
            raise MonitorError(
                f"Timeout: expected {response_size} response byte(s), "
                f"received {len(response)}"
            )
        return response

    def _request(self, command: bytes, response_size: int) -> bytes:
        self._send(command)
        response = self._read_exact(response_size)
        if response[0] == RSP_ERROR:
            raise CommandRejected("The FPGA rejected the command")
        return response

    @staticmethod
    def _address_bytes(address: int) -> bytes:
        return address.to_bytes(4, byteorder="big")

    def ping(self) -> None:
        response = self._request(CMD_PING, len(RSP_PONG))
        if response != RSP_PONG:
            raise MonitorError(f"Invalid PING response: {response.hex(' ')}")

    def get_version(self) -> Version:
        response = self._request(CMD_GET_VERSION, 3)
        if response[0] != RSP_VERSION:
            raise MonitorError(f"Invalid GET_VERSION response: {response.hex(' ')}")

        return Version(major=response[1], minor=response[2])

    def write_byte(self, address: int, value: int) -> None:
        request = (bytes((CMD_WRITE_BYTE,)) + self._address_bytes(address)
                   + bytes((value,)))
        response = self._request(request, len(RSP_WRITE_BYTE))
        if response != RSP_WRITE_BYTE:
            raise MonitorError(f"Invalid WRITE_BYTE response: {response.hex(' ')}")

    def read_byte(self, address: int) -> int:
        request = bytes((CMD_READ_BYTE,)) + self._address_bytes(address)
        self._send(request)
        header = self._read_exact(1)
        if header[0] == RSP_ERROR:
            raise CommandRejected("The FPGA rejected the command")
        if header[0] != RSP_READ_BYTE:
            raise MonitorError(f"Invalid READ_BYTE response: {header.hex(' ')}")

        return self._read_exact(1)[0]

    def read_word(self, address: int) -> int:
        """Lee 32 bits en UNA transaccion de bus, y por tanto sin desgarro.

        Cuatro read_byte tardan cerca de un milisegundo entre el primero y el
        cuarto, y hay registros que siguen vivos con el nucleo parado: en la
        22, `frame_count` avanza con el scanout, que cuelga de `reset` y no de
        `core_reset`. Leido a trozos puede salir un valor que nunca existio.
        """
        if address % 4:
            raise MonitorError(
                f"READ_WORD requiere direccion alineada a 4: {address:#x}")
        request = bytes((CMD_READ_WORD,)) + self._address_bytes(address)
        self._send(request)
        header = self._read_exact(1)
        if header[0] == RSP_ERROR:
            raise CommandRejected("The FPGA rejected the command")
        if header[0] != RSP_READ_WORD:
            raise MonitorError(f"Invalid READ_WORD response: {header.hex(' ')}")

        return int.from_bytes(self._read_exact(4), byteorder="little")

    def write_word(self, address: int, value: int) -> None:
        """Escribe 32 bits en UNA transaccion de bus, y por tanto sin desgarro.

        Simetrico de `read_word`, y por la misma razon dada la vuelta: un
        registro MMIO de 32 bits escrito con cuatro WRITE_BYTE pasa por TRES
        valores intermedios que el hardware si ve, y entre el primero y el
        cuarto hay cerca de un milisegundo de serie.

          - `FB_FRONT` lo lee el scanout, que cuelga de `reset` y no de
            `core_reset`, asi que sigue vivo con el nucleo parado: durante esa
            ventana el puntero es mitad viejo y mitad nuevo.
          - `HALT_AT` es peor: CUALQUIER escritura reinicia la cuenta de la
            alarma y la rearma con el valor ya mezclado, asi que byte a byte eso
            pasa cuatro veces y con valores intermedios.

        Vive en la clase base y no en un mixin --donde nacio, cuando solo la 19
        lo tenia-- porque ya es parte del PROTOCOLO: las diez copias de
        `monitor.v` lo implementan. Un mixin aqui diria que hay hardware que no,
        y eso dejo de ser verdad.
        """
        if address % 4:
            raise MonitorError(
                f"WRITE_WORD requiere direccion alineada a 4: {address:#x}")
        if not 0 <= value <= 0xFFFF_FFFF:
            raise MonitorError(f"WRITE_WORD admite 32 bits: {value:#x}")
        request = (bytes((CMD_WRITE_WORD,))
                   + self._address_bytes(address)
                   + value.to_bytes(4, byteorder="little"))
        response = self._request(request, 1)
        if response[0] != RSP_WRITE_WORD:
            raise MonitorError(f"Invalid WRITE_WORD response: {response.hex(' ')}")

    def probe_sys_id(self) -> int | None:
        """Identificacion del host, sin confundir ausencia y transporte.

        Devuelve el SYS_ID con magic valido, 0 para el cero historico de CPU,
        o None si el acceso fue rechazado explicitamente (no prueba antiguedad).
        Un timeout, respuesta incompleta o magic invalido sigue siendo error.
        No se usa para inferir dispositivos: DEV_BITMAP=0 aun es sin declarar.
        """
        try:
            value = self.read_word(0x80000F00)
        except CommandRejected:
            return None
        if value != 0 and value >> 16 != 0x4D47:
            raise MonitorError(f"Invalid SYS_ID magic: {value:#010x}")
        return value

    def write_block(self, address: int, data: bytes) -> None:
        validate_block(address, len(data), self.MEMORY_REGIONS,
                       self.MAX_WRITE_BLOCK_SIZE)
        request = (
            bytes((CMD_WRITE_BLOCK,))
            + self._address_bytes(address)
            + len(data).to_bytes(2, byteorder="big")
            + data
        )
        response = self._request(request, len(RSP_WRITE_BLOCK))
        if response != RSP_WRITE_BLOCK:
            raise MonitorError(f"Invalid WRITE_BLOCK response: {response.hex(' ')}")

    def read_block(self, address: int, length: int) -> bytes:
        validate_block(address, length, self.MEMORY_REGIONS)
        request = (
            bytes((CMD_READ_BLOCK,))
            + self._address_bytes(address)
            + length.to_bytes(2, byteorder="big")
        )
        self._send(request)
        header = self._read_exact(1)
        if header[0] == RSP_ERROR:
            raise CommandRejected("The FPGA rejected the command")
        if header[0] != RSP_READ_BLOCK:
            raise MonitorError(f"Invalid READ_BLOCK response: {header.hex(' ')}")

        return self._read_exact(length)

    def write_memory(
        self,
        address: int,
        data: bytes,
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        validate_transfer(address, len(data), self.MEMORY_REGIONS)
        for offset in range(0, len(data), self.MAX_WRITE_BLOCK_SIZE):
            chunk = data[offset:offset + self.MAX_WRITE_BLOCK_SIZE]
            self.write_block(address + offset, chunk)
            if progress is not None:
                progress(offset + len(chunk), len(data))

    def read_memory(self, address: int, length: int) -> bytes:
        validate_transfer(address, length, self.MEMORY_REGIONS)
        result = bytearray()
        for offset in range(0, length, self.MAX_BLOCK_SIZE):
            chunk_length = min(self.MAX_BLOCK_SIZE, length - offset)
            result.extend(self.read_block(address + offset, chunk_length))
        return bytes(result)

    def run_cpu(self) -> None:
        response = self._request(bytes((CMD_RUN,)), 1)
        if response != RSP_RUN:
            raise MonitorError(f"Invalid RUN response: {response.hex(' ')}")

    def halt_cpu(self) -> None:
        response = self._request(bytes((CMD_HALT,)), 1)
        if response != RSP_HALT:
            raise MonitorError(f"Invalid HALT response: {response.hex(' ')}")

    def step_cpu(self) -> None:
        response = self._request(bytes((CMD_STEP,)), 1)
        if response != RSP_STEP:
            raise MonitorError(f"Invalid STEP response: {response.hex(' ')}")

    def get_status(self) -> CpuStatus:
        response = self._request(bytes((CMD_GET_STATUS,)), 7)
        if response[0] != RSP_STATUS:
            raise MonitorError(f"Invalid STATUS response: {response.hex(' ')}")

        return CpuStatus(
            halted=bool(response[1] & 0x01),
            error=bool(response[1] & 0x02),
            error_code=response[2],
            pc=int.from_bytes(response[3:7], byteorder="big"),
        )

    def read_register(self, register: int) -> int:
        if not 0 <= register < 32:
            raise MonitorError("Register number must be between 0 and 31")

        self._send(bytes((CMD_READ_REGISTER, register)))
        header = self._read_exact(1)
        if header[0] == RSP_ERROR:
            raise CommandRejected("The FPGA rejected the command")
        if header[0] != RSP_READ_REGISTER:
            raise MonitorError(f"Invalid READ_REG response: {header.hex(' ')}")
        return int.from_bytes(self._read_exact(4), byteorder="big")

    def reset_cpu(self) -> None:
        response = self._request(bytes((CMD_RESET_CPU,)), 1)
        if response != RSP_RESET_CPU:
            raise MonitorError(f"Invalid RESET_CPU response: {response.hex(' ')}")


class PerfMixin:
    """Contadores de rendimiento, para el hardware con CPU PERFORMANCE (§13.2).

    Se leen del MMIO y no de un comando propio. `GET_CYCLES` (`0x36`) y
    `GET_INSTRUCTIONS` (`0x37`) existieron y se retiraron al pasar los
    contadores a MMIO: con eso, un PROGRAMA puede medirse a sí mismo en marcha,
    que es lo que nunca pudo hacer mientras la única vía era preguntar por
    serie con el núcleo parado.
    """

    def get_cycles(self) -> int:
        """Ciclos que el núcleo ha estado corriendo desde el último RUN.

        Se lee por separado de `get_instructions`, así que no son del mismo
        instante; se leen con el núcleo ya parado, así que ninguno de los dos
        se mueve entre una lectura y otra.
        """
        return self.read_word(PERF_CYCLES)

    def get_instructions(self) -> int:
        return self.read_word(PERF_RETIRED)


class WarpMixin:
    """Configuración de warps y depuración por carril, sólo en la MiniGPU.

    Las tres direcciones son atributos de clase porque han cambiado de sitio:
    la ventana de warps se movió de `0x80000000` a `0x80001000` en la fase 1
    para dejar la página compartida libre, y las carpetas sin migrar
    declaraban la vieja. Tenerlas aquí como constantes cableadas habría sido
    volver a poner la dirección en un sitio del que hay que acordarse.
    """

    # Lo declara cada prototipo.
    WARP_CONFIG_BASE = 0x8000_1000
    # Los dos arrays de una palabra por warp, a continuacion de los descriptores
    # (mmio.md §14.2). Son del contrato y valen para todos los prototipos.
    LOGICAL_ID_OFFSET = 0x200
    WARP_ARG_OFFSET = 0x280
    # Dispositivo 1 de la página MMIO: depuración.
    DEBUG_BASE = 0x8000_0100
    # La memoria del MODELO con el que se valida el JSON antes de tocar el
    # hardware. No es la de la placa: la 12 tiene 128 KiB de EBR y la 22 SDRAM.
    MODEL_MEMORY_SIZE = 32 * 1024 * 1024

    def select_context(self, warp: int, lane: int) -> None:
        if not 0 <= warp < 8 or not 0 <= lane < 8:
            raise MonitorError("Warp and lane must be in 0..7")
        self.write_byte(self.DEBUG_BASE, warp * 8 + lane)

    def read_registers(self, warp: int, lane: int) -> list[int]:
        """Read the complete register file for one halted GPU lane."""
        self.select_context(warp, lane)
        return [self.read_register(register) for register in range(32)]

    def configure_warps(self, config: object) -> None:
        # La validación del JSON se comparte con el simulador, y se hace ANTES
        # de tocar el hardware: un config malo no debe dejar la placa a medio
        # configurar.
        import sys
        from pathlib import Path

        sys.path.insert(
            0, str(Path(__file__).resolve().parent.parent / '11.gpu-sim-func'))
        from minigpu_sim import System
        model = System(self.MODEL_MEMORY_SIZE, 8, 8)
        try:
            model.configure_warps(config)
        except (ValueError, TypeError) as exc:
            raise MonitorError(str(exc)) from exc
        warps = model.streaming_multiprocessor.warps
        if any(w.workgroup_id > 0xffffffff for w in warps):
            raise MonitorError("Hardware workgroup IDs must fit in 32 bits")
        if not self.get_status().halted:
            raise MonitorError("Halt the GPU before configuring warps")
        self.reset_cpu()
        deadline = time.monotonic() + 2
        while not self.get_status().halted:
            if time.monotonic() > deadline:
                raise MonitorError("GPU did not finish register initialization")
        for w in warps:
            base = self.WARP_CONFIG_BASE + w.warp_id * 16
            self.write_memory(base, w.pc.to_bytes(4, 'little'))
            self.write_memory(base + 4, w.active_mask.to_bytes(4, 'little'))
            self.write_memory(base + 8, w.workgroup_id.to_bytes(4, 'little'))
            # LOGICAL_WARP_ID[n] y WARP_ARG[n] (mmio.md 14.2): solo en el RTL
            # que los tiene (capacidad `gpu_ids`). El reset de arriba los deja
            # a cero, asi que un warp sin ellos no escribe nada y las GPU que no
            # los implementan siguen configurandose igual que antes.
            if w.logical_warp_id:
                self.write_memory(self.WARP_CONFIG_BASE + self.LOGICAL_ID_OFFSET + w.warp_id * 4,
                                  w.logical_warp_id.to_bytes(4, 'little'))
            if w.arg:
                self.write_memory(self.WARP_CONFIG_BASE + self.WARP_ARG_OFFSET + w.warp_id * 4,
                                  w.arg.to_bytes(4, 'little'))


class SerialMixin:
    """El puerto serie de la CPU, encapsulado en este mismo enlace.

    Estos dos métodos son el CODEC: convierten bytes en paquetes y nada más. El
    terminal interactivo vive fuera, en el `monitor.py` de cada carpeta, y esa
    separación es lo que permite probar el codec sin consola y sin placa.
    """

    def send_bytes(self, data: bytes) -> int:
        """Mete lo que quepa en la cola de entrada y dice cuántos entraron.

        El valor devuelto puede ser MENOR que `len(data)`, y no es un error: es
        el control de flujo. La cola de la FPGA tiene 64 bytes y quien decide
        cuántos caben es ella. Ver `send_all()` para el bucle de reenvío.
        """
        if not 0 <= len(data) <= 255:
            raise ValueError("un paquete SEND_BYTES son entre 0 y 255 bytes")
        request = bytes((CMD_SEND_BYTES, len(data))) + data
        response = self._request(request, 2)
        if response[0] != RSP_SEND_BYTES:
            raise MonitorError(f"Invalid SEND_BYTES response: {response.hex(' ')}")
        accepted = response[1]
        if accepted > len(data):
            raise MonitorError(
                f"SEND_BYTES acepto {accepted} de {len(data)} bytes")
        return accepted

    def send_all(self, data: bytes, timeout: float = 5.0) -> None:
        """Reenvía hasta colocarlo todo, respetando el control de flujo."""
        pending = memoryview(data)
        deadline = time.monotonic() + timeout
        while pending:
            accepted = self.send_bytes(bytes(pending[:255]))
            pending = pending[accepted:]
            if accepted == 0:
                # La CPU no esta consumiendo. Sin este limite, un programa
                # parado deja al PC girando para siempre.
                if time.monotonic() >= deadline:
                    raise MonitorError(
                        f"la cola de entrada sigue llena tras {timeout:g} s; "
                        f"quedan {len(pending)} bytes. ¿Esta corriendo la CPU?")
                time.sleep(0.005)
            else:
                deadline = time.monotonic() + timeout

    def recv_bytes(self, maximum: int = 255) -> bytes:
        """Saca hasta `maximum` bytes de la cola de salida; puede devolver b''."""
        if not 1 <= maximum <= 255:
            raise ValueError("RECV_BYTES admite entre 1 y 255 bytes")
        self._send(bytes((CMD_RECV_BYTES, maximum)))
        header = self._read_exact(2)
        if header[0] == RSP_ERROR:
            raise CommandRejected("The FPGA rejected the command")
        if header[0] != RSP_RECV_BYTES:
            raise MonitorError(f"Invalid RECV_BYTES response: {header.hex(' ')}")
        count = header[1]
        if count > maximum:
            raise MonitorError(f"RECV_BYTES devolvio {count} de {maximum}")
        return self._read_exact(count) if count else b""


class InputMixin:
    """El bloque INPUT (teclado y ratón, mmio.md §25) alimentado por el enlace.

    El adaptador es el PC: calcula los eventos (`InputDevice.keyboard_events`,
    `mouse_events`) y la FPGA solo los guarda. Los dos comandos devuelven los
    huecos libres de la FIFO DESPUÉS de aplicarlos, que es el control de flujo.
    """

    INPUT_FIFO_DEPTH = 16

    def send_input_events(self, words) -> int:
        """Manda 0..16 eventos en un solo comando y devuelve los huecos libres.

        La FPGA consume siempre todas las palabras, aunque no quepan: las que
        sobran se pierden con OVERFLOW, y es el cliente quien decide no
        mandarlas mirando el valor devuelto por la llamada anterior. Con cero
        palabras el comando es un sondeo: no cambia nada y dice los huecos que
        hay ahora, que es lo que hace falta para saber cuándo la CPU ha vaciado
        la cola.
        """
        words = list(words)
        if len(words) > self.INPUT_FIFO_DEPTH:
            raise ValueError("INPUT_EVENTS lleva como mucho 16 palabras")
        payload = b"".join(w.to_bytes(4, byteorder="little") for w in words)
        request = bytes((CMD_INPUT_EVENTS, len(words))) + payload
        return self._input_response(request, RSP_INPUT_EVENTS, "INPUT_EVENTS")

    def set_input_presence(self, keyboard: bool, mouse: bool) -> int:
        """Conecta (True) o desconecta (False) cada dispositivo; devuelve los
        huecos libres. Desconectar pone a cero el STATE de ese dispositivo."""
        flags = int(keyboard) | (int(mouse) << 1)
        request = bytes((CMD_INPUT_PRESENCE, flags))
        return self._input_response(request, RSP_INPUT_PRESENCE, "INPUT_PRESENCE")

    def _input_response(self, request: bytes, expected: int, name: str) -> int:
        # Un comando que la FPGA no conoce (HAS_INPUT=0) se contesta con un solo
        # byte 0xFF: se mira el primero antes de esperar el segundo.
        self._send(request)
        first = self._read_exact(1)
        if first[0] == RSP_ERROR:
            raise CommandRejected("The FPGA rejected the command")
        response = first + self._read_exact(1)
        if response[0] != expected:
            raise MonitorError(f"Invalid {name} response: {response.hex(' ')}")
        free = response[1]
        if free > self.INPUT_FIFO_DEPTH:
            raise MonitorError(f"{name} dice {free} huecos libres (máximo 16)")
        return free
