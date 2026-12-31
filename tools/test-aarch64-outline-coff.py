"""Check ARM64 Windows helper registers and post-RMW barriers in COFF code."""
from pathlib import Path
import runpy
import struct
import subprocess
import sys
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


def main(compiler, plugin, directory):
    syslib = subprocess.check_output([compiler, "--target=aarch64-unknown-linux-gnu",
                                      "--print=target-libdir"], text=True).strip()
    archive, = Path(syslib).glob("libcompiler_builtins-*.rlib")
    runtime, obj = directory / "runtime", directory / "probe.o"
    retain = [flag for suffix in sorted({suffix for _, suffix in ORDERS})
              for stem in ("cas16", "ldadd8") for flag in ("-u", f"__aarch64_{stem}_{suffix}")]
    subprocess.run(["aarch64-linux-gnu-ld", "-static", "--gc-sections", "-e", "__rust_enable_lse",
                    *retain, archive, "-o", runtime], check=True, timeout=60)
    for target in ("aarch64-pc-windows-gnullvm", "aarch64-pc-windows-msvc"):
        for engine in ("llvm", plugin):
            for order, suffix in ORDERS:
                source = elf["SOURCE"].replace(b"Ordering::SeqCst},{Ordering::SeqCst",
                                               b"Ordering::SeqCst},{Ordering::Relaxed")
                source = source.replace(b"Ordering::SeqCst", f"Ordering::{order}".encode())
                subprocess.run([compiler, f"-Zcodegen-backend={engine}", "--target", target,
                                "--crate-type=lib", "--edition=2024", "-Cpanic=abort",
                                "--emit=obj", "-o", obj, "-"], input=source, check=True, timeout=60)
                fence = target.endswith("msvc") and order == "SeqCst"
                for lse in (False, True):
                    events = []
                    elf["execute"](runtime, lse, load=lambda cpu, symbols:
                                   load_coff(cpu, symbols, obj, suffix, fence, events))
                    # One add, then CAS success and two failures. A barrier
                    # before the call or only on success would be incorrect.
                    tail = ["dmb ish"] if fence else []
                    expected = [f"__aarch64_ldadd8_{suffix}", *tail]
                    expected += [f"__aarch64_cas16_{suffix}", *tail] * 3
                    assert events == expected, (target, order, lse, events)
            print(target, Path(engine).name, "all five orderings passed both runtime paths")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(sys.argv[1]).resolve(strict=True), sys.argv[2], Path(tmp))
