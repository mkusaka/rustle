#!/usr/bin/env bash
# Called on a private copy of Clippy from bootstrap-host's verified archive.
set -euo pipefail
tools=$(realpath "$(dirname "$0")")
root=$(realpath -e "$1")
src=$(realpath -e "$2")
lock=$(realpath -e "$3")
host=x86_64-unknown-linux-gnu
source "$tools/host-seed.sh"
rustle_use_host_seed "$root" 8eb778d04094d3af4b26580cab327e0413eb1e02
cd "$src"
# Clippy's development config enables split DWARF for upstream UI tests.
# Keep bootstrap's compiler flags and target directory instead.
rm -f .cargo/config.toml
# rustc_tools_util must not pick up the enclosing checkout's revision.
export GIT_CEILING_DIRECTORIES="$(dirname "$src")"
export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_DEV_DEBUG_ASSERTIONS=false
export CARGO_ENCODED_RUSTFLAGS="-Awarnings"$'\x1f'"--sysroot=$root"
# Isolate the two tools from the compiler workspace. Keep all non-dev
# dependencies including the path copy of rustc_tools_util.
python3 - <<'PY'
from pathlib import Path
manifest = Path("Cargo.toml")
text = manifest.read_text()
start = text.index("[dev-dependencies]")
end = text.index("[build-dependencies]")
if start >= end or "[workspace]" in text:
    raise SystemExit("Unexpected Clippy workspace")
manifest.write_text(text[:start] + text[end:] + '\n[workspace]\nresolver="2"\n')
PY
cp "$lock" Cargo.lock
# Resolve and prune the parent lock before executing any build scripts.
# Every retained package identity and registry checksum must match it.
rustle_with_gnu_tools "$host" "$root/bin/cargo" metadata --format-version 1 \
    --filter-platform "$host" > /dev/null
python3 - "$lock" <<'PY'
from pathlib import Path
import sys
import tomllib

def packages(path):
    return {(row["name"], row["version"], row.get("source"), row.get("checksum"))
            for row in tomllib.loads(Path(path).read_text())["package"]}

selected = packages("Cargo.lock")
if not selected <= packages(sys.argv[1]) or ("clippy", "0.1.101", None, None) not in selected:
    raise SystemExit("Clippy resolution differs from the pinned Rust lock")
PY
rustle_with_gnu_tools "$host" "$root/bin/cargo" build --locked --offline \
    -j "${JOBS:-3}" -p clippy --bin cargo-clippy --bin clippy-driver
for name in cargo-clippy clippy-driver; do
    exe="target/debug/$name"
    ldd "$exe" > dependencies
    if rustle_unexpected_libraries dependencies; then
        echo "Unexpected runtime dependency for $name" >&2
        exit 1
    fi
    grep -Fq "=> $root/lib/librustc_driver" dependencies || {
        echo "$name is not linked to the staged driver" >&2
        exit 1
    }
    ln "$exe" "$root/bin/$name"
done
"$root/bin/rustc" -vV > compiler-version
"$root/bin/clippy-driver" --rustc -vV > clippy-version
cmp -s compiler-version clippy-version || {
    echo "Clippy compiler identity mismatch" >&2
    exit 1
}
"$root/bin/cargo-clippy" clippy --version | grep -E '^clippy 0\.1\.101([ (]|$)'
python3 - "$root" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
tools = {}
for name in ("rustc", "clippy-driver", "cargo-clippy"):
    with (root / "bin" / name).open("rb") as binary:
        tools[name] = hashlib.file_digest(binary, "sha256").hexdigest()
(root / "lib/rustlib/rustle-clippy.json").write_text(json.dumps(tools, sort_keys=True) + "\n")
PY
