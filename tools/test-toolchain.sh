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
trap 'echo "Toolchain smoke test failed at line $LINENO" >&2' ERR
export RUSTUP_HOME="$tmp/home" RUSTLE_TRACE=1
unset RUSTUP_TOOLCHAIN RUSTUP_TOOLCHAIN_SOURCE RUSTLE_MODE RUSTLE_RESIDENT
mkdir -p "$tmp/automatic" "$RUSTUP_HOME" "$tmp/app/src" "$tmp/logs"
cd "$tmp/app"
# Stale compiler binaries in the product used to take priority over
# the validated host, even for direct rustc calls in build scripts.
mkdir "$tmp/stale"
for item in cargo-rustle librustc_codegen_rustle.so sysroot; do
    ln -s "$product/$item" "$tmp/stale/$item"
done
for tool in rustc rustdoc cargo rustup; do
    ln -s "$host/bin/rustc" "$tmp/stale/$tool"
    if (source "$repo/tools/activate-portable.sh" "$host" "$tmp/stale") 2>stale.log; then
        echo "Accepted a conflicting $tool executable" >&2
        exit 1
    fi
    grep -Fq "Unexpected $tool executable" stale.log
    rm "$tmp/stale/$tool"
done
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
# Independent dylibs must share one copy of std. A paired bootstrap
# sysroot may contain only static target libraries.
if [[ ! -f "$product/sysroot/rustle-consumer.json" ]]; then
    (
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
        std=("$product"/sysroot/lib/rustlib/x86_64-unknown-linux-gnu/lib/libstd-*.so)
        [[ ${#std[@]} == 1 && -f ${std[0]} ]]
        export EXPECTED_STD="${std[0]}"
        proxy run --offline >stdout 2>run-log
        grep -Fxq 42 stdout
        RUSTFLAGS=-Cprefer-dynamic proxy test --offline >stdout 2>test-log
        grep -Fq '1 passed; 0 failed' stdout
    )
fi
# Only this temporary rustup home gets a default.
rustup toolchain link smoke-default "$host"
rustup default smoke-default
if PATH="$repo/bin:$PATH" RUSTC_WRAPPER=unexpected cargo rustle check --offline 2>conflict-log; then
    echo 'Unexpectedly ignored a compiler wrapper' >&2
    exit 1
fi
grep -Fq 'conflicts with RUSTC_WRAPPER' conflict-log
# Native dependencies must not inherit Clang through the default cc/c++
# aliases. Explicit user choices, including flags, still take precedence.
(
    export CC='custom cc' CXX=custom-cxx AR=custom-ar RANLIB=custom-ranlib NM=custom-nm
    source "$repo/tools/activate-portable.sh" "$host" "$product"
    [[ $CC == 'custom cc' && $CXX == custom-cxx && $AR == custom-ar ]]
    [[ $RANLIB == custom-ranlib && $NM == custom-nm ]]
)
unset CC CXX AR RANLIB NM
echo 'int native_probe(void) { return 42; }' >probe.c
cat >build.rs <<'RS'
use std::{env, process::Command};
fn main() {
    let out = env::var_os("OUT_DIR").unwrap();
    let mut cc = Command::new(env::var_os("CC").unwrap());
    assert_eq!(cc.get_program(), "gcc");
    assert_eq!(env::var("CXX").unwrap(), "g++");
    assert!(cc.args(["-c", "probe.c", "-o"]).arg(std::path::Path::new(&out).join("probe.o"))
        .status().unwrap().success());
    for (key, name, args) in [
        ("AR", "gcc-ar", &["cr", "libprobe.a", "probe.o"][..]),
        ("RANLIB", "gcc-ranlib", &["libprobe.a"]),
        ("NM", "gcc-nm", &["libprobe.a"]),
    ] {
        assert_eq!(env::var(key).unwrap(), name);
        assert!(Command::new(name).current_dir(&out).args(args).status().unwrap().success());
    }
}
RS
PATH="$repo/bin:$PATH" LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/automatic/loader" \
    cargo rustle run --offline -- 'default route' >stdout 2>default-log
grep -Fxq 'default route' stdout
grep -Fq '"backend":"cranelift"' default-log
echo '// check the explicit selector' >>build.rs
proxy run --offline -- 'two words' >stdout 2>run-log
grep -Fxq 'two words' stdout
rm build.rs probe.c
# Resolve both build-std graphs with an empty registry cache, without
# recompiling core and std in this registration smoke test.
for kind in core std; do
    CARGO_HOME="$tmp/empty-home" proxy build --offline -Zunstable-options \
        --unit-graph "-Zbuild-std=$kind" >graph.json 2>graph-log
    python3 - "$kind" <<'PYTHON'
import json
import sys
from pathlib import Path

units = json.loads(Path("graph.json").read_text())["units"]
names = {unit["target"]["name"] for unit in units if unit.get("is_std")}
assert {"core", "compiler_builtins"} <= names
assert ("std" in names) == (sys.argv[1] == "std")
PYTHON
done
proxy test --offline >stdout 2>test-log
grep -Fq '1 passed; 0 failed' stdout
# Check native coverage and keep the loader audit active.
LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" \
    python3 "$repo/tools/coverage.py" --source-root . -o "$tmp/test.info" -- cargo +rustle test --offline \
    >stdout 2>coverage-log
grep -Fq '1 passed; 0 failed' stdout
test "$(grep '^SF:' "$tmp/test.info")" = 'SF:src/main.rs'
grep -Eq '^DA:3,[1-9][0-9]*$' "$tmp/test.info"
grep -Eq '^FNDA:1,toolchain_test::smoke(#[0-9]+)?$' "$tmp/test.info"
for mode in generate use; do
    LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" \
        python3 "$repo/tools/pgo.py" "$mode" "$tmp/train.pgo" -- \
        cargo +rustle run --release --offline -- trained >stdout 2>"pgo-$mode-log"
    grep -Fxq trained stdout
done

# Exercise the same backend through the Cargo rustc subcommand. Request
# all four forms of instrumentation on the final crate only.
cp "$repo/tools/mcount-test.rs" src/main.rs
proxy rustc --offline --message-format=json -- \
    -Zallow-partial-mitigations=stack-protector -Zstack-protector=all \
    -Zinstrument-mcount -Zemit-stack-sizes -Zpatchable-function-entry=13,4 \
    >artifacts.jsonl 2>instrument-log
artifact() {
    python3 - <<'PYTHON'
import json
from pathlib import Path
outputs = [msg["executable"] for line in Path("artifacts.jsonl").read_text().splitlines()
           if (msg := json.loads(line)).get("executable")]
assert len(outputs) == 1
print(outputs[0])
PYTHON
}
binary=$(artifact)
readelf -WS "$binary" >sections
grep -Fq '.stack_sizes ' sections
grep -Fq '__patchable_function_entries ' sections
gcc-nm -u "$binary" >imports
grep -Fq __stack_chk_fail imports
unset GMON_OUT_PREFIX
"$binary"
LC_ALL=C gprof -b -p "$binary" gmon.out >profile
awk '$NF == "profiled" && $4 == 37 { ok=1 } END { exit !ok }' profile
# A separate mode inserts the hook before the prologue. Verify both the
# Cargo flag gate and the linked executable, including register preservation.
proxy rustc --offline --message-format=json -- -Zinstrument-mcount=fentry \
    >artifacts.jsonl 2>fentry-log
binary=$(artifact)
gcc-nm -u "$binary" >imports
grep -Fq __fentry__ imports
"$binary"
# Share a proc macro and a target directory across both documentation formats.
mkdir -p maker/src
cat >>Cargo.toml <<'TOML'
[dependencies]
maker = { path = "maker" }
TOML
cat >maker/Cargo.toml <<'TOML'
[package]
name = "maker"
edition = "2024"
version = "0.1.0"
[lib]
proc-macro = true
TOML
cat >maker/src/lib.rs <<'RS'
extern crate proc_macro;
use proc_macro::TokenStream;
#[proc_macro]
pub fn make(_: TokenStream) -> TokenStream {
    "pub fn generated() -> i32 { 3 }".parse().unwrap()
}
RS
# Doctests use a separate rustdoc invocation. Their collector must see
# the same instrumented rlib and count calls from the test executable.
cat >src/lib.rs <<'RS'
/// ```
/// for i in 1..=500 { assert_eq!(toolchain_test::number(i), i * toolchain_test::generated()); }
/// ```
#[inline(never)]
pub fn number(value: i32) -> i32 {
    if value > 0 {
        value * 3
    } else {
        value - 10
    }
}
maker::make!();
RS
docs=(--offline --lib --target-dir "$tmp/docs")
PATH="$repo/bin:$PATH" LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/automatic/loader" \
    cargo rustle doc "${docs[@]}" --no-deps >stdout 2>html-log
grep -Fq 'rustle-clif: rustdoc' html-log
python3 - "$tmp/docs" <<'PYTHON'
from pathlib import Path
import sys
page, = Path(sys.argv[1]).rglob("toolchain_test/fn.generated.html")
assert "generated" in page.read_text()
PYTHON
PATH="$repo/bin:$PATH" LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/automatic/loader" \
    cargo rustle rustdoc "${docs[@]}" -- -Zunstable-options --output-format=json >stdout 2>json-log
grep -Fq 'rustle-clif: rustdoc' json-log
python3 - "$tmp/docs" <<'PYTHON'
import json
from pathlib import Path
import sys
report, = Path(sys.argv[1]).rglob("doc/toolchain_test.json")
index = json.loads(report.read_text())["index"]
assert any(item["name"] == "generated" and "function" in item["inner"] for item in index.values())
PYTHON
LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" \
    python3 "$repo/tools/coverage.py" --level branch -o "$tmp/doc.info" -- \
    cargo +rustle test --doc --offline --target-dir "$tmp/docs" >stdout 2>doc-log
grep -Fq '1 passed; 0 failed' stdout
if grep -Eq '^SF:.*/rustdoctest[^/]*/doctest_(bundle|runner)_' "$tmp/doc.info"; then
    echo 'Generated doctest harnesses leaked into the coverage report' >&2
    exit 1
fi
grep -Fxq 'FNDA:500,toolchain_test::number' "$tmp/doc.info"
grep -Fxq 'BRDA:6,0,0,500' "$tmp/doc.info"
grep -Fxq 'BRDA:6,0,1,0' "$tmp/doc.info"
for log in doc-log default-log run-log test-log coverage-log pgo-generate-log pgo-use-log instrument-log fentry-log; do
    grep -Fq '"backend":"cranelift"' "$log"
    grep -Fq '"llvm":false' "$log"
    grep -Fq '"llvm_items":0' "$log"
done
# The explicit selector must not mask missing observations on the automatic route.
python3 "$repo/tools/audit-registered.py" "$tmp/automatic" "$tmp/logs"
echo 'Toolchain registration, argument forwarding, tests and loader checks passed.'
