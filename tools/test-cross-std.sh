#!/usr/bin/env bash
# Rebuild target std from the Rust source component and run a threaded binary.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
case "${2:?expected aarch64 or riscv64}" in
    aarch64) target=aarch64-unknown-linux-gnu; machine=AArch64 ;;
    riscv64) target=riscv64gc-unknown-linux-gnu; machine=RISC-V ;;
    *) echo 'expected aarch64 or riscv64' >&2; exit 2 ;;
esac
arch=$2
loader_var="QEMU_${arch^^}_LD_PREFIX"
loader="${!loader_var:-${QEMU_LD_PREFIX:-/usr/$arch-linux-gnu}}"
root=$(rustc +nightly-2026-11-13 --print sysroot)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir src
cat > Cargo.toml <<'TOML'
[package]
name = "rustle_cross_std"
edition = "2024"
version = "0.0.0"

[workspace]
TOML
cat > src/main.rs <<'RUST'
use std::{collections::BTreeMap, sync::Arc, thread};

fn main() {
    assert_eq!(std::env::consts::ARCH, env!("PROBE_ARCH"));
    let data = Arc::new(BTreeMap::from([(0, 41u64), (1, 1)]));
    let other = Arc::clone(&data);
    let worker = thread::spawn(move || other.values().sum::<u64>());
    assert_eq!(data.len(), 2);
    let sum = worker.join().unwrap();
    assert_eq!(sum, 42);
    println!("{} std {sum}", std::env::consts::ARCH);
}
RUST
export PROBE_ARCH="$arch"
export RUSTC="$root/bin/rustc" CARGO_TARGET_DIR="$work/target"
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
flags=(-Cpanic=abort "-Zcodegen-backend=$plugin" -Zinline-mir "-Clinker=$arch-linux-gnu-gcc"
       -Zunstable-options -Clinker-features=-lld -Clink-arg=-fuse-ld=bfd)
CARGO_ENCODED_RUSTFLAGS=$(IFS=$'\x1f'; printf '%s' "${flags[*]}")
export CARGO_ENCODED_RUSTFLAGS
"$root/bin/cargo" build --config "$root/lib/rustlib/src/rust/library/.cargo/config.toml" \
    -Zbuild-std=std,panic_abort --offline --target "$target"
binary="target/$target/debug/rustle_cross_std"
readelf -h "$binary" | grep -q "Machine:.*$machine"
timeout 60 "qemu-$arch" -L "$loader" "$binary" >output
grep -Fx "$arch std 42" output
