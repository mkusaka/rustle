#!/usr/bin/env python3
"""Cargo external subcommand and rustc wrapper for Rustle."""
import hashlib
import json
import mmap
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = str(ROOT / "bin/rustle-ohm-mir")
TARGET = "x86_64-unknown-linux-gnu"
MARKER = b"RUSTLE_RUSTC_V1\0"
USAGE = """cargo [+toolchain] rustle build|run [Cargo arguments]
cargo [+toolchain] rustle test [--test NAME] [--no-run] (harness=false only)
cargo [+toolchain] rustle watch [--run] [Cargo arguments]
cargo [+toolchain] rustle doctor
cargo [+toolchain] rustle daemon start|status|stop

Set RUSTLE_BACKEND to the dylib built with the selected rustc.
Set RUSTLE_TOOLCHAIN to explicitly select a different rustup rustc for this Cargo.
Set RUSTLE_OHM_MIR=1 for the experimental single-bin Ohm MIR text bridge.
Set RUSTLE_MODE=daemon to keep incremental compiler state and RUSTLE_TRACE=1 for counters.
Set RUSTLE_ENGINE=baseline or verified with RUSTLE_VERIFIED for reference builds.
Use --release for oneshot O3 builds with the MIR adapter.
Set RUSTLE_EXTENDED=1 for experimental optimized MIR with the native plugin.
Target x86_64-unknown-linux-gnu only.
"""


class Error(Exception):
    pass


def option(args, name):
    for i, arg in enumerate(args):
        if arg.startswith(name + "="):
            return arg[len(name) + 1:]
        if arg == name:
            if i + 1 == len(args):
                raise Error("missing argument to " + name)
            return args[i + 1]
    return None


def wrapper(args):
    """Cargo passes the compiler as argv[1]. Preserve host and probe invocations."""
    rustc, *flags = args
    target = option(flags, "--target")
    probe = any(f in ("-vV", "-V", "--version", "--print") or f.startswith("--print=")
                for f in flags)
    if target and not probe and "--crate-name" in flags:
        if target != TARGET:
            raise Error(f"unsupported target {target}")
        if any("codegen-backend" in f for f in flags):
            raise Error("conflicting backend specified in rustflags")
        if any(f.startswith("panic=") and f != "panic=abort" for f in flags):
            raise Error("Rustle requires panic=abort")
        if "--test" in flags:
            raise Error("libtest is unsupported; select a harness=false test with --test NAME")
        if os.environ.get("RUSTLE_OHM_MIR") == "1":
            if option(flags, "--crate-type") != "bin" and not (
                    option(flags, "--crate-type") is None and ("--cfg", "test") in zip(flags, flags[1:])):
                raise Error("Ohm MIR text mode supports only a single target binary")
            os.execv(BRIDGE, [BRIDGE, rustc, *flags, "-Cpanic=abort"])
        if os.environ.get("RUSTLE_EXTENDED") == "1":
            flags.append("-Zmir-opt-level=4")
        if option(flags, "--crate-type") in ("lib", "rlib"):
            os.environ.pop("RUSTLE_MIR_OUT", None)
        flags += ["-Zcodegen-backend=" + os.environ["RUSTLE_BACKEND"],
                  "-Zalways-encode-mir", "-Cpanic=abort"]
    os.execvp(rustc, [rustc, *flags])


def output(*cmd, env=None):
    return subprocess.check_output(cmd, env=env).decode().strip()


def file_identity(path):
    # Local cache invalidation, not provenance. Avoid rereading the compiler and
    # plugin binaries for every no-op Cargo invocation.
    st = path.stat()
    return repr((str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)).encode()


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1 << 20), b""):
            digest.update(data)
    return digest.hexdigest()


def configure(env, doctor=False):
    if env.get("RUSTLE_SYNC", "1") not in ("0", "1"):
        raise Error("expected RUSTLE_SYNC=0 or 1")
    bridge = env.get("RUSTLE_OHM_MIR") == "1"
    if env.get("RUSTLE_EXTENDED", "0") not in ("0", "1"):
        raise Error("expected RUSTLE_EXTENDED=0 or 1")
    if bridge and env.get("RUSTLE_EXTENDED") == "1":
        raise Error("RUSTLE_EXTENDED requires the native rustc plugin")
    if bridge and env.get("RUSTLE_TOOLCHAIN"):
        raise Error("choose either RUSTLE_OHM_MIR or RUSTLE_TOOLCHAIN")
    if selected := env.get("RUSTLE_TOOLCHAIN"):
        # Keep the caller's Cargo. rustup chooses only rustc and rustdoc here.
        for tool in ("rustc", "rustdoc"):
            env[tool.upper()] = output("rustup", "which", "--toolchain", selected, tool)
        lib = Path(env["RUSTC"]).parents[1] / "lib"
        env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, (str(lib), env.get("LD_LIBRARY_PATH"))))
        if "(ohm-" in output(env.get("CARGO", "cargo"), "-V"):
            env["RUSTLE_OHM_HYBRID"] = "1"
        print(f"rustle: using selected Cargo with {selected} rustc", file=sys.stderr)
    compiler = env.get("RUSTC") or "rustc"
    env["RUSTC"] = compiler
    vv = output(compiler, "-vV", env=env)
    host = next((line[6:] for line in vv.splitlines() if line.startswith("host: ")), "")
    backend = Path(env.get("RUSTLE_BACKEND", ROOT / "crates/backend/target/debug/librustc_codegen_rustle.so")).resolve()
    driver = Path(env.get("RUSTLE_DRIVER", ROOT / "bin/rustle-driver")).resolve()
    if doctor:
        print(vv)
        if not env.get("CI"):
            print("sysroot:", output(compiler, "--print", "sysroot", env=env))
        print("target:", TARGET)
        print("cargo:", output(env.get("CARGO", "cargo"), "-V"), flush=True)
    if host != TARGET:
        raise Error(f"unsupported host {host}")
    if bridge:
        if "(ohm-" not in vv:
            raise Error("RUSTLE_OHM_MIR requires an Ohm compiler")
        print("rustle: using the experimental single-bin Ohm MIR text bridge", file=sys.stderr)
        backend = Path(BRIDGE)
    else:
        if not backend.is_file():
            raise Error("backend not built; build crates/backend or set RUSTLE_BACKEND")
        with backend.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as blob:
            if blob.find(MARKER + vv.encode() + b"\n\0") < 0:
                raise Error("backend/compiler mismatch; rebuild with this rustc and matching rustc-dev")
    if not driver.is_file() or not os.access(driver, os.X_OK):
        raise Error("RUSTLE_DRIVER must be an executable file")
    if driver == (ROOT / "bin/rustle-driver").resolve():
        env["RUSTLE_BUILTIN_DRIVER"] = "1"
    else:
        env.pop("RUSTLE_BUILTIN_DRIVER", None)
    env.update(RUSTLE_BACKEND=str(backend), RUSTLE_DRIVER=str(driver))
    key = hashlib.sha256(file_identity(backend))
    key.update(vv.encode())
    key.update(output(env.get("CARGO", "cargo"), "-V").encode())
    key.update(Path(__file__).read_bytes())
    key.update((ROOT / "bin/rustle-wrapper").read_bytes())
    key.update(driver.read_bytes())
    for path in sorted((ROOT / "rustle").glob("*.py")):
        key.update(path.read_bytes())
    if doctor:
        env.pop("RUSTLE_MIR_OUT", None)
    elif dump := env.get("RUSTLE_MIR_OUT"):
        # Cargo may invoke rustc from a workspace member directory.
        env["RUSTLE_MIR_OUT"] = str(Path(dump).absolute())
    for name in ("RUSTLE_TOOLCHAIN", "RUSTLE_ENGINE", "RUSTLE_MODE", "RUSTLE_RATTLE",
                 "RUSTLE_SOCKET", "RUSTLE_SYNC", "RUSTLE_MIR_OUT",
                 "RUSTLE_EXTENDED", "RUSTLE_SHARE_GENERICS"):
        key.update(name.encode() + b"=" + env.get(name, "").encode() + b"\0")
    engine = env.get("RUSTLE_ENGINE", "rattle")
    if engine == "o3" and (bridge or not env.get("RUSTLE_BUILTIN_DRIVER")):
        raise Error("O3 requires the native CLI for Ohm and the built-in driver")
    if engine not in ("rattle", "verified", "baseline", "direct", "o3"):
        raise Error("unknown RUSTLE_ENGINE")
    if engine not in ("rattle", "direct") and env.get("RUSTLE_MODE") == "daemon":
        raise Error(f"{engine} only supports oneshot builds")
    variable, default = {
        "rattle": ("RUSTLE_RATTLE", "rattle"),
        "direct": ("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter"),
        "o3": ("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter"),
    }.get(engine, ("RUSTLE_VERIFIED", "verified"))
    path = shutil.which(env.get(variable, default))
    if not path:
        raise Error(f"set {variable} to the {default} executable")
    env[variable] = str(Path(path).resolve())
    key.update(file_identity(Path(path).resolve()))
    if doctor:
        print(default, "sha256:", sha256(Path(path)))
        print("backend sha256:", sha256(backend), flush=True)
    return key.hexdigest()[:20]


def probe(env):
    compiler = env.get("RUSTC") or "rustc"
    cmd = [compiler, "--target", TARGET, "-Cpanic=abort"]
    if env.get("RUSTLE_OHM_MIR") == "1":
        cmd.insert(0, BRIDGE)
        print("Ohm text bridge selected (no plugin)", flush=True)
    else:
        cmd += ["-Zcodegen-backend=" + env["RUSTLE_BACKEND"], "-Zalways-encode-mir"]
        subprocess.run([*cmd, "--print", "target-cpus"],
                       env=env, check=True, stdout=subprocess.DEVNULL)
        print("backend load: ok", flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "probe"
        source = b"""#![no_std]
#![no_main]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }
pub fn entry() -> u8 { 42 }
"""
        path = Path(tmp) / "probe.rs"
        path.write_bytes(source)
        subprocess.run([*cmd, "--crate-name", "probe", "--crate-type", "bin", path, "-o", exe],
                       env=env, check=True)
        if not exe.read_bytes().startswith(b"\x7fELF"):
            raise Error("probe output is not ELF")
        print("ELF generation: ok", flush=True)
        if subprocess.run([exe], timeout=5).returncode != 42:
            raise Error("unexpected exit code from Rustle probe")
        print("ELF execution: ok (42)")


def plan(command, args, env):
    split = args.index("--") if "--" in args else len(args)
    flags, tail = args[:split], args[split:]
    if any(env.get(k) for k in ("RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER",
                                "CARGO_BUILD_RUSTC_WRAPPER", "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER")):
        raise Error("remove conflicting rustc wrapper before launching Rustle")
    profile = option(flags, "--profile")
    if profile not in (None, "dev", "release"):
        raise Error("expected --profile dev or release")
    short_release = any(flag.startswith("-") and flag[1:].lstrip("qv").startswith("r") for flag in flags)
    if "--release" in flags or short_release or profile == "release":
        if env.get("RUSTLE_ENGINE", "rattle") not in ("rattle", "direct", "o3"):
            raise Error("--release requires the O3 adapter")
        if env.get("RUSTLE_MODE") == "daemon" or command == "watch":
            raise Error("O3 only supports oneshot builds")
        env["RUSTLE_ENGINE"] = "o3"
    if {"--bench", "--benches", "--all-targets", "--doc"} & set(flags) or (
            command != "test" and ("--tests" in flags or option(flags, "--test") is not None)):
        raise Error("use cargo rustle test for harness=false test targets")
    if command == "test":
        if "--tests" not in flags and option(flags, "--test") is None:
            flags.append("--tests")
        flags.append("-Zpanic-abort-tests")
    if option(flags, "--target") not in (None, TARGET):
        raise Error("unsupported target; expected " + TARGET)
    if env.get("RUSTLE_MODE", "oneshot") not in ("oneshot", "daemon"):
        raise Error("expected RUSTLE_MODE=oneshot or daemon")
    if command == "watch":
        env["RUSTLE_MODE"] = "daemon"
        command = "run" if "--run" in flags else "build"
        flags = [flag for flag in flags if flag != "--run"]
    key = configure(env)
    cargo = env.get("CARGO") or "cargo"
    if env.get("RUSTLE_OHM_HYBRID") == "1" or env.get("RUSTLE_OHM_MIR") == "1":
        # Ohm defaults include rustc-only flags and relink-only artifacts.
        flags.append("-Zohm-defaults=no")
    manifest = option(flags, "--manifest-path")
    metadata = json.loads(output(cargo, "metadata", "--format-version=1", "--no-deps",
                                 *(["--manifest-path", manifest] if manifest else []), env=env))
    base = option(flags, "--target-dir") or metadata["target_directory"]
    if "--target-dir" in flags:
        index = flags.index("--target-dir")
        del flags[index:index + 2]
    flags = [f for f in flags if not f.startswith("--target-dir=")]
    if option(flags, "--target") is None:
        flags.extend(["--target", TARGET])
    out = str(Path(base).resolve() / "rustle" / key)
    env.update(CARGO_TARGET_DIR=out, CARGO_BUILD_BUILD_DIR=out,
               CARGO_PROFILE_DEV_PANIC="abort", CARGO_PROFILE_RELEASE_PANIC="abort",
               RUSTC_WRAPPER=str(ROOT / "bin/rustle-wrapper"), RUSTLE_WRAPPING="1")
    cmd = [cargo, command, *flags, *tail]
    return cmd, Path(metadata["workspace_root"]), Path(metadata["target_directory"])


def fingerprint(root, excludes):
    values = []
    for directory, dirs, files in os.walk(root):
        path = Path(directory)
        dirs[:] = sorted(d for d in dirs if d not in (".git", "target") and path / d not in excludes)
        for name in sorted(files):
            p = path / name
            try:
                if not p.is_symlink() and p.is_file():
                    st = p.stat()
                    values.append((p, st.st_mtime_ns, st.st_size))
            except FileNotFoundError:
                pass
    return values


def watch(cmd, root, excludes, env):
    previous = None
    while True:
        state = fingerprint(root, excludes)
        if state != previous:
            time.sleep(0.1)
            previous = fingerprint(root, excludes)
            if cmd[1] == "run":
                with subprocess.Popen(cmd, env=env) as child:
                    try:
                        while child.poll() is None:
                            time.sleep(0.1)
                            executable = Path(f"/proc/{child.pid}/exe")
                            if (fingerprint(root, excludes) != previous and
                                    executable.resolve().is_relative_to(env["CARGO_TARGET_DIR"])):
                                child.kill()
                                break
                    finally:
                        if child.poll() is None:
                            child.kill()
                        status = child.wait()
                    print(f"rustle: cargo run exit status: {status}, waiting for edits", file=sys.stderr)
            elif subprocess.run(cmd, env=env).returncode:
                print("rustle: build failed, waiting for edits", file=sys.stderr)
        time.sleep(0.25)


def main(args):
    if os.environ.get("RUSTLE_WRAPPING") == "1" and args and args[0] != "rustle":
        wrapper(args)
    if args and args[0] == "rustle":
        args = args[1:]
    if not args or args[0] in ("help", "-h", "--help"):
        print(USAGE)
        return
    command, *rest = args
    env = os.environ.copy()
    if command == "doctor":
        configure(env, doctor=True)
        probe(env)
        return
    if command == "daemon" and rest in (["start"], ["status"], ["stop"]):
        driver = env.get("RUSTLE_DRIVER", str(ROOT / "bin/rustle-driver"))
        os.execvp(driver, [driver, command, *rest])
    if command not in ("build", "run", "watch", "test"):
        raise Error(f"unsupported command {command}; see cargo rustle help")
    cmd, root, target = plan(command, rest, env)
    if command == "watch":
        watch(cmd, root, {target, Path(env["CARGO_TARGET_DIR"])}, env)
    else:
        os.execvpe(cmd[0], cmd, env)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        sys.exit(130)
    except (Error, OSError, subprocess.SubprocessError, ValueError) as exc:
        sys.exit(f"rustle: {exc}")
