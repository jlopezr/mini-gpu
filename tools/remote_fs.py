"""El lado PC del volumen /pc (runtime/src/vfs_pc.c): sirve una carpeta.

El programa pide por el puerto serie y esto contesta. Lo usan `monitor.py`
(uart/input --fs) y los simuladores (--serial-fs). Quien lo usa mueve los bytes
entre la placa y `feed` / `outbox`; las transferencias directas ('r', 'w') usan
ademas `memory`, que accede a la SDRAM de la placa.

Trama, en los dos sentidos:

    0x1C 'F'  codigo  longitud(16, LE)  datos

El codigo es la operacion al pedir y el estado al contestar (0 bien). Todo lo
que el programa manda fuera de una trama es texto suyo y se devuelve tal cual.

    'H'  -                               -> "FS1"; cierra lo que hubiera abierto
    'O'  modo(r/w/a) ruta                -> manejador(8) tamano(32)
    'R'  manejador(8) pos(32) n(16)      -> hasta n bytes
    'W'  manejador(8) pos(32) datos      -> escritos(16)
    'r'  manejador(8) pos(32) n(16) dir(32) -> leidos(16), ya puestos en `dir`
    'w'  manejador(8) pos(32) n(16) dir(32) -> escritos(16), sacados de `dir`
    'C'  manejador(8)                    -> -     (fichero o carpeta)
    'D'  ruta ("" es la carpeta servida) -> manejador(8)
    'N'  manejador(8)                    -> tipo(8) tamano(32) nombre, o nada
    'M'  ruta                            -> -     crea la carpeta
    'X'  ruta                            -> -     borra fichero o carpeta vacia
    'V'  ruta 0 ruta                     -> -     renombra, sin pisar el destino

No se sale de la carpeta servida: ni con "..", ni con rutas absolutas, ni por
un enlace.

Para saber que pidio el programa justo antes de que algo se callara, con la
variable de entorno MINIGPU_FS_TRACE=<fichero> cada peticion deja una linea
(segundos desde que arranco el servidor, operacion, detalle, resultado). El
fichero se vacia al empezar y se escribe linea a linea, asi que sobrevive a
que el proceso muera.
"""
from __future__ import annotations

import os
import struct
import time
from pathlib import Path

from tools.monitor_protocol import MAX_WRITE_BLOCK_SIZE, MonitorError

MAGIC = b"\x1cF"
MAX_OPEN = 8
MAX_READ = 4096
OK, FAILED = 0, 1
DT_DIR, DT_REG = 4, 8           # los de runtime/include/dirent.h
RAM_END = 0x0200_0000           # las directas no salen de la SDRAM


class BoardMemory:
    """La SDRAM de la placa vista por el monitor con la CPU en marcha.

    Solo algunos bitstreams lo permiten (la 45): antes de la primera
    transferencia se lee un byte, y si el monitor lo rechaza se contesta que no
    hay transferencias directas sin haber escrito nada.
    """

    def __init__(self, client):
        self.client = client
        self.usable = None

    def _check(self, address: int) -> None:
        if self.usable is None:
            try:
                self.client.read_memory(address, 1)
                if self.client.get_version().major >= 6:
                    self.client.MAX_WRITE_BLOCK_SIZE = MAX_WRITE_BLOCK_SIZE
                self.usable = True
            except MonitorError:
                self.usable = False
        if not self.usable:
            raise ValueError("el monitor no accede con la CPU en marcha")

    def read(self, address: int, count: int) -> bytes:
        self._check(address)
        return self.client.read_memory(address, count)

    def write(self, address: int, data: bytes) -> None:
        self._check(address)
        self.client.write_memory(address, data)


class Listing:
    """Una carpeta abierta: la foto de lo que habia al abrirla, para que
    borrar mientras se recorre no se salte entradas."""

    def __init__(self, path: Path):
        self.entries = []
        for child in sorted(path.iterdir()):
            try:
                name = child.name.encode("cp437")
            except UnicodeEncodeError:
                continue                # el programa no podria abrirlo
            folder = child.is_dir()
            size = 0 if folder else min(child.stat().st_size, 0xFFFFFFFF)
            if len(name) <= 255:
                self.entries.append(
                    struct.pack("<BI", DT_DIR if folder else DT_REG, size) + name)

    def next(self) -> bytes:
        return self.entries.pop(0) if self.entries else b""

    def close(self) -> None:
        self.entries.clear()


def describe(operation: str, payload: bytes) -> str:
    """Lo que pide una trama, en una linea legible (para el registro)."""
    try:
        if operation == "O":
            return f"modo={chr(payload[0])} {payload[1:].decode('cp437')!r}"
        if operation in ("D", "M", "X", "V"):
            return repr(payload.decode("cp437").replace("\0", " -> "))
        if operation == "R":
            handle, position, count = struct.unpack("<BIH", payload)
            return f"h={handle} pos={position} n={count}"
        if operation == "W":
            handle, position = struct.unpack("<BI", payload[:5])
            return f"h={handle} pos={position} n={len(payload) - 5}"
        if operation in ("r", "w"):
            handle, position, count, address = struct.unpack("<BIHI", payload)
            return f"h={handle} pos={position} n={count} dir=0x{address:08X}"
        if operation in ("C", "N"):
            return f"h={payload[0]}"
        return ""
    except (IndexError, struct.error, UnicodeDecodeError):
        return "trama mal formada: " + payload[:16].hex()


class RemoteFs:
    def __init__(self, root: Path | str, trace: str | None = None):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise ValueError(f"no es una carpeta: {root}")
        self.outbox = bytearray()      # respuestas pendientes de mandar
        self.pending = bytearray()     # trama a medio llegar
        self.files: dict[int, object] = {}
        self.memory = None             # BoardMemory: la pone `pump`
        self.started = time.monotonic()
        trace = trace if trace is not None else os.environ.get("MINIGPU_FS_TRACE")
        # buffering=1: una linea por peticion, aunque el proceso muera a medias.
        self.trace = open(trace, "w", buffering=1, encoding="utf-8") if trace else None

    # ---- tramas -------------------------------------------------------------

    def feed(self, data: bytes) -> bytes:
        """Procesa lo que ha salido del programa; devuelve su texto."""
        self.pending += data
        text = bytearray()
        while self.pending:
            start = self.pending.find(MAGIC)
            if start < 0:
                # Un 0x1C suelto al final puede ser el principio de una marca.
                keep = 1 if self.pending[-1] == MAGIC[0] else 0
                end = len(self.pending) - keep
                text += self.pending[:end]
                del self.pending[:end]
                break
            text += self.pending[:start]
            del self.pending[:start]
            if len(self.pending) < 5:
                break
            length = self.pending[3] | (self.pending[4] << 8)
            if len(self.pending) < 5 + length:
                break
            operation = chr(self.pending[2])
            payload = bytes(self.pending[5:5 + length])
            del self.pending[:5 + length]
            self._answer(operation, payload)
        return bytes(text)

    def _answer(self, operation: str, payload: bytes) -> None:
        error = None
        try:
            result = self._run(operation, payload)
            status = OK
        except (OSError, ValueError, KeyError, IndexError, struct.error) as exc:
            result, status, error = b"", FAILED, exc
        self.outbox += MAGIC + struct.pack("<BH", status, len(result)) + result
        if self.trace is not None:
            outcome = "ok" if error is None else f"FALLO {type(error).__name__}: {error}"
            self.trace.write(f"{time.monotonic() - self.started:9.3f}  {operation}  "
                             f"{describe(operation, payload)}  ->  {outcome}"
                             f"  ({len(result)} B)\n")

    # ---- operaciones --------------------------------------------------------

    def _run(self, operation: str, payload: bytes) -> bytes:
        if operation == "H":
            self.close()
            return b"FS1"
        if operation == "O":
            return self._open(chr(payload[0]), payload[1:].decode("cp437"))
        if operation == "R":
            handle, position, count = struct.unpack("<BIH", payload)
            stream = self.files[handle]
            stream.seek(position)
            return stream.read(min(count, MAX_READ))
        if operation == "W":
            handle, position = struct.unpack("<BI", payload[:5])
            stream = self.files[handle]
            stream.seek(position)
            written = stream.write(payload[5:])
            stream.flush()
            return struct.pack("<H", written)
        if operation in ("r", "w"):
            handle, position, count, address = struct.unpack("<BIHI", payload)
            stream = self.files[handle]
            if self.memory is None or address + count > RAM_END:
                raise ValueError("sin transferencia directa")
            stream.seek(position)
            if operation == "r":
                data = stream.read(count)
                if data:
                    self.memory.write(address, data)
                return struct.pack("<H", len(data))
            written = stream.write(self.memory.read(address, count))
            stream.flush()
            return struct.pack("<H", written)
        if operation == "C":
            self.files.pop(payload[0]).close()
            return b""
        if operation == "D":
            path = self.path_of(payload.decode("cp437"), root_too=True)
            handle = self._free_handle()
            self.files[handle] = Listing(path)
            return bytes((handle,))
        if operation == "N":
            listing = self.files[payload[0]]
            if not isinstance(listing, Listing):
                raise ValueError("no es una carpeta abierta")
            return listing.next()
        if operation == "M":
            self.path_of(payload.decode("cp437")).mkdir()
            return b""
        if operation == "X":
            path = self.path_of(payload.decode("cp437"))
            path.rmdir() if path.is_dir() else path.unlink()
            return b""
        if operation == "U":
            self.path_of(payload.decode("cp437")).unlink()
            return b""
        if operation == "V":
            old, new = (self.path_of(part)
                        for part in payload.decode("cp437").split("\0"))
            if new.exists():
                raise ValueError(f"ya existe: {new.name}")
            old.rename(new)
            return b""
        raise ValueError(f"operacion desconocida: {operation!r}")

    def path_of(self, name: str, root_too: bool = False) -> Path:
        path = (self.root / name.lstrip("/\\")).resolve()
        if (not path.is_relative_to(self.root)
                or (path == self.root and not root_too)):
            raise ValueError(f"fuera de la carpeta servida: {name}")
        return path

    def _open(self, mode: str, name: str) -> bytes:
        modes = {"r": "rb", "w": "w+b", "a": "a+b"}
        handle = self._free_handle()
        stream = open(self.path_of(name), modes[mode])
        self.files[handle] = stream
        size = stream.seek(0, 2)
        return struct.pack("<BI", handle, size)

    def _free_handle(self) -> int:
        for handle in range(MAX_OPEN):
            if handle not in self.files:
                return handle
        raise ValueError("demasiados abiertos")

    def close(self) -> None:
        for stream in self.files.values():
            stream.close()
        self.files.clear()

    def close_trace(self) -> None:
        if self.trace is not None:
            self.trace.close()
            self.trace = None


def pump(client, server: RemoteFs, on_text) -> bool:
    """Una vuelta contra la placa: recoge, contesta y manda un trozo.

    Devuelve si hubo trafico, para que quien llama no duerma entre vueltas.
    """
    if server.memory is None and hasattr(client, "read_memory"):
        server.memory = BoardMemory(client)
    # Con una respuesta a medias no se pregunta: cada ida y vuelta cuesta lo
    # que tarde el FTDI (16 ms de fabrica en Windows). Si la cola de la placa
    # esta llena, si, para no quedarse los dos esperando.
    if server.outbox:
        sent = client.send_bytes(bytes(server.outbox[:255]))
        del server.outbox[:sent]
        if sent:
            return True
    data = client.recv_bytes(255)
    if data:
        text = server.feed(data)
        if text:
            on_text(text)
    sent = 0
    if server.outbox:
        sent = client.send_bytes(bytes(server.outbox[:255]))
        del server.outbox[:sent]
    return bool(data or sent)
