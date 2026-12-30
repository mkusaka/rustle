"""Run a long-lived cross binary and a unit test across a source edit."""
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time


def exercise(cli, mode):
    target = os.environ["PROBE_TARGET"]
    arch = os.environ["PROBE_ARCH"]
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "app"
        (app / "src").mkdir(parents=True)
        (app / "Cargo.toml").write_text(
            '[package]\nname="cross_watch"\nversion="0.1.0"\nedition="2024"\n[workspace]\n')
        source = app / "src/main.rs"

        def edit(generation):
            source.write_text(f'''
fn main() {{
    println!("observed={{}}-{generation}", std::env::consts::ARCH);
    if {generation} == 1 {{ std::thread::sleep(std::time::Duration::from_secs(300)); }}
}}
#[test]
fn selected() {{ println!("observed={{}}-{generation}", std::env::consts::ARCH); }}
''')

        edit(1)
        subprocess.run([os.environ["CARGO"], "generate-lockfile", "--offline"], cwd=app, check=True)
        command = [cli, "rustle", "watch", mode, "--offline", "--locked", "--target", target]
        if mode == "--run-tests":
            command.extend(["--", "--nocapture"])
        output = Path(tmp) / "log"
        with output.open("w") as stream:
            proc = subprocess.Popen(command, cwd=app, stdout=stream, stderr=subprocess.STDOUT,
                                    start_new_session=True)
            try:
                for generation in (1, 2):
                    if generation == 2:
                        edit(2)
                    deadline = time.monotonic() + 100
                    while True:
                        log = output.read_text(errors="replace")
                        if f"observed={arch}-{generation}" in log:
                            break
                        if proc.poll() is not None or time.monotonic() > deadline:
                            raise RuntimeError(f"{cli.name} {mode} failed to observe generation {generation}\n{log}")
                        time.sleep(0.1)
                print(f"{arch} {cli.name} {mode} observed both generations", flush=True)
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=15)


if __name__ == "__main__":
    repo = Path(os.environ["RUSTLE_ROOT"])
    for cli in (repo / "crates/cli/target/debug/cargo-rustle", repo / "bin/rustle-cli.py"):
        for mode in ("--run", "--run-tests"):
            exercise(cli, mode)
