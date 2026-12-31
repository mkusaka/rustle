"""Check freestanding AArch64 and RV64 split-DWARF units and DWP indexes."""
from itertools import product
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
TARGETS = runpy.run_path(str(HERE / "probe-bare-asm.py"))["TARGETS"]
SOURCE = b"#![no_main]\n" + runpy.run_path(str(HERE / "target-matrix.py"))["SOURCE"]
IDS = runpy.run_path(str(HERE / "test-aarch64-dwarf.py"))["IDS"]


def check(compiler, plugin, target, full):
    arm = target.startswith("aarch64")
    arch = "aarch64" if arm else "riscv64"
    prefix = arch + "-linux-gnu-"
    runner = ["qemu-" + arch]
    rv_gc = target.startswith("riscv64gc")
    rv_im = target.startswith("riscv64im-")
    asm = [] if arm else ["-march=rv64gc", "-mabi=lp64d"]
    if not arm and not rv_gc:
        asm = ["-march=rv64im", "-mabi=lp64"]
        runner += ["-cpu", "sifive-e51" + (",a=false,c=false" if rv_im else "")]
    entry = ("mov x0, #23; bl rustle_identity; sub x0, x0, #23; mov x8, #93; svc #0" if arm else
             "li a0, 23; call rustle_identity; addi a0, a0, -23; li a7, 93; ecall")
    cases = product(range(2, 6), ("unpacked", "packed"), ("split", "single")) if full else (
        (2, "packed", "split"), (3, "unpacked", "single"),
        (4, "unpacked", "split"), (5, "packed", "single"))
    for version, mode, kind in cases:
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)

            def run(*args, source=None):
                return subprocess.check_output(args, cwd=work, text=True, input=source, timeout=120,
                                               env=dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C",
                                                        DEBUGINFOD_URLS=""))

            run(prefix + "as", *asm, "-o", "entry.o", "-", source=f".text\n.globl _start\n_start: {entry}\n")
            (work / "probe.rs").write_bytes(SOURCE)
            run(compiler, f"-Zcodegen-backend={plugin}", "--target=" + target, "-Cpanic=abort",
                "-Clinker=" + prefix + "ld", "-Clinker-flavor=ld", "-Crelocation-model=static",
                "-Clink-arg=-static", "-Clink-arg=entry.o", "-Clink-arg=--no-relax", "-g",
                "-Zunstable-options", f"-Cdwarf-version={version}", "-Csplit-debuginfo=" + mode,
                "-Zsplit-dwarf-kind=" + kind, "probe.rs", "-o", "probe")
            run(*runner, "./probe")
            skeleton = run(prefix + "readelf", "-wN", "-wi", "--dwarf-depth=1", "probe")
            ids = sorted(int(i, 16) for i in IDS.findall(skeleton))
            addr = "DW_AT_GNU_addr_base" if version < 5 else "DW_AT_addr_base"
            if not ids or len(ids) != len(set(ids)) or 0 in ids or addr not in skeleton:
                raise SystemExit(f"{target} invalid DWARF {version} skeleton")
            if mode == "packed":
                run(prefix + "objcopy", "--dump-section=.debug_cu_index=index", "probe.dwp", "copy.dwp")
                data = (work / "index").read_bytes()
                fmt, _, count, slots = struct.unpack_from("<4I", data)
                units = sorted(filter(None, struct.unpack_from(f"<{slots}Q", data, 16)))
                if fmt != (2 if version < 5 else 5) or count != len(ids) or units != ids:
                    raise SystemExit(f"{target} invalid DWP index {version}/{kind}")
            else:
                units = []
                if kind == "split":
                    # Indexed addresses live in the skeleton, not in the
                    # standalone .dwo. Provide them to readelf on a copy.
                    run(prefix + "objcopy", "--dump-section=.debug_addr=addr", "probe", "copy.elf")
                    if not (work / "addr").stat().st_size:
                        raise SystemExit(f"{target} empty skeleton address table")
                for path in work.glob("*.dwo" if kind == "split" else "*.o"):
                    if path.name == "entry.o":
                        continue
                    data = path.read_bytes()
                    expected = 5 if rv_gc else int(not rv_im)
                    if (data[:6] != b"\x7fELF\x02\x01" or data[18] != (183 if arm else 243)
                            or (not arm and data[48] & 15 != expected)):
                        raise SystemExit(f"{target} wrong split ABI {path.name}")
                    if kind == "split":
                        run(prefix + "objcopy", "--add-section=.debug_addr=addr", path, "with-addr.debug")
                        path = work / "with-addr.debug"
                    info = run(prefix + "readelf", "-wN", "-wi", path)
                    if ".debug_info.dwo" in info:
                        units.append(info.split(".debug_info.dwo", 1)[1].split("Contents of the ", 1)[0])
                body = "\n".join(units)
                if sorted(int(i, 16) for i in IDS.findall(body)) != ids or "rustle_identity" not in body:
                    raise SystemExit(f"{target} invalid split units {version}/{kind}")
            print(f"{target} DWARF {version} {mode} {kind} passed", flush=True)


if __name__ == "__main__":
    compiler, plugin, *targets = sys.argv[1:]
    full = "--full" in targets
    if full:
        targets.remove("--full")
    for target in targets or TARGETS:
        check(Path(compiler).resolve(strict=True), Path(plugin).resolve(strict=True), target, full)
