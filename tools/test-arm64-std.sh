#!/usr/bin/env bash
# Rebuild target std from the Rust source component and run a threaded binary.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
root=$(rustc +nightly-2026-11-13 --print sysroot)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir src
cat > Cargo.toml <<'TOML'
[package]
name = "rustle_arm64_std"
edition = "2024"
version = "0.0.0"

[workspace]
TOML
cat > src/main.rs <<'RUST'
use std::{collections::BTreeMap, sync::Arc, thread};

fn main() {
    assert_eq!(std::env::consts::ARCH, "aarch64");
    let data = Arc::new(BTreeMap::from([(0, 41u64), (1, 1)]));
    let other = Arc::clone(&data);
    let worker = thread::spawn(move || other.values().sum::<u64>());
    assert_eq!(data.len(), 2);
    let sum = worker.join().unwrap();
    assert_eq!(sum, 42);
    println!("arm64 std {sum}");
}
RUST
export RUSTC="$root/bin/rustc" CARGO_TARGET_DIR="$work/target"
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
flags=(-Cpanic=abort "-Zcodegen-backend=$plugin" -Zinline-mir -Clinker=aarch64-linux-gnu-gcc
       -Zunstable-options -Clinker-features=-lld -Clink-arg=-fuse-ld=bfd)
CARGO_ENCODED_RUSTFLAGS=$(IFS=$'\x1f'; printf '%s' "${flags[*]}")
export CARGO_ENCODED_RUSTFLAGS
target=aarch64-unknown-linux-gnu
"$root/bin/cargo" build --config "$root/lib/rustlib/src/rust/library/.cargo/config.toml" \
    -Zbuild-std=std,panic_abort --offline --target "$target"
binary="target/$target/debug/rustle_arm64_std"
readelf -h "$binary" | grep -q 'Machine:.*AArch64'
timeout 60 qemu-aarch64 -L "${QEMU_LD_PREFIX:-/usr/aarch64-linux-gnu}" "$binary" >output
grep -Fx 'arm64 std 42' output
