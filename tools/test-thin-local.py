"""Check explicit local ThinLTO across two codegen units and incremental edits."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

compiler, backend = (Path(s).resolve(strict=True) for s in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.run(args, cwd=tmp, env=env, check=True, capture_output=True,
                              timeout=120, text=True).stdout

    source = Path(tmp, "main.rs")
    executable = Path(tmp, "probe")
    version = run(compiler, f"-Zcodegen-backend={backend}", "-vV")
    named = "(rustle-z-output-v1)" in version.split()
    cases = [(42, "-Zthinlto=no", False), (44, "-Zthinlto", True),
             (46, "-Zthinlto", True), (48, "-Zthinlto=off", False)]
    requests = [(*case, False) for case in cases]
    if named:
        requests.extend((mask, "-Zthinlto", True, True) for mask in (50, 52))
    for mask, flag, inline, emit_object in requests:
        source.write_text("""
mod inner {
    #[unsafe(no_mangle)]
    pub extern "C" fn rustle_local_leaf(x: u32) -> u32 { x ^ MASK }
}
fn main() { println!("{}", inner::rustle_local_leaf(std::hint::black_box(3))); }
""".replace("MASK", str(mask)))
        outputs = ["--emit=link", "-o", executable]
        if emit_object:
            # Named paths preserve multiple CGUs. Rustc forces one unit
            # with -o, even when the user supplied -Ccodegen-units=8.
            outputs = ["--emit=link=probe,obj=unit.o,asm=unit.s", "-g", "-Csplit-debuginfo=packed"]
            for path in ("unit.o", "unit.s", "probe.dwp", "probe"):
                Path(tmp, path).unlink(missing_ok=True)
        items = run(compiler, f"-Zcodegen-backend={backend}", "-Clinker=gcc",
                    "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                    "-Zinline-mir=no", "-Ccodegen-units=8", "-Copt-level=2",
                    "-Cincremental=cache", flag, "-Zprint-mono-items=yes", source, *outputs)
        if emit_object:
            for path in ("unit.o", "unit.s", "probe.dwp"):
                if not Path(tmp, path).stat().st_size:
                    raise SystemExit(f"Empty local ThinLTO output {path}")
            run("as", "--64", "--fatal-warnings", "unit.s", "-o", "again.o")
        units = [line.split(" @@ ")[1].split("[")[0] for line in items.splitlines()
                 if line.startswith(("MONO_ITEM fn inner::rustle_local_leaf @@ ", "MONO_ITEM fn main @@ "))]
        if len(set(units)) != 2:
            raise SystemExit("Expected caller and callee in distinct CGUs")
        if run(executable).strip() != str(3 ^ mask):
            raise SystemExit("Local ThinLTO used a stale body")
        if (" T rustle_local_leaf" in run("gcc-nm", executable)) == inline:
            raise SystemExit("Unexpected local ThinLTO symbol retention")
