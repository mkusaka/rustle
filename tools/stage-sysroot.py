"""Install matching Cargo artifacts into the isolated target or host sysroot."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def stage(items, build, lib, mode):
    artifacts = set()
    lib.mkdir(parents=True)
    for item in items:
        if item["reason"] != "compiler-artifact" or item["target"]["name"] == "sysroot":
            continue
        crate = item["target"]["name"]
        paths = list(map(Path, item["filenames"]))
        shared_std = mode == "host" and crate == "std"
        if shared_std:
            # Cargo may advertise libstd.so, but the ELF SONAME and the
            # separate metadata file share the archive's hashed basename.
            archives = [p for p in paths if p.suffix == ".rlib"]
            metadata = [p for p in paths if p.suffix == ".rmeta"]
            dylibs = [p for p in paths if p.suffix == ".so"]
            if (crate in artifacts or len(archives) != 1 or len(dylibs) != 1
                    or not re.fullmatch(r"libstd-[0-9a-f]+\.rlib", archives[0].name)
                    or metadata != [archives[0].with_suffix(".rmeta")]):
                raise SystemExit("Expected matching host std archive, metadata and dylib")
            soname = archives[0].with_suffix(".so").name
            if dylibs[0].name not in ("libstd.so", soname):
                raise SystemExit("Host std dylib does not match the archive")
        for path in paths:
            if path.suffix not in (".rlib", ".rmeta") and not (shared_std and path.suffix == ".so"):
                continue
            if mode == "host" and crate != "std" and path.name.startswith("libstd-"):
                raise SystemExit("Unexpected host std file in unrelated crate")
            if not path.resolve().is_relative_to(build):
                raise SystemExit("Unexpected artifact outside the isolated target build")
            if path.suffix == ".rlib":
                artifacts.add(crate)
            dest = lib / path.name
            if shared_std and path.suffix == ".so":
                dest = lib / soname
            shutil.copyfile(path, dest)
    return artifacts


def main(target, panic, digest, mode):
    root = Path("staged")
    lib = root / "lib/rustlib" / target / "lib"
    with Path("artifacts").open() as items:
        artifacts = stage(map(json.loads, items), Path("build").resolve() / target, lib, mode)
    required = {"core", "compiler_builtins", "alloc", "std", "proc_macro", "test",
                "panic_unwind", "panic_abort", "unwind"}
    if missing := required - artifacts:
        raise SystemExit(f"Missing target libraries: {sorted(missing)}")
    manifest = dict(version=subprocess.check_output([os.environ["RUSTC"], "-vV"], text=True).rstrip(),
                    backend="cranelift", backend_sha256=digest, target=target,
                    panic=panic, crates=sorted(artifacts), unit_bytewise_eq=True)
    (root / "rustle-sysroot.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
