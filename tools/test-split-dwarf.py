"""Verify linked GNU split DWARF with readelf and, if installed, GDB."""
from itertools import product
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C", DEBUGINFOD_URLS="")
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ccodegen-units=2",
       "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
       "-g"]
source = """#[unsafe(no_mangle)]
pub static VALUE: u64 = 41;
#[inline(never)]
#[unsafe(no_mangle)]
pub extern "C" fn split_answer(v: u64) -> u64 { v + 1 }
fn main() { assert_eq!(split_answer(*std::hint::black_box(&VALUE)), 42); }
"""
ids = re.compile(r"(?:DW_AT_GNU_dwo_id|DWO ID)\s*:\s*(0x[0-9a-f]+)")


def run(*args):
    return subprocess.run(args, cwd=root, env=env, check=True, timeout=120,
                          text=True, capture_output=True).stdout


modes = ("unpacked", "packed")
kinds = ("split", "single")
cases = list(product((2, 3, 4, 5), modes, kinds, (None,)))
graph_cases = list(product((5,), modes, kinds, ("thin", "fat")))
version_line = subprocess.check_output([compiler, f"-Zcodegen-backend={backend}", "-vV"],
                                       env=env, text=True)
matrix = [(*case, False) for case in cases + graph_cases]
if "(rustle-split-output-v1)" in version_line.split():
    matrix.extend((*case, True) for case in graph_cases)
for version, mode, kind, lto, emit_object in matrix:
    addr = "DW_AT_GNU_addr_base" if version < 5 else "DW_AT_addr_base"
    opcode = "DW_OP_GNU_addr_index" if version < 5 else "DW_OP_addrx"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        flags = [*cmd, f"-Cdwarf-version={version}", f"-Csplit-debuginfo={mode}",
                 f"-Zsplit-dwarf-kind={kind}"]
        program = source
        if lto:
            # Exercise a referenced upstream CU and an imported CLIF leaf.
            (root / "dep.rs").write_text("""
#[unsafe(no_mangle)]
pub extern "C" fn split_plus(x: u64) -> u64 { x + 1 }
#[inline(never)]
pub fn keep(x: u64) -> u64 { x - 1 }
""")
            run(*flags, "-O", "--crate-type=rlib", "-Clinker-plugin-lto", "dep.rs")
            flags.extend(("-O", "--extern", "dep=libdep.rlib", f"-Clto={lto}", "-Cincremental=cache"))
            program = program.replace("v + 1", "dep::split_plus(dep::keep(v)) + 1")
        (root / "split_probe.rs").write_text(program)
        if emit_object:
            run(*flags, "split_probe.rs", "-Ccodegen-units=1", "--emit=link=probe,obj=combined.o")
        else:
            run(*flags, "split_probe.rs", "-o", "probe")
        run("./probe")
        skeleton = run("readelf", "-wN", "-wi", "--dwarf-depth=1", "probe")
        expected = ids.findall(skeleton)
        if not expected or len(expected) != len(set(expected)) or addr not in skeleton:
            raise SystemExit("Missing or duplicate split DWARF skeletons")
        if emit_object:
            merged = run("readelf", "-wN", "-wi", "--dwarf-depth=1", "combined.o")
            merged = merged.split("Contents of the .debug_info.dwo", 1)[0]
            if sorted(expected) != sorted(ids.findall(merged)):
                raise SystemExit(f"Mismatched object skeletons in {mode}, {kind}, {lto}")
        if mode == "packed":
            # GNU readelf versions without DWARF 5 index support misread
            # abbreviations after the first packed unit. Check the complete
            # signature table directly and inspect DIEs in unpacked mode.
            run("objcopy", "--dump-section=.debug_cu_index=index.bin", "probe.dwp", "copy.dwp")
            index = (root / "index.bin").read_bytes()
            fmt, _, count, slots = struct.unpack_from("<4I", index)
            signatures = struct.unpack_from(f"<{slots}Q", index, 16)
            if (fmt != (2 if version < 5 else 5) or count != len(expected)
                    or sorted(filter(None, signatures)) != sorted(int(x, 16) for x in expected)):
                raise SystemExit("Packed compilation unit index does not match skeletons")
        else:
            files = list(root.glob("*.dwo" if kind == "split" else "*.o"))
            units = []
            for path in files:
                # The original per-unit file is what the skeleton references.
                # Skip temporary copies extracted from upstream archives.
                if lto and (".upstream." in path.name or path.name == "combined.o"):
                    continue
                info = run("readelf", "-wN", "-wi", path)
                if ".debug_info.dwo" in info:
                    units.append(info.split(".debug_info.dwo", 1)[1].split("Contents of the ", 1)[0])
            full = "\n".join(units)
            if sorted(expected) != sorted(ids.findall(full)):
                raise SystemExit(f"Split DWARF IDs do not match in {mode}, {kind}")
            if "DW_TAG_subprogram" not in full or not any(b"split_answer" in p.read_bytes() for p in files):
                raise SystemExit("Missing split subprogram")
            if opcode not in full:
                raise SystemExit("Missing static address index")
        if shutil.which("gdb"):
            debug = run("gdb", "-nx", "-batch", "-iex", "set auto-load off",
                        "-iex", "set debuginfod enabled off", "./probe",
                        "-ex", "info line split_answer", "-ex", "print split_probe::VALUE")
            if not re.search(r'Line 5 of "(?:[^"]*/)?split_probe\.rs"', debug) or "$1 = 41" not in debug:
                raise SystemExit("GDB could not resolve source lines and static data")
