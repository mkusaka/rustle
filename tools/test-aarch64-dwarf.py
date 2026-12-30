"""Check native/cross Linux AArch64 and RV64 compressed DWARF and split debug units."""
import argparse
from itertools import product
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

SOURCE = """
#[unsafe(no_mangle)]
pub static VALUE: u64 = 41;
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn split_answer(x: u64) -> u64 { x.wrapping_add(1) }
fn main() { assert_eq!(split_answer(*std::hint::black_box(&VALUE)), 42); }
"""
IDS = re.compile(r"(?:DW_AT_GNU_dwo_id|DWO ID)\s*:\s*(0x[0-9a-f]+)")


def main(compiler, plugin, arch="aarch64", musl=False):
    rv = arch == "riscv64"
    machine = "RISC-V" if rv else "AArch64"
    marker = "rv64" if rv else arch
    target = "riscv64gc-unknown-linux-gnu" if rv else "aarch64-unknown-linux-gnu"
    rustc = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    if not {f"(rustle-{marker}-dwo-v1)", f"(rustle-{marker}-dwarf-v1)"} <= set(report.split()):
        raise SystemExit(f"Expected {arch} GNU DWARF compression and split units")
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = f"{arch}-linux-gnu-"
        guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
        runner = [f"qemu-{arch}", "-L", guest_lib]
    if musl:
        target = target.removesuffix("-gnu") + "-musl"
        rustc.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
        runner = [f"qemu-{arch}"] if prefix else []
    gcc, readelf = prefix + "gcc", prefix + "readelf"
    env = dict(os.environ, LC_ALL="C", DEBUGINFOD_URLS="")
    flags = [*rustc, "--target=" + target, "--edition=2024", "-Clinker=" + gcc,
             "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1", "-Cpanic=abort", "-g"]

    if rv or musl:
        # rustc only allows split debug info on this target with nightly options.
        flags.append("-Zunstable-options")

    def run(*args):
        result = subprocess.run(args, cwd=work, env=env, text=True,
                                capture_output=True, timeout=180)
        if result.returncode:
            sys.stderr.write(result.stderr)
            result.check_returncode()
        return result.stdout

    def link_object(obj, gc=False):
        if musl:
            # Link through rustc to use the target's self-contained CRT.
            run(prefix + "ar", "crs", "libfuncs.a", obj)
            run(*flags, "-Lnative=.", "-lstatic=funcs", "caller.rs", "-o", "probe")
            if "INTERP" in run(readelf, "-lW", "probe"):
                raise SystemExit("expected a statically linked musl executable")
            (work / "libfuncs.a").unlink()
        else:
            run(gcc, "-fuse-ld=bfd", *(["-Wl,--gc-sections"] if gc else []), "caller.c", obj, "-o", "probe")
        run(*runner, "./probe")

    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        (work / "funcs.rs").write_text("#![no_std]\n" + "".join(
            f'#[unsafe(no_mangle)] pub extern "C" fn compressed_{n}(x: u32) -> u32 '
            f'{{ x.wrapping_add({n}) }}\n' for n in range(32)))
        (work / "caller.c").write_text("""
extern unsigned compressed_21(unsigned);
int main(void) { return compressed_21(21) != 42; }
""")
        if musl:
            (work / "caller.rs").write_text("""
unsafe extern "C" { fn compressed_21(x: u32) -> u32; }
fn main() { assert_eq!(unsafe { compressed_21(21) }, 42); }
""")
        for mode in ("none", "zlib", "zstd"):
            run(*flags, "--crate-type=lib", "--emit=obj", "-Zdebuginfo-compression=" + mode, "funcs.rs")
            sections = run(readelf, "-tW", "funcs.o")
            info = sections.split("] .debug_info\n", 1)[1].splitlines()
            if ("COMPRESSED" in info[1]) != (mode != "none"):
                raise SystemExit(f"Incorrect DWARF compression for {mode}")
            if mode != "none" and not info[2].strip().startswith(mode.upper() + ","):
                raise SystemExit(f"Unexpected ELF compression algorithm for {mode}")
            if "compressed_21" not in run(readelf, "--debug-dump=info", "funcs.o"):
                raise SystemExit(f"Unable to read DWARF for {mode}")
            link_object("funcs.o")
        print(f"{target} DWARF compression passed uncompressed, zlib and zstd")

        # Merge the emitted GNU listing back into an object while preserving
        # split units, stack records and link-order patchable-entry sections.
        run(*flags, "--crate-type=lib", "--emit=asm,obj", "-Zdebuginfo-compression=zlib",
            "-Csplit-debuginfo=unpacked", "-Zsplit-dwarf-kind=single", "-Zemit-stack-sizes",
            "-Zpatchable-function-entry=7,3", "funcs.rs")
        run(prefix + "as", "--compress-debug-sections=zlib", "funcs.s", "-o", "replay.o")
        for obj in ("funcs.o", "replay.o"):
            sections = run(readelf, "-tW", obj)
            details = sections.split("] .debug_info.dwo\n", 1)[1].splitlines()
            if ("COMPRESSED" not in details[1] or not details[2].strip().startswith("ZLIB,")
                    or ".stack_sizes" not in sections or "__patchable_function_entries" not in sections):
                raise SystemExit(f"Incorrect {arch} combined object metadata in {obj}")
            if "compressed_21" not in run(readelf, "-wN", "-wi", obj):
                raise SystemExit(f"Missing {arch} split function in {obj}")
            link_object(obj, gc=True)
        print(f"{target} compressed split units passed directly and after reassembly")

    for version, mode, kind in product((2, 3, 4, 5), ("unpacked", "packed"), ("split", "single")):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            (work / "probe.rs").write_text(SOURCE)
            run(*flags, f"-Cdwarf-version={version}", f"-Csplit-debuginfo={mode}",
                f"-Zsplit-dwarf-kind={kind}", "probe.rs", "-o", "probe")
            run(*runner, "./probe")
            info = run(readelf, "-wN", "-wi", "--dwarf-depth=1", "probe")
            expected = IDS.findall(info)
            addr = "DW_AT_GNU_addr_base" if version < 5 else "DW_AT_addr_base"
            if not expected or len(expected) != len(set(expected)) or addr not in info:
                raise SystemExit(f"Missing {arch} skeleton {version}/{mode}/{kind}")
            if mode == "packed":
                path = work / "probe.dwp"
                run(prefix + "objcopy", "--dump-section=.debug_cu_index=index.bin", path, "copy.dwp")
                index = (work / "index.bin").read_bytes()
                fmt, _, count, slots = struct.unpack_from("<4I", index)
                signatures = struct.unpack_from(f"<{slots}Q", index, 16)
                if (fmt != (2 if version < 5 else 5) or count != len(expected)
                        or sorted(filter(None, signatures)) != sorted(int(x, 16) for x in expected)):
                    raise SystemExit(f"Packed {arch} index mismatch {version}/{kind}")
            else:
                units = []
                for path in work.glob("*.dwo" if kind == "split" else "*.o"):
                    header = run(readelf, "-h", path)
                    if machine not in header:
                        raise SystemExit(f"Wrong split object architecture {path.name}")
                    if rv and not re.search(r"Flags:\s*0x5,", header):
                        raise SystemExit(f"Expected RVC and LP64D flags in {path.name}")
                    full = run(readelf, "-wN", "-wi", path)
                    if ".debug_info.dwo" in full:
                        units.append(full.split(".debug_info.dwo", 1)[1].split("Contents of the ", 1)[0])
                if sorted(expected) != sorted(IDS.findall("\n".join(units))) or not any(
                        "split_answer" in unit for unit in units):
                    raise SystemExit(f"Split {arch} unit mismatch {version}/{kind}")
            print(f"{target} DWARF {version} {mode} {kind} passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--musl", action="store_true", help="test static musl on both AArch64 and RV64")
    args = parser.parse_args()
    for arch in (("aarch64", "riscv64") if args.musl else ("aarch64",)):
        main(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), arch=arch, musl=args.musl)
