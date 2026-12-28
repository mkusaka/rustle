#!/usr/bin/env bash
# Register a custom rustup toolchain without changing the default.
set -euo pipefail
if (( $# > 3 )); then
    echo 'Usage: tools/link-toolchain.sh [host [portable [name]]]' >&2
    exit 2
fi
repo=$(cd "$(dirname "$0")/.." && pwd -P)
host=$(realpath -e "${1:-$repo/target/host}")
product=$(realpath -e "${2:-$repo/target/portable}")
name=${3:-rustle}
if [[ ! $name =~ ^[a-zA-Z][a-zA-Z0-9_-]*$ ]]; then
    echo 'Invalid custom rustup toolchain name' >&2
    exit 2
fi
(source "$repo/tools/activate-portable.sh" "$host" "$product")
home=$(rustup show home)
if [[ -e $home/toolchains/$name || -L $home/toolchains/$name ]]; then
    echo "Toolchain path already exists. Choose a different name." >&2
    exit 1
fi
listing=$(rustup toolchain list)
if awk -v name="$name" '$1 == name { found=1 } END {exit !found}' <<<"$listing"; then
    echo 'Toolchain name already in use. Choose a different name.' >&2
    exit 1
fi
mkdir -p "$repo/target/toolchains"
bundle=$(mktemp -d "$repo/target/toolchains/$name.XXXXXXXX")
trap 'rm -rf -- "$bundle"' EXIT
mkdir "$bundle/bin"
ln -s "$host" "$bundle/host"
ln -s "$product" "$bundle/product"
ln -s "$repo" "$bundle/repo"
ln -s ../host/bin/rustc "$bundle/bin/rustc"
ln -s ../host/bin/rustdoc "$bundle/bin/rustdoc"
ln -s host/lib "$bundle/lib"
install -m 755 "$repo/tools/rustup-cargo" "$bundle/bin/cargo"
rustup toolchain link "$name" "$bundle"
trap - EXIT
echo "Use cargo +$name run or cargo +$name test. The default toolchain is unchanged."
