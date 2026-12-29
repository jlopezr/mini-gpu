"""Boot libtcc on MiniCPU and execute the ELF object it emits."""
from argparse import ArgumentParser
from pathlib import Path
import runpy
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
TCC = ROOT / "u.tcc"
LCC = ROOT / "u.lcc"
RECORD_SIZE = 8 + 256 + 65536


def compiler_headers():
    headers = [TCC / f"include/{name}" for name in ("tccdefs.h", "stdarg.h")]
    headers += [LCC / f"include/mini/none/{name}" for name in ("mini_ext.h", "mini_rop.h")]
    return [(path.name, path.read_bytes()) for path in headers]


def input_image(cases, headers=()):
    files = [*cases, *headers]
    index = bytearray(struct.pack("<II", len(files), len(cases)))
    content = bytearray()
    data_start = len(index) + 72 * len(files)
    for name, data in files:
        encoded = name.encode("ascii")
        if len(encoded) >= 64:
            raise ValueError(f"VFS filename too long: {name}")
        index += struct.pack("<64sII", encoded, data_start + len(content), len(data))
        content += data
    image = index + content
    return image + bytes(-len(image) % 4)


def run(*args, **kwargs):
    return subprocess.run([str(arg) for arg in args], cwd=ROOT, check=True, **kwargs)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path, help="host MiniISA cross compiler")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "_build/mini-libtcc")
    parser.add_argument("--suite", action="store_true", help="compile and run the shared testsuite")
    parser.add_argument("--from", dest="start", type=int, default=1)
    parser.add_argument("--through", type=int, default=185)
    parser.add_argument("--sim-python", default=sys.executable, help="Python interpreter for sim-cpu")
    parser.add_argument("--batch-size", type=int, default=24)
    parser.add_argument("--pc-root", type=Path, help="stage sources and write ELF files through /pc")
    args = parser.parse_args()
    if not 1 <= args.start <= args.through <= 185 or not 1 <= args.batch_size <= 185:
        parser.error("invalid case range or batch size")
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    pc_root = args.pc_root.resolve() if args.pc_root else None

    compiler = args.compiler.resolve()
    includes = (TCC, TCC / "include", RUNTIME / "include", RUNTIME / "src",
                LCC / "include/mini/none")
    flags = ["-nostdinc", "-fno-asynchronous-unwind-tables", "-DMINI_STDIO_FS",
             "-DTCC_TARGET_MINI", "-DCONFIG_TCC_STATIC", "-DCONFIG_TCC_SEMLOCK=0",
             *(f"-I{path}" for path in includes)]
    modules = ("errno", "math", "stdio", "stdlib", "string", "strto", "time", "vfs", "vfs_fd")
    if pc_root:
        flags.append("-DMINI_LIBTCC_PC")
        modules += ("vfs_pc",)
    sources = [ROOT / "t.tests/mini-libtcc-boot.c", TCC / "libtcc.c",
               TCC / "lib/mini-int64.c", TCC / "lib/mini-intfloat.c",
               *(RUNTIME / "src" / f"{name}.c" for name in modules)]
    objects = []
    for source in sources:
        obj = out / f"{source.stem}.o"
        run(compiler, *flags, "-c", source, "-o", obj)
        objects.append(obj)
    linked = out / "boot.o"
    run(compiler, "-nostdlib", "-fno-asynchronous-unwind-tables", "-r", *objects, "-o", linked)

    bridge = runpy.run_path(str(ROOT / "t.tests/run-mini-tcc-smoke.py"))
    suite = runpy.run_path(str(LCC / "run-mini-tst.py"))
    isa = suite["load_module"]("mini_asm_for_libtcc", suite["ASM"]).isa

    def assemble(obj, image):
        source = image.with_suffix(".asm")
        assembly = bridge["smoke_assembly"](obj.read_bytes(), {}, isa)
        source.write_text(assembly, encoding="ascii")
        run(sys.executable, ROOT / "tools/mini-asm", source,
            "-I", RUNTIME / "src", "-I", TCC / "lib", "-o", image)

    def simulate(image, *options):
        result = subprocess.run([args.sim_python, str(ROOT / "tools/sim-cpu"), str(image),
                                 *map(str, options)], cwd=ROOT, text=True, capture_output=True)
        if result.returncode:
            raise SystemExit(f"{image.name}: sim-cpu failed\n{result.stdout}{result.stderr}")
        if "R01 = 0x0000002A (42)" not in result.stdout.splitlines():
            raise SystemExit(f"{image.name}: expected 42 in R1\n{result.stdout}{result.stderr}")
        return result.stdout.splitlines()[0]

    boot = out / "boot.bin"
    assemble(linked, boot)
    if args.suite:
        cases = []
        for number in range(args.start, args.through + 1):
            source, = (LCC / "mini-tst").glob(f"{number:02}_*.c")
            cases.append((source.name, source.read_bytes()))
        native_dir = out / "native-objects"
        native_dir.mkdir(exist_ok=True)
    else:
        cases = [("result.c", b"int main(void) { return 42; }\n")]
        native_dir = out
    headers = compiler_headers()
    if pc_root:
        pc_root.mkdir(parents=True, exist_ok=True)
        native_dir = pc_root / "resultados"
        native_dir.mkdir(exist_ok=True)
        for name, data in (*cases, *headers):
            source = pc_root / name
            if not source.exists() or source.read_bytes() != data:
                source.write_bytes(data)
    compiled = 0
    compile_failures = []
    for start in range(0, len(cases), args.batch_size):
        batch = cases[start:start + args.batch_size]
        inputs = out / "input-volume.bin"
        dump = out / "output-memory.bin"
        serial_options = []
        if pc_root:
            inputs.write_bytes(input_image([(name, b"") for name, _ in batch]))
            serial_options = ["--serial-fs", pc_root]
        else:
            inputs.write_bytes(input_image(batch, headers))
        print(f"Compiling {batch[0][0]} through {batch[-1][0]} on MiniCPU", flush=True)
        summary = simulate(boot, "--load", "0x01800000", inputs, "--dump", "0x00400000",
                           RECORD_SIZE * len(batch), dump, "--run-limit", 60_000_000 * len(batch),
                           *serial_options)
        print(summary, flush=True)
        memory = dump.read_bytes()
        for index, (name, _) in enumerate(batch):
            offset = index * RECORD_SIZE
            size, status, diagnostic = struct.unpack_from("<II256s", memory, offset)
            obj = native_dir / Path(name).with_suffix(".o")
            begin = offset + 264
            if pc_root:
                data = obj.read_bytes() if obj.is_file() else b""
            else:
                data = memory[begin:begin + size] if 0 < size <= 65536 else b""
            if status or not data.startswith(b"\x7fELF"):
                if not pc_root:
                    obj.unlink(missing_ok=True)
                message = diagnostic.split(b"\0", 1)[0].decode("utf-8", errors="replace")
                failure = f"FAIL {name} [native compile, status={status}, size={size}] {message}"
                compile_failures.append(failure)
                print(failure, flush=True)
                continue
            if not pc_root:
                obj.write_bytes(data)
            compiled += 1
    print(f"MiniCPU compiled {compiled}/{len(cases)} cases to ELF", flush=True)
    if args.suite:
        command = [sys.executable, str(ROOT / "t.tests/run-mini-tcc-smoke.py"), str(compiler),
                   "--objects-dir", str(native_dir), "--from", str(args.start),
                   "--through", str(args.through)]
        if pc_root:
            result = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
            print(result.stdout, end="")
            report = native_dir / f"informe-{args.start:03}-{args.through:03}.txt"
            statuses = [line for line in result.stdout.splitlines()
                        if line.startswith(("PASS ", "FAIL ")) or "caso(s)," in line]
            report.write_text("\n".join([f"Compilados en MiniCPU: {compiled}/{len(cases)}",
                                         *compile_failures, *statuses]) + "\n", encoding="utf-8")
            if result.returncode:
                raise SystemExit(result.returncode)
        else:
            run(*command)
    elif compiled == 1:
        image = out / "result.bin"
        assemble(native_dir / "result.o", image)
        print(simulate(image))
    if compiled != len(cases):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
