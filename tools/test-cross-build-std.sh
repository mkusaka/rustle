#!/usr/bin/env bash
# Run from test-cross-cli.sh with the same compiler, Rustle plugin and runner.
set -euo pipefail
root=${1:?expected the host sysroot}
cli=${RUSTLE_TEST_CLI:-${RUSTLE_ROOT:?}/crates/cli/target/debug/cargo-rustle}
target=${PROBE_TARGET:?expected a target triple}
arch=${PROBE_ARCH:?expected a target architecture}
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir .cargo src
library="$root/lib/rustlib/src/rust/library"
cp "$library/.cargo/config.toml" .cargo/
ln -s "$library/vendor" vendor
cat >Cargo.toml <<'TOML'
[package]
name = "cross_src"
edition = "2024"
version = "0.1.0"

[workspace]
TOML
cat > src/lib.rs <<'RUST'
/// ```
/// assert_eq!(std::env::consts::ARCH, env!("PROBE_ARCH"));
/// assert_eq!(cross_src::sum(), 1023);
/// ```
pub fn sum() -> u64 {
    let mut values: Vec<_> = (0..10).map(|n| 1_u64.rotate_left(n)).collect();
    values.sort_unstable();
    values.into_iter().sum()
}
RUST
cat > src/main.rs <<'RUST'
fn main() {
    println!("{} {}", std::env::consts::ARCH, cross_src::sum());
}
#[test]
fn smoke() { assert_eq!(cross_src::sum(), 1023); }
RUST

# Keep one target directory and identical build-std flags for the three
# commands. The unit test needs libtest and the doctest needs rustdoc.
export CARGO_TARGET_DIR="$work/target" CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
args=(--offline --target "$target" -Zbuild-std)
RUSTLE_TRACE=1 "$cli" rustle test "${args[@]}" >stdout 2>trace || { cat trace >&2; exit 1; }
python3 "$RUSTLE_ROOT/tools/audit-cross-trace.py" trace
test "$(grep -Fc '1 passed; 0 failed' stdout)" -eq 2
"$cli" rustle run "${args[@]}" >stdout
grep -Fx "$arch 1023" stdout
"$cli" rustle doc "${args[@]}" --no-deps
test -s target/rustle/*/"$target"/doc/cross_src/index.html
python3 "$RUSTLE_ROOT/tools/audit-cross-build.py" target/rustle/*/"$target"/debug "$target"
