#!/usr/bin/env bash
# Stage the experimental Ohm compiler sources independently of Rustle's host.
set -euo pipefail
if (( $# != 1 )) || [[ -z $1 ]]; then
    echo 'Usage: tools/fetch-ohm-source.sh NEW_DIRECTORY' >&2
    exit 2
fi
tools=$(realpath -- "$(dirname -- "$0")")
revision=0b38077174b1df40ae83c6f02897361f5af1d321
digest=430cd9243a3b821418b7c908665b62c5ec60ba217443b7ea52e5de4185b9ec8b
dest=$(realpath -ms -- "$1")
if [[ -e $dest || -L $dest ]]; then
    echo 'Choose a new Ohm source directory' >&2
    exit 1
fi
parent=$(dirname -- "$dest")
mkdir -p -- "$parent"
work=$(mktemp -d "$parent/.ohm-source.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
archive=$work/source.tar.gz
if [[ -n ${RUSTLE_OHM_ARCHIVE:-} ]]; then
    cp -- "$RUSTLE_OHM_ARCHIVE" "$archive"
else
    curl -fsSL --connect-timeout 20 --speed-limit 1024 --speed-time 45 \
        --max-time 1200 --retry 3 --retry-max-time 1800 \
        "https://codeload.github.com/astral-experiments/ohm-rust/tar.gz/$revision" -o "$archive"
fi
# Check the entire archive, including Rust sources outside the manifest probe.
actual=$(sha256sum < "$archive")
if [[ ${actual%% *} != "$digest" ]]; then
    echo 'Ohm source archive checksum mismatch' >&2
    exit 1
fi

# Preserve sibling paths used by compiler crates, including library/,
# src/tools/ and examples referenced by include_str! under tests/.
tree=$work/tree
mkdir -- "$tree"
tar -xzf "$archive" -C "$tree" --strip-components=1 --no-same-owner "ohm-rust-$revision"
for path in compiler/rustc/src/main.rs compiler/rustc_driver/src/lib.rs \
            library/proc_macro/Cargo.toml src/tools/rustdoc/Cargo.toml; do
    if [[ ! -f $tree/$path ]]; then
        echo "Missing Ohm source file: $path" >&2
        exit 1
    fi
done
python3 "$tools/check-ohm-source.py" "$tree" --require-lock
mv -Tn -- "$tree" "$dest"
if [[ -d $tree ]]; then
    echo 'Ohm source destination already exists' >&2
    exit 1
fi
