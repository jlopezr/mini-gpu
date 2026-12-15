#!/usr/bin/env python3
"""Command-line client for the minimal FPGA UART monitor."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import serial

# Prueba a 25 MHz: divisor UART 100 para cumplir el sobremuestreo x4 y dar un
# Baudrate maximo del FT231X; el tick fraccional de `uart.v` lo obtiene desde
# el reloj de 50 MHz sin redondear el divisor. Ver `top.v`.
BAUDRATE = 3_000_000
DEFAULT_TIMEOUT = 1.0
MAX_ADDRESS = 0x01FF_FFFF
# Espacio MMIO v2 (1.isa/mmio.md §2): bloques de 64 KiB, separados por
# megabytes. Ya no es una pagina de 4 KiB con dieciseis ranuras de 256 B.
#
#   0x80000000  SYSTEM            identificacion, memoria, version
#   0x80100000  SERIAL
#   0x80200000  VIDEO
#   0x81010000  CPU PERFORMANCE
#   0x80020000  SDRAM (PHASE_CTRL, PHASE_STATUS: mmio.md §7.1, opcional)
#
# Las constantes salen del mapa generado y NO se escriben aqui: eran una
# gemela del decodificador Verilog, y §20 existe para quitarla. El mapa lo
# genera `tools/generate-mmio` desde `1.isa/mmio_map.vh`.
#
# De momento se importa el mapa de MMIO v2
# porque `video_registers.v` todavia tiene CTRL en +0x18. Cuando se migren los
# offsets, esta linea pasa a `mmio_map`.
#
# El `sys.path` tiene que estar puesto ANTES, asi que el insert de la raiz del
# repo sube aqui desde mas abajo, donde estaba para `tools/serial_ports.py`.
_RAIZ = Path(__file__).resolve().parents[1]
if str(_RAIZ) not in sys.path:
    sys.path.insert(0, str(_RAIZ))

from tools.mmio_map import (  # noqa: E402
    MMIO_SYSTEM_BASE, MMIO_SERIAL_BASE, MMIO_VIDEO_BASE, MMIO_CPU_PERF_BASE,
    MMIO_BLOCK_SIZE, MMIO_SDRAM_BASE, MMIO_SDRAM_PHASE_CTRL_OFF,
    MMIO_SDRAM_PHASE_STATUS_OFF, MMIO_SDRAM_PHASES,
)

MMIO_BASE = 0x8000_0000
SERIAL_BASE = MMIO_SERIAL_BASE
MMIO_LIMIT = 0xFFFF_FFFF
# Espacio físico unificado: la CPU y el monitor ven las mismas direcciones.
ARCHITECTURAL_REGIONS = (
    (0x0000_0000, 0x0200_0000),
)
# El espacio MMIO que el host deja pasar: la mitad alta del mapa, de una sola pieza. Que
# registro existe y cual no lo dice el decodificador (mmio_decoder.v), que es el unico que lo
# sabe y contesta error a todo hueco; el monitor tampoco repite ya el mapa (solo comprueba
# que un bloque que empieza en RAM acabe en RAM). Antes habia una ventana por dispositivo,
# gemela de las del monitor.v, y anadir un registro sin anadirlo en los tres sitios producia
# un NACK que parecia un bitstream viejo.
#
# Se escribe LITERAL y no derivada con un `tuple(... for ...)`:
# `tools/prototype_report.py` lee esta asignacion del TEXTO del fichero, sin
# importar el modulo, y una comprension lo deja ciego. Hay un test que lo
# exige.
MONITOR_REGIONS = (
    (0x8000_0000, 0x1_0000_0000),   # todo el MMIO
)
MEMORY_REGIONS = ARCHITECTURAL_REGIONS + MONITOR_REGIONS

# `tools` en el camino ANTES de importar de ahi. El insert ya existia
# mas abajo, para tools/serial_ports.py, pero ahora hace falta aqui
# arriba; es idempotente.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# El protocolo del monitor vive UNA vez, en tools/monitor_protocol.py:
# veinte de los veintiun metodos de este cliente eran identicos en las
# diez carpetas con juego de comandos. Lo que se queda aqui es lo que
# describe a ESTE prototipo: su baudrate, su mapa y los comandos que su
# hardware tiene de verdad -- por eso los mixins se componen y no se
# heredan todos.
from tools import monitor_protocol as protocolo  # noqa: E402
from tools.monitor_protocol import (  # noqa: E402,F401
    MAX_BLOCK_SIZE,
    CommandRejected,
    CpuStatus,
    MonitorError,
    Version,
    parse_integer,
    InputMixin,
    SerialMixin,
    PerfMixin,
)

# El cuerpo de una clase no puede LEER un global que ademas asigna, asi
# que estos alias son lo que permite que el atributo de clase y la
# constante del modulo -que es la que se lee desde fuera- se llamen
# igual.
_REGIONES = MEMORY_REGIONS


# Control de fase del reloj de la SDRAM (mmio.md §7.1, opcional): mueve `sdram_clk` en
# la PLL (`phase_mmio.v`). La posicion arranca en 0 tras programar la FPGA y solo
# avanza, dando la vuelta a las 48 posiciones (208,3 ps cada una en la 35).
PHASE_CTRL = MMIO_SDRAM_BASE + MMIO_SDRAM_PHASE_CTRL_OFF
PHASE_STATUS = MMIO_SDRAM_BASE + MMIO_SDRAM_PHASE_STATUS_OFF
PHASES = MMIO_SDRAM_PHASES
VERSION_JSON = Path(__file__).with_name("version.json")


class PhaseMixin:
    """Fase del reloj de la SDRAM, y el valor por defecto de `version.json`."""

    def phase_status(self) -> dict:
        value = self.read_word(PHASE_STATUS)
        return {"busy": bool(value & 1), "err": bool(value & 2),
                "locked": bool(value & 4), "init_done": bool(value & 8),
                "pos": (value >> 8) & 0x3F}

    def phase_move(self, steps: int, timeout: float = 2.0) -> dict:
        """Avanza `steps` posiciones (1..48) y espera a que el controlador acabe."""
        if not 1 <= steps <= PHASES:
            raise MonitorError("steps debe estar entre 1 y 48")
        before = self.phase_status()
        expected_pos = (before["pos"] + steps) % PHASES
        self.write_word(PHASE_CTRL, 1 | (steps << 8))
        deadline = time.monotonic() + timeout
        saw_busy = False
        while time.monotonic() < deadline:
            current = self.phase_status()
            saw_busy |= current["busy"]
            # Un movimiento dura microsegundos y una consulta por UART tarda mucho
            # mas: es normal no llegar a observar BUSY=1. POS es Gray en el CDC y
            # solo cambia al completar cada paso, asi que tambien sirve de ack.
            if (saw_busy or current["pos"] == expected_pos) and not current["busy"]:
                if current["err"] or not current["locked"] or not current["init_done"]:
                    raise MonitorError(f"fallo al mover la fase: {current}")
                return current
            time.sleep(0.002)
        raise MonitorError("el cambio de fase no termino")

    def set_sdram_phase(self, target: int) -> dict:
        """Deja la fase en `target` (0..47). Si ya esta ahi, no escribe nada."""
        if not 0 <= target < PHASES:
            raise MonitorError(f"la fase debe estar entre 0 y {PHASES - 1}")
        current = self.phase_status()
        if current["busy"] or current["err"] or not current["locked"]:
            raise MonitorError(f"estado de fase no valido: {current}")
        delta = (target - current["pos"]) % PHASES
        return self.phase_move(delta) if delta else current

    def apply_version_settings(self, path: Path = VERSION_JSON) -> int | None:
        """Pone la fase que fija `version.json` (`"sdram_phase"`), si la hay.

        Tras programar la FPGA la fase vuelve a 0, que en esta placa no es buena.
        El valor sale de un barrido (`tools/phase-sweep`): el centro de la ventana de
        fases que pasan. Devuelve la fase aplicada, o None si no hay ninguna.
        """
        import json

        phase = json.loads(path.read_text(encoding="utf-8")).get("sdram_phase")
        if phase is None:
            return None
        self.set_sdram_phase(phase)
        return phase


class MonitorClient(PhaseMixin, InputMixin, SerialMixin, PerfMixin, protocolo.MonitorClient):
    MEMORY_REGIONS = _REGIONES


def validate_block(address: int, length: int) -> None:
    protocolo.validate_block(address, length, MEMORY_REGIONS)


def validate_transfer(address: int, length: int) -> None:
    protocolo.validate_transfer(address, length, MEMORY_REGIONS)


def interactive_uart(client: MonitorClient, poll: float = 0.005,
                     server=None) -> None:
    """Terminal sobre el puerto serie de la CPU. Se sale con Ctrl+].

    Esto NO es el codec: es la parte que no se puede probar sin una persona
    delante. Todo lo que sí se puede probar --empaquetar, control de flujo,
    reensamblar-- vive en `send_bytes`/`recv_bytes`/`send_all`, que no saben
    nada de teclados. Por eso estan separados.

    La lectura de teclado usa `msvcrt`, no `select()`: esto es Windows. En otros
    sistemas cae a una lectura por lineas, que sirve para probar aunque no de
    caracter a caracter.
    """
    try:
        import msvcrt
    except ImportError:
        msvcrt = None

    print("Consola sobre el puerto serie de la CPU. Ctrl+] para salir.")
    if msvcrt is None:
        print("  (sin msvcrt: se envia por lineas, no caracter a caracter)")

    pendientes = bytearray()
    while True:
        # Primero lo que venga de la placa, para que el eco se vea antes de
        # que el usuario escriba lo siguiente.
        if server is None:
            datos = client.recv_bytes(255)
            if datos:
                serial_text(datos)
        else:
            from tools.remote_fs import pump
            datos = pump(client, server, serial_text)

        if msvcrt is not None:
            enviados = bytearray()
            while msvcrt.kbhit():
                tecla = msvcrt.getwch()
                if tecla == "\x1d":       # Ctrl+]
                    print()
                    return
                # Enter llega como \r y casi todo programa espera \n.
                enviados += ("\n" if tecla == "\r" else tecla).encode("latin-1")
            pendientes += enviados
            # Una tecla no puede caer en medio de una respuesta de /pc.
            if pendientes and not (server and server.outbox):
                client.send_all(bytes(pendientes))
                pendientes.clear()
            elif not datos:
                time.sleep(poll)
        else:
            linea = sys.stdin.readline()
            if not linea:
                return
            client.send_all(linea.encode("latin-1"))


def serial_text(data: bytes) -> None:
    sys.stdout.write(data.decode("latin-1"))
    sys.stdout.flush()


def interactive_input(client: MonitorClient, home: bool = True, server=None) -> None:
    """Teclado y raton del PC hacia el INPUT de la placa. F12 sale.

    Abre una ventana que SOLO captura (la imagen la ensena el HDMI de la placa:
    leer el framebuffer por UART costaria ~1,5 s por frame) y manda cada report
    como eventos con INPUT_EVENTS. Todo lo que se puede probar sin una persona
    delante --que eventos salen, el control de flujo, las liberaciones al
    salir-- vive en `tools/input_adapter.py`; esto es solo la ventana.
    """
    from tools import input_adapter

    ventana = input_adapter.WindowSource()
    print("Teclado y raton del PC -> INPUT de la placa; UART de CPU -> esta terminal. "
          "F12 en la ventana para salir.")
    ultimo = [0.0]
    ultimo_serial = [0.0]

    def estado(adaptador) -> None:
        ahora = time.monotonic()
        if ahora - ultimo[0] < 0.5:
            return
        ultimo[0] = ahora
        huecos = "?" if adaptador.free is None else adaptador.free
        ventana.panel(
            "Capturando teclado y raton hacia la placa.\n\n"
            f"huecos libres en la FIFO: {huecos}\n"
            f"eventos esperando: {len(adaptador.queue)}\n\n"
            "F12 para salir.")

    def drenar_serial() -> None:
        # RECV_BYTES también es un viaje al monitor (~16 ms con el FTDI), así
        # que no se hace en cada vuelta vacía del capturador. Con 20 Hz basta
        # para que printf no llene la cola de la CPU y mantiene las teclas
        # claramente por delante de la salida de diagnóstico.
        ahora = time.monotonic()
        if ahora - ultimo_serial[0] < 0.05:
            return
        ultimo_serial[0] = ahora
        datos = client.recv_bytes(255)
        if datos:
            sys.stdout.write(datos.decode("latin-1"))
            sys.stdout.flush()

    try:
        servicio = drenar_serial
        if server is not None:
            # pump ya vacía la cola serie, y atiende las peticiones de /pc.
            from tools.remote_fs import pump
            servicio = lambda: pump(client, server, serial_text)
        input_adapter.run_session(client, ventana, status=estado,
                                  service=servicio, home=home)
    except CommandRejected:
        raise MonitorError(
            "La placa rechazo INPUT_PRESENCE: este bitstream no tiene el bloque "
            "INPUT (hace falta monitor 5.x, o sea la 30 con INPUT).") from None
    finally:
        ventana.close()
    print("INPUT desconectado: teclas soltadas y presencia a cero.")

# Deteccion del puerto y listado: en tools/serial_ports.py.
#
# Estaba COPIADA palabra por palabra en los trece monitores, y coger el primer
# puerto del sistema no vale: con la placa desenchufada ese primero puede ser
# el puerto serie de la placa base o un enlace Bluetooth, y entonces el fallo
# aparece tarde y disfrazado de timeout. Se filtra por fabricante (FTDI).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.serial_ports import (  # noqa: E402
    FTDI_VENDOR_ID,
    PortError,
    available_ports,
    detect_port,
    ftdi_ports,
)


# Las unicas opciones que se comen el token siguiente. Lo necesita
# `_extrae_texto_de_send` para saber cual es el primer POSICIONAL.
_OPCIONES_CON_VALOR = ("--port", "--serial-timeout", "--fs")


def _extrae_texto_de_send(argv: list[str]) -> tuple[list[str], str | None]:
    """Saca de `argv` el texto de `send` cuando empieza por `-`.

    `send` es el unico comando cuyo argumento es texto ARBITRARIO, y argparse
    lee como opcion cualquier cosa que empiece por guion: `send -y` moria con
    el usage en vez de mandarle dos caracteres al programa que esta corriendo
    en la CPU. Y mandar `-y` a un programa que pregunta es justo lo que uno
    quiere hacer con `send`.

    El escape `--` de argparse ya valia, pero exige acordarse y ademas es
    GLOBAL: en `send -- -y --port COM6` el puerto tambien se vuelve texto, asi
    que arregla un caso rompiendo el otro. Por eso el texto se saca a mano
    antes de parsear y se devuelve a su sitio despues; `--port`/`--serial-timeout`
    siguen funcionando vayan delante o detras.

    Si el usuario escribe su propio `--`, no se toca nada: ha dicho
    explicitamente donde acaban las opciones.
    """
    if "--" in argv:
        return argv, None
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in _OPCIONES_CON_VALOR:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        # Primer posicional: el comando.
        if token == "send" and index + 1 < len(argv) and argv[index + 1].startswith("-"):
            resto = argv[:index + 1] + argv[index + 2:]
            return resto, argv[index + 1]
        return argv, None
    return argv, None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    argv = list(sys.argv[1:] if argv is None else argv)
    argv, texto_de_send = _extrae_texto_de_send(argv)
    parser = argparse.ArgumentParser(
        description="Communicate with the minimal FPGA UART monitor.",
        epilog="Para mandar texto que empieza por guion sin que argparse lo "
               "lea como opcion: `send -y` ya funciona, y `send -- -y` es el "
               "escape estandar si el texto es algo mas raro.",
    )
    parser.add_argument(
        "command",
        choices=(
            "ping",
            "get-version",
            "write-byte",
            "read-byte",
            "read-word",
            "write-word",
            "write-block",
            "read-block",
            "verify",
            "memory-test",
            "phase-status",
            "phase-step",
            "phase-set",
            "run",
            "halt",
            "step",
            "status",
            "read-register",
            "reset",
            "perf",
            "uart",
            "send",
            "input",
            "screen",
            "dump",
        ),
    )
    parser.add_argument("arguments", nargs="*", metavar="ARG")
    parser.add_argument(
        "--port",
        default=None,
        help="Puerto serie de la ULX3S (por defecto: el unico FTDI conectado)",
    )
    parser.add_argument(
        "--serial-timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"Response timeout in seconds (default: {DEFAULT_TIMEOUT})",
    )
    parser.add_argument(
        "--script",
        default=None,
        metavar="GUION",
        help="input: ejecuta un guion (tools/board_script.py) en vez de abrir la ventana; con --fs sirve /pc durante el guion",
    )
    parser.add_argument(
        "--settle-ms",
        type=int,
        default=150,
        help="input --script: tiempo que se deja a la aplicacion para repintar antes "
             "de mirar la pantalla (por defecto 150)",
    )
    parser.add_argument(
        "--fs",
        default=None,
        metavar="CARPETA",
        help="uart e input: sirve CARPETA al programa como /pc (tools/remote_fs.py)",
    )
    parser.add_argument(
        "--run",
        action="store_true",
        help="uart e input: arranca la CPU cuando ya se esta escuchando",
    )
    parser.add_argument(
        "--keep-pointer",
        action="store_true",
        help="input: no llevar el puntero de la placa al centro al conectar "
             "(por defecto se resincroniza con la ventana)",
    )
    args = parser.parse_args(argv)
    if texto_de_send is not None:
        args.arguments.insert(0, texto_de_send)
    return args


def parse_address(value: str) -> int:
    """Dirección para CUALQUIER comando: SDRAM o la ventana de registros.

    Los registros de vídeo viven en `MMIO_BASE` y no son memoria, pero eso no
    los hace exclusivos del acceso byte a byte, que es lo que esto daba por
    supuesto mientras se llamaba `parse_byte_address` y sólo lo usaban
    `read-byte`/`write-byte`. El RTL atiende una palabra y un bloque sobre el
    MMIO igual que sobre la SDRAM --en el adaptador la rama `is_mmio` va antes
    de la comprobación de `cpu_halted`-- y `MONITOR_REGIONS` abre la página
    entera justamente para que `validate_block` los deje pasar. El resto de
    comandos usaba un tope de 32 MiB que sólo describe la SDRAM, así que
    `read-word 0x80000300` --el contador de ciclos que `perf` sí lee-- se
    rechazaba en el cliente y la única forma de verlo a mano era juntar cuatro
    `read-byte`: exactamente la lectura desgarrada que `read_word` existe para
    evitar.

    Al contrario que la memoria, estos registros responden también con la CPU
    en marcha, que es lo que permite leer el contador de frames o mover el
    framebuffer mientras un programa dibuja.
    """
    try:
        result = int(value, 0)
    except ValueError as error:
        raise MonitorError(f"Invalid address: {value}") from error

    if 0 <= result <= MAX_ADDRESS or MMIO_BASE <= result <= MMIO_LIMIT:
        return result

    raise MonitorError(
        f"Address must be between 0 and 0x{MAX_ADDRESS:x}, "
        f"or inside the MMIO register window "
        f"0x{MMIO_BASE:08x}-0x{MMIO_LIMIT:08x}"
    )


def test_pattern(number: int, address: int, length: int) -> bytes:
    """Build one deterministic SDRAM test pattern for a physical byte range."""
    if number == 0:
        return bytes(length)
    if number == 1:
        return bytes((0xFF,)) * length
    if number == 2:
        return bytes(((address + offset) ^ 0xA5) & 0xFF for offset in range(length))
    return bytes(0xAA if (address + offset) & 1 else 0x55 for offset in range(length))


# Los comandos que tocan la memoria del sistema. Todos empiezan por una
# dirección y ninguno de los demás la tiene, que es lo que permite hacer la
# comprobación de `require_halted` en UN sitio (ver `main`) en vez de
# repetirla en las siete ramas del despacho.
MEMORY_COMMANDS = frozenset({
    "write-byte",
    "read-byte",
    "read-word",
    "write-word",
    "write-block",
    "read-block",
    "verify",
    "memory-test",
})


def require_halted(client: MonitorClient, command: str, address: int) -> None:
    """La SDRAM sólo se deja tocar por el monitor con el núcleo parado.

    No es sólo cosa de las escrituras: en el adaptador, la rama de SDRAM
    contesta `mem_error` si `!cpu_halted` sin mirar si la petición era de
    lectura (`monitor_mem_adapter_128.v`, el `else if (!cpu_halted ||
    !init_done || !address_in_sdram)`). Así que `read-block` y `verify`
    fallaban igual de mal que `write-block`, y el cliente traducía el `ff` a
    "The FPGA rejected the command": verdad, pero no dice lo único que hay que
    hacer.

    Se PREGUNTA en vez de parar por las bravas. Un `halt` automático mataría
    la demo que estuviera corriendo, y quien lanza un test destructivo quiere
    enterarse de eso antes y no después.

    El MMIO queda fuera a propósito, y sale antes de hablar con la placa: esos
    registros responden en marcha --es justo cuando tiene gracia mirarlos-- y
    así `capture-frames`, que lee los registros de vídeo de cuatro en cuatro
    bytes, no paga una consulta de estado por cada byte.
    """
    if MMIO_BASE <= address <= MMIO_LIMIT:
        return
    if not client.get_status().halted:
        raise MonitorError(
            f"{command} necesita la CPU parada: el monitor no puede leer ni "
            f"escribir memoria con el núcleo en marcha. Ejecuta "
            f"`monitor.py halt` (o `reset`) antes."
        )


def memory_test(client: MonitorClient, address: int, length: int) -> None:
    """Destructively write and verify four patterns over an SDRAM range."""
    validate_transfer(address, length)
    names = ("00", "ff", "address XOR a5", "55/aa")
    for pattern_number, name in enumerate(names):
        print(f"Pattern {pattern_number + 1}/4: {name} (write)", flush=True)
        for offset in range(0, length, MAX_BLOCK_SIZE):
            size = min(MAX_BLOCK_SIZE, length - offset)
            client.write_block(
                address + offset,
                test_pattern(pattern_number, address + offset, size),
            )

        print(f"Pattern {pattern_number + 1}/4: {name} (verify)", flush=True)
        for offset in range(0, length, MAX_BLOCK_SIZE):
            size = min(MAX_BLOCK_SIZE, length - offset)
            expected = test_pattern(pattern_number, address + offset, size)
            actual = client.read_block(address + offset, size)
            if actual != expected:
                mismatch = next(
                    index
                    for index, (left, right) in enumerate(zip(actual, expected))
                    if left != right
                )
                absolute = address + offset + mismatch
                raise MonitorError(
                    f"Memory test failed at 0x{absolute:08x}: "
                    f"memory=0x{actual[mismatch]:02x}, "
                    f"expected=0x{expected[mismatch]:02x}"
                )

    print(f"SDRAM test passed: {length} byte(s) from 0x{address:08x}")


def fs_server(args):
    """El servidor de `--fs`, o None."""
    if args.fs is None:
        return None
    from tools.remote_fs import RemoteFs
    try:
        return RemoteFs(args.fs)
    except ValueError as error:
        raise MonitorError(str(error)) from None


def main() -> int:
    args = parse_args()

    try:
        expected_arguments = {
            "ping": 0,
            "get-version": 0,
            "write-byte": 2,
            "read-byte": 1,
            "read-word": 1,
            "write-word": 2,
            "write-block": 2,
            "read-block": 3,
            "verify": 2,
            "memory-test": 2,
            "phase-status": 0,
            "phase-step": 1,
            "phase-set": 1,
            "run": 0,
            "halt": 0,
            "step": 0,
            "status": 0,
            "read-register": 1,
            "reset": 0,
            "perf": 0,
            "uart": 0,
            "send": 1,
            "input": 0,
            "screen": 0,
            "dump": 0,
        }
        # `perf` admite un argumento opcional: la ventana en segundos.
        if args.command == "perf" and len(args.arguments) <= 1:
            pass
        # `screen` admite las filas que se quieren ver; sin ninguna, todas.
        elif args.command in ("screen", "dump"):
            pass
        elif len(args.arguments) != expected_arguments[args.command]:
            raise MonitorError(
                f"{args.command} expects {expected_arguments[args.command]} argument(s)"
            )

        with serial.Serial(
            port=args.port if args.port is not None else detect_port(),
            baudrate=BAUDRATE,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=args.serial_timeout,
            write_timeout=args.serial_timeout,
            xonxoff=False,
            rtscts=False,
            dsrdtr=False,
        ) as connection:
            client = MonitorClient(connection)

            # La fase de `version.json` se aplica al abrir, salvo que el comando
            # sea justo de manejar la fase (un barrido no puede pelearse con ella).
            if not args.command.startswith("phase-"):
                applied = client.apply_version_settings()
                if applied is not None:
                    print(f"SDRAM phase: {applied} (version.json)", file=sys.stderr)

            # Antes de nada, y una sola vez: si el comando toca memoria y la
            # CPU sigue corriendo, decirlo con esas palabras en vez de dejar
            # que la placa conteste `ff` mas abajo.
            if args.command in MEMORY_COMMANDS:
                require_halted(
                    client, args.command, parse_address(args.arguments[0]))

            if args.command == "ping":
                client.ping()
                print("PONG: FPGA monitor is responding")
            elif args.command == "get-version":
                version = client.get_version()
                print(f"FPGA monitor version: {version}")
            elif args.command == "write-byte":
                address = parse_address(args.arguments[0])
                value = parse_integer(args.arguments[1], 0xFF, "byte value")
                client.write_byte(address, value)
                print(f"Written 0x{value:02x} at address 0x{address:04x}")
            elif args.command == "read-byte":
                address = parse_address(args.arguments[0])
                value = client.read_byte(address)
                print(f"Address 0x{address:04x}: 0x{value:02x}")
            elif args.command == "read-word":
                address = parse_address(args.arguments[0])
                value = client.read_word(address)
                print(f"Address 0x{address:08x}: 0x{value:08x}")
            elif args.command == "write-word":
                address = parse_address(args.arguments[0])
                value = parse_integer(args.arguments[1], 0xFFFF_FFFF, "word value")
                client.write_word(address, value)
                print(f"Written 0x{value:08x} at address 0x{address:08x}")
            elif args.command == "write-block":
                address = parse_address(args.arguments[0])
                source = Path(args.arguments[1])
                data = source.read_bytes()
                # El protocolo 6 amplía solo WRITE_BLOCK. Con una placa 5.x
                # (bitstream antiguo) conservar 256 B evita desincronizarla.
                if client.get_version().major >= 6:
                    client.MAX_WRITE_BLOCK_SIZE = protocolo.MAX_WRITE_BLOCK_SIZE
                progress = protocolo.TransferProgress(len(data), stream=sys.stderr)
                client.write_memory(address, data, progress)
                print(f"Written {len(data)} byte(s) at address 0x{address:04x}")
            elif args.command == "read-block":
                address = parse_address(args.arguments[0])
                length = parse_integer(args.arguments[1], MAX_ADDRESS + 1, "length")
                destination = Path(args.arguments[2])
                data = client.read_memory(address, length)
                destination.write_bytes(data)
                print(
                    f"Read {len(data)} byte(s) from address 0x{address:04x} "
                    f"into {destination}"
                )
            elif args.command == "verify":
                address = parse_address(args.arguments[0])
                source = Path(args.arguments[1])
                expected = source.read_bytes()
                actual = client.read_memory(address, len(expected))
                if actual != expected:
                    mismatch = next(
                        index
                        for index, (left, right) in enumerate(zip(actual, expected))
                        if left != right
                    )
                    raise MonitorError(
                        f"Verification failed at address 0x{address + mismatch:04x}: "
                        f"memory=0x{actual[mismatch]:02x}, file=0x{expected[mismatch]:02x}"
                    )
                print(f"Verified {len(expected)} byte(s) at address 0x{address:04x}")
            elif args.command == "memory-test":
                address = parse_address(args.arguments[0])
                length = parse_integer(args.arguments[1], MAX_ADDRESS + 1, "length")
                memory_test(client, address, length)
            elif args.command == "phase-status":
                status = client.read_word(PHASE_STATUS)
                print(
                    f"busy={bool(status & 1)} err={bool(status & 2)} "
                    f"locked={bool(status & 4)} init_done={bool(status & 8)} "
                    f"pos={(status >> 8) & 0x3f} "
                    f"delay_ps={((status >> 8) & 0x3f) * 625 / 3:.1f}"
                )
            elif args.command == "phase-step":
                steps = parse_integer(args.arguments[0], 48, "steps")
                if steps == 0:
                    raise MonitorError("steps debe estar entre 1 y 48")
                client.write_word(PHASE_CTRL, 1 | (steps << 8))
                status = client.read_word(PHASE_STATUS)
                if status & 2:
                    raise MonitorError("el controlador de fase rechazo la peticion")
                print(f"Cambio solicitado: {steps} paso(s) de retraso")
            elif args.command == "phase-set":
                target = parse_integer(args.arguments[0], PHASES - 1, "phase")
                status = client.set_sdram_phase(target)
                print(f"Fase SDRAM: {status['pos']} "
                      f"({status['pos'] * 625 / 3:.1f} ps de retraso)")
            elif args.command == "run":
                client.run_cpu()
                print("CPU started")
            elif args.command == "halt":
                client.halt_cpu()
                print("CPU halt requested")
            elif args.command == "step":
                client.step_cpu()
                print("CPU step requested")
            elif args.command == "status":
                status = client.get_status()
                print(
                    f"CPU halted={status.halted} error={status.error} "
                    f"error_code=0x{status.error_code:02x} pc=0x{status.pc:08x}"
                )
            elif args.command == "perf":
                # Los ocho contadores de CPU PERFORMANCE (mmio.md §13.2), leidos
                # con el bloque congelado para que sean de un mismo instante
                # aunque la CPU siga corriendo. Los da la vuelta a 2^32: ver el
                # aviso si alguno lo ha hecho.
                from tools.perf_counters import difference, format_report, read_counters

                # `perf` da los valores acumulados; `perf N` espera N segundos y
                # da lo contado en ESA ventana, que es lo que sirve con un
                # programa que lleva minutos corriendo (los contadores dan la
                # vuelta a los 53 s y sus valores absolutos ya no dicen nada).
                ventana = None
                if args.arguments:
                    try:
                        ventana = float(args.arguments[0])
                    except ValueError as error:
                        raise MonitorError(
                            f"perf espera segundos, no {args.arguments[0]!r}") from error
                    if ventana <= 0:
                        raise MonitorError("perf espera una ventana de mas de 0 segundos")
                aviso = None
                con_esperas = True
                try:
                    contadores = read_counters(
                        client.read_word, client.write_word, stalls=True)
                except MonitorError:
                    # Un bitstream anterior a los contadores de espera: leer
                    # una ranura sin contador da error de MMIO, no ceros.
                    con_esperas = False
                    contadores = read_counters(client.read_word, client.write_word)
                    aviso = ("  (esta placa solo tiene CYCLES y RETIRED: falta el "
                             "bitstream con los contadores de espera)")
                if ventana is not None:
                    time.sleep(ventana)
                    contadores = difference(contadores, read_counters(
                        client.read_word, client.write_word, stalls=con_esperas))
                    print(f"ventana de {ventana:g} s")
                print("\n".join(format_report(contadores)))
                if aviso:
                    print(aviso)
            elif args.command == "uart":
                if args.run:
                    client.run_cpu()
                interactive_uart(client, server=fs_server(args))
            elif args.command == "input" and args.script is not None:
                from tools import board_script

                servicio = None
                server = fs_server(args)
                if server is not None:
                    from tools.remote_fs import pump
                    servicio = lambda: pump(client, server, serial_text)
                try:
                    pasos = board_script.load(args.script)
                    comprobaciones = board_script.run(
                        client, pasos, home=not args.keep_pointer,
                        settle=args.settle_ms / 1000, service=servicio)
                except (board_script.ScriptError, board_script.ScriptFailure,
                        OSError) as error:
                    raise MonitorError(str(error)) from None
                print(f"Guion terminado: {comprobaciones} comprobacion(es) correctas.")
            elif args.command == "input":
                server = fs_server(args)
                if args.run:
                    client.run_cpu()
                interactive_input(client, home=not args.keep_pointer,
                                  server=server)
            elif args.command == "dump":
                # El estado de la CPU de una vez: `dump`, `dump halt`, `dump [halt] DIRECCION LONGITUD`.
                from tools import board_dump

                pedido = list(args.arguments)
                parar = bool(pedido) and pedido[0].lower() == "halt"
                if parar:
                    pedido.pop(0)
                if len(pedido) not in (0, 2):
                    raise MonitorError("dump admite `[halt] [DIRECCION LONGITUD]`")
                memoria = None
                if pedido:
                    memoria = (parse_integer(pedido[0], 0xFFFFFFFF, "direccion"),
                               parse_integer(pedido[1], 1 << 20, "longitud"))
                board_dump.dump(client, halt=parar, memory=memoria)
            elif args.command == "screen":
                # La pantalla de texto como texto: sin ventana ni captura. Sin
                # argumentos, las 30 filas (~5 s: la RAM de texto se lee palabra
                # a palabra); con numeros, solo esas filas.
                from tools import board_input

                filas = [parse_integer(texto, board_input.ROWS - 1, "fila")
                         for texto in args.arguments] or None
                captura = board_input.read_screen(client, filas)
                for numero in sorted(captura.cells):
                    print(f"{numero:2d}|{captura.row(numero)}")
            elif args.command == "send":
                # Manda una cadena y ensena lo que conteste, sin terminal. Es
                # la forma de probar un programa interactivo desde un script.
                client.send_all(args.arguments[0].encode("latin-1"))
                time.sleep(0.2)
                respuesta = client.recv_bytes(255)
                print(respuesta.decode("latin-1"), end="")
            elif args.command == "read-register":
                register = parse_integer(args.arguments[0], 31, "register number")
                value = client.read_register(register)
                print(f"R{register} = 0x{value:08x} ({value})")
            else:
                client.reset_cpu()
                print("CPU reset: PC, registers and error state cleared")

    except (MonitorError, PortError, OSError, serial.SerialException) as error:
        print(f"Error: {error}", file=sys.stderr)
        print(available_ports(), file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
