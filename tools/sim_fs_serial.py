"""El puerto serie de un simulador con `tools/remote_fs.py` al otro lado."""
from __future__ import annotations

from tools.remote_fs import RemoteFs
from tools.sim_devices import SerialDevice


class FsSerialDevice(SerialDevice):
    """Lo que el programa pide se contesta aqui; su texto sale como siempre."""

    def __init__(self, server: RemoteFs, stdin: bytes = b""):
        super().__init__(stdin=stdin)
        self.server = server

    def pop(self, maximum: int = 255) -> bytes:
        return self.server.feed(super().pop(maximum))

    def tick(self):
        super().tick()
        outbox = self.server.outbox
        room = self.depth - len(self.rx)
        if outbox and room > 0:
            accepted = self.push(bytes(outbox[:room]))
            del outbox[:accepted]
