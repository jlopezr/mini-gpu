"""El registro de pases (`@register_pass`) y el orden por defecto."""
from __future__ import annotations

from collections.abc import Callable

from .model import Unit

# Un pase recibe la unidad (la modifica) y el diccionario de contadores de `--stats`.
Pass = Callable[[Unit, dict], None]

PASSES: dict[str, tuple[Pass, str]] = {}

# El orden importa. Cada pasada describe lo que hace en su `@register_pass`; aqui, por que va donde va. `dce`,
# `copyprop` y compania se repiten para limpiar lo que deja la fase anterior.
DEFAULT_PASSES = [
    # --- Integrar lo marcado con `#pragma miniopt inline` ----------------------------------------------------
    "forceinline",      # la primera: las demas optimizan el cuerpo ya en su sitio
    "deadfuncs",        # (--whole-program) antes de todo: que `licm` y demas no vean las direcciones y las
                        # escrituras del codigo muerto
    # --- Kernels de GPU --------------------------------------------------------------------------------------
    "intrinsics",
    "kernelcalls",      # expande las llamadas de los kernels antes de que `kernels` los prepare
    "kernels",
    "stackslots",       # deja copias; las propagaciones de detras las quitan
    # --- Limpiar lo que sale de lcc --------------------------------------------------------------------------
    "jumps", "boolean",
    "forward", "deadstores",
    "romconst", "constprop", "dce",
    "copyprop", "dce", "retarget",
    "branches", "unreachable",      # las propagaciones descubren branches constantes
    "argblock", "dce",
    # --- No repetir cuentas y sacarlas de los bucles ---------------------------------------------------------
    "cse", "copyprop", "dce",       # antes de `strength` y `licm`, que ven asi cada direccion calculada una vez
    "strength", "dce",
    "licm", "dce",                  # se queda primero con los registros que necesita...
    "strength", "dce",
    "noalias",
    # --- Accesos, marcos y funciones pequenas ----------------------------------------------------------------
    "sharebase",                    # ...y `sharebase` usa los restantes
    "deadstores", "deadsaves",
    "inline",                       # cuando las hojas ya no tienen marco (`deadsaves`)
    # --- Reparto de registros --------------------------------------------------------------------------------
    "stackslots",       # en las funciones que se han quedado sin llamadas, los guardados pasan a copias...
    "leafregs",         # ...y a los R16..R29 se les da el registro de la copia
    "promote",
    "copyprop", "dce",
    "licmkept",         # con los R16..R29 que hayan sobrado
    "retarget", "dce", "copyprop", "dce",
    # --- Remate ----------------------------------------------------------------------------------------------
    "jumps", "unreachable",
    "deadsaves",
    "tailcalls", "unreachable",
    "deadfuncs",        # otra vez: cuando ya no quedan las llamadas que sobraban (`inline` las quita)
    "invert",
    "ssy",              # ve el CFG definitivo
    "lanestack",        # comprueba los marcos definitivos
    "coldmarks",
    "marks",            # detras de todo: una etiqueta parte un bloque
]


def register_pass(name: str, doc: str) -> Callable[[Pass], Pass]:
    def wrap(fn: Pass) -> Pass:
        PASSES[name] = (fn, doc)
        return fn
    return wrap
