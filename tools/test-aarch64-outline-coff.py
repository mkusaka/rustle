"""Check ARM64 Windows helper registers and post-RMW barriers in COFF code."""
import argparse
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile

from unicorn import UC_HOOK_CODE

elf = runpy.run_path(str(Path(__file__).with_name("test-aarch64-outline-elf.py")))
coff_parts = runpy.run_path(str(Path(__file__).with_name("aarch64_probe.py")))["coff_parts"]
ORDERS = (("Relaxed", "relax"), ("Acquire", "acq"), ("Release", "rel"),
          ("AcqRel", "acq_rel"), ("SeqCst", "acq_rel"))


def load_coff(cpu, runtime, obj, suffix, fence, events):
    sections, symbols = coff_parts(obj.read_bytes())
    helpers = []
    barriers = []

    def record(cpu, address, size, event):
        events.append(event)

    for index, (_, flags, raw, sites) in sections.items():
        if not flags & 0x20 or not raw:
            continue
        code = bytearray(raw)
        address = 0x80000 + index * 0x1000
        assert len(code) <= 0x1000
        barriers.extend(address + offset for offset in range(0, len(code), 4)
                        if code[offset:offset + 4] == bytes.fromhex("bf3b03d5"))  # dmb ish
        for offset, sym, kind in sites:
            name = symbols[sym][0]
            helpers.append(name)
            destination = runtime[name]
            if kind == 3:  # IMAGE_REL_ARM64_BRANCH26
                branch = struct.unpack_from("<I", code, offset)[0]
                delta = destination - address - offset
                assert branch in (0x94000000, 0x14000000) and delta % 4 == 0 and abs(delta) < 1 << 27
                struct.pack_into("<I", code, offset, branch | ((delta >> 2) & 0x3ffffff))
            elif kind == 14:  # IMAGE_REL_ARM64_ADDR64
                struct.pack_into("<Q", code, offset, destination)
            else:
                raise AssertionError((name, kind))
        cpu.mem_write(address, bytes(code))
        for name, section, at, _ in symbols.values():
            if section == index and name in ("read_add", "read_cas"):
                runtime[name] = address + at
    assert sorted(helpers) == [f"__aarch64_cas16_{suffix}", f"__aarch64_ldadd8_{suffix}"]
    assert len(barriers) == (2 if fence else 0), barriers
    for name in helpers:
        cpu.hook_add(UC_HOOK_CODE, record, name, begin=runtime[name], end=runtime[name])
    for pc in barriers:
        cpu.hook_add(UC_HOOK_CODE, record, "dmb ish", begin=pc, end=pc)


TARGETS = ("aarch64-pc-windows-gnullvm", "aarch64-pc-windows-msvc")


def main(compiler, plugin, directory, target=None, builtins=None, clif_only=False):
    names = [f"__aarch64_{stem}_{suffix}" for suffix in sorted({suffix for _, suffix in ORDERS})
             for stem in ("cas16", "ldadd8")]
    obj = directory / "probe.o"
    if builtins:
        loader = runpy.run_path(str(Path(__file__).with_name("aarch64_coff_runtime.py")))
        subprocess.run(["ar", "x", builtins], cwd=directory, check=True, timeout=60)
        library = loader["Runtime"](directory.glob("*.o"), [*names, "__rust_enable_lse"])
        runtime = None
    else:
        syslib = subprocess.check_output([compiler, "--target=aarch64-unknown-linux-gnu",
                                          "--print=target-libdir"], text=True).strip()
        archive, = Path(syslib).glob("libcompiler_builtins-*.rlib")
        runtime = directory / "runtime"
        retain = [arg for name in names for arg in ("-u", name)]
        subprocess.run(["aarch64-linux-gnu-ld", "-static", "--gc-sections", "-e", "__rust_enable_lse",
                        *retain, archive, "-o", runtime], check=True, timeout=60)
    for target in ((target,) if target else TARGETS):
        for engine in ((plugin,) if clif_only else ("llvm", plugin)):
            for order, suffix in ORDERS:
                source = elf["SOURCE"].replace(b"Ordering::SeqCst},{Ordering::SeqCst",
                                               b"Ordering::SeqCst},{Ordering::Relaxed")
                source = source.replace(b"Ordering::SeqCst", f"Ordering::{order}".encode())
                subprocess.run([compiler, f"-Zcodegen-backend={engine}", "--target", target,
                                "--crate-type=lib", "--edition=2024", "-Cpanic=abort",
                                "--emit=obj", "-o", obj, "-"], input=source, check=True, timeout=60)
                fence = target.endswith("msvc") and order == "SeqCst"
                for lse in (False, True):
                    events, executed = [], []

                    def load(cpu, symbols):
                        if builtins:
                            library.load(cpu, symbols, executed)
                        load_coff(cpu, symbols, obj, suffix, fence, events)

                    elf["execute"](runtime, lse, load=load)
                    if builtins:
                        wanted = ["ldadd", "casp", "casp", "casp"] if lse else []
                        assert executed == wanted, (target, order, lse, executed)
                    # One add, then CAS success and two failures. A barrier
                    # before the call or only on success would be incorrect.
                    tail = ["dmb ish"] if fence else []
                    expected = [f"__aarch64_ldadd8_{suffix}", *tail]
                    expected += [f"__aarch64_cas16_{suffix}", *tail] * 3
                    assert events == expected, (target, order, lse, events)
            print(target, Path(engine).name, "all five orderings passed both runtime paths")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--target", choices=TARGETS)
    parser.add_argument("--builtins", type=Path, help="A compiler_builtins archive for the selected Windows target")
    parser.add_argument("--clif-only", action="store_true", help="Skip the stock LLVM caller control")
    args = parser.parse_args()
    if args.builtins and not args.target:
        parser.error("--builtins requires --target")
    with tempfile.TemporaryDirectory() as tmp:
        main(args.compiler.resolve(strict=True), str(args.plugin.resolve(strict=True)),
             Path(tmp), args.target, args.builtins.resolve(strict=True) if args.builtins else None, args.clif_only)
