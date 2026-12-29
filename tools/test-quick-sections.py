"""Check a scalar leaf crossing between Quick and annotated Cranelift code."""
import json
from pathlib import Path
import re
import subprocess
import tempfile

SOURCE = """
#![feature(patchable_function_entry)]
#[inline(never)]
fn regular(x: u64) -> u64 { x ^ 1 }
#[inline(never)]
#[unsafe(link_section = "hot_scalar")]
fn custom(x: u64) -> u64 { x ^ 2 }
#[inline(never)]
#[patchable_function_entry(prefix_nops = 2, entry_nops = 3, section = "scalar_records")]
fn padded(x: u64) -> u64 { x ^ 3 }
fn main() {
    let x = std::hint::black_box(42);
    assert_eq!((regular(x), custom(x), padded(x)), (43, 40, 41));
}
"""
ANNOTATED = """
#[unsafe(link_section = "hot_swap")]
#[patchable_function_entry(prefix_nops = 4, entry_nops = 6, section = "swap_records")]
"""


def check(host, env):
    clif, = (host / "lib/rustlib/x86_64-unknown-linux-gnu/codegen-backends").glob(
        "librustc_codegen_cranelift*.so")
    env = dict(env, RUSTLE_CLIF_BACKEND=str(clif), RUSTLE_HOSTED="1")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def run(*cmd):
            result = subprocess.run(cmd, cwd=root, text=True, env=env, capture_output=True,
                                    timeout=120)
            if result.returncode:
                if not env.get("CI"):
                    print(result.stderr[-2000:])
                raise SystemExit(f"Quick section test failed at {Path(cmd[0]).name}")
            return result

        for step, expected in (("plain", 1), ("shifted", 1), ("annotated", 0), ("restored", 1),
                               ("dwarf5", 0), ("dwarf4", 1), ("types", 0), ("profile", 0),
                               ("force", 1), ("abort", 1), ("multi", 1), ("multi-edit", 1),
                               ("release", 1), ("static", 1), ("small", 1), ("global", 0)):
            annotation = ANNOTATED if step == "annotated" else ""
            source = SOURCE.replace("fn regular", annotation + "fn regular")
            multi = step in ("multi", "multi-edit")
            if multi:
                source = source.replace("std::hint::black_box(42)", "aux::input(std::hint::black_box(42))")
                source += """
mod aux {
    #[inline(never)]
    #[unsafe(link_section = "aux_input")]
    pub(super) fn input(x: u64) -> u64 { x }
}
"""
            if step in ("shifted", "multi-edit"):
                source = "\n" * 75 + source
            (root / "quick.rs").write_text(source)
            flags = ["-Zpatchable-function-entry=8,3,global_records"] if step == "global" else []
            if step in ("static", "small"):
                flags.append("-Crelocation-model=static")
                if step == "small":
                    flags.append("-Ccode-model=small")
            if step in ("dwarf5", "dwarf4"):
                flags.append("-Zdwarf-version=5")
                if step == "dwarf4":
                    flags.append("-Cdwarf-version=4")
            if step == "types":
                flags.append("-Zdebug-info-type-line-numbers=yes")
            if step == "profile":
                flags.append("-Zdebuginfo-for-profiling=yes")
            if step in ("force", "abort"):
                flags += ["-Cpanic=abort", "-Cforce-unwind-tables=" + ("yes" if step == "force" else "no")]
            flags += ["-Cdebuginfo=2", f"--remap-path-prefix={root}=mapped"]
            level = 3 if step == "release" else 1
            result = run(host / "bin/rustc", "--edition=2024", "quick.rs", "--sysroot",
                         env["RUSTLE_SYSROOT"], "-Zcodegen-backend=" + env["RUSTLE_BACKEND"],
                         f"-Ccodegen-units={4 if multi else 1}", "-Cincremental=inc", f"-Copt-level={level}",
                         "-Cembed-bitcode=no", "-Clinker=gcc", "-Clinker-features=-lld",
                         "-Clink-arg=-fuse-ld=bfd", *flags)
            trace, = [json.loads(line[8:]) for line in result.stderr.splitlines()
                      if line.startswith("rustle: {")]
            if trace["llvm"] or trace["rattle_functions"] != expected:
                raise SystemExit(f"Unexpected Quick partition after {step}")
            if step in ("static", "small"):
                # ET_EXEC is 2 in little-endian ELF64.
                if (root / "quick").read_bytes()[16:18] != b"\x02\x00":
                    raise SystemExit("Expected a non-PIE executable with static relocation")
            run("./quick")
            table = run("objdump", "-t", "quick").stdout.splitlines()

            def symbol(name, section):
                suffix = f"5quick{len(name)}{name}"
                row, = [line.split() for line in table if line.endswith(suffix)]
                if row[3] != section:
                    raise SystemExit(f"Incorrect {name} section after {step}")
                return int(row[0], 16)

            def records(name):
                (root / "records").unlink(missing_ok=True)
                run("objcopy", "--dump-section", name + "=records", "quick")
                raw = (root / "records").read_bytes()
                return [int.from_bytes(raw[i:i+8], "little") for i in range(0, len(raw), 8)]

            regular = symbol("regular", "hot_swap" if annotation else ".text")
            if step in ("plain", "force", "abort", "multi-edit"):
                frames = run("readelf", "-wf", "quick").stdout
                covered = any(int(lo, 16) <= regular < int(hi, 16)
                              for lo, hi in re.findall(r"pc=([0-9a-f]+)\.\.([0-9a-f]+)", frames))
                if covered != (step != "abort"):
                    raise SystemExit(f"Incorrect CFI coverage for regular after {step}")
            if expected:
                line = source[:source.index("fn regular")].count("\n") + 1
                actual = run("addr2line", "-e", "quick", hex(regular)).stdout.strip()
                if actual != f"mapped/quick.rs:{line}":
                    raise SystemExit(f"Incorrect Quick debug location after {step}")
            custom = symbol("custom", "hot_scalar")
            padded = symbol("padded", ".text")
            if records("scalar_records") != [padded - 2]:
                raise SystemExit(f"Incorrect scalar patch entry after {step}")
            if annotation and records("swap_records") != [regular - 4]:
                raise SystemExit("Incorrect entry after switching from Quick to Cranelift")
            if step == "global" and not {regular - 3, custom - 3}.issubset(records("global_records")):
                raise SystemExit("Global patchable entries did not cover ordinary scalar functions")
    print("Mixed Quick and annotated scalar sections passed", flush=True)
