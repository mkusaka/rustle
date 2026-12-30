"""Apply the same compiler changes to standalone and host Cranelift builds."""
from pathlib import Path
import subprocess
import sys

ohm = "--ohm-1.100.0-18"
args = sys.argv[1:]
if ohm in args:
    import hashlib
    import tomllib

    args.remove(ohm)
    if len(args) != 1:
        raise SystemExit("Expected one Ohm Cranelift source directory")
    root = Path(args[0])
    manifest = tomllib.loads((root / "Cargo.toml").read_text())
    digest = hashlib.sha256((root / "src/debuginfo/unwind.rs").read_bytes()).hexdigest()
    if (manifest["dependencies"]["cranelift-codegen"]["version"] != "0.135.0"
            or digest != "96f7c807efdd1ad599bce8fd8a2e01c513affadab8b7b362d439c54bc36d900d"):
        raise SystemExit("Expected the pinned Ohm Cranelift 0.135.0 sources")

for script in (
    "check-intrinsics", "x86-extra", "asm-linkage", "asm-identity", "asm-sysv", "asm-labels", "asm-masks",
    "asm-pressure", "asm-rbx", "asm-wide", "asm-unwind", "eh-personality",
    "varargs", "va-list", "async-drop", "offload-query", "autodiff", "target-features", "atomics", "volatile", "small-fill", "wide-constant",
    "integer-intrinsics", "black-box", "tail-calls", "sysv-stack", "const-pool", "const-index",
    "codegen-options", "mcount", "emit-obj", "stack-protector", "stack-sizes", "patchable-entry",
    "function-sections", "pair-transmute", "vectorcall", "simd-views", "slice-debug", "cf-return", "jump-tables", "retag", "gnu-as", "return-thunk", "retpoline", "lto", "split-dwarf", "debug-locals", "asm-frame", "native-coverage", "native-pgo",
    "xray-stage", "unwind-tables", "visibility", "odr", "available", "emutls", "debug-profile", "interrupt", "large-model", "forward-fill", "asan", "big-stack", "nostd-memory", "eii", "elf-osabi", "riscv", "cross-abi", "apple-x86", "cross-features", "aarch64-varargs", "aarch64-va-list", "win64-lanes", "aarch64-lanes", "pauth", "import-stubs", "s390x-asm", "s390x-va-list", "s390x-vectors",
):
    extra = [ohm] if ohm in sys.argv[1:] and script in ("cf-return", "retag", "pauth") else []
    subprocess.run([sys.executable, Path(__file__).with_name(script + ".py"), *args, *extra],
                   check=True)

if ohm in sys.argv[1:]:
    # Ohm still reexports rustc_attr_ir as rustc_hir::attrs. Use the
    # existing import so the backend stays on the paired compiler lock.
    for relative in ("src/driver/aot.rs", "src/abi/mod.rs"):
        path = root / relative
        source = path.read_text()
        if "rustc_attr_ir::" not in source:
            raise SystemExit("Unexpected Ohm attribute imports")
        path.write_text(source.replace("rustc_attr_ir::", "rustc_hir::attrs::"))
    subprocess.run([sys.executable, Path(__file__).with_name("ohm-compat.py"), root], check=True)
