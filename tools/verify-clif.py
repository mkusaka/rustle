"""Exercise staged codegen before publishing a compiler or standalone backend."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

tools = Path(__file__).resolve().parent
compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
subprocess.run([sys.executable, tools / "check-intrinsics.py", "--verify", compiler, backend],
               env=env, check=True)
cmd = [compiler, f"-Zcodegen-backend={backend}"]
with tempfile.TemporaryDirectory() as directory:
    def rustc(*args):
        return subprocess.run([*cmd, *args], env=env, cwd=directory, check=True,
                              text=True, stdout=subprocess.PIPE).stdout

    for panic in ("abort", "unwind"):
        for level in (0, 3):
            rustc("--edition=2024", "--crate-type=lib", "--emit=obj", f"-Cpanic={panic}",
                  f"-Copt-level={level}", tools / "test-unreachable-input.rs")

    for level in (0, 3):
        rustc("--edition=2024", "--crate-type=rlib", "-Ccodegen-units=1", f"-Copt-level={level}",
              tools / "test-big-stack.rs", "-o", "stack.rlib")
        for symbol in ("large_five", "large_return"):
            code = subprocess.check_output(["objdump", "-d", "--disassemble=" + symbol, "stack.rlib"],
                                           cwd=directory, text=True)
            if "%rsp,%r9" not in code or "0x40000000000" not in code:
                raise SystemExit(f"Missing large stack adapter for {symbol}")

        code = subprocess.check_output(["objdump", "-d", "--disassemble=large_tuple", "stack.rlib"],
                                       cwd=directory, text=True)
        # The seventh argument remains first on the stack. The frame
        # pointer follows it, pointing beyond both outgoing eightbytes.
        if not all(part in code for part in ("movabs", "-0x1000(%rsp)", "%rax,0x8(%rsp)")):
            raise SystemExit("Missing oversized tuple frame or private stack argument")

    if "(rustle-thin-local-v1)" in rustc("-vV").split():
        subprocess.run([sys.executable, tools / "test-thin-local.py", compiler, backend],
                       env=env, check=True)

    for flags, enabled, disabled in (
        ("+avx2", ("sse4.2", "avx", "avx2"), ()),
        ("+avx2,-avx2", ("avx",), ("avx2",)),
        ("+sse4.2,-sse4.1", ("ssse3",), ("sse4.1", "sse4.2")),
    ):
        cfg = rustc("-Ctarget-feature=" + flags, "--print", "cfg").splitlines()
        for feature in (*enabled, *disabled):
            if (f'target_feature="{feature}"' in cfg) != (feature in enabled):
                raise SystemExit(f"Incorrect cfg for {feature} with {flags}")
    subprocess.run([sys.executable, tools / "test-verbatim-symbols.py", compiler, backend],
                   env=env, check=True)
    binary = Path(directory) / "varargs"
    # The small worker stack deliberately cannot hold the intermediate
    # arrays. Only optimized lowering promises to forward their fills.
    rustc("--edition=2024", "-Clinker=gcc", "-Clinker-features=-lld",
          "-Clink-arg=-fuse-ld=bfd", "-Copt-level=3", "-Cdebuginfo=0",
          tools / "test-forward-fill.rs", "-o", binary)
    subprocess.run([binary], env=env, check=True, timeout=30)
    for source in ("test-varargs.rs", "test-va-list.rs", "test-asm-labels.rs",
                   "test-asm-masks.rs", "test-asm-pressure.rs", "test-asm-rbx.rs",
                   "test-asm-wide.rs", "test-asm-unwind.rs", "test-win64-unwind.rs", "test-win64-half.rs", "test-win64-floats.rs", "test-asm-frame.rs", "test-tail-calls.rs",
                   "test-const-pool.rs", "test-const-index.rs", "test-pair-transmute.rs", "test-big-simd.rs", "test-vectorcall.rs", "waker-clones.rs"):
        for level in ("0", "3"):
            rustc("--edition=2024", "-Clinker=gcc", "-Clinker-features=-lld",
                  "-Clink-arg=-fuse-ld=bfd", "-Copt-level=" + level,
                  tools / source, "-o", binary)
            subprocess.run([binary], env=env, check=True, timeout=30)
            if source == "test-const-index.rs":
                for case in ("bounds", "short", "dynamic", "wide", "signed"):
                    panic = subprocess.run([binary, case], env=env, capture_output=True, timeout=30)
                    if panic.returncode == 0 or b"index out of bounds" not in panic.stderr:
                        raise SystemExit(f"Byte-table lookup lost its bounds check for {case}")
                for name in ("lookup", "lookup_byte"):
                    code = subprocess.check_output(["objdump", "-d", "--disassemble=" + name, binary],
                                                   text=True, env=env)
                    if f"<{name}>:" not in code or (level == "3" and "memcpy" in code):
                        raise SystemExit("Missing lookup or redundant optimized byte-table copy")
                    if level == "3" and name == "lookup_byte" and "call" in code:
                        raise SystemExit("Unnecessary failure path for a byte indexing 256 entries")
            if source == "test-const-pool.rs":
                symbols = subprocess.check_output(["gcc-nm", "--defined-only", binary],
                                                  text=True, env=env)
                names = {line.split()[-1] for line in symbols.splitlines() if line.strip()}
                expected = {"KEPT_ZERO", "KEPT_OTHER_ZERO", "KEPT_VALUE"}
                if missing := expected - names:
                    raise SystemExit(f"Linker discarded retained statics: {sorted(missing)}")

    for level in ("0", "3"):
        source = tools / "test-preserve-none.rs"
        library = Path(directory) / "libprovider.rlib"
        rustc("--edition=2024", "--crate-type=rlib", "--crate-name=provider", "--cfg=provider",
              "-Copt-level=" + level, source, "-o", library)
        rustc("--edition=2024", "--extern", f"provider={library}", "-Clinker=gcc",
              "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-Copt-level=" + level,
              source, "-o", binary)
        subprocess.run([binary], env=env, check=True, timeout=30)

    # Compile both paths on every runner. Execute the feature-specific
    # binary only if the host advertises CX16 independently of rustc cfg.
    flags = [line.split() for line in Path("/proc/cpuinfo").read_text().splitlines()
             if line.startswith("flags")]
    cx16 = bool(flags) and all("cx16" in cpu for cpu in flags)
    for source, native in (
        ("test-cmpxchg.rs", False),
        ("test-atomic128.rs", False),
        ("test-atomic128.rs", True),
    ):
        for level in ("0", "3"):
            rustc("--edition=2024", "-Clinker=gcc", "-Clinker-features=-lld",
                  "-Clink-arg=-fuse-ld=bfd", "-Copt-level=" + level,
                  "-Ctarget-feature=" + ("+" if native else "-") + "cmpxchg16b",
                  tools / source, "-o", binary)
            if not native or cx16:
                subprocess.run([binary], env=env, check=True, timeout=30)

# Run all independent probes even when an earlier one fails. Report
# fixed script names so a failure never prints local compiler paths.
failed = []
for script in ("test-cross-objects.py", "xray-test.py", "ffi-varargs/test.py", "test-emit-obj.py", "test-cpu-cfg.py", "test-emutls.py", "test-movrs.py",
               "test-simd-views.py", "test-volatile.py", "test-small-fill.py", "test-wide-constant.py", "test-intrinsic-fallback.py",
               "test-native-coverage.py", "test-native-pgo.py", "test-sample-reader.py", "test-compression.py", "test-codegen-options.py", "test-unwind-tables.py", "test-visibility.py", "test-odr.py", "test-available.py", "test-offload-query.py", "test-autodiff.py", "test-debug-profile.py", "test-interrupt.py", "test-split-dwarf.py", "test-slice-debug.py", "test-debug-locals.py", "cf-return-test.py", "test-jump-tables.py", "test-retag.py", "test-return-thunk.py", "test-retpoline.py", "test-lto.py", "mcount-test.py", "test-stack-sizes.py",
               "stack-protector-test.py", "patchable-entry-test.py", "function-sections-test.py", "test-backend-requests.py",
               "test-nostd-memory.py", "test-eii.py"):
    result = subprocess.run([sys.executable, tools / script, compiler, backend], env=env)
    if result.returncode:
        failed.append(script)
        print(f"Failed {script} (status {result.returncode})", file=sys.stderr, flush=True)
if failed:
    raise SystemExit("Failed Cranelift checks: " + ", ".join(failed))
