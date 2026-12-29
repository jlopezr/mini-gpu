"""El servidor de /pc (tools/remote_fs.py): tramas, ficheros y que no se escape."""

import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.remote_fs import MAGIC, RemoteFs, pump  # noqa: E402


def frame(operation, payload=b""):
    return MAGIC + struct.pack("<BH", ord(operation), len(payload)) + payload


def replies(server):
    found = []
    while server.outbox:
        status, length = struct.unpack("<BH", server.outbox[2:5])
        found.append((status, bytes(server.outbox[5:5 + length])))
        del server.outbox[:5 + length]
    return found


class RemoteFsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.outside = Path(folder.name) / "secreto.txt"
        self.outside.write_bytes(b"no")
        self.root = Path(folder.name) / "pc"
        self.root.mkdir()
        (self.root / "hola.txt").write_bytes(b"hola PC\n")
        self.server = RemoteFs(self.root)
        self.addCleanup(self.server.close)

    def ask(self, operation, payload=b""):
        self.server.feed(frame(operation, payload))
        return replies(self.server)[0]

    def test_texto_y_tramas_partidas(self):
        data = b"antes" + frame("H") + b"despues"
        text = b"".join(self.server.feed(bytes([byte])) for byte in data)
        self.assertEqual(b"antesdespues", text)
        self.assertEqual([(0, b"FS1")], replies(self.server))

    def test_un_1c_suelto_es_texto(self):
        self.assertEqual(b"a", self.server.feed(b"a\x1c"))
        self.assertEqual(b"\x1cb", self.server.feed(b"b"))

    def test_leer_y_escribir(self):
        status, answer = self.ask("O", b"rhola.txt")
        self.assertEqual((0, 8), (status, struct.unpack("<BI", answer)[1]))
        self.assertEqual((0, b"PC\n"),
                         self.ask("R", struct.pack("<BIH", answer[0], 5, 100)))
        status, answer = self.ask("O", b"wnuevo.bin")
        self.assertEqual((0, struct.pack("<H", 3)),
                         self.ask("W", struct.pack("<BI", answer[0], 0) + b"abc"))
        self.assertEqual((0, b""), self.ask("C", answer[:1]))
        self.assertEqual(b"abc", (self.root / "nuevo.bin").read_bytes())

    def test_carpetas(self):
        self.assertEqual((0, b""), self.ask("M", b"sub"))
        self.assertEqual(1, self.ask("M", b"sub")[0])
        status, handle = self.ask("D", b"")
        names = []
        while True:
            entry = self.ask("N", handle)[1]
            if not entry:
                break
            names.append((entry[0], entry[5:]))
        self.assertEqual([(8, b"hola.txt"), (4, b"sub")], names)
        self.assertEqual((0, b""), self.ask("C", handle))
        self.assertEqual((0, b""), self.ask("V", b"hola.txt\0sub/adios.txt"))
        self.assertEqual(1, self.ask("X", b"sub")[0])          # no esta vacia
        self.assertEqual((0, b""), self.ask("X", b"sub/adios.txt"))
        self.assertEqual((0, b""), self.ask("X", b"sub"))
        self.assertEqual([], list(self.root.iterdir()))

    def test_las_carpetas_tampoco_salen(self):
        for operation, payload in (("D", b".."), ("M", b"../x"), ("X", b""),
                                   ("X", b"../secreto.txt"),
                                   ("V", b"hola.txt\0../x"),
                                   ("V", b"../secreto.txt\0x")):
            with self.subTest(operation=operation, payload=payload):
                self.assertEqual(1, self.ask(operation, payload)[0])
        self.assertEqual(b"no", self.outside.read_bytes())

    def test_unlink_solo_ficheros(self):
        directory = self.root / "sub"
        directory.mkdir()
        self.assertEqual(1, self.ask("U", b"sub")[0])
        self.assertTrue(directory.is_dir())
        self.assertEqual(1, self.ask("U", b"../secreto.txt")[0])
        self.assertEqual((0, b""), self.ask("U", b"hola.txt"))
        self.assertFalse((self.root / "hola.txt").exists())

    def test_no_sale_de_la_carpeta(self):
        for name in ("../secreto.txt", "..\\secreto.txt", str(self.outside),
                     "a/../../secreto.txt", "."):
            for mode in "rwa":
                with self.subTest(name=name, mode=mode):
                    self.assertEqual(1, self.ask("O", (mode + name).encode())[0])
        self.assertEqual(b"no", self.outside.read_bytes())

    def test_registro_de_peticiones(self):
        log = self.root.parent / "trace.log"
        server = RemoteFs(self.root, trace=str(log))
        self.addCleanup(server.close)
        for operation, payload in (("O", b"rhola.txt"), ("O", b"rnoesta"),
                                   ("D", b""), ("Z", b"")):
            server.feed(frame(operation, payload))
        server.feed(MAGIC + b"\x52\x02")       # una trama a medias no deja linea
        server.close_trace()
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(4, len(lines))
        self.assertIn("O  modo=r 'hola.txt'  ->  ok  (5 B)", lines[0])
        self.assertIn("modo=r 'noesta'  ->  FALLO FileNotFoundError", lines[1])
        self.assertIn("D  ''  ->  ok", lines[2])
        self.assertIn("Z    ->  FALLO ValueError: operacion desconocida", lines[3])

    def test_sin_variable_no_hay_registro(self):
        self.assertIsNone(self.server.trace)

    def test_errores(self):
        self.assertEqual(1, self.ask("O", b"rnoesta")[0])
        self.assertEqual(1, self.ask("C", b"\x05")[0])
        self.assertEqual(1, self.ask("Z")[0])

    def test_transferencias_directas(self):
        class Memory:
            def __init__(self):
                self.data = bytearray(64)

            def read(self, address, count):
                return bytes(self.data[address:address + count])

            def write(self, address, data):
                self.data[address:address + len(data)] = data

        handle = self.ask("O", b"rhola.txt")[1][:1]
        request = handle + struct.pack("<IHI", 5, 100, 16)
        self.assertEqual(1, self.ask("r", request)[0])          # sin memoria
        self.server.memory = memory = Memory()
        self.assertEqual((0, struct.pack("<H", 3)), self.ask("r", request))
        self.assertEqual(b"PC\n", bytes(memory.data[16:19]))
        fuera = handle + struct.pack("<IHI", 0, 4, 0x01FF_FFFE)
        self.assertEqual(1, self.ask("r", fuera)[0])
        copy = self.ask("O", b"wcopia.txt")[1][:1]
        self.assertEqual((0, struct.pack("<H", 3)),
                         self.ask("w", copy + struct.pack("<IHI", 0, 3, 16)))
        self.assertEqual((0, b""), self.ask("C", copy))
        self.assertEqual(b"PC\n", (self.root / "copia.txt").read_bytes())

    def test_pump_respeta_el_control_de_flujo(self):
        class Board:
            def __init__(self):
                self.tx = bytearray(b"log" + frame("H"))
                self.rx = bytearray()

            def recv_bytes(self, maximum):
                data = bytes(self.tx[:maximum])
                del self.tx[:maximum]
                return data

            def send_bytes(self, data):
                self.rx += data[:3]          # la cola solo admite 3 cada vez
                return len(data[:3])

        board, text = Board(), bytearray()
        while pump(board, self.server, text.extend):
            pass
        self.assertEqual(b"log", bytes(text))
        self.assertEqual(MAGIC + b"\x00\x03\x00FS1", bytes(board.rx))


if __name__ == "__main__":
    unittest.main()
