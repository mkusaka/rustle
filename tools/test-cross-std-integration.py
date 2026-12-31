"""Run pinned GNU/Linux std integration tests natively or under QEMU."""
import argparse
import json
import os
import platform
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

TARGETS = {"x86_64": "x86_64-unknown-linux-gnu", "riscv64": "riscv64gc-unknown-linux-gnu", "aarch64": "aarch64-unknown-linux-gnu"}
# Re-execution and PATH search require a target kernel or binfmt support.
PROCESS = ("process_spawning", "pipe-subprocess")
SUITES = {
    # This upstream macro-resolution regression has no #[test] functions.
    "ambiguous-hash_map": 0,
    "builtin-clone": 1, "create_dir_all_bare": 1, "env": 8, "env_modify": 8,
    "eq-multidispatch": 1, "error": 14, "istr": 5, "log-knows-the-names-of-variants-in-std": 1,
    "minmax-stability-issue-23687": 1, "num": 25, "panic": 1, "path": 35, "seq-compare": 1,
    "slice-from-array-issue-113238": 1, "switch-stdout": 1, "sync_view": 4, "thread": 5,
    "thread_local": 12, "time": 15, "type-name-unsized": 1, "volatile-fat-ptr": 1,
    "sync": 340,
}


def test_manifest(name):
    if name == "pipe-subprocess":
        return '[[test]]\nname = "pipe-subprocess"\npath = "tests/pipe_subprocess.rs"\nharness = false\n'
    suffix = "/lib" if name in ("sync", "thread_local") else ""
    return f'[[test]]\nname = "{name}"\npath = "tests/{name}{suffix}.rs"\n'


def stage_process_runner(directory, rustle_only):
    script = directory / "run.sh"
    engines = "Rustle" if rustle_only else "LLVM Rustle"
    check = "" if rustle_only else "cmp LLVM/pipe Rustle/pipe"
    script.write_text(f"""#!/bin/sh
set -eu
cd "$(dirname "$0")"
export LC_ALL=C RUST_BACKTRACE=0
unset I_AM_THE_CHILD
for engine in {engines}; do
    (
        cd "$engine"
        ./process_spawning --test-threads=1 >result
        grep -Fx 'test issue_15149 ... ok' result
        grep -F 'test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out;' result
        ./pipe-subprocess >pipe
        grep -Fx 'Test pipe_subprocess.rs success' pipe
    )
done
{check}
echo "Both std process tests passed with {engines.replace(' ', ' and ')}"
""")
    script.chmod(0o755)


def run(compiler, plugin, arch, root, suites, build_std, stress, stage=None, rustle_only=False,
        include_ignored=False):
    target = TARGETS[arch]
    query = [compiler, f"-Zcodegen-backend={plugin}", "--print", "sysroot"]
    sysroot = Path(subprocess.check_output(query, text=True, env=dict(os.environ, RUSTC_BOOTSTRAP="1")).strip())
    cargo = sysroot / "bin/cargo"
    library = sysroot / "lib/rustlib/src/rust/library"
    guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
    native = platform.system() == "Linux" and platform.machine() == arch
    runner = [] if native else [f"qemu-{arch}", "-L", guest_lib]
    linker = "gcc" if native else f"{arch}-linux-gnu-gcc"
    shutil.copytree(library / "std/tests", root / "tests")
    (root / ".cargo").mkdir()
    (root / ".cargo/config.toml").write_text(
        '[source.crates-io]\nreplace-with = "vendor"\n[source.vendor]\ndirectory = '
        + json.dumps(str(library / "vendor")) + '\n')
    (root / "Cargo.toml").write_text("""[workspace]
[package]
name = "std_integration_probe"
version = "0.0.0"
edition = "2024"
autotests = false
[dev-dependencies]
rand = { version = "0.9.0", default-features = false, features = ["alloc"] }
rand_xorshift = "0.4.0"
[profile.dev]
debug = 0
incremental = false
[lints.rust]
unexpected_cfgs = { level = "warn", check-cfg = ["cfg(skip_unsupported_miri_tests)"] }
""" + "".join(map(test_manifest, suites)))
    std = ["-Zbuild-std"] if build_std else []
    env = dict(os.environ, RUSTC=str(compiler), RUSTC_BOOTSTRAP="1", CARGO_BUILD_JOBS="1",
               CARGO_INCREMENTAL="0", TMPDIR=str(root), RUST_TEST_THREADS="1")
    engines = [("Rustle", plugin)]
    if rustle_only:
        # Cargo target rustflags do not cover host build scripts and probes.
        wrapper = root / "rustc-wrapper"
        wrapper.write_text("""#!/bin/sh
set -eu
compiler=$1
shift
exec "$compiler" "-Zcodegen-backend=$RUSTLE_TEST_BACKEND" "$@"
""")
        wrapper.chmod(0o755)
        env.update(RUSTC_WRAPPER=str(wrapper), RUSTC_WORKSPACE_WRAPPER="", RUSTLE_TEST_BACKEND=str(plugin),
                   CARGO_ENCODED_RUSTFLAGS="")
    else:
        engines.insert(0, ("LLVM", "llvm"))
    verdict = "passed with Rustle" if rustle_only else "matches LLVM"
    # Stress jobs may take hours under emulation, including compilation
    # on a shared builder. Keep the ordinary CI time limits otherwise.
    build_timeout = None if stress else (7200 if build_std else 1200)
    subprocess.run([cargo, "generate-lockfile", "--offline"], cwd=root, env=env, check=True,
                   timeout=None if stress else 60)
    total = ignored = skipped = 0
    for name in suites:
        results = []
        # On Linux this exact case intentionally acquires (1 << 30) - 2
        # read guards. Keep the other 339 synchronization cases enabled.
        exclude = name == "sync" and not stress
        filters = ["--exact", "--skip", "rwlock::test_rwlock_max_readers"] if exclude else []
        if include_ignored:
            filters.append("--include-ignored")
        skipped += int(exclude)
        for label, engine in engines:
            flags = [f"-Clinker={linker}",
                     "-Zunstable-options", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"]
            if not rustle_only:
                flags.insert(0, f"-Zcodegen-backend={engine}")
            # The pinned sync harness uses the gated std::sync::poison module.
            # Enable it for both engines without modifying the test sources.
            extra = ["--", "-Zcrate-attr=feature(sync_poison_mod)"] if name == "sync" else []
            child = dict(env, CARGO_ENCODED_RUSTFLAGS="\x1f".join(flags), CARGO_TARGET_DIR=str(root / label))
            print(target, name, label, flush=True)
            build = subprocess.run([cargo, "rustc", "--locked", "--offline", "--target", target, *std,
                                    "--test", name, "--message-format=json-render-diagnostics", *extra],
                                   cwd=root, env=child, text=True, stdout=subprocess.PIPE, check=True, timeout=build_timeout)
            binary, = [Path(obj["executable"]) for obj in map(json.loads, build.stdout.splitlines())
                       if obj.get("executable") and obj.get("target", {}).get("name") == name]
            if not binary.resolve(strict=True).is_relative_to((root / label).resolve()):
                raise RuntimeError(f"unexpected test binary outside scratch target: {binary}")
            if stage:
                (stage / label).mkdir(exist_ok=True)
                shutil.copy2(binary, stage / label / name)
                continue
            result = subprocess.run([*runner, binary, "--test-threads=1", *filters], cwd=root, env=env,
                                    text=True, stdout=subprocess.PIPE, timeout=None if stress else 1800)
            if result.returncode:
                print(result.stdout[-3000:], flush=True)
                result.check_returncode()
            # switch-stdout writes directly to descriptor 1 before redirecting it.
            output = result.stdout
            if name == "switch-stdout":
                output = output.replace("test switch_stdout ... foo\nok\n", "test switch_stdout ... ok\n")
            rows = sorted(re.findall(r'^test (.+) \.\.\. (ok|ignored)', output, re.M))
            counts = re.findall(r'^test result: ok\. (\d+) passed; 0 failed; (\d+) ignored; 0 measured; (\d+) filtered out;',
                                result.stdout, re.M)
            expected = [(str(sum(s == "ok" for _, s in rows)), str(sum(s == "ignored" for _, s in rows)), str(int(exclude)))]
            ignored_names = [test for test, status in rows if status == "ignored"]
            allowed = ["oneshot::recv_timeout_before_send"] if name == "sync" and not include_ignored else []
            if (len(rows) + int(exclude) != suites[name] or counts != expected
                    or ignored_names != allowed
                    or len({test for test, _ in rows}) != len(rows)):
                raise RuntimeError(f"incomplete {name} results: {result.stdout[-1000:]}")
            results.append(rows)
            binary.unlink()
        if stage:
            continue
        if not rustle_only and results[0] != results[1]:
            raise RuntimeError(f"{name} differs from LLVM: {set(results[0]) ^ set(results[1])}")
        if name == "ambiguous-hash_map":
            print(f"{target} {name} empty harness {verdict}", flush=True)
            continue
        passed = sum(s == "ok" for _, s in results[0])
        total += passed
        ignored += len(results[0]) - passed
        print(f"{target} {name} {verdict}: {passed} passed, {len(results[0])-passed} ignored", flush=True)
    if stage:
        stage_process_runner(stage, rustle_only)
        print(f"Staged {target} process tests. Run {stage}/run.sh on the target.")
        return
    print(f"{target} std integration {verdict}: {total} passed, {ignored} ignored, {skipped} filtered", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("arch", choices=TARGETS)
    parser.add_argument("--suite", action="append", choices=[*SUITES, "run-time-detect"])
    parser.add_argument("--build-std", action="store_true", help="rebuild std with each backend")
    parser.add_argument("--rustle-only", action="store_true", help="use Rustle for host and target without a control")
    parser.add_argument("--include-ignored", action="store_true", help="also require the timing-sensitive oneshot test")
    parser.add_argument("--stress", action="store_true", help="include all 1,073,741,822 read-lock acquisitions")
    parser.add_argument("--stage-process", type=Path, metavar="DIR",
                        help="prepare the two process tests for a native host or full-system guest")
    args = parser.parse_args()
    if args.stage_process and (args.suite or args.stress or args.include_ignored):
        parser.error("--stage-process selects only the process tests")
    suites = dict(SUITES)
    if args.arch in ("aarch64", "x86_64"):
        suites["run-time-detect"] = 1
    if args.suite:
        if set(args.suite) - suites.keys():
            parser.error("run-time-detect has no RV64 tests on this nightly")
        suites = {name: suites[name] for name in args.suite}
    if args.stage_process:
        args.stage_process.mkdir()
        suites = PROCESS
    with tempfile.TemporaryDirectory() as tmp:
        run(args.compiler.resolve(strict=True), args.plugin.resolve(strict=True), args.arch, Path(tmp),
            suites, args.build_std, args.stress, args.stage_process, args.rustle_only, args.include_ignored)
