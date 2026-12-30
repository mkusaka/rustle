"""Stage Rustle in a disposable, already patched Ohm compiler workspace.

After copying ohm-host.lock but before stage-codegen.py, run:
    python3 tools/stage-ohm-plugin.py compiler-src
Build rustc-main, rustc_codegen_cranelift and rustc_codegen_rustle together
using the seed, the same Cargo target directory and the same compiler flags.
Before installing the plugin, check the joint build against the packaged host:
    python3 tools/stage-ohm-plugin.py --verify HOST TARGET/debug
"""
import argparse
import filecmp
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tempfile
import tomllib

TOOLS = Path(__file__).resolve().parent
TRIPLE = runpy.run_path(str(Path(__file__).resolve().with_name("audit-native.py")))["native_triple"]()
PINS = {"object": "0.39.1", "rustix": "1.1.2", "serde_json": "1.0.145",
        "sha2": "0.10.9", "tempfile": "3.23.0"}
REVISION = "0b38077174b1df40ae83c6f02897361f5af1d321"


def require(ok, msg):
    if not ok:
        raise SystemExit(msg)


def replace(text, old, new):
    require(text.count(old) == 1, "Unexpected Ohm plugin staging input")
    return text.replace(old, new)


def version_script(compiler):
    # The compiler that runs build.rs is the seed. The plugin's ABI belongs
    # to the new compiler, whose -vV is not runnable yet. Check the exact
    # version bytes against the installed driver before loading the plugin.
    source = (compiler / "rustc_codegen_cranelift/src/lib.rs").read_text()
    fmt, = re.findall(r'println!\("(Cranelift version: \{\}[^"]*)", cranelift_codegen::VERSION\);', source)
    require("(rustle-gnu-as-v1)" in fmt, "Stage the Ohm Cranelift backend first")
    line = json.dumps(fmt.replace("{}", "0.135.0") + "\n")
    return r'''fn main() {
    let version = concat!(
        "RUSTLE_RUSTC_V1\0rustc ", env!("CFG_VERSION"), "\n",
        "binary: rustc\ncommit-hash: ", env!("CFG_VER_HASH"), "\n",
        "commit-date: ", env!("CFG_VER_DATE"), "\n",
        "host: ", env!("CFG_COMPILER_HOST_TRIPLE"), "\n",
        "release: ", env!("CFG_RELEASE"), "\n",
        CLIF_VERSION, "\0",
    );
    let out = std::path::PathBuf::from(std::env::var_os("OUT_DIR").unwrap());
    std::fs::write(out.join("rustc-version"), version).unwrap();
    println!("cargo:rerun-if-changed=build.rs");
}
'''.replace("CLIF_VERSION", line)


def stage(root):
    manifest = root / "Cargo.toml"
    lock = root / "Cargo.lock"
    compiler = root / "compiler"
    dest = root / "rustle"
    require(not dest.exists() and not dest.is_symlink(), "Expected a fresh Ohm workspace")
    pin = runpy.run_path(str(TOOLS / "check-ohm-source.py"))["HOST_LOCK_SHA256"]
    require(hashlib.sha256(lock.read_bytes()).hexdigest() == pin,
            "Expected pristine ohm-host.lock before staging the Cranelift emitter")
    old = 'members=["compiler/rustc", "compiler/rustc_codegen_cranelift"]'
    workspace = replace(manifest.read_text(), old, old[:-1] + ', "rustle/backend"]')
    ssa = tomllib.loads((compiler / "rustc_codegen_ssa/Cargo.toml").read_text())
    require(ssa["dependencies"]["object"]["version"] == PINS["object"],
            "Unexpected Ohm object dependency")
    script = version_script(compiler)
    entries = []
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        for name in ("backend", "codegen", "transport"):
            src = TOOLS.parent / "crates" / name
            out = Path(tmp) / name
            shutil.copytree(src / "src", out / "src")
            text = (src / "Cargo.toml").read_text()
            if name == "backend":
                require(tomllib.loads(text)["dependencies"]["object"]["version"] == "=0.39.1",
                        "Expected Rustle object 0.39.1")
                (out / "build.rs").write_text(script)
                # Nested lowering modules also use rustc_ast.
                imports = {dep for rs in (out / "src").rglob("*.rs")
                           for dep in re.findall(r"^\s*extern crate (rustc_\w+);", rs.read_text(), re.M)}
                # Ohm exposes target-sized constant evaluation through a trait.
                for module in ("aggregate", "boxed"):
                    rs = out / "src/lower" / f"{module}.rs"
                    body = rs.read_text()
                    require("try_to_target_usize(" in body, "Unexpected constant evaluation site")
                    rs.write_text(replace(body, "use super::*;",
                                          "use super::*;\nuse rustc_middle::ty::consts::ConstExt;"))
                imports.remove("rustc_codegen_llvm")
                require({"rustc_ast", "rustc_driver", "rustc_codegen_ssa"} <= imports,
                        "Unexpected Rustle compiler imports")
                for dep in sorted(imports):
                    package = tomllib.loads((compiler / dep / "Cargo.toml").read_text())["package"]
                    require(package["name"] == dep and package["version"] == "0.0.0",
                            "Unexpected private compiler dependency")
                    text += f'\n[dependencies.{dep}]\npath = "../../compiler/{dep}"\n'
                text = replace(text, "llvm = []\n", "")
            # Use only versions already resolved in the compiler workspace.
            for dep, version in PINS.items():
                text = re.sub(rf'^({dep} = (?:\{{ version = )?)"[^"]+"',
                              rf'\g<1>"={version}"', text, flags=re.M)
            crate = tomllib.loads(text)
            package = crate["package"]
            deps = set(crate["dependencies"]) | set(crate.get("dev-dependencies", {}))
            require(package["version"] == "0.1.0" and
                    all(d in PINS or d.startswith(("rustc_", "rustle-")) for d in deps),
                    "Unexpected plugin dependency")
            entries.append(f'[[package]]\nname = "{package["name"]}"\nversion = "0.1.0"\n'
                           'dependencies = [\n' + ''.join(f' "{d}",\n' for d in sorted(deps)) + ']\n')
            (out / "Cargo.toml").write_text(text)
        Path(tmp).rename(dest)
    lock.write_text(lock.read_text().rstrip() + "\n\n" + "\n".join(entries))
    manifest.write_text(workspace)


def verify(host, build):
    plugin = build / "librustc_codegen_rustle.so"
    lib = host / "lib"
    clif, = (lib / "rustlib" / TRIPLE / "codegen-backends").glob("librustc_codegen_cranelift*.so")
    driver, = lib.glob("librustc_driver*.so")
    require(any(filecmp.cmp(path, driver, shallow=False)
                for path in build.rglob("librustc_driver*.so")) and
            filecmp.cmp(build / "librustc_codegen_cranelift.so", clif, shallow=False) and
            filecmp.cmp(build / "rustc-main", host / "bin/rustc", shallow=False),
            "The packaged compiler and plugin must come from the same build")
    env = dict(PATH="/usr/bin:/bin", LD_LIBRARY_PATH=str(lib), RUSTC_BOOTSTRAP="1",
               RUSTLE_ENGINE="cranelift", RUSTLE_HOSTED="1", RUSTLE_CLIF_BACKEND=str(clif))

    def run(*cmd):
        result = subprocess.run(cmd, env=env, capture_output=True, timeout=60)
        require(result.returncode == 0, "Ohm plugin dependency or version probe failed")
        return result.stdout

    deps = run("ldd", plugin)
    require(b"=> " + os.fsencode(driver) + b" " in deps and not re.search(
        rb"not found|libLLVM|libclang|liblld|libLTO|librustc_codegen_llvm", deps, re.I),
        "Unexpected Ohm plugin runtime dependency")
    rustc = host / "bin/rustc"
    version = run(rustc, "-vV")
    require(f"commit-hash: {REVISION}\n".encode() in version and
            b"Cranelift version: 0.135.0 " in version and
            b"RUSTLE_RUSTC_V1\0" + version + b"\0" in plugin.read_bytes(),
            "Ohm plugin identity mismatch")
    require(run(rustc, f"-Zcodegen-backend={plugin}", "-vV") == version,
            "Ohm plugin did not load the staged Cranelift backend")
    print("Verified Ohm driver, Cranelift and Rustle plugin identity.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", metavar="HOST", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.verify:
        verify(args.verify.resolve(strict=True), args.directory.resolve(strict=True))
    else:
        stage(args.directory.resolve(strict=True))
