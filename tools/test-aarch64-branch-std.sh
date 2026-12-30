#!/usr/bin/env bash
# Compile the entire test harness with matching AArch64 branch protection.
set -euo pipefail
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
root=$(rustc +nightly-2026-11-13 --print sysroot)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir src
cat >Cargo.toml <<'TOML'
[package]
name = "branch_std"
edition = "2024"
version = "0.0.0"

[workspace]
TOML
cat >src/main.rs <<'RUST'
#[inline(never)]
fn callback(value: u32) -> u32 {
    value + 1
}

fn main() {
    let f = std::hint::black_box(callback as fn(u32) -> u32);
    assert_eq!(f(41), 42);
    println!("indirect call passed");
}

#[test]
fn indirect() {
    main();
}

#[test]
fn spawn() {
    assert_eq!(std::thread::spawn(|| callback(41)).join().unwrap(), 42);
}

#[test]
fn unwind() {
    let payload = std::panic::catch_unwind(|| panic!("expected")).unwrap_err();
    assert_eq!(payload.downcast_ref::<&str>(), Some(&"expected"));
}
RUST
target=aarch64-unknown-linux-gnu
export RUSTC="$root/bin/rustc" CARGO_TARGET_DIR="$work/target"
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
export QEMU_LD_PREFIX="${QEMU_AARCH64_LD_PREFIX:-${QEMU_LD_PREFIX:-/usr/aarch64-linux-gnu}}"
export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUNNER=qemu-aarch64
flags=("-Zcodegen-backend=$plugin" -Zbranch-protection=bti,pac-ret,leaf
       -Clinker=aarch64-linux-gnu-gcc -Zunstable-options -Clinker-features=-lld -Clink-arg=-fuse-ld=bfd)
CARGO_ENCODED_RUSTFLAGS=$(IFS=$'\x1f'; printf '%s' "${flags[*]}")
export CARGO_ENCODED_RUSTFLAGS
args=(--config "$root/lib/rustlib/src/rust/library/.cargo/config.toml" -Zbuild-std --offline --target "$target")
"$root/bin/cargo" run "${args[@]}" >output
grep -Fx "indirect call passed" output
"$root/bin/cargo" test "${args[@]}" -- --test-threads=1 >tests
grep -F "test result: ok. 3 passed" tests
