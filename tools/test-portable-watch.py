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
        program = 'fn main() { println!("watch result {}", std::hint::black_box(41) + 1); }'
        source.write_text(program)
        log = root / "events"
        env = environment(host, product, False)
        env.update(RUSTLE_RESIDENT="1", LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(root / "loader"))
        subprocess.run([host / "bin/cargo", "generate-lockfile", "--offline"],
                       cwd=project, env=env, check=True, capture_output=True, timeout=60)
        with log.open("w") as out:
            watch = subprocess.Popen([host / "bin/cargo", "rustle", "watch", "--run", "--offline", "--locked"],
                                     cwd=project, env=env, stdout=out, stderr=subprocess.STDOUT,
                                     start_new_session=True)

            def wait_for(marker):
                deadline = time.monotonic() + 180
                while time.monotonic() < deadline and watch.poll() is None:
                    text = log.read_text(errors="replace")
                    if marker in text:
                        return text
                    time.sleep(0.05)
                if not env.get("CI"):
                    print(log.read_text(errors="replace")[-2000:])
                raise SystemExit("Missing watch event: " + marker)

            try:
                wait_for("watch result 42")
                source.write_text('compile_error!("bad watch edit");')
                wait_for("resident compiler status 1")
                wait_for("cargo run exit status: 101")
                source.write_text(program.replace("41", "42"))
                events = wait_for("watch result 43")
            finally:
                if watch.poll() is None:
                    os.killpg(watch.pid, signal.SIGTERM)
                watch.wait(timeout=15)

        if events.count("watch result 42") != 1 or events.count("resident compiler status 0") < 2:
            raise SystemExit("Stale execution or missing resident build")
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
