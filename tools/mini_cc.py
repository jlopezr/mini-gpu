"""Compila un programa en C con CPU y GPU a una imagen para el simulador (y la placa).

    mini-cc programa.c [otro.c|otro.s|otro.inc ...] [-o salida.bin] [--output-dir DIR] [-I DIR]...
                       [-D NOMBRE[=VALOR]]... [--data ETIQUETA=FICHERO]... [-p PROTOTIPO [--load] [--no-run]]

Se compila lo que se pide y nada mas. Cada .c pasa por mini-lcc --no-crt; luego una sola llamada a mini-opt con
todos los .s, que los junta en `<programa>.opt.s` y optimiza el programa entero (intrinsecos, kernels...). Los demas
ficheros (.s, .asm, .inc: el runtime de la GPU `runtime/src/gpu_runtime.inc` y `bench.inc`, ensamblador a mano) no
se optimizan: se `.include`n tal cual detras del codigo, en el orden de la linea de ordenes, y sus simbolos cuentan
como usados desde fuera. `gpu.c` (que lleva `gpu_launch` y la pila de los kernels, `__gpu_stack`) y `string.c` (la biblioteca C minima,
`runtime/src/string.c`) son .c como los demas: se piden.
Los `static` de cada unidad pasan a `<nombre>.<unidad>` (`scope_statics`): dos unidades pueden tener el mismo.
-D define una macro en todas las unidades; mini-lcc ya define __LCC__ y __MINIGPU__.
Lo unico que se pone solo es el arranque (runtime/src/crt0.s), primero, cuando hay algun .c. Todo se ensambla con
mini-asm y queda en `--output-dir`.
Con -p PROTOTIPO: el runtime que lanza con RUN (la 36 no tiene WARP_START) y los ciclos de CPU reales en
`bench_now()`; la salida se llama `<nombre>_board.bin`.
--data pega un fichero binario tras el codigo, con `.incbin`, bajo una etiqueta que el C declara con
`extern unsigned etiqueta[]`. Quien lo genera es quien llama, no esta herramienta.
--load (necesita -p) sube la imagen a la placa de ese prototipo con la misma carga que
`board-load`: no comprueba el bitstream. --no-run la carga sin arrancarla.
Necesita u.lcc/build/rcc y un preprocesador de C (MSVC en Windows: lo busca mini-lcc).
"""
from __future__ import annotations

import argparse
import re
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(ROOT / "1.isa"))
sys.path.insert(0, str(TOOLS))
from msvc_env import ensure_msvc_environment  # noqa: E402
from mini_asm import assemble_bytes, write_hex  # noqa: E402
from runtime_dirs import ASM_INCLUDE_DIRS, C_INCLUDE_DIRS, SRC  # noqa: E402

CRT0 = SRC / "crt0.s"
GPU_C = SRC / "gpu.c"
# El runtime de la GPU, para quien llama desde Python: se pasa en `sources` como cualquier otro fichero.
GPU_RUNTIME = (GPU_C, SRC / "gpu_runtime.inc", SRC / "bench.inc")
INCLUDE_DIRS = ASM_INCLUDE_DIRS                 # para ensamblar: runtime/include y runtime/src
DEFAULT_OUTDIR = ROOT / "_build" / "c"


class BuildError(RuntimeError):
    pass


def run(*command: str, report: bool = False) -> None:
    done = subprocess.run([sys.executable, *map(str, command)], capture_output=True, text=True)
    if done.returncode != 0:
        raise BuildError(f"{' '.join(map(str, command))}\n{done.stdout}{done.stderr}")
    if report:
        sys.stderr.write(done.stderr)


def unit_names(units: list[Path]) -> dict[Path, str]:
    """Nombre unico de cada unidad: el del fichero, o con carpetas delante si otro `.c` se llama igual.

    Los proyectos grandes repiten nombres en carpetas distintas (`frame/frame_terrain.c` y
    `supersight/frame_terrain.c`, o `math/math.c` y el `math.c` del runtime). Solo las unidades repetidas
    llevan prefijo, asi que los programas de siempre mantienen los nombres de sus intermedios."""
    names = {unit: unit.stem for unit in units}
    pending = [unit for unit in units if sum(other.stem == unit.stem for other in units) > 1]
    depth = 1
    while pending and depth < 64:
        for unit in pending:
            names[unit] = re.sub(r"[^A-Za-z0-9_]", "_", "_".join((*unit.parts[-depth - 1:-1], unit.stem)))
        taken = [names[unit] for unit in units]
        pending = [unit for unit in pending if taken.count(names[unit]) > 1]
        depth += 1
    return names


def lower_c(source: Path, outdir: Path, includes: tuple[Path, ...] = (), defines: tuple[str, ...] = (),
            fp32: bool = False, name: str | None = None) -> Path:
    """C -> .s sin arranque. `fp32`: float con FADD/FSUB/FMUL/FDIV (mini-lcc --fp32).

    `name`: nombre del intermedio y de la unidad (por defecto el del fichero)."""
    outdir.mkdir(parents=True, exist_ok=True)
    plain = outdir / f"{name or source.stem}.s"
    flags = [arg for folder in (*C_INCLUDE_DIRS, *includes) for arg in ("-I", folder)]
    flags += [arg for define in defines for arg in ("-D", define)]
    run(TOOLS / "mini-lcc", source, "--no-crt", *(["--fp32"] if fp32 else []), *flags, "-o", plain)
    scope_statics(plain)
    return plain


SYMBOL_RE = re.compile(r"[A-Za-z_.$@][A-Za-z0-9_.$@]*")
LABEL_RE = re.compile(r"^\s*([A-Za-z_.$@][A-Za-z0-9_.$@]*):")
COMMON_RE = re.compile(r"^\s*\.(?:l?comm)\s+([A-Za-z_.$@][A-Za-z0-9_.$@]*)", re.IGNORECASE)
COMPILER_LOCAL_RE = re.compile(r"^L\.\d+$")
MINIOPT_NAME_RE = re.compile(r"^(\s*@miniopt\s+(?:volatile|const|inline)\s+)(\S+\s*)$")


def scope_statics(plain: Path) -> None:
    """Los `static` de C de una unidad pasan a `<nombre>.<unidad>`.

    El ensamblador junta los `.s` con `.include` y solo hace privadas de cada fichero las `L.n` de lcc: dos
    unidades con un `static` del mismo nombre (`min2`, `weight`...) chocarian, o en el caso de un `.comm`, se
    fundirian sin aviso. En C, lo que lcc no marca con `.globl` es `static`, y por tanto de la unidad: se le pone
    el nombre de la unidad, que es unico (`build` lo comprueba). El ensamblador escrito a mano no pasa por aqui:
    alli una etiqueta sin `.globl` si se usa desde otros ficheros."""
    lines = plain.read_text(encoding="utf-8").splitlines()
    exported, defined = set(), set()
    for line in lines:
        code = line.split(";", 1)[0]
        words = code.split()
        if len(words) >= 2 and words[0].lower() in (".globl", ".global"):
            exported.update(name.strip() for name in " ".join(words[1:]).split(","))
        match = LABEL_RE.match(code) or COMMON_RE.match(code)
        if match and not COMPILER_LOCAL_RE.match(match.group(1)):
            defined.add(match.group(1))
    private = defined - exported
    if not private:
        return
    tag = re.sub(r"[^A-Za-z0-9_]", "_", plain.stem)

    def rename(text: str) -> str:
        return SYMBOL_RE.sub(lambda m: f"{m.group(0)}.{tag}" if m.group(0) in private else m.group(0), text)

    out = []
    for line in lines:
        code, sep, comment = line.partition(";")
        fact = MINIOPT_NAME_RE.match(comment) if not code.strip() else None
        if fact:                                        # la marca nombra el simbolo: se renombra con el
            comment = fact.group(1) + rename(fact.group(2))
        label = LABEL_RE.match(code)
        head = ""
        if label:                                       # `nombre:` y lo que siga en la linea
            head, code = rename(code[:label.end()]), code[label.end():]
        stripped = code.lstrip()
        if stripped:                                    # la instruccion o directiva no se toca; sus operandos si
            word = stripped.split(None, 1)[0]
            start = len(code) - len(stripped) + len(word)
            code = code[:start] + rename(code[start:])
        out.append(head + code + sep + comment)
    plain.write_text("\n".join(out) + "\n", encoding="utf-8")


def share_runtime(plains: list[Path]) -> None:
    """Una sola copia del runtime del compilador entre todas las unidades.

    mini-lcc pega al final de cada `.s` las rutinas de runtime que usa (soft-float, 64 bits...) con `.globl`:
    con dos unidades que usan `float`, `__mulsf3` quedaria definido dos veces. Se queda la primera definicion;
    en las demas unidades la etiqueta pasa a `<nombre>.dup.<unidad>`, sin `.globl`, y las llamadas de esa
    unidad van a la primera. La copia ya no la nombra nadie y `mini-opt --whole-program` la borra. Solo los
    nombres que empiezan por `__`, reservados a la implementacion en C: dos unidades con la misma funcion de
    usuario siguen siendo un error del ensamblador."""
    seen: set[str] = set()
    for plain in plains:
        lines = plain.read_text(encoding="utf-8").splitlines()
        exported = set()
        for line in lines:
            words = line.split(";", 1)[0].split()
            if len(words) >= 2 and words[0].lower() in (".globl", ".global"):
                exported.update(name.strip() for name in " ".join(words[1:]).split(","))
        runtime = {name for name in exported if name.startswith("__")}
        repeated = runtime & seen
        seen |= runtime
        if not repeated:
            continue
        tag = re.sub(r"[^A-Za-z0-9_]", "_", plain.stem)
        out = []
        for line in lines:
            code = line.split(";", 1)[0]
            words = code.split()
            if len(words) >= 2 and words[0].lower() in (".globl", ".global"):
                names = [name.strip() for name in " ".join(words[1:]).split(",")]
                kept = [name for name in names if name not in repeated]
                if kept:
                    out.append(f"{words[0]} {', '.join(kept)}")
                continue
            label = LABEL_RE.match(code)
            if label and label.group(1) in repeated:
                line = line.replace(f"{label.group(1)}:", f"{label.group(1)}.dup.{tag}:", 1)
            out.append(line)
        plain.write_text("\n".join(out) + "\n", encoding="utf-8")


def optimize_s(plains: list[Path], foreign: list[Path], optimized: Path,
               stats: bool = False) -> Path:
    """Los .s de todas las unidades -> un solo .s con los pases de mini-opt, que los junta antes de optimizar.
    `foreign`: lo que se ensambla aparte y puede nombrar sus simbolos (el arranque, el runtime): un simbolo que
    nombran no se da por privado del programa, y las funciones que ninguna de esas raices alcanza se borran."""
    passes = os.environ.get("MINI_OPT_PASSES")       # para comparar (opt_stats.py); por defecto, todos
    # por defecto, mini-opt solo saca de un bucle la carga de una global que ningun puntero puede alcanzar. Con
    # MINI_OPT_NOALIAS=1 basta que el kernel no la escriba (--assume-noalias), aunque su direccion escape
    noalias = ["--assume-noalias"] if os.environ.get("MINI_OPT_NOALIAS") == "1" else []
    refs = [arg for path in foreign for arg in ("--extern-refs", path)]
    run(TOOLS / "mini-opt", *plains, "-o", optimized, "--whole-program", *noalias, *refs,
        *(["--passes", passes] if passes is not None else []),
        *(["--stats"] if stats else []), report=stats)
    return optimized


def image_name(program: Path, board: bool = False) -> str:
    return program.stem + ("_board" if board else "")


def wrapper_path(program: Path, board: bool = False, outdir: Path | None = None) -> Path:
    """El .asm que une el arranque, el programa y los ficheros a mano: lo que `build` ensambla."""
    return (outdir or DEFAULT_OUTDIR) / f"{image_name(program, board)}.asm"


def expand_far_calls(path: Path) -> None:
    """Lower direct calls to an address load plus JALR.

    JAL has a signed 16-bit word displacement.  Large freestanding images
    (such as Doom with an embedded IWAD) can exceed it; R14/R15 are volatile
    according to the MiniISA ABI and are safe call-site scratch registers.
    """
    pattern = re.compile(r"^(\s*)JAL\s+(R\d+),\s*([A-Za-z_.$][\w.$]*)\s*(;.*)?$")
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        match = pattern.match(line.rstrip("\n"))
        if not match:
            lines.append(line)
            continue
        indent, link, target, comment = match.groups()
        scratch = "R14" if link == "R15" else "R15"
        suffix = comment or ""
        lines.extend((f"{indent}LI {scratch}, {target}\n",
                      f"{indent}JALR {link}, {scratch}, 0{suffix}\n"))
    path.write_text("".join(lines), encoding="utf-8")


def build(program: Path, output: Path | None = None, board: bool = False,
          outdir: Path | None = None, includes: tuple[Path, ...] = (),
          data: tuple[tuple[str, Path], ...] = (), sources: tuple[Path, ...] = (),
          defines: tuple[str, ...] = (), fp32: bool = False,
          far_calls: bool = False, opt_stats: bool = False, base: int = 0, stack: int = 0) -> Path:
    """`data`: (etiqueta, fichero) de cada binario que se pega tras el codigo. `program` da el nombre a la
    imagen y suele llevar `main`. `sources`: el resto de ficheros, en orden: los .c se compilan y optimizan
    juntos, los demas (.s, .asm, .inc) se incluyen sin tocar tras el codigo. Con algun .c se pone el arranque.
    `stack`: bytes de pila (multiplo de 4); 0 deja el `CRT_STACK_SIZE` de crt0.s (8 KiB)."""
    if stack and (stack < 0 or stack % 4):
        raise BuildError(f"--stack debe ser un multiplo de 4 positivo, no {stack}")
    program = program.resolve()
    outdir = (outdir or DEFAULT_OUTDIR).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    output = output or outdir / f"{image_name(program, board)}.bin"
    files = (program, *map(Path.resolve, sources))
    units = [path for path in files if path.suffix == ".c"]
    by_hand = [path for path in files if path.suffix != ".c"]
    names = unit_names(units)             # cada unidad deja <nombre>.s en outdir: no pueden repetirse
    if len(set(names.values())) != len(units):
        raise BuildError(f"la misma unidad dos veces: {', '.join(map(str, units))}")
    startup = [CRT0] if units else []
    compiled = []
    if units:
        # Cada unidad es un proceso aparte (cl + rcc): en paralelo. En Windows el entorno de MSVC se carga
        # aqui una vez; los mini-lcc hijos lo heredan en vez de lanzar vcvars32 cada uno (~1 s).
        if sys.platform == "win32":
            ensure_msvc_environment()
        with ThreadPoolExecutor(max_workers=min(len(units), os.cpu_count() or 1)) as pool:
            plains = list(pool.map(lambda unit: lower_c(unit, outdir, includes, defines, fp32, names[unit]),
                                   units))
        share_runtime(plains)
        optimized = optimize_s(plains, startup + by_hand, outdir / f"{program.stem}.opt.s",
                               opt_stats)
        if far_calls:
            expand_far_calls(optimized)
        compiled = [optimized]
    blobs = "".join(
        f'.align 4\n{label}:\n.incbin "{Path(path).resolve().as_posix()}"\n{label}_end:\n'
        for label, path in data
    )
    wrapper = wrapper_path(program, board, outdir)
    wrapper.write_text(
        "; generado por mini-cc\n" + (".define BOARD\n" if board else "")
        + "".join(f".define {name}\n" for name in defines if name.isidentifier())   # los -D sin valor tambien valen para .ifdef
        # La pila la reserva crt0.s con CRT_STACK_SIZE; si ya viene definida, crt0.s no pone la suya.
        + (f".define CRT_STACK_CUSTOM\n.equ CRT_STACK_SIZE, {stack}\n" if stack else "")
        + "".join(f'.include "{path.as_posix()}"\n' for path in (*startup, *compiled, *by_hand)) + blobs,
        encoding="utf-8")
    image = assemble_bytes(wrapper.read_text(encoding="utf-8"), wrapper.parent, wrapper.name,
                           INCLUDE_DIRS, base=base)
    output.write_bytes(image)
    write_hex(image, output.with_suffix(".hex"))
    return output


def parse_data(text: str) -> tuple[str, Path]:
    label, separator, path = text.partition("=")
    if not separator or not label.isidentifier() or not path:
        raise argparse.ArgumentTypeError(f"--data espera ETIQUETA=FICHERO, no {text!r}")
    return label, Path(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("program", type=Path, help="el .c con main y los kernels (da el nombre a la imagen)")
    parser.add_argument("sources", nargs="*", type=Path, metavar="otro",
                        help=".c (se compilan y optimizan con el programa) o .s/.asm/.inc (se incluyen sin tocar, "
                             "detras del codigo y en este orden)")
    parser.add_argument("-o", "--output", type=Path)
    parser.add_argument("--output-dir", type=Path, help=f"carpeta de los intermedios (por defecto {DEFAULT_OUTDIR})")
    parser.add_argument("-I", dest="includes", action="append", type=Path, default=[], metavar="DIR",
                        help="carpeta extra para #include (repetible); runtime/include va siempre")
    parser.add_argument("-D", dest="defines", action="append", default=[], metavar="NOMBRE[=VALOR]",
                        help="define una macro en todas las unidades (repetible)")
    parser.add_argument("--data", action="append", type=parse_data, default=[], metavar="ETIQUETA=FICHERO",
                        help="pega un binario tras el codigo con esa etiqueta (repetible)")
    parser.add_argument("-p", "--prototype", metavar="PROTOTIPO",
                        help="compila para la placa de este prototipo (RUN y ciclos reales)")
    parser.add_argument("--load", action="store_true",
                        help="sube la imagen a la placa de -p tras compilar")
    parser.add_argument("--no-run", action="store_true", help="con --load, la carga pero no la arranca")
    parser.add_argument("--fp32", action="store_true",
                        help="float con FADD/FSUB/FMUL/FDIV (capability fp32, solo la 38) en vez de softfloat")
    parser.add_argument("--far-calls", action="store_true",
                        help="fuerza LI+JALR en todas las llamadas directas; normalmente innecesario, "
                             "porque el ensamblador alarga solo los JAL fuera de ±128 KiB "
                             "(salvo en modo reubicable, donde no relaja)")
    parser.add_argument("--stack", type=lambda text: int(text, 0), default=0, metavar="BYTES",
                        help="tamano de la pila (multiplo de 4); por defecto 8192. La pila va en el .bss del "
                             "programa, que se carga con el resto: cada KiB mas son 1 KiB mas de imagen")
    parser.add_argument("--opt-stats", action="store_true",
                        help="muestra las instrucciones que añade o elimina cada pase de mini-opt")
    parser.add_argument("--base", type=lambda text: int(text, 0), default=0, metavar="DIRECCION",
                        help="direccion a la que se cargara la imagen (multiplo de 4096), p. ej. 0x01F00000. "
                             "No se puede subir con --load: la carga siempre es en 0")
    args = parser.parse_args(argv)
    if args.load and args.prototype is None:
        parser.error("--load necesita -p/--prototype")
    if args.load and args.base:
        parser.error("--load carga en 0: no se combina con --base")
    board = args.prototype is not None
    try:
        out = build(args.program, args.output, board, args.output_dir, tuple(args.includes), tuple(args.data),
                    tuple(args.sources), tuple(args.defines), args.fp32, args.far_calls, args.opt_stats, args.base, args.stack)
    except BuildError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"{out} ({out.stat().st_size} bytes)")
    if not args.load:
        return 0
    sys.path.insert(0, str(TOOLS))
    import run_board
    return run_board.main_load(["-p", args.prototype, "--program", str(out)] + (["--no-run"] if args.no_run else []))


if __name__ == "__main__":
    raise SystemExit(main())
