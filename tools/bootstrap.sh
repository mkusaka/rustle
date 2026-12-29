#!/usr/bin/env bash
# Install local Linux x86-64 developer tools. No system-wide writes or PATH edits.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $(uname -sm) != "Linux x86_64" ]]; then
    echo "Rustle currently supports only Linux x86-64" >&2
    exit 1
fi
dest="$PWD/target/tools"
mkdir -p "$dest"
tmp=$(mktemp -d "$dest/build.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
release=https://github.com/rattle-foundation/rattle/releases/download/v0.1.0-preview.4
revision=3237c1496bb7566637d2bacf51c67d8c984d4e56
fetch() {
    local url=$1 file=$2 digest=$3
    if [[ ! -f $file ]] || ! echo "$digest  $file" | sha256sum -c --status; then
        curl -fsSL --connect-timeout 20 --speed-limit 1024 --speed-time 45 --max-time 1200 --retry 3 --retry-max-time 1800 "$url" -o "$tmp/archive"
        echo "$digest  $tmp/archive" | sha256sum -c --status || {
            echo "unexpected checksum for ${url##*/}" >&2
            exit 1
        }
        mv "$tmp/archive" "$file"
    fi
}
fetch "$release/rattle-x86_64-linux.tar.xz" "$dest/rattle.tar.xz" \
    28c8ecdd1abdf68c17d87b962b176458b3c00cf6e19b6eb7bab692b1baa77ef8
fetch "$release/antt-x86_64-linux.tar.gz" "$dest/antt.tar.gz" \
    58c3b0c221d93696d17c6ba6f247399ae1dd7b561efd3242cf2f4f0254533e54
fetch "https://codeload.github.com/anthropics/rattle/tar.gz/$revision" "$dest/source.tar.gz" \
    4e5d430bc3da0ac290af65d97899923e08cb2941e95258d198666c8b752446f0
tar -xJf "$dest/rattle.tar.xz" -C "$tmp" --occurrence=1 rattle-x86_64-linux/rattle
tar -xzf "$dest/antt.tar.gz" -C "$tmp"
tar -xzf "$dest/source.tar.gz" -C "$tmp"
# The pinned build uses AnTT for generated tables and Rattle to compile
# and link. Keep rustc, Cargo and native compilers off its search path.
source tools/host-seed.sh
check_tool() {
    local file=$1 headers deps
    headers=$(LC_ALL=C readelf -lW "$file")
    # Static Rattle images need no loader and ldd rejects them.
    if grep -Eq '^[[:space:]]+INTERP[[:space:]]' <<<"$headers"; then
        deps=$(LC_ALL=C ldd "$file")
        if rustle_unexpected_libraries <<<"$deps"; then
            echo "Unexpected runtime dependency of ${file##*/}" >&2
            exit 1
        fi
    fi
}
antt="$tmp/antt-x86_64-linux"
mkdir "$tmp/bin"
for tool in awk bash cat cp cut dirname echo find grep ls mkdir mktemp realpath rm sed sha256sum sort tail tr wc xargs; do
    path=$(type -P "$tool") || { echo "Missing build tool: $tool" >&2; exit 1; }
    ln -s "$(realpath -s "$path")" "$tmp/bin/$tool"
done
export RUSTLE_RATTLE="$tmp/rattle-x86_64-linux/rattle"
echo "92172bca5632c6940f13a93da7af946df35c637191c1d41e501b0d5a80ff3570  $RUSTLE_RATTLE" | sha256sum -c --status
src="$tmp/rattle-$revision/rattle"
check_tool "$RUSTLE_RATTLE"
check_tool "$antt/antt"
check_tool "$antt/antt-core"
PATH="$antt:$tmp/bin" tools/build-verified.sh "$src" "$tmp/verified"
PATH="$antt:$tmp/bin" tools/build-mir-adapter.sh "$src" "$tmp/rustle-mir-adapter"
check_tool "$tmp/verified"
check_tool "$tmp/rustle-mir-adapter"
mv "$RUSTLE_RATTLE" "$tmp/verified" "$tmp/rustle-mir-adapter" "$dest/"
echo 'Installed in target/tools. Add target/tools and bin to PATH.'
