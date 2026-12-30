#!/usr/bin/env bash
# Exercise both Cargo's RUSTC and bare rustc on a host == target build.
set -euo pipefail
tools=$(cd "$(dirname "$0")" && pwd)
for script in build-ohm-sysroot.sh build-sysroot.sh ohm-std-rustc; do
    bash -n "$tools/$script"
done
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
export RUSTLE_OHM_STD_DRIVER="$tmp/Ohm driver" RUSTLE_OHM_STD_SEED="$tmp/seed"
export RUSTLE_OHM_SEED_LIBS="$tmp/seed/lib:$tmp/seed/stdlib"
export RUSTLE_OHM_SEED_BACKEND="$tmp/seed/plugin.so" RUSTLE_BUILD_CLIF="$tmp/Ohm driver/plugin.so"
export RUSTLE_OHM_STD_TOOLS="$tools" LD_LIBRARY_PATH="$tmp/untrusted"
for root in "$RUSTLE_OHM_STD_DRIVER" "$RUSTLE_OHM_STD_SEED"; do
    mkdir -p "$root/bin"
    cat >"$root/bin/rustc" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
case "$0" in
    "$RUSTLE_OHM_STD_DRIVER/bin/rustc")
        [[ $LD_LIBRARY_PATH == "$RUSTLE_OHM_STD_DRIVER/lib" ]]
        backend="$RUSTLE_OHM_STD_DRIVER/plugin.so"
        name=ohm ;;
    "$RUSTLE_OHM_STD_SEED/bin/rustc")
        [[ $LD_LIBRARY_PATH == "$RUSTLE_OHM_SEED_LIBS" ]]
        backend="$RUSTLE_OHM_SEED_BACKEND"
        name=seed ;;
    *) exit 1 ;;
esac
offset=4
if [[ $(uname -m) == aarch64 ]]; then offset=3; fi
[[ ${@: -offset:1} == "-Zcodegen-backend=$backend" && ${@: -1} == -Clink-arg=-fuse-ld=bfd ]]
echo "$name"
SH
    chmod +x "$root/bin/rustc"
done
ln -s "$tools/ohm-std-rustc" "$tmp/rustc"
export RUSTC="$tmp/rustc" PATH="$tmp:$PATH"
source "$tools/host-seed.sh"
target=$(rustle_host_triple)
[[ $("$RUSTC" -vV) == ohm ]]
# Cargo probes both kinds using stdin, --print flags and no source file.
probe=(- --crate-name ___ --print=file-names)
[[ $("$RUSTC" "${probe[@]}" --crate-type bin --print=sysroot --print=cfg) == seed ]]
[[ $("$RUSTC" "${probe[@]}" --sysroot=/dev/null --target "$target" \
     --crate-type rlib --print=sysroot --print=cfg) == ohm ]]
[[ $(rustc --crate-name build_script_build build.rs) == seed ]]
[[ $("$RUSTC" --crate-name shlex src/lib.rs) == seed ]]
[[ $(rustc --target "$target" --crate-name core core.rs) == ohm ]]
[[ $("$RUSTC" --target="$target" --crate-name test test.rs) == ohm ]]
other=aarch64-unknown-linux-gnu
if [[ $target == "$other" ]]; then other=x86_64-unknown-linux-gnu; fi
for arg in "--target=$other" --target --target= --target=unknown -Zcodegen-backend=llvm -Zcodegen_backend=llvm; do
    if "$RUSTC" "$arg" >/dev/null 2>&1; then
        echo 'Invalid sysroot compiler selection accepted' >&2
        exit 1
    fi
done
echo 'Ohm sysroot routing passed'
