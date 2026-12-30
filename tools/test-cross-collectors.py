"""Exercise Cargo collector flags with explicit and inherited GNU targets."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

TOOLS = Path(__file__).resolve().parent


def check(cli, target):
    probe = runpy.run_path(str(TOOLS / "test-ohm-instrumentation.py"))
    command = [cli, "rustle", "run", "--offline", "--release"]
    with tempfile.TemporaryDirectory() as folder:
        app = Path(folder).resolve()
        (app / "src").mkdir()
        (app / "src/main.rs").write_text(probe["SOURCE"])
        (app / "Cargo.toml").write_text(
            '[package]\nname="ohm_probe"\nversion="0.1.0"\nedition="2024"\n[workspace]\n')

        def run(tool, *flags, args=(), **environment):
            result = subprocess.run([sys.executable, TOOLS / tool, *flags, "--", *command, *args],
                                    cwd=app, env=dict(os.environ, **environment), timeout=240,
                                    capture_output=True)
            if result.returncode or result.stdout != b"verified\n":
                sys.stderr.buffer.write(result.stderr)
                raise RuntimeError(f"unexpected {tool} result for {target}")
            return result.stderr

        run("coverage.py", "-o", "coverage.info", "--source-root", app, "--level", "branch",
            args=("--target", target))
        probe["check_coverage"](app / "coverage.info")
        run("xray.py", "-o", "events.json", CARGO_BUILD_TARGET=target)
        events = json.loads((app / "events.json").read_text())["traceEvents"]
        if [e["cat"] for e in events if e["name"] == "choose"] != ["entry", "return"] * 500:
            raise RuntimeError(f"incorrect native event pairs for {target}")
        run("pgo.py", "generate", "train.pgo", args=("--target=" + target,))
        probe["check_training"](app / "train.pgo")
        result = run("pgo.py", "use", "train.pgo", args=("--target=" + target, "--", "negative"),
                     RUSTLE_PGO_REPORT="1")
        probe["check_use"](result)
        # A late dynamic -lc can leave a static PIE with a libc.so.6
        # dependency and no interpreter. Exercise its exit-time collector.
        static_dir = app / "static"
        run("coverage.py", "-o", "static.info", "--source-root", app, "--level", "branch",
            args=("--target", target), CARGO_TARGET_DIR=str(static_dir),
            CARGO_ENCODED_RUSTFLAGS="-Ctarget-feature=+crt-static")
        probe["check_coverage"](app / "static.info")
        binary, = static_dir.rglob("release/ohm_probe")
        elf = subprocess.check_output(["readelf", "-lWd", binary], env=dict(os.environ, LC_ALL="C"))
        if b"INTERP" in elf or b"(NEEDED)" in elf:
            raise RuntimeError(f"unexpected dynamic dependency in static {target} program")
        print(f"{target} Cargo coverage, trace and training checks passed")


if __name__ == "__main__":
    root = Path(os.environ["RUSTLE_ROOT"])
    check(root / "crates/cli/target/debug/cargo-rustle", os.environ["PROBE_TARGET"])
