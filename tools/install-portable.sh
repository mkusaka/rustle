#!/usr/bin/env bash
# Copy a trusted, rebuilt pair and the runtime files into a fresh prefix.
set -euo pipefail
if [[ $# != 1 && $# != 3 ]] || [[ -z ${1:-} || -e $1 || -L $1 ]]; then
    echo 'Usage: tools/install-portable.sh NEW_PREFIX [HOST PRODUCT]' >&2
    exit 2
fi
repo=$(cd "$(dirname "$0")/.." && pwd -P)
out=$(realpath -m -- "$1")
host=$(realpath -e -- "${2:-$repo/target/host}")
product=$(realpath -e -- "${3:-$repo/target/portable}")
if [[ $out == "$host"/* || $out == "$product"/* || $out == *:* ]]; then
    echo 'Use a new directory outside the compiler and product without a PATH separator.' >&2
    exit 2
fi
mkdir -p "$(dirname "$out")"
tmp=$(mktemp -d "$(dirname "$out")/.install.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
root="$tmp/install"
mkdir -p "$root"/{bin/selected,tools,rustle,target/tools}
cp -- "$repo/LICENSE" "$root/"
cp -- "$repo/tools/"{coverage.py,pgo.py,native_flags.py,native-coverage.c,xray.py,xray.c,xray-entry.c} "$root/tools/"
cp -- "$repo/rustle/"{__init__,codegen,daemon,direct,engine,mixed,verified}.py "$root/rustle/"
cp -- "$repo/bin/"{cargo-rustle,rustle-cli.py,rustle-wrapper,rustle-driver,rustle-rustdoc,rustle-ohm-host,rustle-ohm-mir} "$root/bin/"
cp -- "$repo/bin/selected/"{rustc,rustdoc} "$root/bin/selected/"
cp -- "$repo/tools/"{activate-portable.sh,activate-ohm.sh,link-toolchain.sh,rustup-cargo,check-install.sh,host-seed.sh,audit-native.py,verify-cranelift.py,bench-crate.py,audit-registered.py} "$root/tools/"
if [[ $(uname -sm) == "Linux x86_64" ]]; then
    cp -- "$repo/target/tools/rustle-mir-adapter" "$root/target/tools/"
fi
cp -a --reflink=auto -- "$host" "$root/target/host"
cp -a --reflink=auto -- "$product" "$root/target/portable"
# A link into the old tree would silently stop working after relocation.
if [[ -n $(find "$root" -type l -print -quit) ]]; then
    echo 'Unexpected symbolic link in the portable installation.' >&2
    exit 1
fi
"$root/tools/check-install.sh"
mv -nT -- "$root" "$out"
if [[ -e $root ]]; then
    echo 'Destination appeared during installation.' >&2
    exit 1
fi
echo 'Installation ready. Source tools/activate-portable.sh inside the new prefix.'
