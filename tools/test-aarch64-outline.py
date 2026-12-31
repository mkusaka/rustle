"""Exercise AArch64 compiler-builtins atomics on baseline and LSE CPUs."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile


SOURCE = """
#![feature(core_intrinsics)]
#![allow(internal_features)]
use core::intrinsics::{self as ops, AtomicOrdering::*};
unsafe extern "C" { fn __rust_enable_lse(); }

#[unsafe(no_mangle)]
#[inline(never)]
unsafe fn exercise(p: *mut u128) {
    unsafe {
        BODY
    }
}

fn main() {
    if std::env::args().nth(1).as_deref() == Some("lse") {
        unsafe { __rust_enable_lse(); }
    }
    let mut value = 0;
    unsafe { exercise(&mut value); }
}
"""


def probe():
    body = []
    for ty in ("u8", "u16", "u32", "u64", "u128"):
        for success, failure in [("Relaxed", "Relaxed"), ("Acquire", "Acquire"),
                                 ("Release", "Relaxed"), ("AcqRel", "Acquire"),
                                 ("SeqCst", "SeqCst")]:
            body.append(f"""
                let a = p.cast::<{ty}>();
                let old = {ty}::MAX - 1;
                let new = (1{ty} << ({ty}::BITS - 1)) + 3;
                a.write(old);
                let cas = ops::atomic_cxchg::<_, {{ {success} }}, {{ {failure} }}>;
                assert_eq!(cas(a, old, new), (old, true));
                let weak = ops::atomic_cxchgweak::<_, {{ {success} }}, {{ {failure} }}>;
                assert_eq!(weak(a, old, 0), (new, false));
                assert_eq!(a.read(), new);
            """)
            if ty == "u128":
                continue
            body.append(f"""
                assert_eq!(ops::atomic_xchg::<_, {{ {success} }}>(a, old), new);
                assert_eq!(ops::atomic_xadd::<_, _, {{ {success} }}>(a, 5{ty}), old);
                assert_eq!(ops::atomic_xsub::<_, _, {{ {success} }}>(a, 4{ty}), 3);
                assert_eq!(ops::atomic_and::<_, _, {{ {success} }}>(a, 0xf0{ty}), {ty}::MAX);
                assert_eq!(ops::atomic_or::<_, _, {{ {success} }}>(a, 5{ty}), 0xf0);
                assert_eq!(ops::atomic_xor::<_, _, {{ {success} }}>(a, 0xff{ty}), 0xf5);
                assert_eq!(a.read(), 10);
            """)
    return SOURCE.replace("BODY", "\n".join(body))


def test(compiler, plugin, target, features, directory):
    args = [compiler, f"-Zcodegen-backend={plugin}", f"--target={target}", "--edition=2024",
            "-Cpanic=abort", "-Ccodegen-units=1",
            "-Clinker=aarch64-linux-gnu-gcc", "-Clink-arg=-fuse-ld=bfd"]
    if features:
        args.append(f"-Ctarget-feature={features}")
    enabled = features in ("", "+outline-atomics")
    cfg = subprocess.check_output(args + ["--print=cfg"], text=True)
    if ('target_feature="outline-atomics"' in cfg.splitlines()) != (features != "-outline-atomics"):
        raise AssertionError(features)
    subprocess.run([*args, "--crate-name=probe", "--emit=obj,link", "-"],
                   text=True, input=probe(), cwd=directory, check=True, timeout=120)
    names = subprocess.check_output(["aarch64-linux-gnu-nm", "-u", "probe.o"],
                                    text=True, cwd=directory)
    actual = {s for s in names.split() if s.startswith("__aarch64_")}
    expected = {f"__aarch64_{op}{size}_{order}"
                for op in ("cas", "swp", "ldadd", "ldclr", "ldset", "ldeor")
                for size in (1, 2, 4, 8, 16) if size < 16 or op == "cas"
                for order in ("relax", "acq", "rel", "acq_rel")} if enabled else set()
    if actual != expected:
        raise AssertionError((target, features, expected - actual, actual - expected))
    if "+lse" not in features:
        subprocess.run(["qemu-aarch64", "-cpu", "cortex-a53", "./probe"], cwd=directory,
                       check=True, timeout=60)
    subprocess.run(["qemu-aarch64", "-cpu", "max", "./probe", "lse"], cwd=directory,
                   check=True, timeout=60)
    print(target, features or "default", len(actual), "external atomic helpers, execution passed")


def check_other_targets(compiler, plugin, directory):
    fixture = runpy.run_path(str(Path(__file__).with_name("test-aarch64-cas.py")))["SOURCE"]
    for target in ("aarch64-unknown-fuchsia", "aarch64-unknown-uefi"):
        features = ("-outline-atomics",) if target.endswith("-fuchsia") else (
            "+outline-atomics", "-outline-atomics")
        for feature in features:
            args = [compiler, f"-Zcodegen-backend={plugin}", f"--target={target}",
                    f"-Ctarget-feature={feature}", "-Cpanic=abort"]
            cfg = subprocess.check_output(args + ["--print=cfg"], text=True)
            if 'target_feature="outline-atomics"' in cfg.splitlines():
                raise AssertionError((target, feature))
            output = Path(directory) / "cas.o"
            subprocess.run([*args, "--crate-type=lib", "--edition=2024", "--emit=obj",
                            "-o", output, "-"], input=fixture, check=True, timeout=60)
            code = output.read_bytes()
            if b"read_cas" not in code or b"__aarch64_cas" in code:
                raise AssertionError((target, feature))
        print(target, "CAS16 kept inline")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        for libc in ("gnu", "musl"):
            for features in ("", "+outline-atomics", "-outline-atomics", "+outline-atomics,+lse"):
                test(*sys.argv[1:], f"aarch64-unknown-linux-{libc}", features, directory)
        check_other_targets(*sys.argv[1:], directory)
