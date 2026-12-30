"""Check native/cross GNU AArch64 compressed DWARF and split debug units."""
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


def main(compiler, plugin):
    target = "aarch64-unknown-linux-gnu"
    rustc = [compiler, f"-Zcodegen-backend={plugin}"]
    report = subprocess.check_output([*rustc, "-vV"], text=True, timeout=120)
    if not {"(rustle-aarch64-dwo-v1)", "(rustle-aarch64-dwarf-v1)"} <= set(report.split()):
        raise SystemExit("Expected AArch64 GNU DWARF compression and split units")
    prefix, runner = "", []
    if f"host: {target}" not in report:
        prefix = "aarch64-linux-gnu-"
        runner = ["qemu-aarch64", "-L", os.environ.get("QEMU_LD_PREFIX", "/usr/aarch64-linux-gnu")]
    gcc, readelf = prefix + "gcc", prefix + "readelf"
    env = dict(os.environ, LC_ALL="C", DEBUGINFOD_URLS="")
    flags = [*rustc, "--target=" + target, "--edition=2024", "-Clinker=" + gcc,
             "-Clink-arg=-fuse-ld=bfd", "-Ccodegen-units=1", "-Cpanic=abort", "-g"]

    def run(*args):
        result = subprocess.run(args, cwd=work, env=env, text=True,
                                capture_output=True, timeout=180)
        if result.returncode:
            sys.stderr.write(result.stderr)
            result.check_returncode()
        return result.stdout

    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        (work / "funcs.rs").write_text("#![no_std]\n" + "".join(
            f'#[unsafe(no_mangle)] pub extern "C" fn compressed_{n}(x: u32) -> u32 '
            f'{{ x.wrapping_add({n}) }}\n' for n in range(32)))
        (work / "caller.c").write_text("""
extern unsigned compressed_21(unsigned);
int main(void) { return compressed_21(21) != 42; }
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
            run(gcc, "-fuse-ld=bfd", "caller.c", "funcs.o", "-o", "probe")
            run(*runner, "./probe")
        print("AArch64 DWARF compression passed uncompressed, zlib and zstd")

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
                raise SystemExit(f"Missing AArch64 skeleton {version}/{mode}/{kind}")
            if mode == "packed":
                path = work / "probe.dwp"
                run(prefix + "objcopy", "--dump-section=.debug_cu_index=index.bin", path, "copy.dwp")
                index = (work / "index.bin").read_bytes()
                fmt, _, count, slots = struct.unpack_from("<4I", index)
                signatures = struct.unpack_from(f"<{slots}Q", index, 16)
                if (fmt != (2 if version < 5 else 5) or count != len(expected)
                        or sorted(filter(None, signatures)) != sorted(int(x, 16) for x in expected)):
                    raise SystemExit(f"Packed AArch64 index mismatch {version}/{kind}")
            else:
                units = []
                for path in work.glob("*.dwo" if kind == "split" else "*.o"):
                    if "AArch64" not in run(readelf, "-h", path):
                        raise SystemExit(f"Wrong split object architecture {path.name}")
                    full = run(readelf, "-wN", "-wi", path)
                    if ".debug_info.dwo" in full:
                        units.append(full.split(".debug_info.dwo", 1)[1].split("Contents of the ", 1)[0])
                if sorted(expected) != sorted(IDS.findall("\n".join(units))) or not any(
                        "split_answer" in unit for unit in units):
                    raise SystemExit(f"Split AArch64 unit mismatch {version}/{kind}")
            print(f"AArch64 DWARF {version} {mode} {kind} passed")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
