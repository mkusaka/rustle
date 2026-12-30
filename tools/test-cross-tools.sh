#!/usr/bin/env bash
# Verify target-specific edits and run a benchmark on the configured runner.
set -euo pipefail
target=${PROBE_TARGET:?}
arch=${PROBE_ARCH:?}
repo=${RUSTLE_ROOT:?}
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir src benches
cat >Cargo.toml <<'TOML'
[package]
name = "target_tools"
edition = "2024"
version = "0.1.0"
[workspace]
TOML
cat >benches/sum.rs <<'RUST'
#![feature(test)]
extern crate test;
#[bench]
fn sum(b: &mut test::Bencher) {
    assert_eq!(std::env::consts::ARCH, env!("PROBE_ARCH"));
    b.iter(|| assert_eq!(target_tools::sum(), 42));
}
RUST
for cli in "$repo/bin/rustle-cli.py" "$repo/crates/cli/target/debug/cargo-rustle"; do
    cat >src/lib.rs <<RUST
#[cfg(target_arch = "$arch")]
pub fn sum() -> usize { let mut answer = 41; answer + 1 }
#[cfg(not(target_arch = "$arch"))]
compile_error!("compiled for the wrong target");
RUST
    args=(--offline --target "$target")
    "$cli" rustle fix "${args[@]}" --allow-no-vcs --allow-dirty --lib
    grep -Fq 'let answer = 41;' src/lib.rs
    "$cli" rustle clippy "${args[@]}" --lib -- -Dwarnings
    "$cli" rustle package "${args[@]}" --allow-dirty
    "$cli" rustle bench "${args[@]}" --bench sum >stdout
    grep -F '1 measured' stdout
done
