#!/usr/bin/env bash
# Source from a toolchain test with its loader-traced Cargo runner.
rustle_check_shared_std() (
    local runner=$1 product=$2 tmp=$3
    # Independent dylibs must share one copy of std. A paired bootstrap
    # sysroot may contain only static target libraries.
    if [[ -f "$product/sysroot/rustle-consumer.json" ]]; then return 0; fi
    mkdir -p "$tmp/dynamic"/{src,left/src,right/src}
    cd "$tmp/dynamic"
    cat >Cargo.toml <<'TOML'
[package]
name = "dynamic_probe"
version = "0.1.0"
edition = "2024"
[workspace]
[dependencies]
left = { path = "left" }
right = { path = "right" }
TOML
    for name in left right; do
        cat >"$name/Cargo.toml" <<TOML
[package]
name = "$name"
version = "0.1.0"
edition = "2024"

[lib]
crate-type = ["dylib"]
TOML
        echo 'pub fn value() -> u32 { std::hint::black_box(21) }' >"$name/src/lib.rs"
    done
    cat >src/main.rs <<'RS'
fn answer() -> u32 {
    let expected = std::env::var("EXPECTED_STD").unwrap();
    let maps = std::fs::read_to_string("/proc/self/maps").unwrap();
    assert!(maps.lines().any(|line| line.ends_with(expected.as_str())));
    left::value() + right::value()
}
fn main() { println!("{}", answer()); }
#[test]
fn shared() { assert_eq!(answer(), 42); }
RS
    local triple
    triple="$(uname -m)-unknown-linux-gnu"
    std=("$product/sysroot/lib/rustlib/$triple/lib"/libstd-*.so)
    [[ ${#std[@]} == 1 && -f ${std[0]} ]]
    export EXPECTED_STD="${std[0]}"
    "$runner" run --offline >stdout 2>run-log
    grep -Fxq 42 stdout
    RUSTFLAGS=-Cprefer-dynamic "$runner" test --offline >stdout 2>test-log
    grep -Fq '1 passed; 0 failed' stdout
)
