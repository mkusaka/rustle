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
edits = runpy.run_path(str(ROOT / "tools/check-portable-edits.py"))
environment = edits["environment"]
ARM_HOST = edits["ARM_HOST"]


def check_test_watch(host, product, *, late=False):
    # Once configured, only the profile in the normally ignored Cargo output
    # tree changes. Exercise warm discovery and adding the first config.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        project = root / "workspace"
        (project / "member/src").mkdir(parents=True)
        (project / "Cargo.toml").write_text(
            '[workspace]\nresolver="2"\nmembers=["member"]\n'
            '[profile.training]\ninherits="dev"\nincremental=false\ndebug=0\n')
        (project / "member/Cargo.toml").write_text(
            '[package]\nname="sample_check"\nversion="0.1.0"\nedition="2024"\n')
        source = project / "member/src/lib.rs"
        source.write_text(
            '#[test]\nfn check(){assert_eq!(std::hint::black_box(7), 7);}\n')
        env = environment(host, product, False)
        # Native sample profiles currently require x86-64. On ARM64,
        # exercise a real libtest failure and recovery instead.
        if not ARM_HOST:
            profile = project / "target/samples input.prof"
            profile.parent.mkdir()
            valid = "choose:2001:10\n 2: 2000\n 4.0: 1\n"
            profile.write_text(valid)
            (project / ".cargo").mkdir()
            config = project / ".cargo/config.toml"
            contents = ("[target.'cfg(unix)']\nrustflags=" +
                        json.dumps(["-C", f"profile-sample-use={profile}"]) + "\n")
            if late:
                env["CARGO_HOME"] = str(root / "cargo-home")
            else:
                config.write_text(contents)
        env.update(CARGO_INCREMENTAL="0", LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(root / "loader"))
        cargo = host / "bin/cargo"
        subprocess.run([cargo, "generate-lockfile", "--offline"], cwd=project, env=env,
                       check=True, capture_output=True, timeout=60)
        # A fresh unit need not call the wrapper again when watch starts.
        subprocess.run([cargo, "rustle", "test", "--workspace", "--lib", "--profile",
                        "training", "--offline", "--locked"], cwd=project, env=env,
                       check=True, capture_output=True, timeout=90)
        log = root / "events"
        with log.open("w") as out:
            watch = subprocess.Popen(
                [cargo, "rustle", "watch", "--run-tests", "--workspace", "--lib",
                 "--profile", "training", "--offline", "--locked"],
                cwd=project, env=env, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)

            def expect(status, count=1):
                deadline = time.monotonic() + 90
                while watch.poll() is None and time.monotonic() < deadline:
                    events = log.read_text(errors="replace")
                    if events.count(f"cargo test exit status: {status}") >= count:
                        return events
                    time.sleep(0.05)
                raise SystemExit(f"Missing workspace test watch status {status}")

            try:
                expect(0)
                if ARM_HOST:
                    original = source.read_text()
                    source.write_text(original.replace("black_box(7)", "black_box(8)"))
                    if "test result: FAILED" not in expect(101):
                        raise SystemExit("Missing failed ARM64 libtest")
                    source.write_text(original)
                    expect(0, count=2)
                else:
                    if late:
                        config.write_text(contents)
                        expect(0, count=2)
                    staged = profile.with_suffix(".tmp")
                    staged.write_text(valid.replace("4.0:", "4.1:"))
                    stamp = time.time() + 2
                    os.utime(staged, (stamp, stamp))
                    staged.replace(profile)
                    if "Invalid sample text profile" not in expect(101):
                        raise SystemExit("Failed to revalidate workspace sample profile")
            finally:
                if watch.poll() is None:
                    os.killpg(watch.pid, signal.SIGTERM)
                watch.wait(timeout=15)
        runpy.run_path(str(ROOT / "tools/verify-cranelift.py"))["audit_loader"](root, strict=True)


def watch_environment(host, product, root):
    env = environment(host, product, False)
    # The resident compiler and the incremental x86 linker are independent.
    # Native ARM64 can preload rustc_driver while retaining oneshot linking.
    env.update(CARGO_INCREMENTAL="0", LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(root / "loader"),
               RUSTLE_RESIDENT="1", RUSTLE_MODE="oneshot")
    if env.get("RUSTLE_CLIF_ONLY") != "1":
        env.update(RUSTLE_MODE="daemon", RUSTLE_SOCKET=str(root / "ipc/d"),
                   RUSTLE_LINK_TRACE=str(root / "links"))
    return env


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
        env = watch_environment(host, product, root)
        daemon = env["RUSTLE_MODE"] == "daemon"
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
                wait_for("bad watch edit")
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
                if daemon:
                    subprocess.run([ROOT / "bin/rustle-driver", "daemon", "stop"], env=env,
                                   capture_output=True, timeout=15)

        if events.count("watch result ") != 5:
            raise SystemExit("Stale watch execution")
        if (events.count("resident compiler status 0") < 5
                or events.count("resident compiler status 1") < 2
                or "resident compiler unavailable" in events):
            raise SystemExit("Stale execution or missing resident build")
        if daemon:
            leaves = [json.loads(line.split(": ", 1)[1]) for line in events.splitlines()
                      if line.startswith("rustle-leaves: ")]
            if {"sent": 1, "reused": 1} not in leaves:
                raise SystemExit("Missing changed-body transfer")
            links_seen = [json.loads(line) for line in Path(env["RUSTLE_LINK_TRACE"]).read_text().splitlines()]
            if not any(e["hit"] and e["changed"] == 1 for e in links_seen):
                raise SystemExit("Missing incremental ELF update: " + str(links_seen))
        rows = [json.loads(line[8:]) for line in events.splitlines() if line.startswith("rustle: {")]
        if len(rows) < 2 or any(r["backend"] != "cranelift" or r["llvm"] or r["llvm_items"] for r in rows):
            raise SystemExit("Unexpected codegen trace")
        runpy.run_path(str(ROOT / "tools/verify-cranelift.py"))["audit_loader"](root, strict=True)
        if not daemon and (any(r["rattle_functions"] for r in rows)
                           or not any(r["cranelift_items"] for r in rows)):
            raise SystemExit("Expected Cranelift-only watch codegen")
        mode = "Resident" if daemon else "Cranelift-only resident"
        print(f"{mode} watch recovered from a bad edit without loading LLVM")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    args = parser.parse_args()
    check(args.host.resolve(strict=True), args.portable.resolve(strict=True))
    check_test_watch(args.host.resolve(strict=True), args.portable.resolve(strict=True))
    if not ARM_HOST:
        check_test_watch(args.host.resolve(strict=True), args.portable.resolve(strict=True), late=True)
