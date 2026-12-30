#!/usr/bin/env bash
# Verify a stage-0 Cranelift sysroot under a matching stage-1 compiler.
set -euo pipefail
if (( $# != 4 )); then
    echo 'Usage: tools/pair-sysroot.sh <source sysroot> <source Cranelift .so> <consumer host> <new directory>' >&2
    exit 2
fi
repo=$(cd "$(dirname "$0")/.." && pwd)
source_root=$(realpath -e "$1")
producer=$(realpath -e "$2")
host=$(realpath -e "$3")
out=$(realpath -m "$4")
source "$repo/tools/host-seed.sh"
target=$(rustle_host_triple)
backends=("$host/lib/rustlib/$target/codegen-backends"/librustc_codegen_cranelift*.so)
if [[ -e "$out" || -L "$4" || ${#backends[@]} != 1 || ! -f ${backends[0]} ]]; then
    echo 'Expected a new destination and one Cranelift backend in the consumer host' >&2
    exit 1
fi
export LD_LIBRARY_PATH="$host/lib:$host/lib/rustlib/$target/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export RUSTLE_BUILD_CLIF="${backends[0]}"
compiler=$host/bin/rustc
mkdir -p "$(dirname "$out")"
tmp=$(mktemp -d "$(dirname "$out")/.pair.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
cd "$tmp"
"$compiler" -vV > version
cmp -s version "$RUSTLE_BUILD_CLIF.rustc-version" || {
    echo 'Missing or mismatched consumer backend version stamp' >&2
    exit 1
}
python3 - "$source_root" "$producer" "$target" <<'PY'
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys


def digest(path):
    hasher = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1048576), b''):
            hasher.update(chunk)
    return hasher.hexdigest()


source, producer, target = sys.argv[1:]
source = Path(source)
manifest = (source / "rustle-sysroot.json").read_bytes()
original = json.loads(manifest)
version = Path("version").read_text().rstrip()
commit = "8eb778d04094d3af4b26580cab327e0413eb1e02"
lines = version.splitlines()
if (original.get("backend") != "cranelift" or original.get("target") != target
        or original.get("panic") != "unwind" or not lines[-1].startswith("Cranelift version: ")
        or f"commit-hash: {commit}" not in lines or f"host: {target}" not in lines
        or original["version"].splitlines()[:-1] != lines[:-1]):
    raise SystemExit("Expected the same pinned rustc revision and Cranelift with unwinding")
if (not re.fullmatch(r"librustc_codegen_cranelift(-.*)?\.so", Path(producer).name)
        or Path(producer + ".rustc-version").read_bytes() != (original["version"] + "\n").encode()
        or digest(Path(producer)) != original["backend_sha256"]):
    raise SystemExit("Producer backend or version stamp does not match the source sysroot")
dest = Path("staged")
lib = Path("lib/rustlib") / target / "lib"
(dest / lib).mkdir(parents=True)
for path in (source / lib).iterdir():
    if path.is_symlink() or not path.is_file() or not re.fullmatch(
            r"lib\w+-[a-f0-9]+\.(rlib|rmeta)", path.name):
        raise SystemExit("Unexpected source sysroot artifact")
    shutil.copyfile(path, dest / lib / path.name)
for suffix in ("rlib", "rmeta"):
    names = sorted(p.name[3:].split("-")[0] for p in (dest / lib).glob("*." + suffix))
    if names != sorted(original["crates"]):
        raise SystemExit(f"Incomplete {suffix} set in source sysroot")
(dest / "rustle-sysroot.json").write_bytes(manifest)
consumer = dict(original, version=version, backend_sha256=digest(Path(os.environ["RUSTLE_BUILD_CLIF"])),
                producer_version=original["version"], producer_backend_sha256=original["backend_sha256"],
                producer_manifest_sha256=hashlib.sha256(manifest).hexdigest())
(dest / "rustle-consumer.json").write_text(json.dumps(consumer, indent=2) + "\n")
PY
compile() {
    "$repo/tools/clif-rustc" "$compiler" --sysroot "$tmp/staged" -Cpanic=unwind "$@"
}
compile --test "$repo/tools/sysroot-smoke.rs" -o smoke
./smoke
cat > maker.rs <<'RS'
extern crate proc_macro;
#[proc_macro]
pub fn answer(_: proc_macro::TokenStream) -> proc_macro::TokenStream {
    "42".parse().unwrap()
}
RS
cat > caller.rs <<'RS'
extern crate maker;
fn main() { assert_eq!(maker::answer!(), 42); }
RS
compile --crate-type proc-macro maker.rs -o libmaker.so
compile --extern maker="$tmp/libmaker.so" caller.rs -o caller
./caller
mv -T "$tmp/staged" "$out"
echo 'Paired sysroot passed the consumer tests. The original producer manifest is preserved.'
