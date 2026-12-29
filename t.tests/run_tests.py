#!/usr/bin/env python3
"""Ejecuta casos de conformidad sobre el simulador, la FPGA o ambos."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

from backends import board
from backends import sim_sys as sim_sys_backend
from backends import fpga_cpu as fpga_cpu_backend
from backends import fpga_sys as fpga_sys_backend
from backends import fpga_gpu as fpga_gpu_backend
from backends import sim_cpu as sim_cpu_backend
from backends import sim_gpu as sim_gpu_backend
from backends.sim_gpu import SimGpuBackend
from backends.sim_sys import SimSysBackend
from backends.fpga_cpu import FpgaCpuBackend
from backends.fpga_sys import FpgaSysBackend
from backends.fpga_gpu import FpgaGpuBackend
from backends.sim_cpu import SimCpuBackend

ROOT = Path(__file__).resolve().parent
REPOSITORY = ROOT.parent
if str(REPOSITORY) not in sys.path:
    sys.path.insert(0, str(REPOSITORY))

from tools.cli_common import add_serial_timeout  # noqa: E402
from tools.lane_markers import resolve_lanes  # noqa: E402
from tools.measure_archive import archive_measurement  # noqa: E402
from tools.perf_counters import breakdown as perf_breakdown  # noqa: E402
from tools.perf_counters import (  # noqa: E402
    dcache_breakdown, muldiv_breakdown, pipeline_breakdown, video_breakdown)
from tools.rtl_facts import capability_architectures, load_capability_signals  # noqa: E402
from tools.prototype import PrototypeResolutionError, resolve_prototype  # noqa: E402
from tools.board_record import folder_sha256  # noqa: E402

# Límite común a todos los casos: que quepan en un espacio de 32 bits. Si el
# caso cabe en el mapa concreto de un backend lo decide `incompatibility()`.
ARCHITECTURAL_MEMORY_SIZE = 32 * 1024 * 1024
# Opciones de construcción que un caso GPU puede fijar sobre el simulador.
SIMULATOR_OPTIONS = ("simt_region_depth", "simt_path_depth")
# A partir de aquí se anota el tiempo junto al resultado del caso.
SLOW_CASE_SECONDS = 1.0
BACKEND_DEFINITIONS = {
    "sim-gpu": {
        "class": SimGpuBackend,
        "module": sim_gpu_backend,
        "architecture": SimGpuBackend.ARCHITECTURE,
        "versions": sim_gpu_backend.VERSIONS,
        "default_version": sim_gpu_backend.DEFAULT_VERSION,
    },
    # El modelo de ciclos es un BACKEND y no una `--version` del funcional,
    # aunque comparta clase: son dos simuladores distintos de la misma ISA, con
    # su propio lanzador (`tools/sim-gpu-cycle`) y su propio `SYS_ID`. Tenerlo
    # escondido detrás de `--version cycle` hacía que pareciera una variante de
    # otra cosa.
    "sim-gpu-cycle": {
        "class": SimGpuBackend,
        "module": sim_gpu_backend,
        "architecture": SimGpuBackend.ARCHITECTURE,
        "versions": sim_gpu_backend.VERSIONS,
        "default_version": "cycle",
    },
    "sim-cpu": {
        "class": SimCpuBackend,
        "module": sim_cpu_backend,
        "architecture": SimCpuBackend.ARCHITECTURE,
        "versions": sim_cpu_backend.VERSIONS,
        "default_version": sim_cpu_backend.DEFAULT_VERSION,
    },
    # La CPU con una GPU colgada del bus (carpeta 32): lo que la 36 y la 37 son en
    # hardware, y por eso su pareja es `fpga-cpu` sobre ellas, no `fpga-sys`.
    "sim-sys": {
        "class": SimSysBackend,
        "module": sim_sys_backend,
        "architecture": SimSysBackend.ARCHITECTURE,
        "versions": sim_sys_backend.VERSIONS,
        "default_version": sim_sys_backend.DEFAULT_VERSION,
    },
    "fpga-cpu": {
        "class": FpgaCpuBackend,
        "module": fpga_cpu_backend,
        "architecture": FpgaCpuBackend.ARCHITECTURE,
        "versions": fpga_cpu_backend.VERSIONS,
        "default_version": fpga_cpu_backend.DEFAULT_VERSION,
    },
    "fpga-gpu": {
        "class": FpgaGpuBackend,
        "module": fpga_gpu_backend,
        "architecture": FpgaGpuBackend.ARCHITECTURE,
        "versions": fpga_gpu_backend.VERSIONS,
        "default_version": fpga_gpu_backend.DEFAULT_VERSION,
    },
    # La GPU de un prototipo CPU+GPU (36 y 37), lanzada por el host por GPU CORE.
    # Es un backend propio y no versiones de `fpga-gpu`: esas carpetas siguen
    # siendo CPU para `fpga-cpu`, y el monitor gobierna la CPU, no la GPU.
    "fpga-sys": {
        "class": FpgaSysBackend,
        "module": fpga_sys_backend,
        "architecture": FpgaSysBackend.ARCHITECTURE,
        "versions": fpga_sys_backend.VERSIONS,
        "default_version": fpga_sys_backend.DEFAULT_VERSION,
    },
}

# Los backends que hablan con la placa. Se declara aqui, como SIMULADORES, y no
# se repite la lista en cada sitio que la necesita.
BACKENDS_DE_PLACA = ("fpga-cpu", "fpga-gpu", "fpga-sys")

# Qué backends son modelos y cuáles son hardware. Se declara, en vez de
# deducirse del nombre: mientras se llamaron `*-simulator` había código que los
# reconocía por el sufijo, y al renombrarlos dejó de encontrarlos **en
# silencio** -- el reparto en procesos se apagó sin decir nada, y un backend sin
# construir daba «1 caso, 0 fallos» sin ejecutar nada.
SIMULADORES = frozenset({"sim-cpu", "sim-gpu", "sim-gpu-cycle", "sim-sys"})
# Los dos modelos de GPU. Hay cosas que valen para cualquiera de los dos --las
# profundidades SIMT son parámetros del MODELO, no del hardware-- y escribirlas
# como `== "sim-gpu"` dejaba fuera al de ciclos.
SIMULADORES_GPU = frozenset({"sim-gpu", "sim-gpu-cycle"})
assert SIMULADORES_GPU <= SIMULADORES
assert SIMULADORES <= set(BACKEND_DEFINITIONS)


def resolve_backend_versions(
    specifications: list[str], backend_names: tuple[str, ...]
) -> dict[str, str]:
    """Resolve repeatable VERSION or BACKEND=VERSION command-line values."""
    selected = {
        name: BACKEND_DEFINITIONS[name]["default_version"]
        for name in backend_names
    }
    for specification in specifications:
        if "=" in specification:
            backend_name, version = specification.split("=", 1)
            if backend_name not in backend_names:
                raise ValueError(
                    f"--version menciona el backend no seleccionado {backend_name!r}"
                )
        else:
            if len(backend_names) != 1:
                raise ValueError(
                    "Con varios backends usa --version BACKEND=VERSION"
                )
            backend_name = backend_names[0]
            version = specification

        versions = BACKEND_DEFINITIONS[backend_name]["versions"]
        if version not in versions:
            choices = ", ".join(sorted(versions))
            raise ValueError(
                f"Versión {version!r} no disponible para {backend_name}; "
                f"opciones: {choices}"
            )
        selected[backend_name] = version
    return selected


def version_for_prototype(
    prototype: str, backend_names: tuple[str, ...]
) -> tuple[str, str]:
    """Devuelve ``(backend FPGA, versión)`` para un prototipo registrado."""
    hardware_names = tuple(
        name for name in backend_names if name in BACKENDS_DE_PLACA
    )
    if not hardware_names:
        raise ValueError(
            "--prototype solo se puede usar con un backend FPGA "
            "(fpga-cpu, fpga-gpu, fpga-sys, both, sys-both, gpu-both o gpu-sys-both)"
        )

    try:
        directory = resolve_prototype(prototype, REPOSITORY)
    except PrototypeResolutionError as error:
        raise ValueError(str(error)) from error

    for backend_name in hardware_names:
        for version, configuration in BACKEND_DEFINITIONS[backend_name]["versions"].items():
            monitor_path = REPOSITORY / configuration["monitor_path"]
            if monitor_path.parent.resolve() == directory.resolve():
                return backend_name, version

    choices = ", ".join(hardware_names)
    raise ValueError(
        f"El prototipo {directory.name!r} no es una versión registrada para {choices}"
    )


def load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"No se puede cargar el módulo {path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def parse_integer(value: int | str, description: str) -> int:
    if type(value) is int:
        result = value
    elif isinstance(value, str):
        try:
            result = int(value, 0)
        except ValueError as error:
            raise ValueError(f"{description} inválido: {value}") from error
    else:
        raise TypeError(f"{description} debe ser un entero o una cadena")

    if not 0 <= result <= 0xFFFF_FFFF:
        raise ValueError(f"{description} fuera de 32 bits: {result}")
    return result


def load_program(path: Path) -> bytes:
    suffix = path.suffix.lower()
    if suffix == ".bin":
        data = path.read_bytes()
    elif suffix == ".hex":
        words = [
            int(line.strip(), 16)
            for line in path.read_text(encoding="ascii").splitlines()
            if line.strip()
        ]
        data = b"".join(struct.pack("<I", word) for word in words)
    elif suffix == ".asm":
        assembler = load_module(
            "mini_asm_for_tests",
            REPOSITORY / "1.isa" / "mini_asm.py",
        )
        # La carpeta del .asm y su nombre: la primera para que `.include`
        # resuelva sus rutas relativas al programa y no al directorio desde el
        # que se lance el runner, y el segundo para que un error de ensamblado
        # diga de que fichero viene.
        words = assembler.assemble(
            path.read_text(encoding="utf-8"), path.parent, path.name,
            (REPOSITORY / "runtime" / "include", REPOSITORY / "runtime" / "src"),
        )
        data = b"".join(struct.pack("<I", word) for word in words)
    else:
        raise ValueError(f"Formato de programa no soportado: {path}")

    if not data or len(data) % 4:
        raise ValueError("El programa debe contener palabras completas de 32 bits")
    return data


# Script que escribe los ficheros esperados de un caso: un modelo de referencia
# independiente del programa. Los `*.bin` están ignorados por git
# (t.tests/.gitignore), así que en un clon limpio faltan los esperados que se
# calculan en vez de grabarse: se generan al vuelo. Un único nombre a propósito.
DATA_GENERATORS = ("reference.py",)


def generate_missing_data_file(path: Path) -> None:
    """Si `path` no existe, ejecuta el generador del caso que lo produce.

    El generador está junto al fichero o una carpeta más arriba (`expected/`).
    Solo se llama cuando el fichero falta, de modo que no altera casos que ya
    funcionan; si no hay generador o no deja el fichero, `load_data_file`
    falla con el error de siempre."""
    for folder in (path.parent, path.parent.parent):
        for name in DATA_GENERATORS:
            script = folder / name
            if not script.is_file():
                continue
            print(f"  generando {path.name}: {script.parent.name}/{script.name}")
            completed = subprocess.run(
                [sys.executable, str(script)], cwd=folder,
                capture_output=True, text=True,
            )
            if completed.returncode != 0:
                raise ValueError(
                    f"{script.name} falló al generar {path.name}:\n"
                    f"{completed.stdout}{completed.stderr}"
                )
            if path.exists():
                return


MAX_LANES = 8


def load_lane_variants(directory: Path, template: str) -> dict[int, bytes]:
    """Los esperados de un caso que depende de N: `template` lleva `{lanes}`.

    Se prueba de 1 a MAX_LANES y se queda lo que existe, que es lo que el caso sabe
    hacer (un kernel puede no valer para todos los N). Si no hay ninguno, se llama una
    sola vez al generador, que escribe todos los que soporta de golpe."""
    paths = {lanes: directory / template.replace("{lanes}", str(lanes))
             for lanes in range(1, MAX_LANES + 1)}
    if not any(path.exists() for path in paths.values()):
        generate_missing_data_file(paths[1])
    variants: dict[int, bytes] = {
        lanes: load_data_file(path) for lanes, path in paths.items() if path.exists()}
    if not variants:
        raise ValueError(f"Ningun esperado para {template} (de 1 a {MAX_LANES} lanes)")
    if len({len(data) for data in variants.values()}) != 1:
        raise ValueError(f"Los esperados de {template} no miden lo mismo")
    return variants


def load_data_file(path: Path) -> bytes:
    """Load raw bytes, or little-endian 32-bit words from a textual .hex file."""
    if not path.exists():
        generate_missing_data_file(path)
    if path.suffix.lower() != ".hex":
        return path.read_bytes()
    words = [
        int(line.split("#", 1)[0].strip(), 16)
        for line in path.read_text(encoding="ascii").splitlines()
        if line.split("#", 1)[0].strip()
    ]
    if any(not 0 <= word <= 0xFFFF_FFFF for word in words):
        raise ValueError(f"Palabra fuera de 32 bits en {path}")
    return b"".join(struct.pack("<I", word) for word in words)


def parse_register(name: str) -> int:
    if not isinstance(name, str) or not name.upper().startswith("R"):
        raise ValueError(f"Registro inválido: {name!r}")
    try:
        number = int(name[1:])
    except ValueError as error:
        raise ValueError(f"Registro inválido: {name!r}") from error
    if not 0 <= number < 32:
        raise ValueError(f"Registro fuera de rango: {name}")
    return number


def first_memory_difference(expected: bytes, actual: bytes) -> int | None:
    for offset, (expected_byte, actual_byte) in enumerate(zip(expected, actual)):
        if expected_byte != actual_byte:
            return offset
    return None if len(expected) == len(actual) else min(len(expected), len(actual))


def compare_result(case: dict, result: dict, backend_name: str) -> list[str]:
    expected = case["expected"]
    errors: list[str] = []

    for field in ("halted", "error"):
        if result[field] != expected[field]:
            errors.append(
                f"{backend_name}: {field}: esperado {expected[field]!r}, "
                f"obtenido {result[field]!r}"
            )

    for field in ("error_code", "pc"):
        if field not in expected:
            continue
        if result[field] != expected[field]:
            errors.append(
                f"{backend_name}: {field}: esperado 0x{expected[field]:08x}, "
                f"obtenido 0x{result[field]:08x}"
            )

    if expected.get("video") is not None:
        observado = result.get("video", {})
        esperado_under = expected["video"]["underflow"]
        if observado.get("underflow") != esperado_under:
            errors.append(
                f"{backend_name}: video.underflow: esperado {esperado_under!r}, "
                f"obtenido {observado.get('underflow')!r}"
            )

    if expected.get("frame") is not None:
        obtenido = result.get("video", {}).get("frame")
        if obtenido is None:
            errors.append(f"{backend_name}: el backend no devolvio ningun frame")
        elif obtenido != expected["frame"]:
            # Un recuento de pixeles distintos no orienta; DONDE estan si. El
            # detalle fino lo da tools/compare-frames.py sobre los volcados.
            distintos = sum(
                1 for a, b in zip(expected["frame"][::2], obtenido[::2])
            )
            offset = first_memory_difference(expected["frame"], obtenido)
            pixel = offset // 2 if offset is not None else 0
            errors.append(
                f"{backend_name}: frame distinto del esperado; primera "
                f"diferencia en el pixel {pixel} "
                f"(x={pixel % 320}, y={pixel // 320}) de {distintos}"
            )

    if expected.get("stdout") is not None:
        obtenido = result.get("stdout")
        if obtenido is None:
            errors.append(f"{backend_name}: el backend no devolvio stdout")
        elif obtenido != expected["stdout"]:
            # El flujo de bytes es corto y legible, asi que se ensena entero:
            # es mas util que decir en que posicion difiere.
            errors.append(
                f"{backend_name}: stdout: esperado "
                f"{expected['stdout'].decode('latin-1')!r}, obtenido "
                f"{obtenido.decode('latin-1')!r}"
            )

    for register, expected_value in expected["registers"].items():
        actual = result["registers"][register]
        if actual != expected_value:
            errors.append(
                f"{backend_name}: R{register}: esperado 0x{expected_value:08x}, "
                f"obtenido 0x{actual:08x}"
            )

    for memory_range, expected_data in expected["memory"].items():
        variants = expected.get("memory_by_lanes", {}).get(memory_range)
        if variants is not None:
            # Las lanes de verdad: las que informa el backend (la placa, de GPU_CAPS)
            # o, si no dice nada, las del caso.
            lanes = result.get("lanes") or case_lanes(case)
            if lanes not in variants:
                errors.append(f"{backend_name}: el caso no tiene esperado para {lanes} lanes "
                              f"(tiene {sorted(variants)})")
                continue
            expected_data = variants[lanes]
        actual_data = result["memory"][memory_range]
        difference = first_memory_difference(expected_data, actual_data)
        if difference is not None:
            address, _ = memory_range
            expected_byte = expected_data[difference] if difference < len(expected_data) else None
            actual_byte = actual_data[difference] if difference < len(actual_data) else None
            errors.append(
                f"{backend_name}: memoria 0x{address + difference:08x}: "
                f"esperado {expected_byte!r}, obtenido {actual_byte!r} "
                f"(offset 0x{difference:x})"
            )

    for field, value in expected.get("observations", {}).items():
        actual = result.get("observations", {}).get(field, "<ausente>")
        if actual != value:
            errors.append(f"{backend_name}: {field}: esperado {value!r}, obtenido {actual!r}")
    return errors


def gpu_expectations(raw: dict, warp_size: int) -> dict:
    """Normaliza observaciones por warp/hilo sin inventar un PC global."""
    observations = {}
    if "fault" in raw:
        fault = raw["fault"]
        observations["fault.present"] = fault is not None
        if fault is not None:
            fields = {"pc", "warp_id", "core_id", "address"}
            if not isinstance(fault, dict) or fault.keys() != fields:
                raise ValueError("expect.fault requiere pc, warp_id, core_id y address")
            for field, value in fault.items():
                if value is None and field in ("core_id", "address"):
                    observations[f"fault.{field}"] = None
                else:
                    number = parse_integer(value, f"fault.{field}")
                    if field == "warp_id" and number >= 8:
                        raise ValueError("fault.warp_id fuera de rango")
                    if field == "core_id" and number >= warp_size:
                        raise ValueError("fault.core_id fuera de rango")
                    observations[f"fault.{field}"] = number
    if "instructions_executed" in raw:
        observations["instructions_executed"] = parse_integer(
            raw["instructions_executed"], "instructions_executed")
    warps = raw.get("warps", {})
    if not isinstance(warps, dict):
        raise ValueError("expect.warps debe ser un objeto indexado por ID")
    for warp_id, state in warps.items():
        if warp_id not in {str(i) for i in range(8)}:
            raise ValueError(f"ID de warp esperado inválido: {warp_id}")
        if not isinstance(state, dict) or state.keys() - {
            "pc", "active_mask", "instructions_executed", "registers"
        }:
            raise ValueError(f"Estado esperado inválido del warp {warp_id}")
        prefix = f"warp[{warp_id}]"
        for field in ("pc", "active_mask", "instructions_executed"):
            if field in state:
                observations[f"{prefix}.{field}"] = parse_integer(state[field], field)
        lanes = state.get("registers", {})
        if not isinstance(lanes, dict):
            raise ValueError("registers del warp debe estar indexado por hilo")
        for lane_id, registers in lanes.items():
            if lane_id not in {str(i) for i in range(warp_size)}:
                raise ValueError(f"ID de hilo esperado inválido: {lane_id}")
            if not isinstance(registers, dict):
                raise ValueError("Los registros del hilo deben ser un objeto")
            for name, value in registers.items():
                number = parse_register(name)
                observations[f"{prefix}.lane[{lane_id}].R{number}"] = parse_integer(value, name)
    return observations


def simulator_options(raw: dict, architecture: str) -> dict:
    """Opciones de construcción del simulador declaradas por el caso."""
    options = raw.get("simulator_options", {})
    if not options:
        return {}
    if architecture != "gpu":
        raise ValueError("simulator_options solo se admite en casos GPU")
    if not isinstance(options, dict):
        raise ValueError("simulator_options debe contener un objeto JSON")
    unknown = set(options) - set(SIMULATOR_OPTIONS)
    if unknown:
        raise ValueError(f"simulator_options desconocidas: {', '.join(sorted(unknown))}")
    for name, value in options.items():
        if type(value) is not int or value < 1:
            raise ValueError(f"simulator_options.{name} debe ser un entero positivo")
    return dict(options)


# ---------------------------------------------------------------------------
# Capacidades
#
# Un caso declara en `requires` lo que necesita del sistema, y cada backend
# publica `incompatibility(case, version)` diciendo si lo tiene. El runner
# imprime SKIP y lo cuenta aparte de los fallos: un caso omitido por no haber
# hardware no es un caso roto, y mezclarlos haria inutil el recuento.
#
# El mecanismo ya existia para `atomic_warp_faults`. Lo que se anade aqui es
# video, y con el la posibilidad de usar `requires` tambien en casos de CPU:
# hasta ahora estaba restringido a GPU porque no habia ninguna otra capacidad.
#
# Dos capacidades y no una, porque la diferencia es real:
#
#   video          hay scanout leyendo un framebuffer de memoria y ventana de
#                  registros en 0x80000000.
#   frame_capture  ademas hay SWAP_COUNT, o sea se puede parar en un
#                  intercambio concreto y leer el frame de forma repetible
#                  (el arnes sondea el contador: backends/frame_capture.py). Se
#                  escribio cuando solo la 18 tenia con que capturar; hoy la
#                  tienen todas las que tienen video, CPU y GPU.
#
# Con una sola capacidad, un caso de captura se omitiria donde hay video por el
# motivo equivocado: lo que faltaria seria con que capturar.
#
# Las otras dos son de ISA, no de periferico, y aparecen porque la 19 extiende
# el juego de instrucciones y las anteriores no:
#
#   subword_memory  LOADB/LOADUB/STOREB/LOADH/LOADUH/STOREH, opcodes 0x18..0x1D
#                   del mapa de propuesta-v0.2. En un bitstream sin ellas el
#                   programa no da un resultado distinto: para con error 0x01,
#                   que es justamente lo que un SKIP evita confundir con un bug.
#   calls           JAL/JALR/JR, opcodes 0x2C..0x2E del mismo mapa.
#
# Separadas porque son extensiones independientes: un backend futuro puede
# tener una sin la otra, y de hecho el backport a las versiones anteriores
# --si llega-- no tiene por que traer las dos a la vez.
#
# La 21 anade tres mas, y van SEPARADAS porque son tres extensiones
# independientes: se pueden implementar, portar y romper por separado, y un
# backend futuro puede tener una sin las otras.
#
#   shift_immediate  SHLI/SHRI/SARI. No son opcodes nuevos: SHL/SHR/SAR con el
#                    bit 10 del campo `extra` puesto (isa.md §3,
#                    desplazamientos inmediatos). Ojo con esto, porque es el unico caso del
#                    repositorio en el que la capacidad NO se puede detectar por
#                    un ERROR_INVALID_OPCODE: en un bitstream sin ella, el bit
#                    10 sigue siendo reservado y el programa para con
#                    ERROR_INVALID_ENCODING (0x05). El SKIP evita confundir esa
#                    parada con un bug del ensamblador.
#   alu_extended     MULHI (0x0B), DIVU (0x0D), REM (0x0E) y REMU (0x0F). En un
#                    bitstream sin ellas, ERROR_INVALID_OPCODE.
#
# `R0` CABLEADO A CERO NO ESTA EN ESTA LISTA, y estuvo. Fue la capacidad
# `zero_register` mientras solo la tenia la 21. Con el backport aplicado la
# tienen todas las implementaciones, asi que dejo de ser algo que un backend
# pueda o no tener y paso a ser una regla de la MiniISA: 1.isa/isa.md seccion 1.
#
# Fue ademas la unica capacidad NO ADITIVA que ha tenido este runner, y por eso
# no podia quedarse a medias mucho tiempo: las demas se detectan porque un
# bitstream que no las tiene para con ERROR_INVALID_OPCODE, mientras que un
# backend con R0 general no para, da otro resultado en silencio. Una capacidad
# sirve para omitir un caso con criterio; no sirve para proteger de una
# divergencia muda entre dos backends que el diferencial compararia.
#
# El camino rapido de MULHI/REM/REMU tampoco tiene capacidad, por el motivo
# contrario: es invisible para la arquitectura. Acierto y fallo dan el mismo
# numero y solo cambian los ciclos, que el diferencial ya excluye. Un caso no
# puede depender de el, asi que no hay nada que declarar.
#
# `mul_div` es una extension opcional de ISA para CPU y GPU que comprende
# MUL, MULFX y DIV. Sus opcodes estan reservados aunque el backend no la ofrezca;
# ejecutarlos sin soporte produce ERROR_INVALID_OPCODE. No son parte de la base.
# La CPU `sdram` (10.fpga-cpu-ram) no la implementa por temporizacion; el resto
# de backends actuales la ofrece. Un caso que use cualquiera de esas operaciones
# debe pedir `mul_div`, o una extension que la implique, como `alu_extended`.
# Sin ella el caso se omite: no es un fallo de conformidad de la base.
# `CAPABILITIES` (arquitectura de cada una) y `CAPABILITY_IMPLIES` ya no se
# escriben aqui: se derivan de tools/capabilities.json, que es el mismo
# fichero de donde `backends/fpga_cpu.py` y `tools/prototype_report.py` leen que
# buscar en el RTL. Una tabla, no tres. `implies` alli documenta lo mismo que
# el parrafo anterior --`frame_capture` implica `video`, `alu_extended`
# implica `mul_div`-- pero como metadato, para que un caso pueda declarar solo
# la mas especifica sin repetir sus dependencias.
_CAPABILITY_SIGNALS = load_capability_signals(REPOSITORY)
# El valor es la TUPLA de arquitecturas que pueden declarar la capacidad, no
# una sola: `video` lo tienen CPU y GPU, y mientras fuese un unico valor un caso
# GPU no podia declarar `requires: ["video"]` aunque la placa tuviese el
# dispositivo -- que es justo lo que impide compartir un programa entre familias.
CAPABILITIES = {
    name: capability_architectures(spec) for name, spec in _CAPABILITY_SIGNALS.items()
}
CAPABILITY_IMPLIES = {
    name: tuple(spec["implies"])
    for name, spec in _CAPABILITY_SIGNALS.items()
    if "implies" in spec
}


# Campos que el diferencial `--backend both` NO compara.
#
# `cycles`, `instructions` y `clock_hz` son de rendimiento: el simulador no
# tiene ciclos ni reloj, y el numero de instrucciones se contrasta en
# `--measure`, no aqui.
#
# `video.frames` es el caso interesante, y se excluye por la misma razon por la
# que el simulador puede declarar `frame_capture` honestamente: aqui un frame
# son N instrucciones ejecutadas y en la placa son 16,7 ms de barrido. Los dos
# numeros son correctos y no pueden coincidir --medido: 1 contra 7068 en
# `video-registers`--, asi que compararlos hacia que los tres casos de video
# fallaran SIEMPRE el diferencial, pasando los dos backends por separado.
#
# Lo que si se compara de `video` es todo lo demas, que es lo que de verdad
# dice si las dos implementaciones hacen lo mismo: `swaps` esta anclado al
# intercambio y no al tiempo, `fb_front` y `frame` son el resultado visible, y
# `underflow` es la excepcion consciente --el simulador siempre da False, asi
# que coincidir ahi no demuestra nada; ver backends/sim_cpu.py--.
#
# Y `pc` se excluye, pero solo en los casos con `run_until`: esa parada es
# asincrona y deja el PC donde pille a la CPU. Es exactamente el motivo por el
# que `parse_run_until` prohibe declarar `expect.pc` junto a `run_until`;
# compararlo entre backends tiene el mismo problema y no lo veia nadie --medido:
# 196 contra 192 en `video-bounce`, dos instrucciones del bucle de espera--.
# Sin `run_until` el PC si se compara, porque entonces es determinista.
PERF_FIELDS = ("cycles", "instructions", "clock_hz", "stalls")
VIDEO_FIELDS_EXCLUDED = ("frames",)


def comparable(resultado: dict, case: dict) -> dict:
    """El estado observado sin lo que no puede coincidir entre backends.

    `stdout` se excluye en los casos que no piden `serial`, y esto arregla un
    fallo que estaba escondido: el simulador declara `serial` siempre, asi que
    devuelve `b''` para cualquier caso, mientras que un bitstream sin puerto
    serie devuelve `None`. Los dos quieren decir «aqui no hubo salida», pero no
    son iguales, asi que el diferencial fallaba en TODOS los casos contra los
    bitstreams `ebr`, `sdram`, `hdmi` y `bl8` --los cuatro sin serie-- mientras
    cada backend pasaba por separado. No se habia visto porque el README solo
    documentaba el diferencial contra `sdram`, que tampoco lo tiene, y nadie lo
    habia corrido.

    Para un caso que SI pide `serial`, los dos backends lo declaran y los dos
    devuelven bytes, asi que se compara y es lo que tiene que ser.
    """
    excluidos = set(PERF_FIELDS)
    if "serial" not in case.get("requires", ()):
        excluidos.add("stdout")
    if case.get("run_until"):
        excluidos.add("pc")
    recortado = {k: v for k, v in resultado.items() if k not in excluidos}
    if recortado.get("video"):
        video_excluidos = set(VIDEO_FIELDS_EXCLUDED)
        # `swaps` sale de SWAP_COUNT, que es parte de `frame_capture`. Un
        # bitstream con video pero sin esa capacidad --`hdmi`-- devuelve None
        # mientras el simulador devuelve el numero real, asi que comparar ahi
        # hacia fallar el diferencial de `video-registers` contra `hdmi`
        # pasando los dos backends por separado. Es el mismo fallo que tenia
        # `stdout`, y estaba escondido por el mismo motivo: nadie habia corrido
        # esa combinacion.
        if "frame_capture" not in case.get("requires", ()):
            video_excluidos.add("swaps")
        recortado["video"] = {
            k: v for k, v in recortado["video"].items()
            if k not in video_excluidos
        }
    return recortado


def video_timing_suffix(resultado: dict, case: dict, backend_name: str) -> str:
    """Resume la cadencia HDMI real de un caso que para tras N swaps.

    El simulador tambien devuelve ambos contadores, pero sus frames avanzan por
    instrucciones y no por tiempo de barrido. Mostrarlo alli con el mismo
    aspecto que en placa sugeriria una medida fisica que no existe.
    """
    if backend_name != "fpga-cpu" or not case.get("run_until"):
        return ""
    video = resultado.get("video") or {}
    frames = video.get("frames")
    swaps = video.get("swaps")
    if not isinstance(frames, int) or not isinstance(swaps, int):
        return ""
    # Los deltas ya llegan calculados modulo 2^32 por el backend. Durante una
    # medida normal hay como mucho un swap por frame, de modo que la diferencia
    # son refrescos en los que se repitio el buffer frontal.
    repetidos = frames - swaps
    frame_label = "refresco" if frames == 1 else "refrescos"
    swap_label = "swap" if swaps == 1 else "swaps"
    resumen = (f"{frames} {frame_label}, {swaps} {swap_label}, "
               f"{repetidos} sin swap")
    # Con muy pocos intercambios, los frames de arranque y detencion dominan
    # el cociente. A partir de diez ya es una orientacion util. MMIO no expone
    # la frecuencia del modo de video, asi que se declara el supuesto de 60 Hz.
    if swaps >= 10 and frames > 0:
        fps = 60.0 * swaps / frames
        resumen += f", ~{fps:.1f} FPS @ 60 Hz"
    return f" ({resumen})"


def expand_capabilities(names) -> frozenset:
    """Anade las capacidades implicadas por las declaradas."""
    resultado = set(names)
    for name in list(resultado):
        resultado.update(CAPABILITY_IMPLIES.get(name, ()))
    return frozenset(resultado)


def parse_requires(raw: dict, architecture: str) -> list:
    requires = raw.get("requires", [])
    if not isinstance(requires, list):
        raise ValueError("requires debe ser una lista")
    for item in requires:
        if item not in CAPABILITIES:
            opciones = ", ".join(sorted(CAPABILITIES))
            raise ValueError(f"capacidad desconocida {item!r}; opciones: {opciones}")
        if architecture not in CAPABILITIES[item]:
            raise ValueError(
                f"la capacidad {item!r} es de arquitectura "
                f"{'/'.join(CAPABILITIES[item])}, y el caso es {architecture}"
            )
    if len(set(requires)) != len(requires):
        raise ValueError("requires tiene capacidades repetidas")
    return sorted(requires)


def parse_run_until(raw: dict, requires: list) -> dict | None:
    """Condicion de parada distinta de «hasta que el programa haga HALT».

    Hoy solo `swap`: parar al completar el intercambio numero N. Se ancla al
    intercambio y no al contador de frames de video a proposito. Parar cuando
    el contador de frames llega a N para la CPU en un punto cualquiera de su
    dibujo, con el buffer trasero a medias, y lo que se capture depende de la
    velocidad relativa entre la CPU y el barrido: el caso saldria distinto cada
    vez. En el N-esimo intercambio completado el frame esta entero por
    construccion.
    """
    run_until = raw.get("run_until")
    if run_until is None:
        return None
    if not isinstance(run_until, dict) or set(run_until) != {"swap"}:
        raise ValueError("run_until solo admite {\"swap\": N}")
    swap = run_until["swap"]
    if not isinstance(swap, int) or swap < 1:
        raise ValueError("run_until.swap debe ser un entero positivo")
    if "frame_capture" not in requires:
        raise ValueError(
            "run_until.swap necesita requires: [\"frame_capture\"], que es "
            "quien declara que el sistema tiene el registro HALT_AT"
        )
    return {"swap": swap}


ARCHITECTURES = ("cpu", "gpu")


def case_architectures(raw: object) -> tuple[str, ...]:
    """Las arquitecturas en las que el caso puede correr.

    Casi siempre una. Un caso declara las DOS cuando su programa es el mismo
    binario en las dos familias, que exige un solo hilo: sin `GETTID` ni
    reparto de trabajo, porque un programa de GPU reparte entre 64 hilos y uno
    de CPU no. Desde que `SSY` y `BAR` son no-op en la MiniCPU, ese binario
    unico incluye los programas de video —escribir `FB_FRONT`/`FB_BACK`, pedir
    `SWAP`, sondear `STATUS`—, que es justo donde interesa: un caso que pase
    igual en la 21 y en la 22 es la prueba de que el contrato MMIO es uno solo,
    y no dos parecidos.

    `warp_config` se mira contra el conjunto, no contra una: un caso que pueda
    correr como GPU lo necesita aunque tambien pueda correr como CPU, y
    `load_case` lo ignora cuando se resuelve a CPU.
    """
    if not isinstance(raw, dict):
        raise ValueError("El caso requiere architecture: cpu o gpu")
    declared = raw.get("architecture")
    values = tuple(declared) if isinstance(declared, list) else (declared,)
    if not values or any(value not in ARCHITECTURES for value in values):
        raise ValueError("El caso requiere architecture: cpu o gpu")
    if len(set(values)) != len(values):
        raise ValueError("architecture repite una arquitectura")
    if ("warp_config" in raw) != ("gpu" in values):
        raise ValueError("warp_config es obligatorio para GPU y no se admite para CPU")
    return values


def case_architecture(raw: object) -> str:
    """La primera arquitectura declarada, para quien no elige backend."""
    return case_architectures(raw)[0]


def validate_compatibility(architecture, backend_names: tuple[str, ...]) -> None:
    supported_by_case = ((architecture,) if isinstance(architecture, str)
                         else tuple(architecture))
    for name in backend_names:
        supported = BACKEND_DEFINITIONS[name]["architecture"]
        if supported not in supported_by_case:
            raise ValueError(
                f"Caso {'/'.join(supported_by_case)} incompatible con backend "
                f"{name} ({supported})")


def resolve_architecture(architectures: tuple[str, ...],
                         backend_names: tuple[str, ...]) -> str:
    """Con que arquitectura cargar un caso para estos backends.

    Un caso de las dos familias no es ambiguo en el momento de ejecutarlo: lo
    decide el backend. Lo que no puede es correr en una sola pasada contra
    backends de familias distintas, porque el resultado esperado se valida
    contra una (`expect.warps` existe en GPU y no en CPU).
    """
    validate_compatibility(architectures, backend_names)
    supported = {BACKEND_DEFINITIONS[name]["architecture"]
                 for name in backend_names}
    if len(supported) != 1:
        raise ValueError(
            "los backends de una misma ejecucion han de compartir arquitectura, "
            f"y estos son {'/'.join(sorted(supported))}")
    return supported.pop()


def slow_reason(raw: dict) -> str | None:
    """Motivo declarativo por el que un caso queda fuera de pasadas rápidas."""
    value = raw.get("slow")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("slow debe ser una cadena no vacía que explique el motivo")
    return value.strip()


def build_case_artifacts(raw: dict, directory: Path) -> None:
    """Ejecuta el build declarado por el caso antes de abrir sus artefactos."""
    build = raw.get("build")
    if build is None:
        return
    if not isinstance(build, dict) or set(build) != {"command"}:
        raise ValueError("build solo admite command")
    command = build["command"]
    if not (isinstance(command, list) and command
            and all(isinstance(arg, str) and arg for arg in command)):
        raise ValueError("build.command debe ser una lista de cadenas no vacias")
    # Una línea por caso, con su nombre, como SKIP/PASS/FAIL: el comando es casi siempre `make case`
    # y no dice de qué caso se trata.
    print(f"BUILD {raw.get('name') or directory.name}")
    environment = os.environ.copy()
    # GNU Make para Windows ejecuta las recetas con bash; las barras inversas
    # de una ruta heredada en PYTHON se interpretarían como escapes.
    environment["PYTHON"] = Path(sys.executable).as_posix()
    try:
        completed = subprocess.run(
            command, cwd=directory, env=environment,
            capture_output=True, text=True,
        )
    except OSError as error:
        raise ValueError(f"no se pudo ejecutar el build: {error}") from error
    if completed.returncode:
        raise ValueError(
            f"el build termino con codigo {completed.returncode}:\n"
            f"{completed.stdout}{completed.stderr}"
        )


def skip_reason_before_build(raw: dict, architecture: str, backend_names, backend_versions) -> str | None:
    """Por qué un caso no cabe en estos backends, mirando solo lo que se sabe sin construirlo.

    `load_case` ejecuta el build del caso (`make case`...) antes de abrir sus artefactos, y no
    tiene sentido compilar lo que luego se va a omitir por capacidades: tarda, y falla si falta
    `make` aunque el caso nunca fuera a correr. Aquí se llama a cada `incompatibility` con un
    caso provisional que solo lleva `requires` y `name`. Las razones que dependen únicamente de
    `requires` (`sin dma_device`, `atomic_warp_faults`...) salen igual que con el caso entero;
    si el backend necesita algo más (`expect`, `run_until`...), la comprobación se aplaza al
    caso cargado y esto devuelve None.
    """
    provisional = {"name": raw.get("name"), "requires": parse_requires(raw, architecture)}
    for name in backend_names:
        check = getattr(BACKEND_DEFINITIONS[name]["module"], "incompatibility", None)
        if check is None:
            continue
        try:
            reason = check(provisional, backend_versions[name])
        except (KeyError, TypeError):
            continue
        if reason:
            return f"[{name}]: {reason}"
    return None


def load_case(path: Path, architecture: str | None = None) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8"))
    directory = path.parent

    build_case_artifacts(raw, directory)

    architectures = case_architectures(raw)
    if architecture is None:
        architecture = architectures[0]
    elif architecture not in architectures:
        raise ValueError(
            f"El caso es {'/'.join(architectures)}, no {architecture}")
    gpu = architecture == "gpu"
    warp_config = None
    if gpu:
        warp_config = json.loads((directory / raw["warp_config"]).read_text(encoding="utf-8-sig"))

    if not isinstance(raw.get("name"), str) or not raw["name"]:
        raise ValueError("El caso necesita un nombre")

    program_path = directory / raw["program"]
    program = load_program(program_path)
    if len(program) > ARCHITECTURAL_MEMORY_SIZE:
        raise ValueError(
            f"El programa ocupa {len(program)} bytes; el máximo es "
            f"{ARCHITECTURAL_MEMORY_SIZE}"
        )
    expected_raw = raw["expect"]
    if gpu and ("pc" in expected_raw or "registers" in expected_raw):
        raise ValueError("GPU: PC y registros deben estar dentro de expect.warps")
    if not gpu and any(field in expected_raw for field in ("warps", "instructions_executed", "fault")):
        raise ValueError("warps e instructions_executed requieren --backend sim-gpu")
    registers = {
        parse_register(name): parse_integer(value, name)
        for name, value in expected_raw.get("registers", {}).items()
    }

    initial_memory = []
    for item in raw.get("initial_memory", []):
        address = parse_integer(item["address"], "dirección inicial")
        data = load_data_file(directory / item["file"])
        if not data:
            raise ValueError(f"El fichero inicial {item['file']} está vacío")
        if address + len(data) > ARCHITECTURAL_MEMORY_SIZE:
            raise ValueError(f"Inicialización fuera del mapa de memoria: {item['file']}")
        initial_memory.append((address, data))

    expected_memory = {}
    expected_by_lanes = {}
    for item in expected_raw.get("memory_dumps", []):
        address = parse_integer(item["address"], "dirección de dump")
        if "{lanes}" in item["file"]:
            # Depende de N: se guardan todas las variantes, y `memory` lleva la del
            # `warp_size` del caso para que lo demas (rangos, tamaños) no cambie.
            variants = load_lane_variants(directory, item["file"])
            declared = parse_integer((warp_config or {}).get("warp_size", 8), "warp_size")
            data = variants.get(declared, next(iter(variants.values())))
            expected_by_lanes[(address, len(data))] = variants
        else:
            data = load_data_file(directory / item["file"])
        if not data:
            raise ValueError(f"El dump esperado {item['file']} está vacío")
        if address + len(data) > ARCHITECTURAL_MEMORY_SIZE:
            raise ValueError(f"Dump fuera del mapa de memoria: {item['file']}")
        expected_memory[(address, len(data))] = data

    requires = parse_requires(raw, architecture)
    run_until = parse_run_until(raw, requires)
    # `frame_capture` implica `video`, asi que un caso que declare la captura
    # no tiene que declarar las dos.
    capacidades = expand_capabilities(requires)

    # --- expectativas de video -------------------------------------------
    #
    # `frame` no lleva direccion a proposito. Tras el intercambio N, FB_FRONT
    # alterna entre los dos buffers segun la paridad, asi que si el caso tuviera
    # que decir la direccion, la mitad de los casos apuntarian al buffer que no
    # es. El backend lee FB_FRONT y vuelca desde ahi.
    expected_video = None
    if "video" in expected_raw:
        video_raw = expected_raw["video"]
        if not isinstance(video_raw, dict) or set(video_raw) - {"underflow"}:
            raise ValueError("expect.video solo admite underflow")
        if not isinstance(video_raw.get("underflow", False), bool):
            raise ValueError("expect.video.underflow debe ser booleano")
        expected_video = {"underflow": video_raw.get("underflow", False)}

    expected_frame = None
    if "frame" in expected_raw:
        frame_raw = expected_raw["frame"]
        if not isinstance(frame_raw, dict) or set(frame_raw) != {"file"}:
            raise ValueError("expect.frame solo admite file")
        expected_frame = load_data_file(directory / frame_raw["file"])
        if not expected_frame:
            raise ValueError(f"El frame esperado {frame_raw['file']} esta vacio")

    if (expected_video or expected_frame is not None) and "video" not in capacidades:
        raise ValueError(
            "las expectativas de video necesitan requires: [\"video\"] o "
            "[\"frame_capture\"]"
        )

    # ------------------------------------------------------------------ serie
    #
    # `stdin` son los bytes que el PC mete en la cola de entrada ANTES de
    # arrancar, y `expect.stdout` lo que tiene que haber en la de salida al
    # parar. Se escriben como texto en el JSON, que es lo que hace legible un
    # caso de consola; para bytes que no son texto, `\xNN`.
    #
    # El limite de 64 bytes es la profundidad de la cola del hardware. Meter
    # mas exigiria ir alimentandola mientras el programa corre, y entonces el
    # caso dejaria de ser determinista: lo que se capture dependeria de lo
    # rapido que vaya la CPU. Un caso de consola tiene que ser
    # peticion-respuesta.
    SERIAL_FIFO_DEPTH = 64
    stdin_raw = raw.get("stdin", "")
    if not isinstance(stdin_raw, str):
        raise ValueError("stdin debe ser una cadena")
    stdin_bytes = stdin_raw.encode("latin-1", "backslashreplace").decode(
        "unicode_escape").encode("latin-1")
    if len(stdin_bytes) > SERIAL_FIFO_DEPTH:
        raise ValueError(
            f"stdin son {len(stdin_bytes)} bytes y la cola tiene "
            f"{SERIAL_FIFO_DEPTH}: un caso mas largo no seria determinista")

    expected_stdout = None
    if "stdout" in expected_raw:
        salida_raw = expected_raw["stdout"]
        if not isinstance(salida_raw, str):
            raise ValueError("expect.stdout debe ser una cadena")
        expected_stdout = salida_raw.encode(
            "latin-1", "backslashreplace").decode(
            "unicode_escape").encode("latin-1")

    if (stdin_bytes or expected_stdout is not None) and "serial" not in capacidades:
        raise ValueError(
            "stdin y expect.stdout necesitan requires: [\"serial\"]")

    # ------------------------------------------------------------------ input
    #
    # `input` es un guion de INPUT (tools/input_script.py) como lista de lineas:
    # lo que el teclado y el raton hacen y cuando, medido en instrucciones
    # completadas. El guion conecta lo que use --no hay flags aqui-- y se
    # comprueba al CARGAR el caso: un error de guion es del caso, no del
    # simulador, y tiene que aparecer con su linea y no a media ejecucion.
    input_raw = raw.get("input")
    input_text = None
    if input_raw is not None:
        if not (isinstance(input_raw, list)
                and all(isinstance(line, str) for line in input_raw)):
            raise ValueError("input debe ser una lista de lineas de guion")
        if "input" not in capacidades:
            raise ValueError("input necesita requires: [\"input\"]")
        from tools import input_script
        input_text = "\n".join(input_raw) + "\n"
        input_script.check(input_script.parse(input_text))

    max_instructions = raw.get("max_instructions", 1_000_000)
    timeout_seconds = raw.get("timeout_seconds", 5.0)
    if not isinstance(max_instructions, int) or max_instructions < 1:
        raise ValueError("max_instructions debe ser un entero positivo")
    if not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds debe ser positivo")

    case = {
        "requires": requires,
        "run_until": run_until,
        "architecture": architecture,
        # Con cual se ha cargado (arriba) y en cuales podria correr (aqui).
        "architectures": architectures,
        "name": raw["name"],
        "program": program,
        "initial_memory": initial_memory,
        "max_instructions": max_instructions,
        "timeout_seconds": float(timeout_seconds),
        "simulator_options": simulator_options(raw, architecture),
        "stdin": stdin_bytes,
        "input_script": input_text,
        "expected": {
            "stdout": expected_stdout,
            "halted": expected_raw.get("halted", True),
            "error": expected_raw.get("error", False),
            "error_code": parse_integer(
                expected_raw.get("error_code", 0), "error_code"
            ),
            "registers": registers,
            "memory": expected_memory,
            "memory_by_lanes": expected_by_lanes,
            "video": expected_video,
            "frame": expected_frame,
        },
    }
    if gpu:
        if not isinstance(warp_config, dict):
            raise ValueError("warp_config debe contener un objeto JSON")
        size = parse_integer(warp_config.get("warp_size", 8), "warp_size")
        if size == 0:
            raise ValueError("warp_size debe ser positivo")
        # Lo mismo que el PC en CPU, mas abajo: con `run_until` la parada es
        # asincrona y el estado de los warps en ese instante no es del programa.
        if run_until is not None and (
                "warps" in expected_raw or "instructions_executed" in expected_raw):
            raise ValueError(
                "con run_until el estado de los warps no es determinista: "
                "la parada es asincrona; solo se comprueba halted, error y el frame"
            )
        # `logical_warp_id` y `arg` solo existen donde existe GETID: un caso que
        # los ponga y no lo diga se ejecutaria en un RTL sin ellos con otro
        # significado (o error), no con un SKIP que explique por que.
        warps_raw = warp_config.get("warps", [])
        if "gpu_ids" not in capacidades and isinstance(warps_raw, list) and any(
                isinstance(w, dict) and ({"logical_warp_id", "arg"} & w.keys())
                for w in warps_raw):
            raise ValueError(
                "logical_warp_id y arg en warp_config necesitan "
                "requires: [\"gpu_ids\"]")
        case["warp_config"] = warp_config
        case["expected"]["observations"] = gpu_expectations(expected_raw, size)
    elif run_until is not None:
        # Con `run_until` la parada es ASINCRONA: llega cuando se completa el
        # intercambio, y el PC queda donde pillara a la CPU. Exigirlo aqui haria
        # el caso intermitente, asi que se admite no declararlo. Lo que si
        # sigue comprobandose es que paro y que no fue por error.
        if "pc" in expected_raw:
            raise ValueError(
                "con run_until el PC no es determinista: la parada es asincrona"
            )
    else:
        if "pc" in expected_raw:
            case["expected"]["pc"] = parse_integer(expected_raw["pc"], "PC")
    return case


class SelectionError(ValueError):
    """Un caso nombrado en la linea de ordenes que el backend pedido no puede
    ejecutar: error de uso, no un fallo del caso."""


def discover_cases(arguments: list[Path]) -> list[Path]:
    if arguments:
        # Un directorio vale por todos los casos que cuelgan de el, que es como
        # lo documenta el README (`cases-cpu/video`).
        encontrados = []
        for path in arguments:
            path = path.resolve()
            if path.is_dir():
                encontrados.extend(sorted(path.glob("**/test.json")))
            else:
                encontrados.append(path)
        return encontrados
    # `cases-shared` son los casos que declaran las DOS arquitecturas: el mismo
    # binario y las mismas expectativas en las dos familias. Tienen carpeta
    # propia porque ahi esta su valor -- si viven mezclados con los de CPU, el
    # dia que uno deje de correr como GPU nadie lo nota.
    return sorted(path for folder in ("cases-cpu", "cases-gpu", "cases-shared", "cases-cpu-gpu")
                  for path in (ROOT / folder).glob("**/test.json"))


def exclude_cases(case_paths: list[Path], exclusions: list[Path], cwd: Path | None = None) -> list[Path]:
    """Quita ficheros concretos o árboles completos, con rutas relativas a cwd."""
    base = cwd or Path.cwd()
    resolved = [(path if path.is_absolute() else base / path).resolve()
                for path in exclusions]
    return [path for path in case_paths
            if not any(path.resolve() == exclusion or exclusion in path.resolve().parents
                       for exclusion in resolved)]


# ---------------------------------------------------------------------------
# Modo medida
#
# Ejecuta los mismos casos en varias versiones y saca una tabla. Lo que se mide
# NO es el tiempo de pared: entre `run` y `halt` hay decenas de vueltas de USB a
# 1 Mbaud, y eso enmascara por completo un programa de milisegundos. Se mide el
# contador de ciclos de la placa, y el tiempo se deriva de el y del reloj.
#
# El numero de instrucciones es arquitectonico: tiene que salir igual en todas
# las versiones y en el simulador. Cuando no sale igual, la tabla lo dice en vez
# de elegir uno, porque una discrepancia ahi es un fallo de CPU, no una medida.
# ---------------------------------------------------------------------------

def _format_cpi(medida: dict | None) -> str:
    if medida is None:
        return "—"
    if medida.get("skipped"):
        return "n/a"
    cycles, instructions = medida.get("cycles"), medida.get("instructions")
    # `is None` y no verdad logica: 0 instrucciones es una medida real (el
    # caso trampea antes de retirar ninguna), y ahi el CPI esta indefinido,
    # no es que falte el contador.
    if cycles is None or instructions is None:
        return "sin contadores"
    if instructions == 0:
        return "n/d"
    return f"{cycles / instructions:.2f}"


def _format_ms(medida: dict | None) -> str:
    if medida is None:
        return "—"
    if medida.get("skipped"):
        return "n/a"
    cycles, clock_hz = medida.get("cycles"), medida.get("clock_hz")
    if cycles is None or clock_hz is None:
        return "sin contadores"
    return f"{1000.0 * cycles / clock_hz:.3f}"


def _markdown_row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _stall_breakdown(medida: dict | None) -> dict | None:
    """Reparto de los ciclos de una medida, o `None` si no hay con que hacerlo.

    Es `tools.perf_counters.breakdown`, la misma cuenta que `monitor.py perf`:
    una tabla y un comando que repartieran distinto los ciclos del mismo programa
    serian peor que no tener ninguno.
    """
    if not medida or medida.get("skipped"):
        return None
    return perf_breakdown(medida.get("cycles"), medida.get("instructions"),
                          medida.get("stalls"))


def _video_pacing(medida: dict | None) -> dict | None:
    """Frames, intercambios y su cociente, o `None` si la medida no los tiene.

    Solo hay `swaps` donde el RTL tiene `frame_capture`: sin ella, `frames` sale
    de un registro que en v2 ya no lo lleva, y una tabla con ese cero seria una
    mentira que parece una medida.
    """
    if not medida or medida.get("skipped"):
        return None
    video = medida.get("video")
    cycles = medida.get("cycles")
    # Sin ciclos es el simulador, cuyos `frames` no miden tiempo real.
    if not video or video.get("swaps") is None or cycles is None:
        return None
    frames, swaps = video["frames"], video["swaps"]
    return {
        "frames": frames,
        "swaps": swaps,
        "swaps_per_frame": swaps / frames if frames else None,
        "cycles_per_swap": cycles / swaps if swaps else None,
        # Con `perf_video`: ciclos por frame, trabajo por swap y su cociente.
        "occupancy": video_breakdown(cycles, swaps, medida.get("stalls")),
    }


def _format_percent(fraction: float | None) -> str:
    return "n/d" if fraction is None else f"{100.0 * fraction:.1f} %"


def measurement_table(medidas: dict, casos: list[str], versiones: list[str],
                      video_realtime: frozenset = frozenset(),
                      serial_realtime: frozenset = frozenset()) -> str:
    """Tabla en Markdown a partir de `medidas[(caso, version)] -> dict`.

    Cada `dict` lleva `instructions`, `cycles`, `clock_hz`, o `skipped`. Es
    funcion pura a proposito: la parte que da forma a la tabla se puede probar
    entera sin placa, que es la mitad del codigo y la que mas se toca.

    `video_realtime`/`serial_realtime`: nombres de casos que sincronizan con
    algo real (vsync o bytes de UART) en vez de con un numero fijo de
    instrucciones. Su numero de instrucciones VARIA por diseno segun el reloj
    o el baudrate de cada version — no es una discrepancia de CPU, así que se
    marcan con `*1`/`*2` en vez de disparar el aviso de "¡discrepan!".
    """
    lineas = ["## Ciclos por instruccion", ""]
    lineas.append(_markdown_row(["Caso", "Instr."] + versiones))
    lineas.append(_markdown_row(["---", "---:"] + ["---:"] * len(versiones)))

    discrepancias = []
    notas_usadas = set()
    for caso in casos:
        fila = [medidas.get((caso, v)) for v in versiones]
        # `is not None` y no verdad logica: cero instrucciones es una medida
        # real (el programa trampea en la primera), y un hueco no lo es.
        contadas = {
            m["instructions"] for m in fila
            if m and not m.get("skipped") and m.get("instructions") is not None
        }
        if len(contadas) > 1 and caso in video_realtime:
            instr, nota = "¡varía! *1", 1
        elif len(contadas) > 1 and caso in serial_realtime:
            instr, nota = "¡varía! *2", 2
        elif len(contadas) > 1:
            instr, nota = "¡discrepan!", None
            discrepancias.append((caso, sorted(contadas)))
        elif contadas:
            instr, nota = f"{contadas.pop():,}".replace(",", " "), None
        else:
            instr, nota = "—", None
        if nota is not None:
            notas_usadas.add(nota)
        lineas.append(_markdown_row(
            [caso, instr] + [_format_cpi(m) for m in fila]))

    lineas += ["", "## Tiempo de CPU (ms)", ""]
    lineas.append(_markdown_row(["Caso"] + versiones))
    lineas.append(_markdown_row(["---"] + ["---:"] * len(versiones)))
    for caso in casos:
        lineas.append(_markdown_row(
            [caso] + [_format_ms(medidas.get((caso, v))) for v in versiones]))

    # El reparto de los ciclos, solo para las versiones con contadores de espera
    # (capacidad `perf_stalls`). Sin ninguna, la tabla es la de siempre.
    reparto = [(caso, v, medidas.get((caso, v)), _stall_breakdown(medidas.get((caso, v))))
               for caso in casos for v in versiones]
    reparto = [fila for fila in reparto if fila[3] is not None]
    if reparto:
        lineas += ["", "## Reparto de los ciclos", ""]
        lineas.append(_markdown_row(
            ["Caso", "Version", "Ciclos", "CPI", "Calculo", "Busqueda", "Datos",
             "MMIO", "Acierto buffer", "Tx/instr."]))
        lineas.append(_markdown_row(["---", "---"] + ["---:"] * 8))
        for caso, version, medida, r in reparto:
            tx = r["tx_per_instruction"]
            lineas.append(_markdown_row([
                caso, version, f"{medida['cycles']:,}".replace(",", " "),
                _format_cpi(medida), _format_percent(r["compute"]),
                _format_percent(r["fetch"]), _format_percent(r["data"]),
                _format_percent(r["mmio"]), _format_percent(r["hit_rate"]),
                "n/d" if tx is None else f"{tx:.3f}"]))
        lineas += [
            "",
            "Calculo + Busqueda + Datos + MMIO = 100 % de los ciclos con la CPU en",
            "marcha. `Busqueda`: esperando una instruccion; `Datos`: esperando un",
            "LOAD/STORE a memoria; `MMIO`: esperando a un dispositivo. `Acierto",
            "buffer`: busquedas servidas sin ir a la SDRAM. `Tx/instr.`: peticiones",
            "de la CPU al fabric (busquedas que fallan y accesos a datos) por",
            "instruccion. Contadores de CPU PERFORMANCE, mmio.md §13.2.",
        ]

    # El CPI por motivo, solo para las CPU segmentadas (capacidad
    # `perf_pipeline`): cada ciclo sin emitir cuenta en un solo motivo.
    pipeline = []
    for caso in casos:
        for v in versiones:
            medida = medidas.get((caso, v))
            if medida and not medida.get("skipped"):
                p = pipeline_breakdown(medida.get("cycles"), medida.get("instructions"),
                                       medida.get("stalls"))
                if p is not None:
                    pipeline.append((caso, v, medida, p))
    if pipeline:
        # La columna MUL/DIV solo si alguna medida trae STALL_MULDIV; en las
        # que no, sus esperas van en `EX con memoria`.
        con_muldiv = any("muldiv" in p for _, _, _, p in pipeline)
        claves = ["ex_mem"] + (["muldiv"] if con_muldiv else []) + [
            "raw", "branch", "id_empty", "other"]
        lineas += ["", "## Reparto del pipeline (ciclos por instruccion)", ""]
        lineas.append(_markdown_row(
            ["Caso", "Version", "CPI", "EX con memoria"] +
            (["MUL/DIV"] if con_muldiv else []) +
            ["Dependencia", "Salto", "ID vacio", "Otros"]))
        lineas.append(_markdown_row(["---", "---"] + ["---:"] * (len(claves) + 1)))
        for caso, version, medida, p in pipeline:
            lineas.append(_markdown_row(
                [caso, version, _format_cpi(medida)] +
                [f"{p[k]:.2f}" if k in p else "—" for k in claves]))
        lineas += [
            "",
            "CPI = 1 + EX con memoria" + (" + MUL/DIV" if con_muldiv else "") +
            " + Dependencia + Salto + ID vacio + Otros. Cada",
            "columna son los ciclos por instruccion en que ninguna instruccion paso",
            "de ID a EX por ese motivo. `EX con memoria`: un LOAD/STORE o MMIO",
            "ocupando EX; " + ("`MUL/DIV`: una MUL/DIV ocupando EX; " if con_muldiv else "") +
            "`Dependencia`: ID esperando un registro; `Salto`: ID vacio",
            "tras un salto tomado; `ID vacio`: fallo de busqueda o arranque. Ranuras",
            "8 a 11" + (" y 14" if con_muldiv else "") + " de CPU PERFORMANCE, mmio.md §13.2.",
        ]

    # MUL/DIV (capacidad `perf_muldiv`): cuantas hay y cuanto esperan.
    muldiv = []
    for caso in casos:
        for v in versiones:
            medida = medidas.get((caso, v))
            if medida and not medida.get("skipped"):
                m = muldiv_breakdown(medida.get("instructions"), medida.get("stalls"))
                if m is not None and m["retired"]:
                    muldiv.append((caso, v, m))
    if muldiv:
        lineas += ["", "## MUL/DIV", ""]
        lineas.append(_markdown_row(
            ["Caso", "Version", "Retiradas", "Parte de las instr.", "Espera media"]))
        lineas.append(_markdown_row(["---", "---"] + ["---:"] * 3))
        for caso, version, m in muldiv:
            lineas.append(_markdown_row([
                caso, version, f"{m['retired']:,}".replace(",", " "),
                _format_percent(m["fraction"]), f"{m['cycles_per_op']:.1f}"]))
        lineas += [
            "",
            "`Espera media`: ciclos que cada MUL/DIV tiene EX ocupado, ademas del",
            "suyo (MUL 3, DIV 34, REM tras su DIV 2). Solo los casos con alguna.",
            "Ranuras 14 y 15 de CPU PERFORMANCE, mmio.md §13.2.",
        ]

    # Los aciertos de la cache de datos (capacidad `perf_dcache`).
    dcache = []
    for caso in casos:
        for v in versiones:
            medida = medidas.get((caso, v))
            if medida and not medida.get("skipped"):
                d = dcache_breakdown(medida.get("instructions"), medida.get("stalls"))
                if d is not None:
                    dcache.append((caso, v, d))
    if dcache:
        lineas += ["", "## Cache de datos", ""]
        lineas.append(_markdown_row(
            ["Caso", "Version", "Aciertos", "Fallos", "Acierto", "Fallos/instr."]))
        lineas.append(_markdown_row(["---", "---"] + ["---:"] * 4))
        for caso, version, d in dcache:
            mpi = d["misses_per_instruction"]
            lineas.append(_markdown_row([
                caso, version, f"{d['hits']:,}".replace(",", " "),
                f"{d['misses']:,}".replace(",", " "),
                "n/d" if d["hit_rate"] is None else _format_percent(d["hit_rate"]),
                "n/d" if mpi is None else f"{mpi:.3f}"]))
        lineas += [
            "",
            "Cada LOAD a memoria acierta o falla en la cache de datos; los STORE,",
            "el MMIO y los accesos fuera de memoria no cuentan. `n/d`: el caso no",
            "hace ningun LOAD a memoria. Ranuras 12 y 13 de CPU PERFORMANCE,",
            "mmio.md §13.2.",
        ]

    # El ritmo de los casos de video: frames emitidos e intercambios hechos
    # durante la ejecucion. Es lo que dice si el MMIO del reparto es espera de
    # vsync (swaps ~ frames) o una CPU que no llega (swaps < frames).
    ritmo = [(caso, v, _video_pacing(medidas.get((caso, v))))
             for caso in casos for v in versiones]
    ritmo = [fila for fila in ritmo if fila[2] is not None]
    if ritmo:
        # Las columnas de ocupacion solo si alguna medida trae `perf_video`.
        con_ocupacion = any(p["occupancy"] is not None for _, _, p in ritmo)

        def _ciclos(valor):
            return "n/d" if valor is None else f"{valor:,.0f}".replace(",", " ")

        lineas += ["", "## Ritmo de video", ""]
        lineas.append(_markdown_row(
            ["Caso", "Version", "Frames", "Swaps", "Swaps/frame", "Ciclos/swap"] +
            (["Ciclos/frame", "Trabajo/swap", "Frame ocupado"] if con_ocupacion else [])))
        lineas.append(_markdown_row(["---", "---"] + ["---:"] * (7 if con_ocupacion else 4)))
        for caso, version, p in ritmo:
            fila = [
                caso, version, f"{p['frames']:,}".replace(",", " "),
                f"{p['swaps']:,}".replace(",", " "),
                "n/d" if p["swaps_per_frame"] is None
                else f"{p['swaps_per_frame']:.2f}",
                _ciclos(p["cycles_per_swap"])]
            if con_ocupacion:
                o = p["occupancy"] or {}
                fila += [_ciclos(o.get("cycles_per_frame")),
                         _ciclos(o.get("work_per_swap")),
                         _format_percent(o.get("occupancy")) if o else "—"]
            lineas.append(_markdown_row(fila))
        lineas += [
            "",
            "`Frames`: frames emitidos por el scanout entre arrancar y parar la CPU;",
            "`Swaps`: intercambios de framebuffer completados en ese tiempo.",
            "`Swaps/frame` cerca de 1 con un programa que pide un intercambio por",
            "frame: la CPU llega sobrada y el tiempo que no calcula es espera de",
            "vsync. Bien por debajo de 1: se pierden vblanks, la CPU es el limite.",
            "Los frames se cuentan con el reloj de pared de la placa, asi que llevan",
            "unos pocos de mas por el viaje de parada; no compares un caso corto.",
        ]
        if con_ocupacion:
            lineas += [
                "`Ciclos/frame`: ciclos de CPU que dura un frame (CYCLES / VIDEO_FRAMES,",
                "estos sin viaje de parada). `Trabajo/swap`: ciclos que no esperan un",
                "intercambio pedido, por intercambio. `Frame ocupado`: su cociente; por",
                "encima del 100 % el trabajo de un frame no cabe en un frame. Supone que",
                "el programa espera justo tras pedir el swap. Ranuras 16 y 17 de CPU",
                "PERFORMANCE, mmio.md §13.2. `—`: la version no tiene esos contadores.",
            ]

    lineas += [
        "",
        "`n/a`: la version no admite el caso (mapa de memoria o capacidades).",
        "`sin contadores`: la version no tiene el bloque CPU PERFORMANCE (los",
        "contadores de ciclos y de instrucciones), o es el simulador, que cuenta",
        "instrucciones pero no modela el tiempo.",
        "`n/d`: 0 instrucciones retiradas (el caso trampea desde el arranque);",
        "el CPI esta indefinido, no es que falte el contador.",
        "",
        "El tiempo sale de los ciclos y del reloj, no del reloj de pared: entre",
        "arrancar y parar la CPU hay decenas de vueltas de UART que no son parte",
        "del programa.",
    ]
    if discrepancias:
        lineas += ["", "> **Aviso**: el numero de instrucciones no coincide entre",
                   "> versiones. Eso no es una medida lenta, es una CPU que hace",
                   "> cosas distintas:"]
        for caso, valores in discrepancias:
            lineas.append(f"> - `{caso}`: {valores}")
    if 1 in notas_usadas:
        lineas += ["",
                  "*1: el numero de instrucciones varia por diseno, no es un fallo de",
                  "CPU: el caso espera un intercambio de framebuffer real (vsync), que",
                  "ocurre a un ritmo fijo en el tiempo; una version con reloj mas rapido",
                  "ejecuta mas vueltas de espera en el mismo tiempo real."]
    if 2 in notas_usadas:
        lineas += ["",
                  "*2: el numero de instrucciones varia por diseno, no es un fallo de",
                  "CPU: el caso espera bytes reales por UART, y el numero de vueltas de",
                  "espera depende del baudrate de cada version, no de su arquitectura."]
    return "\n".join(lineas) + "\n"


def run_measurements(case_paths, versiones, args, upload_policy) -> int:
    """Ejecuta cada caso en cada version y escribe la tabla.

    Cambiar de version recarga el bitstream, asi que el bucle exterior es la
    version y no el caso: al reves seria una carga por caso y por version.
    """
    # Una tabla compara una familia: los casos de CPU y los de GPU no se
    # mezclan. Los de las dos familias se miden como la que se pida.
    familia = "gpu" if args.backend.startswith("gpu") else "cpu"
    nombre_sim, nombre_fpga = (("sim-gpu", "fpga-gpu") if familia == "gpu"
                               else ("sim-cpu", "fpga-cpu"))
    fpga_versions = (fpga_gpu_backend if familia == "gpu" else fpga_cpu_backend).VERSIONS
    casos = []
    for path in case_paths:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if familia not in case_architectures(raw):
                continue
            case = load_case(path, familia)
        except (OSError, ValueError, TypeError, KeyError) as error:
            print(f"ERROR {path}: {error}", file=sys.stderr)
            return 2
        casos.append(case)
    if not casos:
        print(f"No hay casos de {familia.upper()} que medir", file=sys.stderr)
        return 2

    # Se detecta una sola vez, no en cada versión FPGA del bucle.
    port = args.port
    if port is None and any(version != "sim" for version in versiones):
        port = board.detect_port()

    medidas = {}
    for version in versiones:
        simulador = version == "sim"
        if simulador:
            backend = (SimGpuBackend if familia == "gpu" else SimCpuBackend)(REPOSITORY)
        else:
            try:
                backend = (FpgaGpuBackend if familia == "gpu" else FpgaCpuBackend)(
                    REPOSITORY, port=port,
                    serial_timeout=args.serial_timeout, version=version,
                    upload_policy=upload_policy,
                )
            except (board.BoardNotConnected, board.MonitorSilent,
                    board.BitstreamMismatch) as error:
                print(f"ERROR [{version}]: {error}", file=sys.stderr)
                return 2

        for case in casos:
            clave = (case["name"], version)
            modulo = BACKEND_DEFINITIONS[
                nombre_sim if simulador else nombre_fpga]["module"]
            comprueba = getattr(modulo, "incompatibility", None)
            motivo = None
            if comprueba:
                motivo = (comprueba(case) if simulador
                          else comprueba(case, version))
            if motivo:
                medidas[clave] = {"skipped": True, "reason": motivo}
                print(f"SKIP {case['name']} [{version}]: {motivo}")
                continue
            try:
                if familia == "gpu":
                    result = backend.run(**backend_arguments(
                        case, nombre_sim if simulador else nombre_fpga, args))
                    # El simulador no tiene contadores: da las instrucciones de
                    # warp y nada de tiempo, como el de CPU.
                    if result.get("instructions") is None and simulador:
                        result["instructions"] = (
                            result["observations"]["instructions_executed"])
                else:
                    result = backend.run(
                        program=case["program"],
                        initial_memory=case["initial_memory"],
                        register_numbers=set(case["expected"]["registers"]),
                        memory_ranges=list(case["expected"]["memory"]),
                        max_instructions=case["max_instructions"],
                        timeout_seconds=case["timeout_seconds"],
                        stdin=case["stdin"],
                        **({"input_script": case["input_script"]}
                           if case.get("input_script") is not None else {}),
                        **({"video": {
                            "run_until_swap": (case["run_until"] or {}).get("swap"),
                            "capture_frame": case["expected"]["frame"] is not None,
                        }} if (case["run_until"] or case["expected"]["video"]
                               or case["expected"]["frame"] is not None) else {}),
                    )
            except Exception as error:
                medidas[clave] = {"skipped": True, "reason": str(error)}
                print(f"ERROR {case['name']} [{version}]: {error}",
                      file=sys.stderr)
                continue
            # Se compara con lo que el caso ESPERA, no con "sin error": los
            # casos de trampa terminan en error a proposito y su CPI es tan
            # valido como el de los demas. Lo que no mide nada es un programa
            # que hizo algo distinto de lo previsto.
            if (result["halted"] != case["expected"]["halted"]
                    or result["error"] != case["expected"]["error"]):
                medidas[clave] = {"skipped": True, "reason": "resultado inesperado"}
                print(f"ERROR {case['name']} [{version}]: resultado inesperado")
                continue
            medidas[clave] = {
                "instructions": result.get("instructions"),
                "cycles": result.get("cycles"),
                "clock_hz": result.get("clock_hz"),
                "stalls": result.get("stalls"),
            }
            if result.get("video"):
                # Solo lo que sirve para juzgar el ritmo; `frame` son 150 KB de
                # pixeles que no caben en un measure.json.
                medidas[clave]["video"] = {
                    "frames": result["video"]["frames"],
                    "swaps": result["video"]["swaps"],
                }
            r = _stall_breakdown(medidas[clave])
            reparto = ("" if r is None else
                       f" (busqueda {_format_percent(r['fetch'])}, "
                       f"datos {_format_percent(r['data'])}, "
                       f"MMIO {_format_percent(r['mmio'])})")
            p = _video_pacing(medidas[clave])
            ritmo = ("" if p is None else
                     f", {p['swaps']} swaps en {p['frames']} frames")
            print(f"PROFILED {case['name']} [{version}]: "
                  f"CPI {_format_cpi(medidas[clave])}{reparto}{ritmo}")

    # Casos que sincronizan con algo real (vsync o UART) en vez de con un
    # numero fijo de instrucciones: su recuento varia por diseno entre
    # versiones con reloj o baudrate distintos, no es un fallo de CPU.
    video_realtime = frozenset(
        case["name"] for case in casos
        if {"video", "frame_capture"} & set(case["requires"]))
    serial_realtime = frozenset(case["name"] for case in casos if case["stdin"])

    nombres = [case["name"] for case in casos]
    tabla = measurement_table(
        medidas, nombres, list(versiones),
        video_realtime=video_realtime, serial_realtime=serial_realtime)
    # Sin FICHERO la medida solo se archiva en reports; con FICHERO tambien se
    # escribe ahi.
    if args.measure:
        args.measure.write_text(tabla, encoding="utf-8")
        print(f"\nTabla escrita en {args.measure}")
    print(tabla)

    # Una carpeta por version, junto al build de ESE RTL: el CPI solo vale para
    # las fuentes con que se midio, y `measure_archive compare` lo junta con el
    # Fmax de cada build.
    for version in versiones:
        if version == "sim":
            continue
        propias = {nombre: medidas[(nombre, version)] for nombre in nombres
                   if (nombre, version) in medidas}
        if not propias:
            continue
        directorio = REPOSITORY / fpga_versions[version]["monitor_path"].parent
        carpeta = archive_measurement(
            directorio, version, propias,
            measurement_table(medidas, nombres, [version],
                              video_realtime=video_realtime,
                              serial_realtime=serial_realtime),
            args.measure_label,
            realtime=video_realtime | serial_realtime)
        document = json.loads((carpeta / "measure.json").read_text(encoding="utf-8"))
        fmax = document["fmax"]
        print(f"Medida archivada en {carpeta.relative_to(REPOSITORY)}"
              + (f" (Fmax {fmax['achieved_mhz']:.2f} MHz)" if fmax else
                 " (sin build de estas fuentes: falta el Fmax)"))
    return 0


def case_lanes(case: dict) -> int:
    """Las lanes por warp que declara el caso (`warp_size` de su warp_config)."""
    config = case["warp_config"]
    if not isinstance(config, dict):
        return 8
    return parse_integer(config.get("warp_size", 8), "warp_size")

def backend_arguments(case: dict, backend_name: str, args) -> dict:
    """Los argumentos de `backend.run` para un caso.

    Estaba embebido en el bucle principal. Sale aquí porque ahora hay dos
    caminos que lo necesitan --el secuencial y el de los procesos-- y tener dos
    copias de esta lista sería la manera de que un backend recibiera cosas
    distintas según cómo se lanzara.
    """
    return dict(
        program=case["program"],
        initial_memory=case["initial_memory"],
        register_numbers=set(case["expected"]["registers"]),
        memory_ranges=list(case["expected"]["memory"]),
        max_instructions=case["max_instructions"],
        timeout_seconds=case["timeout_seconds"],
        # Los simuladores GPU comparten serie; el backend GPU FPGA no.
        **({"stdin": case["stdin"]} if case["architecture"] == "cpu"
           or backend_name in SIMULADORES_GPU else {}),
        # Solo los simuladores declaran `input`, y el runner omite el caso en
        # los demas backends antes de llegar aqui.
        **({"input_script": case["input_script"]}
           if case.get("input_script") is not None else {}),
        # pga-sys sustituye $NUM_LANES con el NUM_LANES real de la placa; los demas,
        # con el warp_size del caso (resolve_lanes en tools/lane_markers.py).
        **({"warp_config": case["warp_config"] if backend_name == "fpga-sys"
                           else resolve_lanes(case["warp_config"], case_lanes(case))}
           if case["architecture"] == "gpu" else {}),
        **({"observation_fields": set(case["expected"]["observations"])}
           if backend_name in ("fpga-gpu", "fpga-sys") else {}),
        # Solo se pasa cuando el caso lo pide: asi un caso normal no paga las
        # lecturas de registros ni el volcado del frame. HALT_AT existe en los
        # tres simuladores; el backend GPU FPGA sigue sin implementarlo.
        **({"video": {
            "run_until_swap": (case["run_until"] or {}).get("swap"),
            "capture_frame": case["expected"]["frame"] is not None,
        }} if backend_name in ("fpga-cpu", "sim-cpu", "sim-gpu", "sim-sys",
                               "sim-gpu-cycle", "fpga-gpu") and (
            case["run_until"] or case["expected"]["video"]
            or case["expected"]["frame"] is not None) else {}),
        **({
            "trace": args.trace,
            "trace_detail": args.trace_detail,
            "trace_limit": args.trace_limit,
            "trace_file": args.trace_file,
            "simulator_options": case["simulator_options"],
        } if backend_name in SIMULADORES_GPU else {}),
    )


def resolve_jobs(pedidos: int, simuladores: int, casos: int, args) -> int:
    """Cuántos procesos usar, y cuándo no usar ninguno.

    `--jobs 0` es automático. El reparto solo tiene sentido si hay backends de
    simulador y más de un caso; con `--trace` se fuerza a uno, porque las
    trazas de varios procesos a la vez se entrelazarían en el mismo fichero y
    el resultado no sería la traza de nada.
    """
    if simuladores == 0 or casos < 2:
        return 1
    if args.trace or args.trace_detail or args.trace_file is not None:
        return 1
    if pedidos > 0:
        return pedidos
    import os

    return max(1, min(os.cpu_count() or 1, casos))


# Un backend por proceso, construido la primera vez que hace falta. No viaja
# por `pickle` --lleva módulos cargados con importlib-- así que cada worker se
# construye el suyo a partir del nombre y la versión, que sí viajan.
_WORKER_BACKENDS: dict[str, object] = {}


def _run_in_worker(trabajo):
    """Ejecuta un (caso, backend) en un proceso aparte.

    Devuelve el error como TEXTO en vez de dejar volar la excepción: una
    excepción de un backend puede no ser picklable, y entonces el fallo que se
    vería sería el del transporte y no el del caso.
    """
    nombre_caso, backend_name, version, case, args = trabajo
    backend = _WORKER_BACKENDS.get(backend_name)
    if backend is None:
        backend = BACKEND_DEFINITIONS[backend_name]["class"](
            REPOSITORY, version=version)
        _WORKER_BACKENDS[backend_name] = backend
    begun = time.monotonic()
    try:
        result = backend.run(**backend_arguments(case, backend_name, args))
    except Exception as error:                      # noqa: BLE001
        return nombre_caso, backend_name, time.monotonic() - begun, None, f"{error}"
    return nombre_caso, backend_name, time.monotonic() - begun, result, None


def run_cases_in_parallel(cases, simulator_names, backend_versions, args, jobs):
    """Reparte los casos de simulador entre procesos, y devuelve lo ejecutado.

    Tres decisiones que no son obvias:

    **Procesos y no hilos.** El simulador ejecuta el modelo dentro del proceso:
    es Python ligado a CPU, así que con hilos el GIL lo serializa y no se gana
    nada.

    **La placa no entra aquí, y además no comparte máquina.** Hay una sola
    placa y un solo puerto, así que sus casos van en serie de todas formas.
    Pero es que además sus timeouts son de reloj de pared: con los procesos
    saturando la máquina, una lectura del serie podría agotarlos por contienda
    y no por un fallo real, que es la peor clase de fallo intermitente. Por eso
    esto termina ANTES de que se toque la placa, en vez de solaparse. Se pierde
    el solape --la placa es I/O y podría correr mientras tanto-- y se gana que
    un rojo en placa siga significando lo que dice.

    **La salida no se imprime aquí.** Los resultados vuelven a `main`, que los
    imprime en orden de caso. Hoy dos ejecuciones se pueden comparar con un
    `diff`, y eso se perdería imprimiendo según acaba cada worker.
    """
    from concurrent.futures import ProcessPoolExecutor

    trabajos = [
        (case["name"], name, backend_versions[name], case, args)
        for path, case in cases
        for name in simulator_names
    ]
    hechos = {}
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        for nombre_caso, backend_name, elapsed, result, error in pool.map(
                _run_in_worker, trabajos):
            hechos[(nombre_caso, backend_name)] = (elapsed, result, error)
    return hechos


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*", type=Path, metavar="TEST_JSON")
    parser.add_argument(
        "--exclude-case",
        action="append",
        default=[],
        type=Path,
        metavar="RUTA",
        help="omite un test.json o todos los casos bajo una carpeta; puede repetirse",
    )
    parser.add_argument("--skip-slow", action="store_true",
                        help="omite casos cuyo test.json declare slow con un motivo. Es el inverso de "
                             "`--full` en `test`/`test-timings`: aquí lo lento corre por defecto")
    parser.add_argument(
        "--backend",
        choices=(
            "sim-cpu", "fpga-cpu", "both", "sim-sys", "sys-both",
            "sim-gpu", "sim-gpu-cycle", "fpga-gpu", "gpu-both",
            "fpga-sys", "gpu-sys-both",
        ),
        default="sim-gpu",
    )
    parser.add_argument("--port", default=None,
                        help="por defecto, detecta el primer adaptador FTDI conectado")
    add_serial_timeout(parser)
    parser.add_argument(
        "--version",
        action="append",
        default=[],
        metavar="[BACKEND=]VERSION",
        help="versión del backend; puede repetirse al usar varios backends",
    )
    parser.add_argument(
        "-p", "--prototype",
        metavar="PROTOTIPO",
        help="selecciona la versión FPGA por número, nombre o ruta del prototipo",
    )
    parser.add_argument("--trace", action="store_true",
                        help="traza del scheduler GPU por instrucción de warp")
    parser.add_argument("--trace-detail", action="store_true",
                        help="incluye registros y memoria en la traza GPU")
    parser.add_argument("--trace-limit", type=int,
                        help="máximo de eventos mostrados; no limita la ejecución")
    parser.add_argument("--trace-file", type=Path,
                        help="guarda la traza GPU en este fichero")
    parser.add_argument("-y", "--yes", action="store_true",
                        help="autoriza sin preguntar la carga del bitstream "
                             "si la placa tiene otra versión")
    parser.add_argument("--no-upload", action="store_true",
                        help="nunca cargar el bitstream: si la placa no tiene "
                             "la versión correcta, falla")
    parser.add_argument("--measure", type=Path, nargs="?",
                        const=False, default=None, metavar="FICHERO",
                        help="ejecuta cada caso en todas las versiones "
                             "aplicables y archiva la medida (instrucciones, "
                             "tiempo, CPI, reparto de ciclos y Fmax del build) "
                             "en <prototipo>/reports/. Con FICHERO escribe "
                             "ademas la tabla Markdown ahi")
    parser.add_argument("--measure-label", default="medida", metavar="ETIQUETA",
                        help="nombre de la medida archivada, p. ej. "
                             "'antes-de-segmentar' (medida si se omite)")
    parser.add_argument("--jobs", "-j", type=int, default=0, metavar="N",
                        help="procesos para los casos de simulador (0 = tantos "
                             "como hilos tenga la máquina; 1 = secuencial de "
                             "verdad, sin pool, para depurar)")
    parser.add_argument("--durations", type=int, nargs="?", const=10, default=0,
                        metavar="N",
                        help="lista las N ejecuciones más lentas al terminar "
                             "(10 si se omite el valor)")
    parser.add_argument("--instructions", action="store_true",
                        help="muestra las instrucciones ejecutadas de cada caso que pasa")
    parser.add_argument("--output-timings-json", type=Path, metavar="FICHERO",
                        help="escribe tiempos de pared por caso y el total en JSON "
                             "(para herramientas; no cambia las comprobaciones)")
    parser.add_argument("--output-results-json", type=Path, metavar="FICHERO",
                        help="escribe el resultado de cada caso (PASS/FAIL, errores y el "
                             "hash de su carpeta) en JSON; lo usa `test-board` para el "
                             "registro de pruebas en placa")
    args = parser.parse_args()
    if args.trace_limit is not None and args.trace_limit < 0:
        parser.error("--trace-limit no puede ser negativo")
    if (args.trace or args.trace_detail or args.trace_limit is not None or args.trace_file is not None) and args.backend != "sim-gpu":
        parser.error("las opciones --trace solo están disponibles con --backend sim-gpu")
    if args.yes and args.no_upload:
        parser.error("--yes y --no-upload se contradicen")
    if args.durations < 0:
        parser.error("--durations no puede ser negativo")
    if args.jobs < 0:
        parser.error("--jobs no puede ser negativo")

    case_paths = discover_cases(args.cases)
    if args.exclude_case:
        case_paths = exclude_cases(case_paths, args.exclude_case)
    if not case_paths:
        print("No se encontraron casos", file=sys.stderr)
        return 2

    if args.measure is not None:
        gpu_measure = args.backend.startswith("gpu")
        if args.backend in ("both", "gpu-both", "gpu-sys-both"):
            parser.error("--measure mide una familia: usa --backend fpga-cpu o fpga-gpu")
        if args.backend == "fpga-sys":
            parser.error("--measure todavia no admite fpga-sys")
        medibles = (fpga_gpu_backend if gpu_measure else fpga_cpu_backend).VERSIONS
        # Las versiones a medir: las que se pidan con --version, o todas las
        # del backend FPGA mas el simulador, que aporta las instrucciones de
        # los casos que ninguna placa puede contar.
        if args.prototype is not None and args.version:
            parser.error("--prototype y --version no se pueden combinar")
        pedidas = [v.split("=", 1)[-1] for v in args.version]
        if args.prototype is not None:
            try:
                _, version = version_for_prototype(
                    args.prototype, ("fpga-gpu",) if gpu_measure else ("fpga-cpu",)
                )
            except ValueError as error:
                parser.error(str(error))
            pedidas = [version]
        if not pedidas:
            pedidas = list(medibles) + ["sim"]
        desconocidas = [v for v in pedidas
                        if v != "sim" and v not in medibles]
        if desconocidas:
            parser.error(f"versiones desconocidas: {', '.join(desconocidas)}")
        return run_measurements(
            case_paths, pedidas, args,
            board.UploadPolicy(allowed=not args.no_upload,
                               assume_yes=args.yes),
        )

    backend_groups = {
        "both": ("sim-cpu", "fpga-cpu"),
        "sys-both": ("sim-sys", "fpga-cpu"),
        "gpu-both": ("sim-gpu", "fpga-gpu"),
        "gpu-sys-both": ("sim-gpu", "fpga-sys"),
    }
    backend_names = backend_groups.get(args.backend, (args.backend,))
    try:
        version_specs = list(args.version)
        if args.prototype is not None:
            if version_specs:
                raise ValueError("--prototype y --version no se pueden combinar")
            backend_name, version = version_for_prototype(
                args.prototype, backend_names
            )
            version_specs.append(f"{backend_name}={version}")
        backend_versions = resolve_backend_versions(version_specs, backend_names)
    except ValueError as error:
        parser.error(str(error))

    # Valida todos los casos antes de construir backends o contactar hardware.
    # Un caso nombrado (su test.json en la linea de ordenes) que no case con el
    # backend es un error de uso: se para sin construir backends. Uno que llega
    # por una carpeta o por el descubrimiento se omite, igual que sin
    # argumentos. Un caso que no se puede preparar (JSON invalido, build que
    # falla) cuenta como fallo y no detiene a los demas: antes uno solo dejaba
    # la suite entera sin ejecutar.
    named = {path.resolve() for path in args.cases if not path.is_dir()}
    cases = []
    skipped = 0
    unprepared = 0
    for path in case_paths:
        explicit = path.resolve() in named
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            reason_slow = slow_reason(raw)
            if args.skip_slow and reason_slow:
                print(f"SKIP {raw.get('name', path)}: lento ({reason_slow})")
                skipped += 1
                continue
            architectures = case_architectures(raw)
            if not explicit and any(
                BACKEND_DEFINITIONS[name]["architecture"] not in architectures
                for name in backend_names
            ):
                skipped += 1
                continue
            # La familia la elige el backend, no el caso: uno que declare las
            # dos se carga como CPU contra un backend de CPU y como GPU contra
            # uno de GPU, con el mismo binario.
            try:
                architecture = resolve_architecture(architectures, backend_names)
            except ValueError as error:
                raise SelectionError(str(error)) from None
            # Las profundidades SIMT son parámetros del simulador: la FPGA las
            # tiene fijadas en el hardware y no puede reproducir el caso.
            if (simulator_options(raw, architecture)
                    and set(backend_names) - SIMULADORES_GPU):
                if not explicit:
                    print(f"SKIP {raw.get('name', path)}: simulator_options "
                          f"requiere un simulador de GPU")
                    skipped += 1
                    continue
                raise SelectionError(
                    "simulator_options requiere --backend sim-gpu o sim-gpu-cycle")
            # Lo que se puede saber sin construir el caso se comprueba antes del build.
            reason = skip_reason_before_build(raw, architecture, backend_names, backend_versions)
            if reason:
                if explicit:
                    raise SelectionError(reason)
                print(f"SKIP {raw.get('name', path)} {reason}")
                skipped += 1
                continue
            case = load_case(path, architecture)
            # Cada backend decide si el caso cabe en su mapa; los que no
            # publican `incompatibility` aceptan todo lo que valide load_case.
            reason = None
            for name in backend_names:
                check = getattr(BACKEND_DEFINITIONS[name]["module"],
                                "incompatibility", None)
                reason = check(case, backend_versions[name]) if check else None
                if reason:
                    reason = f"[{name}]: {reason}"
                    break
            if reason:
                if explicit:
                    raise SelectionError(reason)
                print(f"SKIP {case['name']} {reason}")
                skipped += 1
                continue
            cases.append((path, case))
        except SelectionError as error:
            print(f"ERROR {path}: {error}", file=sys.stderr)
            return 2
        except (OSError, ValueError, TypeError, KeyError) as error:
            print(f"ERROR {path}: {error}", file=sys.stderr)
            unprepared += 1
    if not cases:
        print("Ningun caso se pudo preparar" if unprepared
              else "No se encontraron casos compatibles", file=sys.stderr)
        return 2

    backends = {}
    # Los de simulador se construyen desde la definición, y no con un `if` por
    # nombre: al añadir `sim-gpu-cycle` su `if` se olvidó, así que corría con
    # CERO backends y decía «1 caso, 0 fallos» sin ejecutar nada. Un verde
    # vacío es peor que un rojo.
    for name in backend_names:
        if name in SIMULADORES:
            backends[name] = BACKEND_DEFINITIONS[name]["class"](
                REPOSITORY, version=backend_versions[name])
    upload_policy = board.UploadPolicy(
        allowed=not args.no_upload, assume_yes=args.yes
    )
    port = args.port
    if port is None and any(name in BACKENDS_DE_PLACA for name in backend_names):
        port = board.detect_port()
    # Construir un backend FPGA comprueba la placa y, si hace falta y se
    # autoriza, carga el bitstream. Es el fallo más habitual del flujo con
    # hardware, así que merece un mensaje y no un volcado de pila.
    try:
        if "fpga-cpu" in backend_names:
            backends["fpga-cpu"] = FpgaCpuBackend(
                REPOSITORY,
                port=port,
                serial_timeout=args.serial_timeout,
                version=backend_versions["fpga-cpu"],
                upload_policy=upload_policy,
            )
        if "fpga-gpu" in backend_names:
            backends["fpga-gpu"] = FpgaGpuBackend(
                REPOSITORY,
                port=port,
                serial_timeout=args.serial_timeout,
                version=backend_versions["fpga-gpu"],
                upload_policy=upload_policy,
            )
        if "fpga-sys" in backend_names:
            backends["fpga-sys"] = FpgaSysBackend(
                REPOSITORY,
                port=port,
                serial_timeout=args.serial_timeout,
                version=backend_versions["fpga-sys"],
                upload_policy=upload_policy,
            )
    except (board.BoardNotConnected, board.MonitorSilent,
            board.BitstreamMismatch) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    # Sin esto, un backend que no se llegue a construir no ejecuta nada y la
    # suite informa «N caso(s), 0 fallo(s)»: un verde que no ha probado nada.
    # Paso de verdad al añadir `sim-gpu-cycle`, cuyo `if` de construcción se
    # olvidó.
    faltan = [n for n in backend_names if n not in backends]
    if faltan:
        print(f"ERROR: no se construyó ningún backend para {', '.join(faltan)}",
              file=sys.stderr)
        return 2

    failures = unprepared
    durations: list[tuple[float, str, str]] = []
    case_results: list[dict] = []
    started = time.monotonic()

    # Los backends de simulador pueden repartirse entre procesos; los de placa
    # no, porque hay una sola placa. Ver `run_cases_in_parallel`.
    simulator_names = [n for n in backends if n in SIMULADORES]
    jobs = resolve_jobs(args.jobs, len(simulator_names), len(cases), args)
    if jobs > 1:
        print(f"Ejecutando casos de simulador en paralelo con {jobs} procesos; "
              "los tiempos individuales se solapan.")
    parallel_results = (
        run_cases_in_parallel(cases, simulator_names, backend_versions, args, jobs)
        if jobs > 1 else {}
    )

    for path, case in cases:
        try:
            results = {}
            for backend_name, backend in backends.items():
                precalculado = parallel_results.get((case["name"], backend_name))
                if precalculado is not None:
                    elapsed, result, error_text = precalculado
                    if error_text is not None:
                        raise RuntimeError(error_text)
                else:
                    begun = time.monotonic()
                    result = backend.run(**backend_arguments(case, backend_name, args))
                    elapsed = time.monotonic() - begun
                durations.append((elapsed, case["name"], backend_name))
                results[backend_name] = result
                errors = compare_result(case, result, backend_name)
                # El tiempo solo se anota junto al caso cuando es alto, para no
                # ensuciar la salida de los casos rápidos.
                slow = f" ({elapsed:.1f}s)" if elapsed >= SLOW_CASE_SECONDS else ""
                video_timing = video_timing_suffix(
                    result, case, backend_name)
                case_results.append({
                    "case": case["name"], "backend": backend_name,
                    "path": str(Path(path).resolve().relative_to(REPOSITORY))
                            if Path(path).resolve().is_relative_to(REPOSITORY) else str(path),
                    "status": "fail" if errors else "pass",
                    "errors": list(errors), "seconds": round(elapsed, 2),
                    "case_sha256": folder_sha256(Path(path).parent),
                })
                if errors:
                    failures += 1
                    print(f"FAIL {case['name']} [{backend_name}]"
                          f"{slow}{video_timing}")
                    for error in errors:
                        print(f"  {error}")
                else:
                    print(f"PASS {case['name']} [{backend_name}]"
                          f"{slow}{video_timing}")
                    if args.instructions and result.get("instructions") is not None:
                        print(f"INSTRUCTIONS {case['name']} {backend_name} {result['instructions']}")

            if args.backend in ('gpu-both', 'gpu-sys-both'):
                left = results['sim-gpu']
                right = results['fpga-gpu' if args.backend == 'gpu-both' else 'fpga-sys']
                fields = case['expected']['observations']
                mismatch = any(left[field] != right[field] for field in ('halted', 'error', 'error_code', 'memory'))
                mismatch |= any(left['observations'].get(key, '<ausente>') != right['observations'].get(key, '<ausente>') for key in fields)
                if mismatch:
                    failures += 1
                    print(f"FAIL {case['name']} [diferencial GPU]: los estados observados no coinciden")
            observado = {nombre: comparable(resultado, case)
                         for nombre, resultado in results.items()}
            if args.backend in ('both', 'sys-both'):
                sim_name = 'sim-cpu' if args.backend == 'both' else 'sim-sys'
            if (args.backend in ('both', 'sys-both')
                    and observado[sim_name] != observado["fpga-cpu"]):
                failures += 1
                print(f"FAIL {case['name']} [diferencial]")
                # Decir QUE campo difiere, y no solo que algo difiere. Sin esto
                # el fallo obligaba a reproducir el caso a mano en los dos
                # backends para averiguar por donde iba la diferencia.
                simulador, fpga = observado[sim_name], observado["fpga-cpu"]
                for clave in sorted(set(simulador) | set(fpga)):
                    izquierda = simulador.get(clave, "<ausente>")
                    derecha = fpga.get(clave, "<ausente>")
                    if izquierda != derecha:
                        print(f"  {clave}: simulador={izquierda!r} fpga={derecha!r}")
        except Exception as error:
            failures += 1
            print(f"ERROR {path}: {error}", file=sys.stderr)
            case_results.append({
                "case": case["name"], "backend": args.backend, "path": str(path),
                "status": "error", "errors": [str(error)], "seconds": None,
                "case_sha256": folder_sha256(Path(path).parent),
            })

    if args.output_results_json is not None:
        payload = {
            "backend": args.backend,
            "failures": failures,
            "skipped": skipped,
            "unprepared": unprepared,
            "results": case_results,
        }
        args.output_results_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_results_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    if args.durations and durations:
        print(f"\n{min(args.durations, len(durations))} ejecución(es) más lentas:")
        for elapsed, name, backend_name in sorted(durations, reverse=True)[:args.durations]:
            print(f"  {elapsed:7.2f}s  {name} [{backend_name}]")

    total = time.monotonic() - started
    if args.output_timings_json is not None:
        payload = {
            "backend": args.backend,
            "total_seconds": total,
            "case_count": len(cases) + unprepared,
            "failures": failures,
            "skipped": skipped,
            "executions": [
                {"seconds": elapsed, "case": name, "backend": backend_name}
                for elapsed, name, backend_name in sorted(durations, reverse=True)
            ],
        }
        args.output_timings_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_timings_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"{len(cases) + unprepared} caso(s), {failures} fallo(s), "
          f"{skipped} omitido(s) por arquitectura, capacidades o selección, {total:.1f}s")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
