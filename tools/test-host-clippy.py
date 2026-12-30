"""Check staged Clippy with a real host build script, proc macro and lint."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile


TOOLS = Path(__file__).resolve().parent
VERIFY = runpy.run_path(str(TOOLS / "verify-cranelift.py"))
TARGET = os.uname().machine + "-unknown-linux-gnu"
require = VERIFY["require"]


def smoke(host, product, root):
    env = dict(PATH=f"{product}:{host}/bin:/usr/bin:/bin", HOME=str(root),
               CARGO_HOME=str(root / "cargo"), CARGO_TERM_COLOR="never",
               RUSTLE_ROOT=str(TOOLS.parent), RUSTLE_SYSROOT=str(product / "sysroot"),
               RUSTLE_BACKEND=str(product / "librustc_codegen_rustle.so"),
               RUSTLE_ENGINE="cranelift", RUSTLE_CLIF_ONLY="1",
               CARGO_PROFILE_DEV_DEBUG="0", CARGO_INCREMENTAL="0",
               LD_LIBRARY_PATH=f"{host}/lib:{host}/lib/rustlib/{TARGET}/lib",
               LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(root / "loader"))
    version = subprocess.run([host / "bin/cargo", "rustle", "clippy", "--version"],
                             env=env, cwd=root, capture_output=True, timeout=90)
    require(version.returncode == 0 and version.stdout.startswith(b"clippy "),
            "missing staged Clippy version outside a workspace")
    (root / "src").mkdir()
    (root / "maker/src").mkdir(parents=True)
    (root / "Cargo.toml").write_text(
        '[package]\nname="probe"\nversion="0.1.0"\nedition="2024"\n[dependencies]\nmaker={path="maker"}\n')
    (root / "maker/Cargo.toml").write_text(
        '[package]\nname="maker"\nversion="0.1.0"\nedition="2021"\n[lib]\nproc-macro=true\n')
    (root / "maker/src/lib.rs").write_text(
        'extern crate proc_macro;\nuse proc_macro::TokenStream;\n'
        '#[proc_macro] pub fn flag(_:TokenStream)->TokenStream { "true".parse().unwrap() }\n')
    (root / "build.rs").write_text('fn main() { println!("cargo::rustc-env=PROBE=enabled"); }\n')
    source = root / "src/lib.rs"
    valid = 'pub fn flag() -> bool { maker::flag!() && env!("PROBE") == "enabled" }\n'

    def run():
        return subprocess.run([host / "bin/cargo", "rustle", "clippy", "--offline", "--all-targets",
                               "--", "-D", "clippy::bool_comparison"], env=env, cwd=root,
                              capture_output=True, timeout=240)

    source.write_text(valid + "pub fn lint(b: bool) -> bool { b == true }\n")
    denied = run()
    require(denied.returncode != 0 and b"clippy::bool" in denied.stderr, "missing staged Clippy lint")
    source.write_text(valid)
    require(run().returncode == 0, "staged Clippy failed after correction")
    compiler = ("librustc_driver", "librustc_codegen_cranelift")
    expected = {"loader": {
        "cargo-rustle": (), "cargo-clippy": ("librustc_driver",), "rustc": compiler,
        "clippy-driver": (*compiler, "librustc_codegen_rustle", "libmaker-"),
    }}
    VERIFY["audit_loader"](root, strict=True, stages=expected, build_script="probe")

    # Cargo fix replaces RUSTC_WRAPPER. Verify this cold build independently.
    logs = root / "fix-logs"
    logs.mkdir()
    source.write_text(valid + "pub fn lint(b: bool) -> bool { b == true }\n")
    fixed = subprocess.run([host / "bin/cargo", "rustle", "clippy", "--fix", "--offline",
                            "--allow-no-vcs", "--lib", "--", "-W", "clippy::bool_comparison"],
                           env=dict(env, CARGO_TARGET_DIR=str(root / "fix-target"),
                                    LD_DEBUG_OUTPUT=str(logs / "loader")),
                           cwd=root, capture_output=True, timeout=240)
    require(fixed.returncode == 0 and "== true" not in source.read_text(), "Clippy fix failed")
    VERIFY["audit_loader"](logs, strict=True, stages=expected, build_script="probe")


if __name__ == "__main__":
    try:
        with tempfile.TemporaryDirectory() as tmp:
            smoke(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(tmp))
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    print("Matched Clippy driver rejected the lint and accepted the correction without LLVM")
