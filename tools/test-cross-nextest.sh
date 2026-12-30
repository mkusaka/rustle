#!/usr/bin/env bash
# Exercise nextest listing and execution through the selected Cargo runner.
set -euo pipefail
target=${PROBE_TARGET:?}
: "${PROBE_ARCH:?}"
repo=${RUSTLE_ROOT:?}
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir src
cat >Cargo.toml <<'TOML'
[package]
name = "cross_nextest"
edition = "2024"
version = "0.1.0"
[workspace]
TOML
cat >build.rs <<'RUST'
fn main() {
    assert_eq!(std::env::consts::ARCH, std::env::var("HOST").unwrap().split('-').next().unwrap());
    assert_eq!(std::env::var("TARGET").unwrap(), std::env::var("PROBE_TARGET").unwrap());
}
RUST
cat >src/lib.rs <<'RUST'
#[test]
fn selected() {
    assert_eq!(std::env::consts::ARCH, env!("PROBE_ARCH"));
    assert_eq!(std::env::var("CROSS_RUNNER_MARK").unwrap(), "selected");
}
#[test]
fn excluded() { panic!("filter was ignored"); }
RUST
runner="CARGO_TARGET_${target^^}_RUNNER"
runner=${runner//-/_}
export "$runner=env CROSS_RUNNER_MARK=selected ${!runner:?missing Cargo runner}"
export CARGO_TERM_COLOR=never CARGO_ALIAS_NEXTEST=check
for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
    "$cli" rustle nextest run --offline --target "$target" --lib -- --skip excluded >log 2>&1 || { cat log >&2; exit 1; }
    grep -F '1 passed, 1 skipped' log
    python3 "$repo/tools/audit-cross-trace.py" log
    CARGO_BUILD_TARGET="$target" "$cli" rustle nextest run --offline --lib -- --skip excluded >log 2>&1 || { cat log >&2; exit 1; }
    grep -F '1 passed, 1 skipped' log
done

# Selecting a workspace member must configure the runner for that member.
mkdir guest
mv src build.rs Cargo.toml guest/
sed -i '1i cargo-features = ["per-package-target"]' guest/Cargo.toml
sed -i "s/^\[workspace\]/default-target = '$target'/" guest/Cargo.toml
printf '[workspace]\nmembers = ["guest"]\nresolver = "3"\n' >Cargo.toml
for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
    "$cli" rustle nextest run --offline -p cross_nextest --lib -- --skip excluded >log 2>&1 || { cat log >&2; exit 1; }
    grep -F '1 passed, 1 skipped' log
    sed -i 's/^default-target/forced-target/' guest/Cargo.toml
    "$cli" rustle nextest run --offline --target host-tuple -p cross_nextest@0.1.0 --lib -- --skip excluded >log 2>&1 || { cat log >&2; exit 1; }
    grep -F '1 passed, 1 skipped' log
    sed -i 's/^forced-target/default-target/' guest/Cargo.toml
done
