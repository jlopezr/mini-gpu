"""Lo que comparten TODOS los backends, de simulador y de placa."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"No se puede cargar el módulo {path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def expand_for(names) -> frozenset:
    """Expande las capacidades implicadas.

    El import va dentro para no crear una dependencia circular: `run_tests`
    importa los backends al arrancar.
    """
    from run_tests import expand_capabilities

    return expand_capabilities(names)


def capabilities_of(versions: dict, version: str) -> frozenset:
    """Lo que tiene una versión, con las implicaciones ya expandidas."""
    return expand_for(versions[version]["capabilities"])


def missing_capabilities(case: dict, available: frozenset) -> list[str]:
    """Las capacidades que el caso pide y la versión no declara."""
    return [name for name in case.get("requires", []) if name not in available]


LANES_MARKER = "$NUM_LANES"


def resolve_lanes(warp_config, lanes: int):
    """Copia de `warp_config` con el marcador "$NUM_LANES" cambiado por `lanes`.

    Un kernel de GPU no puede saber cuantas lanes tiene el warp (GETTID da
    `warp * N + lane`, y N no sale de ahi), pero GETARG le da el `arg` de su warp. Un
    caso que quiera ser independiente de N pone `"arg": "$NUM_LANES"` en
    `warps.json` y lee N con GETARG. Aqui se sustituye, y quien lo hace es el
    backend que sabe cuantas lanes hay: los simuladores y la GPU sola, el
    `warp_size` del caso; la placa, el NUM_LANES de GPU_CAPS.

    Solo cambia el valor que es EXACTAMENTE el marcador, en cualquier nivel del
    JSON. No modifica el original.
    """
    def walk(value):
        if value == LANES_MARKER:
            return lanes
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value
    return walk(warp_config)