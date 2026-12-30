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

# Counts for the x86-64 Linux host suite.
HOST_PACKAGES = {
    "same-file-1.0.6": ("93fc1dc3aaa9bfed95e02e6eadabb4baf7e3078b0bd1b4d7b6b0b68378900502", 16, 0),
    "walkdir-2.5.0": ("29790946404f91d9c5d06f9874efddea1dc06c5efe94541a7d6863108e3a5e4b", 68, 0),
    "cpufeatures-0.2.17": ("59ed5838eebb26a2bb2e58f6d5b5316989ae9d08bab10e0e6d103e656d1b0280", 3, 0),
    "ppv-lite86-0.2.21": ("85eae3c4ed2f50dcfe72643da4befc30deadb458a9b590d720cde2f2b1e97da9", 2, 8),
    "libc-0.2.192": ("8cccbe505377e09edd634cc071be482879f2a2c6e8503a71693da34dba924308", 17, 5),
}
HOST_SUITE = ("version_check-0.9.5", *HOST_PACKAGES)
# Only expose extra cases on targets with a measured control run.
# ppv-lite86 registers eight ignored x86 SIMD tests only on x86.
NON_X86_COUNTS = {
    "ppv-lite86-0.2.21": (2, 0),
    "libc-0.2.192": (17, 5),
}
# Longer builds require an explicit --package.
OPTIONAL = {
    "cranelift-isle-0.137.0": (
        "b1c5809e8636a37e5a25ecc35242d33d6e7391c49b67488b83446e2898af2a2f", 76, 0),
    "regex-syntax-0.8.8": (
        "7a2d987857b319362043e95f5353c0535c1f58eec5336fdfcf626430af7def58", 195, 0),
    "leb128fmt-0.1.0": (
        "09edd9e8b54e49e587e4f6295a7d29c3ea94d469cb40ab8ca70b288248a81db2", 34, 0),
    "dissimilar-1.0.10": (
        "8975ffdaa0ef3661bfe02dbdcc06c9f829dfafe6a3c474de366a8d5e44276921", 12, 0),
    "scoped-tls-1.0.1": (
        "e1cf6437eb19a8f4a6cc0f7dca544973b0b78843adbfeb3683d1a94a0024a294", 8, 0),
    "shlex-2.0.1": (
        "f8fadd59c855ef2080decdef8ff161eb6661b86933c9d82e5ba29dc602a55aba", 8, 0),
    "rustc-demangle-0.1.28": (
        "b74b56ffa8bb2830709a538c2cbcae9aa062db0d2a42563bfb09bdaae44020eb", 62, 0),
    "strsim-0.11.1": (
        "7da8b5736845d9f2fcb837ea5d9e2628564b3b043a70948a3f0b778838c5fb4f", 107, 0),
    "num-traits-0.2.19": (
        "071dfc062690e90b734c0b2273ce72ad0ffa95f0c74596bc250dcfd960262841", 67, 0),
    "wasmtime-internal-core-50.0.0": (
        "83d4ac46034b149aed44335595402503094a04e3b70d0cff8c169d83437318b8", 104, 2),
}
CASES = {**{name: (*data, 0) for name, data in PACKAGES.items()}, **HOST_PACKAGES, **OPTIONAL}


def counts(name, arch):
    if arch in ("aarch64", "riscv64") and name in OPTIONAL:
        return CASES[name][1:]
    if arch == "x86_64" or name in PACKAGES:
        return CASES[name][1:]
    if arch in ("aarch64", "s390x", "riscv64") and name in NON_X86_COUNTS:
        return NON_X86_COUNTS[name]
    raise ValueError(f"No reference counts for {name} on {arch}")


def validate(name, rows, arch="x86_64"):
    passed, ignored = counts(name, arch)
    if (len(rows) != passed + ignored or library["expected_count"](rows, "ok") != passed
            or library["expected_count"](rows, "ignored") != ignored):
        raise RuntimeError(f"Unexpected test results for {name}")


def snapshot(root):
    return {file.relative_to(root): hashlib.sha256(file.read_bytes()).digest()
            for file in root.rglob("*") if file.is_file()}


def configure_target(env, arch, host):
    triple = ("riscv64gc" if arch == "riscv64" else arch) + "-unknown-linux-gnu"
    if arch == host:
        return triple, "gcc"
    runner = "CARGO_TARGET_" + triple.upper().replace("-", "_") + "_RUNNER"
    if runner not in env:
        # Pass the prefix separately so Cargo never splits a path containing spaces.
        env[runner] = f"qemu-{arch}"
        prefix = env.get("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu")
        env["QEMU_LD_PREFIX"] = env.get(f"QEMU_{arch.upper()}_LD_PREFIX", prefix)
    return triple, f"{arch}-linux-gnu-gcc"


def compare(name, arch, plugin, cli, backend):
    checksum = CASES[name][0]
    count, ignored = counts(name, arch)
    cargo_home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")).absolute()
    cache = cargo_home / "registry/cache"
    archive = next((p for p in cache.glob(f"*/{name}.crate")
                    if hashlib.sha256(p.read_bytes()).hexdigest() == checksum), None)
    if not archive:
        raise RuntimeError(f"Missing pinned Cargo archive for {name}")
    nightly = library["audit"]["NIGHTLY"]
    sysroot = Path(subprocess.check_output(["rustc", nightly, "--print", "sysroot"], text=True).strip())
    env = dict(os.environ, RUSTUP_TOOLCHAIN=nightly.removeprefix("+"), CARGO=str(sysroot / "bin/cargo"),
               CARGO_INCREMENTAL="0", CARGO_PROFILE_DEV_DEBUG="0", RUST_TEST_THREADS="2")
    env["CARGO_HOME"] = str(cargo_home)
    target, compiler = configure_target(env, arch, os.uname().machine)
    reference = None
    reference_lock = None
    for engine in ("llvm", "rustle"):
        with tempfile.TemporaryDirectory() as tmp:
            with tarfile.open(archive) as source:
                source.extractall(tmp, filter="data")
            root = Path(tmp) / name
            before = snapshot(root)
            target_dir = str(Path(tmp) / "target")
            child = dict(env, CARGO_TARGET_DIR=target_dir, CARGO_BUILD_BUILD_DIR=target_dir)
            args = ["test", "--offline", "--target", target]
            if name == "num-traits-0.2.19":
                # Keep the numerical comparison separate from the many doctest binaries.
                args.extend(["--lib", "--tests"])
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
                lock = after.pop(Path("Cargo.lock"), None)
                if not lock or (engine == "rustle" and lock != reference_lock):
                    raise RuntimeError(f"Missing or differing generated lockfiles for {name}")
                reference_lock = lock
            if before != after:
                raise RuntimeError(f"{engine} modified the published package")
            rows = library["outcomes"](result.stdout)
            validate(name, rows, arch)
            if engine == "llvm":
                reference = rows
            else:
                items = audit(result.stderr.splitlines())
                if rows != reference:
                    raise RuntimeError(f"Test names or outcomes differ for {name}")
                skipped = f", {ignored} ignored" if ignored else ""
                print(f"{target} {name}: {count} passed{skipped}, {items} Cranelift items", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("arch", choices=["x86_64", "aarch64", "riscv64", "s390x"])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--package", choices=CASES, action="append")
    group.add_argument("--host-suite", action="store_true", help="six pinned x86_64 Linux test suites")
    parser.add_argument("--cli", type=Path, default=TOOLS.parent / "crates/cli/target/debug/cargo-rustle")
    parser.add_argument("--backend", type=Path,
                        default=TOOLS.parent / "crates/backend/target/debug/librustc_codegen_rustle.so")
    opts = parser.parse_args()
    selected = HOST_SUITE if opts.host_suite else opts.package or PACKAGES
    if opts.host_suite and opts.arch != "x86_64":
        parser.error("--host-suite requires x86_64")
    try:
        for name in selected:
            counts(name, opts.arch)
    except ValueError as error:
        parser.error(str(error))
    for name in selected:
        try:
            compare(name, opts.arch, opts.plugin.resolve(strict=True),
                    opts.cli.resolve(strict=True), opts.backend.resolve(strict=True))
        except RuntimeError as error:
            raise SystemExit(str(error)) from None
        except (OSError, subprocess.SubprocessError, tarfile.TarError, ValueError):
            raise SystemExit(f"Could not complete {name}. Check the pinned toolchain, artifacts and cache.") from None
