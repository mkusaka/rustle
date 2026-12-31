#!/usr/bin/env bash
# Exercise both launchers on the native ARM64 CI runner without Quick or Rattle.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd -P)
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
nightly=nightly-2026-11-13
root=$(rustc +"$nightly" --print sysroot)
[[ $(uname -sm) == "Linux aarch64" ]]
export LIBRARY_PATH="$root/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
for crate in cli backend; do
    cargo +"$nightly" build --locked --no-default-features --manifest-path "$repo/crates/$crate/Cargo.toml"
done
cargo +"$nightly" test --locked --manifest-path "$repo/crates/cli/Cargo.toml"
export RUSTLE_ROOT="$repo" RUSTLE_CLIF_BACKEND="$plugin" RUSTLE_TRACE=1
export RUSTLE_BACKEND="$repo/crates/backend/target/debug/librustc_codegen_rustle.so"
export CARGO="$root/bin/cargo" RUSTUP_TOOLCHAIN="$nightly"
unset RUSTLE_ENGINE RUSTLE_MIR_ADAPTER RUSTLE_CLIF_ONLY RUSTLE_HOSTED RUSTLE_MODE
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
# Direct users must not be able to select the x86-only backend.
if RUSTLE_CLIF_ONLY=0 "$root/bin/rustc" "-Zcodegen-backend=$RUSTLE_BACKEND" -vV >direct 2>&1; then
    echo "ARM64 accepted standalone code generation" >&2
    exit 1
fi
grep -Fq 'Linux ARM64 hosts require Cranelift-only mode' direct
mkdir src
cat > Cargo.toml <<'TOML'
[package]
name = "native_cli"
edition = "2024"
version = "0.1.0"
[workspace]
TOML
cat > build.rs <<'RUST'
fn main() {
    assert_eq!(std::env::var("HOST").unwrap(), "aarch64-unknown-linux-gnu");
    assert_eq!(std::env::var("TARGET").unwrap(), "aarch64-unknown-linux-gnu");
}
RUST
cat > src/lib.rs <<'RUST'
/// ```
/// assert_eq!(native_cli::answer(), 42);
/// ```
pub fn answer() -> u64 { 42 }
RUST
cat > src/main.rs <<'RUST'
fn main() { println!("{} {}", std::env::consts::ARCH, native_cli::answer()); }
#[test]
fn smoke() { assert_eq!(native_cli::answer(), 42); }
RUST
for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
    export CARGO_TARGET_DIR="$work/target-${cli##*/}"
    "$cli" rustle check --offline --all-targets
    "$cli" rustle run --offline >stdout 2>log || { cat log >&2; exit 1; }
    grep -Fxq "aarch64 42" stdout
    grep -Fq '"backend":"cranelift"' log
    grep -Fq '"llvm_items":0' log
    grep -Fq '"rattle_functions":0' log
    grep -Eq '"cranelift_items":[1-9]' log
    "$cli" rustle test --offline --target aarch64-unknown-linux-gnu >stdout
    test "$(grep -Fc '1 passed; 0 failed' stdout)" -eq 2
done

# QEMU user mode cannot reliably re-exec the copied guest binary via PATH.
# Exercise the unmodified std process tests on the native ARM64 host.
LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    python3 "$repo/tools/test-cross-std-integration.py" "$root/bin/rustc" "$plugin" \
        aarch64 --rustle-only --stage-process "$work/process"
sh "$work/process/run.sh"
