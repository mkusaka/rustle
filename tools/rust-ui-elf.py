"""Pinned GNU/Linux run-pass cases with backend-specific requirements."""
import re


CASES = """
abi/stack-probes.rs:x64
attributes/fn-align-dyn.rs
backtrace/backtrace.rs
backtrace/std-backtrace.rs
codegen/no-segfault-with-multiple-codegen-units.rs
explicit-tail-calls/become-cast-return.rs
explicit-tail-calls/become-indirect-return.rs
explicit-tail-calls/callee_is_track_caller.rs
explicit-tail-calls/callee_is_track_caller_polymorphic.rs
explicit-tail-calls/indirect.rs
explicit-tail-calls/tailcc-no-signature-restriction.rs:x86_64
extern/extern-vectorcall.rs:x64
extern/lgamma-linkage.rs
linkage-attr/linkage-attr-does-not-panic-llvm-issue-33992.rs
linkage-attr/raw-dylib/elf/glibc-x86_64.rs
linking/executable-no-mangle-strip.rs
linking/export-executable-symbols.rs
panics/lsda-multiple-action.rs
panics/panic-abort-backtrace-without-debuginfo.rs
panics/unwind-force-no-unwind-tables.rs
runtime/out-of-stack.rs
runtime/signal-alternate-stack-cleanup.rs
""".split()

TAIL_CC = [
    "revisions: x86 x86_64 aarch64",
    "[x86] only-x86",
    "[x86_64] only-x86_64",
    "[aarch64] only-aarch64",
]


VECTORCALL = [
    "revisions: x64 x32",
    "[x64]only-x86_64",
    "[x32]only-x86",
    "[x32]compile-flags: -Ctarget-feature=+sse2",
]

STACK_PROBES = [
    "revisions: aarch64 x32 x64",
    "[aarch64] only-aarch64",
    "[x32] only-x86",
    "[x64] only-x86_64",
]


def files(case):
    return ["auxiliary/rust_test_helpers.c"] if case.partition(":")[0] == "abi/stack-probes.rs" else []


def options(source, revision):
    lines = re.findall(r"^//@[ \t]*(.+)$", source.decode(), re.M)
    if "run-pass" not in lines:
        raise RuntimeError("Expected a run-pass test")
    flags = []
    year = "2015"
    targets = [line for line in lines if line.startswith(("revisions:", "["))]
    if targets or revision:
        if (targets, revision) not in (
            (TAIL_CC, "aarch64"), (STACK_PROBES, "aarch64"),
            (TAIL_CC, "x86_64"), (VECTORCALL, "x64"), (STACK_PROBES, "x64")
        ):
            raise RuntimeError("Unexpected ABI revision")
        flags.append("--cfg=" + revision)
    for line in lines:
        if line == "edition: 2024":
            year = "2024"
        elif line.startswith("compile-flags:"):
            setting = line.partition(":")[2].strip()
            if setting not in {
                "-C codegen-units=8 -O", "-C panic=abort -C opt-level=0 -C debuginfo=0",
                "-C panic=unwind -C force-unwind-tables=n", "-Copt-level=3", "-Cpanic=abort",
                "-Ctarget-feature=-crt-static -Zexport-executable-symbols", "-Cstrip=none", "-g",
            }:
                raise RuntimeError("Unsupported ELF test compiler flags")
            flags.extend(setting.split())
        elif line in targets or line in {
            # These cases use GNU/Linux, static Rust dependencies,
            # a pinned LLVM 23 control and a real executable on both sides.
            "run-pass", "only-x86_64-unknown-linux-gnu", "needs-dynamic-linking",
            "needs-subprocess", "needs-unwind", "ignore-backends: gcc", "no-prefer-dynamic",
            "min-llvm-version: 23", "no-pass-override (checks for a warning produced by codegen)",
        }:
            continue
        elif line.partition(" ")[0].removesuffix(":") not in {
            "ignore-aix", "ignore-android", "ignore-apple", "ignore-arm-unknown-linux-gnueabihf",
            "ignore-cross-compile", "ignore-csky", "ignore-fuchsia", "ignore-loongarch32",
            "ignore-loongarch64", "ignore-mips", "ignore-mips64", "ignore-msvc",
            "ignore-openbsd", "ignore-powerpc", "ignore-powerpc64", "ignore-riscv64",
            "ignore-nto", "ignore-qnx", "ignore-ios", "ignore-tvos", "ignore-visionos",
            "ignore-watchos", "ignore-ohos", "ignore-sgx", "ignore-vxworks",
            "ignore-wasm", "ignore-wasm32", "ignore-windows", "ignore-windows-gnu",
        }:
            raise RuntimeError("Unsupported ELF test directive")
    return year, flags


def messages(fixture, artifacts, label):
    if fixture not in {
        "explicit-tail-calls/callee_is_track_caller.rs",
        "explicit-tail-calls/callee_is_track_caller_polymorphic.rs",
    }:
        return
    if not any(event.get("reason") == "compiler-message"
               and event["message"]["level"] == "warning"
               and (event["message"].get("code") or {}).get("code") == "tail_call_track_caller"
               for event in artifacts):
        raise RuntimeError(f"{label} omitted tail_call_track_caller warning")


def cross_cases(arch, sources):
    names = []
    for case in CASES:
        name, _, revision = case.partition(":")
        source = sources["ui/" + name]
        if b"//@ ignore-cross-compile" in source or b"//@ only-x86_64" in source:
            continue
        if arch == "riscv64" and b"//@ ignore-riscv64" in source:
            continue
        if revision:
            if arch != "aarch64" or b"[aarch64] only-aarch64" not in source:
                continue
            case = name + ":aarch64"
        names.append(case)
    return names
