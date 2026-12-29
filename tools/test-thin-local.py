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
    for mask, flag, inline in [(42, "-Zthinlto=no", False), (44, "-Zthinlto", True),
                               (46, "-Zthinlto", True), (48, "-Zthinlto=off", False)]:
        source.write_text("""
mod inner {
    #[unsafe(no_mangle)]
    pub extern "C" fn rustle_local_leaf(x: u32) -> u32 { x ^ MASK }
}
fn main() { println!("{}", inner::rustle_local_leaf(std::hint::black_box(3))); }
""".replace("MASK", str(mask)))
        items = run(compiler, f"-Zcodegen-backend={backend}", "-Clinker=gcc",
                    "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                    "-Zinline-mir=no", "-Ccodegen-units=8", "-Copt-level=2",
                    "-Cincremental=cache", flag, "--emit=link", "-Zprint-mono-items=yes",
                    source, "-o", executable)
        units = [line.split(" @@ ")[1].split("[")[0] for line in items.splitlines()
                 if line.startswith(("MONO_ITEM fn inner::rustle_local_leaf @@ ", "MONO_ITEM fn main @@ "))]
        if len(set(units)) != 2:
            raise SystemExit("Expected caller and callee in distinct CGUs")
        if run(executable).strip() != str(3 ^ mask):
            raise SystemExit("Local ThinLTO used a stale body")
        if (" T rustle_local_leaf" in run("gcc-nm", executable)) == inline:
            raise SystemExit("Unexpected local ThinLTO symbol retention")
