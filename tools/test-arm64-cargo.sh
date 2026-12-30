#!/usr/bin/env bash
# Cross-build the target libraries from the pinned vendored Rust source.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
root=$(rustc +nightly-2026-11-13 --print sysroot)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir src
cat > Cargo.toml <<'TOML'
[package]
name = "rustle_arm64"
version = "0.0.0"
edition = "2024"

[workspace]
TOML
cat > src/lib.rs <<'RUST'
#![no_std]
extern crate alloc;
use alloc::vec::Vec;
#[unsafe(no_mangle)]
pub extern "C" fn reduce(seed: u64, len: usize) -> u64 {
    let mut data: Vec<_> = (0..len).map(|i| seed.rotate_left(i as u32)).collect();
    data.sort_unstable();
    data.into_iter().fold(0, u64::wrapping_add)
}
RUST
export CARGO_TARGET_DIR="$work/target" CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
export RUSTC="$root/bin/rustc"
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export CARGO_ENCODED_RUSTFLAGS="-Cpanic=abort"$'\x1f'"-Zcodegen-backend=$plugin"$'\x1f'"-Clinker=aarch64-linux-gnu-ld"$'\x1f'"-Zinline-mir"
target=aarch64-unknown-linux-gnu
"$root/bin/cargo" build --config "$root/lib/rustlib/src/rust/library/.cargo/config.toml" \
    -Zbuild-std=core,alloc -Zbuild-std-features=compiler-builtins-mem --offline --target "$target" --lib
archive=$(find "target/$target" -name 'librustle_arm64*.rlib' -print -quit)
test -s "$archive"
aarch64-linux-gnu-objdump -d "$archive" >disassembly
grep -q 'file format elf64-littleaarch64' disassembly
grep -q '<reduce>:' disassembly
