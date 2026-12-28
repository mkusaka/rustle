#!/usr/bin/env python3
"""Check for a stale executable or LLVM fallback after a failed watch build."""
import argparse
import json
from pathlib import Path
import os
import runpy
import signal
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
environment = runpy.run_path(str(ROOT / "tools/check-portable-edits.py"))["environment"]


def check(host, product):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        project = root / "consumer"
        project.mkdir()
        (project / "src").mkdir()
        (project / "Cargo.toml").write_text(
            '[package]\nname="consumer"\nversion="0.1.0"\nedition="2024"\n')
        source = project / "src/main.rs"
        program = ('#[inline(never)] pub fn edit(x:u8)->u8 { x ^ 3 }\n'
                   '#[inline(never)] pub fn keep(x:u8)->u8 { x ^ 9 }\n'
                   # The mixed linker is not an assembler. Require a separate
                   # GNU as invocation even if std stops using inline asm.
                   'fn main(){unsafe { core::arch::asm!("nop"); } println!("watch result {} {}", edit(41), keep(0));}')
        source.write_text(program)
        log = root / "events"
        env = environment(host, product, False)
        links = root / "links"
        env.update(RUSTLE_RESIDENT="1", RUSTLE_MODE="daemon", RUSTLE_SOCKET=str(root / "ipc/d"),
                   RUSTLE_LINK_TRACE=str(links), CARGO_INCREMENTAL="0", LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(root / "loader"))
        subprocess.run([host / "bin/cargo", "generate-lockfile", "--offline"],
                       cwd=project, env=env, check=True, capture_output=True, timeout=60)
        with log.open("w") as out:
            watch = subprocess.Popen([host / "bin/cargo", "rustle", "watch", "--run", "--offline", "--locked"],
                                     cwd=project, env=env, stdout=out, stderr=subprocess.STDOUT,
                                     start_new_session=True)

            def wait_for(marker, count=1):
                deadline = time.monotonic() + 180
                while time.monotonic() < deadline and watch.poll() is None:
                    text = log.read_text(errors="replace")
                    if text.count(marker) >= count:
                        return text
                    time.sleep(0.05)
                if not env.get("CI"):
                    print(log.read_text(errors="replace")[-2000:])
                raise SystemExit("Missing watch event: " + marker)

            try:
                wait_for("watch result 42 9")
                source.write_text(program.replace("^ 3", "^ 1"))
                wait_for("watch result 40 9")
                source.write_text('compile_error!("bad watch edit");')
                wait_for("resident compiler status 1")
                wait_for("cargo run exit status: 101")
                # Stage outside the workspace so only the rename wakes the watcher.
                staged = root / "main.rs"
                staged.write_text(program.replace("^ 3", "^ 2"))
                staged.replace(source)
                wait_for("watch result 43 9")

                # Separate the source and directory saves with a failed build.
                # A delayed main.rs event must not hide a missing subtree watch.
                staged.write_text("mod values;\n" + program.replace("edit(41)", "edit(values::X)"))
                staged.replace(source)
                wait_for("error[E0583]")
                wait_for("cargo run exit status: 101", count=2)
                module = root / "values"
                module.mkdir()
                (module / "mod.rs").write_text("pub const X: u8 = 46;")
                module.rename(source.parent / "values")
                wait_for("watch result 45 9")
                (source.parent / "values/mod.rs").write_text("pub const X: u8 = 47;")
                events = wait_for("watch result 44 9")
            finally:
                if watch.poll() is None:
                    os.killpg(watch.pid, signal.SIGTERM)
                watch.wait(timeout=15)
                subprocess.run([ROOT / "bin/rustle-driver", "daemon", "stop"], env=env,
                               capture_output=True, timeout=15)

        if events.count("watch result ") != 5 or events.count("resident compiler status 0") < 5:
            raise SystemExit("Stale execution or missing resident build")
        leaves = [json.loads(line.split(": ", 1)[1]) for line in events.splitlines()
                  if line.startswith("rustle-leaves: ")]
        if {"sent": 1, "reused": 1} not in leaves:
            raise SystemExit("Missing changed-body transfer")
        links_seen = [json.loads(line) for line in links.read_text().splitlines()]
        if not any(e["hit"] and e["changed"] == 1 for e in links_seen):
            raise SystemExit("Missing incremental ELF update: " + str(links_seen))
        rows = [json.loads(line[8:]) for line in events.splitlines() if line.startswith("rustle: {")]
        if len(rows) < 2 or any(r["backend"] != "cranelift" or r["llvm"] or r["llvm_items"] for r in rows):
            raise SystemExit("Unexpected codegen trace")
        libs = {line.rsplit("/", 1)[-1] for path in root.glob("loader.*")
                for line in path.read_text(errors="replace").splitlines() if "calling init:" in line}
        for lib in ("librustc_driver", "librustc_codegen_cranelift", "librustc_codegen_rustle"):
            if not any(name.startswith(lib) for name in libs):
                raise SystemExit("Missing loader evidence for " + lib)
        if any(name.startswith(("libLLVM", "libclang")) for name in libs):
            raise SystemExit("LLVM or Clang loaded in portable watch")
        print("Resident watch recovered from a bad edit without loading LLVM")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    args = parser.parse_args()
    check(args.host.resolve(strict=True), args.portable.resolve(strict=True))
