"""Compare tests and doctests on published crates, using separate scratch projects."""
import argparse
import hashlib
import os
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile

TOOLS = Path(__file__).resolve().parent
library = runpy.run_path(str(TOOLS / "test-rust-library.py"))
audit = runpy.run_path(str(TOOLS / "audit-cross-trace.py"))["audit"]
PACKAGES = {
    "cfg-if-1.0.5": ("4e7648175b45a9a48536d676f68d918270699102aa8dab5496df06904c914600", 4),
    "utf8parse-0.2.2": ("06abde3611657adf66d383f00b093d7faecc7fa57071cce2578660c9f1010821", 1),
    "version_check-0.9.5": ("0b928f33d975fc6ad9f86c8f283853ad26bdd5b10b7f1542aa2fa15e2289105a", 36),
    "heck-0.5.0": ("2304e00983f87ffb38b55b444b5e3b60a884b5d30c0fca7d82fe33449bbe55ea", 127),
}


def snapshot(root):
    return {file.relative_to(root): hashlib.sha256(file.read_bytes()).digest()
            for file in root.rglob("*") if file.is_file()}


def compare(name, arch, plugin, cli, backend):
    checksum, count = PACKAGES[name]
    cache = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")) / "registry/cache"
    archive = next((p for p in cache.glob(f"*/{name}.crate")
                    if hashlib.sha256(p.read_bytes()).hexdigest() == checksum), None)
    if not archive:
        raise RuntimeError(f"Missing pinned Cargo archive for {name}")
    target = ("riscv64gc" if arch == "riscv64" else arch) + "-unknown-linux-gnu"
    compiler = arch + "-linux-gnu-gcc"
    nightly = library["audit"]["NIGHTLY"]
    sysroot = Path(subprocess.check_output(["rustc", nightly, "--print", "sysroot"], text=True).strip())
    env = dict(os.environ, RUSTUP_TOOLCHAIN=nightly.removeprefix("+"), CARGO=str(sysroot / "bin/cargo"),
               CARGO_INCREMENTAL="0", CARGO_PROFILE_DEV_DEBUG="0", RUST_TEST_THREADS="2")
    if arch != "x86_64":
        env.setdefault("CARGO_TARGET_" + target.upper().replace("-", "_") + "_RUNNER",
                       f"qemu-{arch} -L /usr/{arch}-linux-gnu")
    reference = None
    for engine in ("llvm", "rustle"):
        with tempfile.TemporaryDirectory() as tmp:
            with tarfile.open(archive) as source:
                source.extractall(tmp, filter="data")
            root = Path(tmp) / name
            before = snapshot(root)
            child = dict(env, CARGO_TARGET_DIR=str(Path(tmp) / "target"))
            args = ["test", "--offline", "--target", target]
            if Path("Cargo.lock") in before:
                args.append("--locked")
            if engine == "llvm":
                # Cargo does not propagate RUSTFLAGS to the rustdoc linker.
                cmd = [env["CARGO"], "--config", f"target.{target}.linker='{compiler}'"]
                flags = f"-Clinker={compiler} -Clink-arg=-fuse-ld=bfd"
                child.update(RUSTFLAGS="-Zcodegen-backend=llvm " + flags, RUSTDOCFLAGS=flags)
            else:
                cmd = [cli, "rustle"]
                child.update(RUSTLE_TRACE="1", RUSTLE_ENGINE="cranelift", RUSTLE_CLIF_ONLY="1",
                             RUSTLE_BACKEND=str(backend), RUSTLE_CLIF_BACKEND=str(plugin))
            result = subprocess.run([*cmd, *args], cwd=root, env=child, capture_output=True,
                                    text=True, timeout=1200)
            if result.returncode:
                raise RuntimeError(f"{engine} {target} {name} failed with status {result.returncode}")
            after = snapshot(root)
            if Path("Cargo.lock") not in before:
                after.pop(Path("Cargo.lock"), None)
            if before != after:
                raise RuntimeError(f"{engine} modified the published package")
            rows = library["outcomes"](result.stdout)
            if len(rows) != count or any(status != "ok" for _, status in rows):
                raise RuntimeError(f"Unexpected test results for {name}")
            if engine == "llvm":
                reference = rows
            else:
                items = audit(result.stderr.splitlines())
                if rows != reference:
                    raise RuntimeError(f"Test names or outcomes differ for {name}")
                print(f"{target} {name}: {count} passed, {items} Cranelift items", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("arch", choices=["x86_64", "aarch64", "riscv64", "s390x"])
    parser.add_argument("--package", choices=PACKAGES, action="append")
    parser.add_argument("--cli", type=Path, default=TOOLS.parent / "crates/cli/target/debug/cargo-rustle")
    parser.add_argument("--backend", type=Path,
                        default=TOOLS.parent / "crates/backend/target/debug/librustc_codegen_rustle.so")
    opts = parser.parse_args()
    for name in opts.package or PACKAGES:
        compare(name, opts.arch, opts.plugin.resolve(strict=True),
                opts.cli.resolve(strict=True), opts.backend.resolve(strict=True))
