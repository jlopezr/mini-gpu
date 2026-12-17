"""Filtro entre el `.s` del compilador y `mini-asm`: aplica pases a un `.s`."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .merge import merge_sources, split_strings
from .model import SYMBOL_RE, OptError, Unit, parse_unit, render_unit
from .passes import deadfuncs, licm, ssy
from .registry import DEFAULT_PASSES, PASSES


def strip_comments(text: str) -> str:
    """El texto sin los `;` hasta el fin de linea (los de dentro de una cadena no cuentan): una palabra de un
    comentario no es un simbolo que el fichero use."""
    lines = []
    for line in text.splitlines():
        kept = []
        for piece, is_string in split_strings(line):
            if not is_string and ";" in piece:
                kept.append(piece.split(";", 1)[0])
                break
            kept.append(piece)
        lines.append("".join(kept))
    return "\n".join(lines)


def count_instructions(unit: Unit) -> int:
    return sum(1 for line in unit.lines() if line.kind == "instr")


class Dump:
    """El texto de unas funciones tras cada pase que las cambia: `<directorio>/<funcion>/NN-pase.s`, donde NN es el
    lugar del pase en la lista (00 es la entrada)."""

    def __init__(self, directory: Path, names: list[str]):
        self.directory, self.last = directory, dict.fromkeys(names)

    def write(self, unit: Unit, step: int, label: str) -> None:
        functions = {function.name: function for function in unit.functions()}
        for name, last in self.last.items():
            function = functions.get(name)
            if function is None and last is None:
                continue
            text = ("; la funcion ya no esta (integrada o borrada)\n" if function is None
                    else "".join(line.render() + "\n" for line in function.header + function.body))
            if text == last:
                continue
            folder = self.directory / name
            if last is None:
                folder.mkdir(parents=True, exist_ok=True)
                for old in folder.glob("[0-9][0-9]-*.s"):   # los de la vez anterior
                    old.unlink()
            (folder / f"{step:02d}-{label}.s").write_text(text, encoding="utf-8")
            self.last[name] = text


def optimize(source: str, passes: list[str] | None = None, path: str = "<entrada>",
             stats: dict | None = None, dump: Dump | None = None) -> str:
    """Aplica los pases (por defecto `DEFAULT_PASSES`) a un `.s` y devuelve el nuevo."""
    passes = DEFAULT_PASSES if passes is None else passes
    stats = stats if stats is not None else {}
    unit = parse_unit(source, path)
    if dump:
        dump.write(unit, 0, "entrada")
    for step, name in enumerate(passes, 1):
        if name not in PASSES:
            raise OptError(f"pase desconocido '{name}' (--list-passes)")
        before = count_instructions(unit)
        PASSES[name][0](unit, stats)
        key = f"{name}.instrs"
        stats[key] = stats.get(key, 0) + count_instructions(unit) - before
        if dump:
            dump.write(unit, step, name)
    if "noalias" not in passes:
        PASSES["noalias"][0](unit, {})              # las marcas de `__noalias_mark` no son del ensamblador
    if "coldmarks" not in passes:
        PASSES["coldmarks"][0](unit, {})            # ni las de `__cold_mark`
    return render_unit(unit)


def print_stats(stats: dict, passes: list[str] | None) -> None:
    """Una linea por pase: instrucciones estaticas que anade (+) o quita (-) y sus contadores."""
    # Un pase puede aparecer varias veces en el pipeline (DCE limpia entre fases). Sus
    # contadores se acumulan y se muestran una sola vez.
    names = list(dict.fromkeys(DEFAULT_PASSES if passes is None else passes))
    total = 0
    for name in names:
        delta = stats.get(f"{name}.instrs", 0)
        total += delta
        extra = ", ".join(f"{k.split('.', 1)[1] if '.' in k else k}={v}" for k, v in stats.items()
                          if (k == name or k.startswith(name + ".")) and k != f"{name}.instrs")
        print(f"  {name:11s} {delta:+5d} instrucciones  {extra}", file=sys.stderr)
    print(f"  {'total':11s} {total:+5d} instrucciones (estaticas)", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Filtro entre el `.s` del compilador y `mini-asm`: aplica pases a un `.s`.")
    parser.add_argument("input", nargs="*", type=Path,
                        help=".s de entrada; con varios, se juntan en uno (en este orden) y salen como un solo .s")
    parser.add_argument("-o", "--output", type=Path, help="`.s` de salida (por defecto stdout)")
    parser.add_argument("--passes", help="pases separados por coma, en orden "
                        f"(por defecto {','.join(DEFAULT_PASSES)}; vacio = ninguno)")
    parser.add_argument("--ssy-all", action="store_true",
                        help="pase ssy: tratar todo salto condicional como divergente")
    parser.add_argument("--assume-noalias", action="store_true",
                        help="pase licm: en un kernel saca del bucle las cargas de una global que el kernel solo lee "
                             "aunque su direccion escape de la unidad o la nombre codigo ajeno (sin esto, solo las de "
                             "globales que ningun puntero puede alcanzar). Un `volatile` nunca se saca")
    parser.add_argument("--extern-refs", action="append", default=[], type=Path, metavar="FICHERO",
                        help="fichero ensamblado aparte (arranque, runtime...): los simbolos que nombra no se dan por "
                             "privados de la unidad (se puede repetir)")
    parser.add_argument("--whole-program", action="store_true",
                        help="los .s de entrada y los --extern-refs (al menos el arranque, que llama a main) son todo "
                             "el programa: el pase deadfuncs borra las funciones que no nombra nadie, ni la unidad ni "
                             "esos ficheros, y no es un kernel. Sin esto no se borra ninguna")
    parser.add_argument("--stats", action="store_true", help="resumen de lo que hizo cada pase")
    parser.add_argument("--list-passes", action="store_true")
    parser.add_argument("--dump", default=os.environ.get("MINI_OPT_DUMP", ""), metavar="FUNCION[,FUNCION]",
                        help="guarda esas funciones tras cada pase que las cambia, en dump/<funcion>/ junto a la "
                             "salida (tambien con MINI_OPT_DUMP=...)")
    args = parser.parse_args(argv)
    if args.list_passes:
        for name, (_, doc) in PASSES.items():
            print(f"{name:12s} {doc}")
        return 0
    if not args.input:
        parser.error("hace falta un .s de entrada")
    passes = None if args.passes is None else [p for p in args.passes.split(",") if p]
    ssy.SSY_ALL = args.ssy_all
    licm.NOALIAS = args.assume_noalias
    if args.whole_program and not args.extern_refs:
        parser.error("--whole-program necesita --extern-refs: al menos el arranque, que llama a main")
    deadfuncs.WHOLE_PROGRAM = args.whole_program
    stats: dict = {}
    try:
        foreign = [path.read_text(encoding="utf-8") for path in args.extern_refs]
        licm.EXTERNAL = frozenset(name for text in foreign for name in SYMBOL_RE.findall(strip_comments(text)))
        deadfuncs.EXTERNAL = frozenset(name for text in foreign for name in deadfuncs.external_names(text))
        source = merge_sources([(str(path), path.read_text(encoding="utf-8")) for path in args.input])
        names = [name for name in args.dump.split(",") if name]
        dump = Dump((args.output.parent if args.output else Path(".")) / "dump", names) if names else None
        text = optimize(source, passes, ", ".join(map(str, args.input)), stats, dump)
    except OptError as error:
        print(f"mini-opt: {error}", file=sys.stderr)
        return 1
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    if args.stats:
        print_stats(stats, passes)
    return 0
