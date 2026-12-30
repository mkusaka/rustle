#!/usr/bin/env python3
"""Check Cargo reuse across edits with a Rustle compiler and a local proc macro."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ARM_HOST = os.uname().machine == "aarch64"
TARGET = "aarch64-unknown-linux-gnu" if ARM_HOST else "x86_64-unknown-linux-gnu"


def environment(host, product, prebuilt):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RUSTC", "RUSTLE_", "CARGO_BUILD_", "CARGO_PROFILE_",
                                "RUSTDOC", "RUSTUP_TOOLCHAIN", "CARGO_ENCODED_"))
           and k not in ("RUSTFLAGS", "CARGO", "CARGO_TARGET_DIR")}
    env.update(
        RUSTLE_ROOT=str(ROOT), RUSTLE_ENGINE="cranelift", RUSTLE_TRACE="1",
        RUSTLE_BACKEND=str(product / "librustc_codegen_rustle.so"),
        PATH=os.pathsep.join((str(product), str(host / "bin"), env["PATH"])),
        LD_LIBRARY_PATH=os.pathsep.join(map(str, [host / "lib", host / "lib/rustlib" / TARGET / "lib"])),
        CARGO_INCREMENTAL="1", CARGO_PROFILE_DEV_DEBUG="0")
    if ARM_HOST:
        env["RUSTLE_CLIF_ONLY"] = "1"
    else:
        env["RUSTLE_MIR_ADAPTER"] = str(ROOT / "target/tools/rustle-mir-adapter")
    if not prebuilt:
        env["RUSTLE_SYSROOT"] = str(product / "sysroot")
    if shutil.which("cargo-rustle", path=env["PATH"]) != str(product / "cargo-rustle"):
        raise SystemExit("Missing staged Rustle CLI")
    return env


def run(cargo, root, env, step, changed, expected):
    result = subprocess.run([cargo, "rustle", "build", "--offline", "--message-format=json"],
                            cwd=root, env=env, text=True, capture_output=True, timeout=300)
    if result.returncode:
        if not env.get("CI"):
            print(result.stderr[-2000:])
        raise SystemExit(f"{step} build failed")
    artifacts = {}
    for line in result.stdout.splitlines():
        msg = json.loads(line)
        if msg["reason"] == "compiler-artifact":
            artifacts[msg["target"]["name"]] = msg
    rebuilt = {name for name, msg in artifacts.items() if not msg["fresh"]}
    if set(artifacts) != {"rustle_maker", "dep", "app"} or rebuilt != changed:
        raise SystemExit(f"{step} unexpected Cargo artifacts or freshness flags")
    traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
              if line.startswith("rustle: {")]
    if any(t["backend"] != "cranelift" or t["llvm"] or t["llvm_items"] for t in traces):
        raise SystemExit(f"{step} unexpected code generator")
    quick = any(t["rattle_functions"] for t in traces)
    if ARM_HOST and quick:
        raise SystemExit(f"{step} ARM64 build used Quick")
    if step == "cold":
        if not ARM_HOST and not quick:
            raise SystemExit("Missing Quick observations")
        if not any(t["cranelift_items"] for t in traces) or "rustle-clif: host" not in result.stderr:
            raise SystemExit("Missing host or Cranelift observations")
    exe = artifacts["app"]["executable"]
    app = subprocess.run([exe], cwd=root, env=env, text=True, capture_output=True, timeout=20)
    if app.returncode or app.stdout.strip() != str(expected):
        raise SystemExit(f"{step} stale or incorrect executable")
    print(json.dumps(dict(step=step, rebuilt=sorted(rebuilt), answer=expected)), flush=True)


def check(host, product, prebuilt):
    env = environment(host, product, prebuilt)
    cargo = host / "bin/cargo"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copytree(ROOT / "examples/features/maker", root / "maker",
                        ignore=shutil.ignore_patterns("target"))
        (root / "src").mkdir()
        (root / "dep/src").mkdir(parents=True)
        (root / "Cargo.toml").write_text(
            '[package]\nname="app"\nversion="0.1.0"\nedition="2024"\n'
            '[dependencies]\ndep={path="dep"}\nrustle-maker={path="maker"}\n')
        (root / "dep/Cargo.toml").write_text(
            '[package]\nname="dep"\nversion="0.1.0"\nedition="2024"\n')
        lib = root / "dep/src/lib.rs"
        main = root / "src/main.rs"
        lib.write_text('#[inline(never)] pub fn apply(x:u8)->u8 { x ^ 3 }\n')
        main.write_text('fn main(){println!("{}", dep::apply(rustle_maker::answer!() as u8));}\n')
        run(cargo, root, env, "cold", {"rustle_maker", "dep", "app"}, 41)
        run(cargo, root, env, "unchanged", set(), 41)
        lib.write_text(lib.read_text().replace("^ 3", "^ 1"))
        run(cargo, root, env, "dependency", {"dep", "app"}, 43)
        main.write_text(main.read_text().replace("as u8", "as u8 + 2"))
        run(cargo, root, env, "caller", {"app"}, 45)
        run(cargo, root, env, "unchanged-again", set(), 45)
        macro = root / "maker/src/lib.rs"
        macro.write_text(macro.read_text().replace("42u32", "44u32"))
        run(cargo, root, env, "proc-macro", {"rustle_maker", "app"}, 47)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    parser.add_argument("--prebuilt", action="store_true", help="use the compiler's prebuilt std")
    args = parser.parse_args()
    check(args.host.resolve(strict=True), args.portable.resolve(strict=True), args.prebuilt)
