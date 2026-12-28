#!/usr/bin/env bash
# Run from a rustup shell before activating the portable compiler.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd -P)
host=$(realpath -e "${1:-$repo/target/host}")
product=$(realpath -e "${2:-$repo/target/portable}")
tmp=$(mktemp -d)
tmp=$(realpath "$tmp")
bundle=
cleanup() {
    if [[ $bundle == "$repo"/target/toolchains/rustle.* && -L $bundle/repo ]]; then
        rm -rf -- "$bundle"
    fi
    rm -rf -- "$tmp"
}
trap cleanup EXIT
export RUSTUP_HOME="$tmp/home" RUSTLE_TRACE=1
unset RUSTUP_TOOLCHAIN RUSTUP_TOOLCHAIN_SOURCE RUSTLE_MODE RUSTLE_RESIDENT
mkdir -p "$RUSTUP_HOME" "$tmp/app/src" "$tmp/logs"
cd "$tmp/app"
"$repo/tools/link-toolchain.sh" "$host" "$product"
bundle=$(realpath -e "$RUSTUP_HOME/toolchains/rustle")
if "$repo/tools/link-toolchain.sh" "$host" "$product" >/dev/null 2>&1; then
    echo 'Registration unexpectedly replaced an existing toolchain' >&2
    exit 1
fi
test "$bundle" = "$(realpath -e "$RUSTUP_HOME/toolchains/rustle")"
cat > Cargo.toml <<'TOML'
[package]
name = "toolchain_test"
edition = "2024"
version = "0.1.0"
[workspace]
TOML
cat >src/main.rs <<'RS'
fn main() { println!("{}", std::env::args().nth(1).unwrap()); }
#[test]
fn smoke() { assert_eq!(String::from("ok"), "ok"); }
RS
proxy() {
    LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" cargo +rustle "$@"
}
if RUSTLE_MODE=invalid proxy build --offline >stdout 2>mode-log; then
    echo 'Toolchain ignored the requested Rustle mode' >&2
    exit 1
fi
grep -Fq 'unknown RUSTLE_MODE' mode-log
proxy run --offline -- 'two words' >stdout 2>run-log
grep -Fxq 'two words' stdout
proxy test --offline >stdout 2>test-log
grep -Fq '1 passed; 0 failed' stdout
for log in run-log test-log; do
    grep -Fq '"backend":"cranelift"' "$log"
    grep -Fq '"llvm":false' "$log"
    grep -Fq '"llvm_items":0' "$log"
done
grep -h 'calling init:' "$tmp"/logs/loader.* >"$tmp/loaded"
grep -q '/librustc_codegen_cranelift' "$tmp/loaded"
if grep -Eq '/(libLLVM|libclang|librustc_codegen_llvm|liblld)' "$tmp/loaded"; then
    echo 'Unexpected LLVM dependency via rustup' >&2
    exit 1
fi
echo 'Toolchain registration, argument forwarding, tests and loader checks passed.'
