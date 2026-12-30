#!/usr/bin/env bash
# Run with the pinned musl target installed and both Rustle crates already built.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd -P)
export RUSTLE_ROOT="$repo" RUSTLE_TRACE=1
export RUSTLE_CLIF_BACKEND
RUSTLE_CLIF_BACKEND=$(realpath -e "${1:?expected a Cranelift plugin path}")
export RUSTLE_BACKEND=${RUSTLE_BACKEND:-"$repo/crates/backend/target/debug/librustc_codegen_rustle.so"}
export RUSTLE_ENGINE=cranelift RUSTLE_CLIF_ONLY=1
export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_RUNNER=qemu-aarch64
target=aarch64-unknown-linux-musl
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir -p src tests expand/src
cat >Cargo.toml <<'TOML'
[package]
name = "musl-probe"
edition = "2024"
version = "0.1.0"

[dependencies]
expand = { path = "expand" }
TOML
cat >expand/Cargo.toml <<'TOML'
[package]
name = "expand"
edition = "2024"
version = "0.1.0"

[lib]
proc-macro = true
TOML
cat >expand/src/lib.rs <<'RS'
extern crate proc_macro;
#[proc_macro]
pub fn answer(_: proc_macro::TokenStream) -> proc_macro::TokenStream {
    "42u32".parse().unwrap()
}
RS
cat >build.rs <<'RS'
fn main() {
    assert_eq!(std::env::var_os("RUSTLE_NATIVE_RUSTC").is_some(), std::env::var("EXPECT_NATIVE").unwrap() == "1");
    assert_eq!(std::env::var("TARGET").unwrap(), "aarch64-unknown-linux-musl");
    println!("cargo::rustc-env=RUSTLE_TARGET=aarch64-unknown-linux-musl");
}
RS
cat >src/lib.rs <<'RS'
#[cfg(not(all(target_arch="aarch64", target_env="musl", target_feature="crt-static")))]
compile_error!("incorrect target");
/// ```
/// assert_eq!(musl_probe::answer(), 42);
/// ```
pub fn answer() -> u32 {
    assert_eq!(env!("RUSTLE_TARGET"), "aarch64-unknown-linux-musl");
    std::thread::spawn(|| expand::answer!()).join().unwrap()
}
#[test]
fn works() { assert_eq!(answer(), 42); }
RS
echo 'fn main() { println!("{}", musl_probe::answer()); }' >src/main.rs
cat >tests/verify.rs <<'RS'
#[test]
fn check_bin() {
    assert_eq!(musl_probe::answer(), 42);
    let data = std::fs::read(env!("CARGO_BIN_EXE_musl-probe")).unwrap();
    assert_eq!(&data[..4], b"\x7fELF");
    assert_eq!(&data[18..20], &[183,0]);
}
RS
for cli in "${RUSTLE_TEST_CLI:-$repo/crates/cli/target/debug/cargo-rustle}" "$repo/bin/rustle-cli.py"; do
    export CARGO_TARGET_DIR="$work/$(basename "$cli")"
    if [[ "$cli" == "$repo/bin/rustle-cli.py" ]]; then export EXPECT_NATIVE=0; else export EXPECT_NATIVE=1; fi
    args=(--offline --target "$target")
    "$cli" rustle run "${args[@]}" >stdout 2>trace || { cat trace >&2; exit 1; }
    grep -Fxq 42 stdout
    python3 "$repo/tools/audit-cross-trace.py" trace
    binary=("$CARGO_TARGET_DIR"/rustle/*/"$target"/debug/musl-probe)
    LC_ALL=C readelf -Whld "${binary[@]}" >elf
    grep -Eq 'Machine: +AArch64' elf
    if grep -Eq 'INTERP|NEEDED' elf; then
        echo "unexpected dynamic dependencies in static ARM64 musl executable" >&2
        exit 1
    fi
    "$cli" rustle test "${args[@]}" --lib --test verify >stdout
    test "$(grep -Fc '1 passed; 0 failed' stdout)" -eq 2
    "$cli" rustle test "${args[@]}" --doc >stdout
    grep -Fq '1 passed; 0 failed' stdout
    if "$cli" rustle rustc "${args[@]}" --lib -- -Ctarget-feature=-crt-static 2>dynamic; then
        echo 'unexpected dynamic CRT accepted' >&2
        exit 1
    fi
    grep -Fq 'requires static CRT' dynamic
done
