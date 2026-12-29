"""Verify linked GNU split DWARF with readelf and, if installed, GDB."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C", DEBUGINFOD_URLS="")
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ccodegen-units=2",
       "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
       "-g", "-Cdwarf-version=4"]
source = """#[unsafe(no_mangle)]
pub static VALUE: u64 = 41;
#[inline(never)]
#[unsafe(no_mangle)]
pub extern "C" fn split_answer(v: u64) -> u64 { v + 1 }
fn main() { assert_eq!(split_answer(*std::hint::black_box(&VALUE)), 42); }
"""
ids = re.compile(r"DW_AT_GNU_dwo_id\s*:\s*(0x[0-9a-f]+)")


def run(*args):
    return subprocess.run(args, cwd=root, env=env, check=True, timeout=120,
                          text=True, capture_output=True).stdout


for mode in ("unpacked", "packed"):
    for kind in ("split", "single"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "split_probe.rs").write_text(source)
            run(*cmd, f"-Csplit-debuginfo={mode}", f"-Zsplit-dwarf-kind={kind}",
                "split_probe.rs", "-o", "probe")
            run("./probe")
            skeleton = run("readelf", "-wN", "-wi", "--dwarf-depth=1", "probe")
            expected = ids.findall(skeleton)
            if not expected or len(expected) != len(set(expected)) or "DW_AT_GNU_addr_base" not in skeleton:
                raise SystemExit("Missing or duplicate split DWARF skeletons")
            if mode == "packed":
                if ".debug_cu_index" not in run("readelf", "-SW", "probe.dwp"):
                    raise SystemExit("Missing packed compilation unit index")
                files = [root / "probe.dwp"]
            else:
                files = list(root.glob("*.dwo" if kind == "split" else "*.o"))
            units = []
            for path in files:
                info = run("readelf", "-wN", "-wi", path)
                if ".debug_info.dwo" in info:
                    units.append(info.split(".debug_info.dwo", 1)[1].split("Contents of the ", 1)[0])
            full = "\n".join(units)
            if sorted(expected) != sorted(ids.findall(full)):
                raise SystemExit(f"Split DWARF IDs do not match in {mode}, {kind}")
            if not re.search(r"DW_AT_name\s*:.*\bsplit_answer$", full, re.M):
                raise SystemExit("Missing split subprogram")
            if "DW_OP_GNU_addr_index" not in full:
                raise SystemExit("Missing static address index")
            if shutil.which("gdb"):
                debug = run("gdb", "-nx", "-batch", "-iex", "set auto-load off",
                            "-iex", "set debuginfod enabled off", "./probe",
                            "-ex", "info line split_answer", "-ex", "print split_probe::VALUE")
                if 'Line 5 of "split_probe.rs"' not in debug or "$1 = 41" not in debug:
                    raise SystemExit("GDB could not resolve source lines and static data")
