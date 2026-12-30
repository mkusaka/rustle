#!/usr/bin/env bash
# Exercise the Rustle launchers with a native build script and a cross target.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd -P)
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
nightly=nightly-2026-11-13
root=$(rustc +"$nightly" --print sysroot)
case "${2:?expected x86_64, aarch64, riscv64 or s390x}" in
    x86_64) target=x86_64-unknown-linux-gnu ;;
    aarch64) target=aarch64-unknown-linux-gnu ;;
    riscv64) target=riscv64gc-unknown-linux-gnu ;;
    s390x) target=s390x-unknown-linux-gnu ;;
    *) echo 'expected x86_64, aarch64, riscv64 or s390x' >&2; exit 2 ;;
esac
arch=$2
host=$(uname -m)
[[ $arch != "$host" ]] || { echo 'expected a different target architecture' >&2; exit 2; }
features=()
if [[ $host == aarch64 ]]; then
    features+=(--no-default-features)
fi
export PROBE_TARGET="$target" PROBE_ARCH="$arch"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
export LIBRARY_PATH="$root/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
# Check the same helper declarations as compiler-builtins before the
# longer Cargo and build-std runs, including ARM64 -> x86-64 and RV64.
RUSTLE_TEST_SYSROOT="$root" bash "$repo/tools/test-cross-f128-cmp.sh" "$plugin" "$target"
for crate in cli backend; do
    cargo +"$nightly" build --locked "${features[@]}" --manifest-path "$repo/crates/$crate/Cargo.toml"
done
export RUSTLE_ROOT="$repo" RUSTLE_CLIF_BACKEND="$plugin" RUSTLE_TRACE=1
export RUSTLE_BACKEND="$repo/crates/backend/target/debug/librustc_codegen_rustle.so"
export CARGO="$root/bin/cargo" RUSTUP_TOOLCHAIN="$nightly"
runner="CARGO_TARGET_${target^^}_RUNNER"
runner=${runner//-/_}
source "$repo/tools/cross-runner.sh"
rustle_test_cross_runner "$runner" "$arch" "$work"
cd "$work"
mkdir src
cat > Cargo.toml <<'TOML'
[package]
name = "cross_cli"
edition = "2024"
version = "0.1.0"
[workspace]
TOML
cat > build.rs <<'RUST'
fn main() {
    assert_eq!(std::env::var("HOST").unwrap(), format!("{}-unknown-linux-gnu", std::env::consts::ARCH));
    assert_eq!(std::env::var("TARGET").unwrap(), std::env::var("PROBE_TARGET").unwrap());
    println!("cargo:rustc-env=BUILD_HOST={}", std::env::consts::ARCH);
}
RUST
cat > src/lib.rs <<'RUST'
#[cfg(target_arch = "x86_64")]
core::arch::global_asm!(".global from_asm", "from_asm:", "mov eax, 42", "ret");
/// ```
/// assert_eq!(std::env::consts::ARCH, env!("PROBE_ARCH"));
/// assert_eq!(cross_cli::sum(), 1023);
/// ```
pub fn sum() -> u64 {
    #[cfg(target_arch = "x86_64")]
    unsafe {
        unsafe extern "C" { fn from_asm() -> u32; }
        assert_eq!(from_asm(), 42);
    }
    let mut v: Vec<_> = (0..10).map(|n| 1_u64.rotate_left(n)).collect();
    v.sort_unstable();
    v.into_iter().sum()
}
RUST
cat > src/main.rs <<'RUST'
use cross_cli::sum;
fn main() {
    println!("{} {} {}", env!("BUILD_HOST"), std::env::consts::ARCH, sum());
}
#[test]
fn smoke() { assert_eq!(sum(), 1023); }
RUST
for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
    args=(--offline --target "$target" --config "target.$target.linker='$arch-linux-gnu-gcc'")
    "$cli" rustle check "${args[@]}" --all-targets
    "$cli" rustle rustc "${args[@]}" --lib -- -Clinker="$arch-linux-gnu-gcc"
    if "$cli" rustle rustc "${args[@]}" --lib -- -Clinker=gcc 2>wrong-linker; then
        echo "unexpected host linker accepted for $target" >&2
        exit 1
    fi
    grep -Fq 'conflicting backend or linker' wrong-linker
    "$cli" rustle build "${args[@]}"
    "$cli" rustle run "${args[@]}" >stdout 2>run-log || { cat run-log >&2; exit 1; }
    grep -Fxq "$host $arch 1023" stdout
    python3 "$repo/tools/audit-cross-trace.py" run-log
    # A CLI runner must also work without the environment default.
    (
        setting=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1].split()))' "${!runner}")
        unset "$runner"
        "$cli" rustle run "${args[@]}" --config "target.$target.runner=$setting" >stdout
        grep -Fxq "$host $arch 1023" stdout
    )
    # The doctest child inherits the cross target from rustdoc.
    RUSTDOCFLAGS="-Zunstable-options --doctest-build-arg=-Clinker=$arch-linux-gnu-gcc" \
        "$cli" rustle test "${args[@]}" >stdout
    test "$(grep -Fc '1 passed; 0 failed' stdout)" -eq 2
done
"$repo/tools/test-cross-targets.sh"
"$repo/tools/test-cross-tools.sh"
bash "$repo/tools/test-cross-install.sh"
"$repo/tools/test-cross-nextest.sh"
python3 "$repo/tools/test-cross-watch.py"
if [[ $arch != s390x ]]; then
    python3 "$repo/tools/test-cross-collectors.py"
fi
"$repo/tools/test-cross-build-std.sh" "$root"
