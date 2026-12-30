#!/usr/bin/env bash
# Build the pinned compiler's Cranelift backend with exception handling.
set -euo pipefail
toolchain=nightly-2026-11-13
repo=$(cd "$(dirname "$0")/.." && pwd)
if (( $# > 1 )); then
    echo 'Usage: tools/build-cranelift.sh [librustc_codegen_cranelift.so]' >&2
    exit 2
fi
output=$(realpath -m "${1:-$repo/target/tools/librustc_codegen_cranelift.so}")
if [[ ( ${output##*/} != librustc_codegen_cranelift.so &&
        ${output##*/} != librustc_codegen_cranelift-*.so ) || -e $output || -e $output.rustc-version ]]; then
    echo 'Choose an unused librustc_codegen_cranelift.so or librustc_codegen_cranelift-*.so path' >&2
    exit 1
fi
source "$repo/tools/host-seed.sh"
target=$(rustle_host_triple)
root=$(rustc "+$toolchain" --print sysroot)
if ! "$root/bin/rustc" -vV | grep -Fx "host: $target" >/dev/null; then
    echo "Expected the pinned compiler for $target" >&2
    exit 1
fi
src=$root/lib/rustlib/rustc-src/rust/compiler/rustc_codegen_cranelift
if [[ ! -f "$src/Cargo.lock" ]]; then
    echo "Install rustc-dev for $toolchain" >&2
    exit 1
fi
mkdir -p "$(dirname "$output")"
tmp=$(mktemp -d "$(dirname "$output")/.clif.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
# An isolated copy prevents Cargo from finding the compiler's parent workspace.
cp -R "$src" "$tmp/clif"
cp "$src/../rustc_codegen_ssa/src/mir/retag.rs" "$tmp/clif/retag-source.rs"
python3 "$repo/tools/stage-clif.py" "$tmp/clif"
cd "$tmp/clif"
unset CARGO_ENCODED_RUSTFLAGS RUSTFLAGS RUSTC_WORKSPACE_WRAPPER
export RUSTC="$root/bin/rustc" RUSTC_WRAPPER="$repo/tools/clif-rustc"
export RUSTLE_BUILD_CLIF=cranelift CARGO_TARGET_DIR="$tmp/build" CARGO_BUILD_BUILD_DIR="$tmp/build"
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
# Assemble the shipped preview's recursive requests with GNU as. The staged
# compiler itself uses GNU as directly.
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
python3 "$repo/tools/test-stage0-driver.py" "$root" "$tmp"
# rustc_private links the nightly driver's native dependencies. Its own
# lib directory is present even without the separate llvm-tools component.
mkdir "$tmp/bin"
ln -s ../stage0-driver "$tmp/bin/rustc"
PATH="$tmp/bin:$PATH" RUSTC="$tmp/stage0-driver" rustle_with_gnu_tools "$target" "$root/bin/cargo" \
    metadata --locked --format-version 1 --filter-platform "$target" --features unwinding,inline_asm_sym \
    | python3 "$repo/tools/stage-codegen.py"
PATH="$tmp/bin:$PATH" CARGO_ENCODED_RUSTFLAGS="-Lnative=$root/lib" \
    RUSTC="$tmp/stage0-driver" rustle_with_gnu_tools "$target" "$root/bin/cargo" \
    build --locked --quiet --features unwinding,inline_asm_sym --target "$target" \
    -Zembed-metadata=no -j "${JOBS:-2}"
plugin=$tmp/build/$target/debug/librustc_codegen_cranelift.so
cat > "$tmp/asm.rs" <<'RUST'
#[cfg(target_arch = "aarch64")]
core::arch::global_asm!(".text", ".global rustle_value", "rustle_value:", "mov w0, #42", "ret");
#[cfg(target_arch = "x86_64")]
core::arch::global_asm!(".text", ".global rustle_value", "rustle_value:", "mov eax, 42", "ret");
unsafe extern "C" { fn rustle_value() -> u32; }
fn main() {
    let mut value = unsafe { rustle_value() };
    #[cfg(target_arch = "aarch64")]
    unsafe { core::arch::asm!("add {0:w}, {0:w}, #1", inout(reg) value, options(nostack)); }
    #[cfg(target_arch = "x86_64")]
    unsafe { core::arch::asm!("inc {0:e}", inout(reg) value, options(nostack)); }
    assert_eq!(value, 43);
}
RUST
RUSTLE_BUILD_CLIF="$plugin" "$RUSTC_WRAPPER" "$RUSTC" "$tmp/asm.rs" -o "$tmp/asm"
"$tmp/asm"
if [[ $target == aarch64-unknown-linux-gnu ]]; then
    python3 "$repo/tools/test-aarch64-branch.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-native.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-stack-sizes.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-stack-protector.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-tail.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-relocation.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-instrumentation.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-lto.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-emit-asm.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-dwarf.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-patchable-entry.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-function-sections.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-xray.py" "$RUSTC" "$plugin"
    python3 "$repo/tools/test-aarch64-mcount.py" "$RUSTC" "$plugin"
else
    python3 "$repo/tools/verify-clif.py" "$RUSTC" "$plugin"
fi
"$RUSTC" -vV > "$tmp/version"
(
    work=$tmp
    tools=$repo/tools
    cp "$tmp/version" "$plugin.rustc-version"
    rustle_use_stage0_clif "$root" "$plugin"
    rustc "$tmp/asm.rs" -o "$tmp/direct"
    "$tmp/direct"
    "$RUSTC_WRAPPER" "$RUSTC" -vV | grep -q '^Cranelift version:'
    if "$RUSTC" -Zcodegen-backend=llvm "$tmp/asm.rs" -o "$tmp/unexpected" 2>/dev/null; then
        echo 'The stage0 wrapper accepted a conflicting backend' >&2
        exit 1
    fi
)
mv "$tmp/version" "$output.rustc-version"
mv "$plugin" "$output"
echo 'Cranelift with unwinding installed. Rebuild the sysroot with RUSTLE_CLIF_BACKEND pointing to this library.'
