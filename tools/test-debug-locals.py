"""Compare debugger locations with offsets measured inside the running frame."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C", DEBUGINFOD_URLS="")
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Ccodegen-units=1",
       "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"]
source = """// A leaf assembly helper reads its caller's frame directly. Cranelift
// may move ordinary asm! blocks into wrappers with their own frames.
std::arch::global_asm!(".text", ".globl caller_frame", "caller_frame:", "mov rax, rbp", "ret");
unsafe extern "C" { fn caller_frame() -> isize; }
#[inline(never)]
#[unsafe(no_mangle)]
pub extern "C" fn measured(measured_arg: u64, measured_delta: i32) -> u64 {
    let mut measured_local = measured_arg.wrapping_add(measured_delta as u64);
    measured_local = measured_local.wrapping_add(std::hint::black_box(1));
    let frame = unsafe { caller_frame() };
    println!("{} {} {}", &measured_arg as *const _ as isize - frame,
             &measured_delta as *const _ as isize - frame,
             &measured_local as *const _ as isize - frame);
    std::hint::black_box(measured_local)
}

// No references to these variables. They would otherwise stay in SSA.
#[inline(never)]
#[unsafe(no_mangle)]
pub extern "C" fn plain(plain_arg: u64) -> u64 {
    let plain_local = std::hint::black_box(plain_arg.wrapping_add(1));
    std::hint::black_box(plain_local)
}

pub enum Never {}
#[unsafe(no_mangle)]
pub fn empty(normal: usize, _impossible: Never) -> usize { normal }

fn main() {
    assert_eq!(measured(39, 2), 42);
    assert_eq!(plain(41), 42);
}
"""


def run(*args):
    return subprocess.run(args, cwd=root, env=env, check=True, timeout=120,
                          text=True, capture_output=True).stdout


for version, split in ((4, "off"), (5, "unpacked")):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "probe.rs").write_text(source)
        run(*cmd, "-g", f"-Cdwarf-version={version}", f"-Csplit-debuginfo={split}",
            "probe.rs", "-o", "probe")
        observed = [int(value) for value in run("./probe").split()]
        names = ["measured_arg", "measured_delta", "measured_local", "plain_arg", "plain_local"]
        if len(observed) != 3 or len(set(observed)) != 3:
            raise SystemExit("Expected three independent stack addresses")
        info = root / "probe" if split == "off" else next(root.glob("*.dwo"))
        dies = re.split(r"(?m)^\s*<\d+><[0-9a-f]+>:", run("readelf", "-wN", "-wi", info))
        for i, name in enumerate(names):
            entries = [die for die in dies if re.search(rf"DW_AT_name\s*:\s*{name}$", die, re.M)]
            tag = "DW_TAG_variable" if name.endswith("local") else "DW_TAG_formal_parameter"
            if len(entries) != 1 or tag not in entries[0] or "DW_AT_type" not in entries[0]:
                raise SystemExit(f"Missing typed {tag} for {name}")
            offset = re.search(r"DW_OP_breg6 \(rbp\): (-?\d+)", entries[0])
            if not offset or (i < 3 and int(offset[1]) != observed[i]):
                raise SystemExit(f"Incorrect frame offset for {name}")
        if shutil.which("gdb"):
            scope = run("gdb", "-nx", "-batch", "-iex", "set auto-load off",
                        "-iex", "set debuginfod enabled off", "./probe",
                        "-ex", "info scope measured", "-ex", "info scope plain")
            for name in names:
                if f"Symbol {name} " not in scope:
                    raise SystemExit(f"GDB did not resolve {name}")
        run(*cmd, "-Cdebuginfo=limited", "probe.rs", "-o", "limited")
        if "measured_local" in run("readelf", "-wN", "-wi", "limited"):
            raise SystemExit("Full variable information leaked into limited debuginfo")
