#!/usr/bin/env bash
# Run from a rustup shell before activating the portable compiler.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd -P)
resident_only=false
if [[ ${1:-} == --resident-only ]]; then
    resident_only=true
    shift
fi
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
python3 "$repo/tools/test-ohm-resident.py" "$host" --registered "$product"
if [[ $resident_only == true ]]; then exit 0; fi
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
(
    cd "$tmp"
    proxy --list >commands
    grep -Eq '^[[:space:]]+vendor[[:space:]]' commands
    proxy --offline new --vcs none hello
    test -s hello/src/main.rs
    proxy -Z help >unstable-flags
    grep -Fq 'build-std' unstable-flags
    proxy --explain E0382 >explanation
    test -s explanation
    CARGO_HOME="$tmp/analysis-home" proxy -C hello -Zunstable-options --offline -Zbuild-analysis \
        --config build.analysis.enabled=true check >check-out 2>check-log
    test -d hello/target/rustle
    CARGO_HOME="$tmp/analysis-home" proxy -C hello -Zunstable-options --offline \
        -Z build-analysis report sessions >sessions 2>&1
    grep -Fq 'Session IDs' sessions
    CARGO_HOME="$tmp/analysis-home" proxy -C hello -Zunstable-options --offline \
        -Zbuild-analysis report rebuilds >rebuilds 2>&1
    grep -Fq 'Session:' rebuilds
    cat >script.rs <<'RS'
---
[package]
edition = "2024"
---
fn main() { println!("{}", std::env::args().skip(1).collect::<Vec<_>>().join("|")); }
RS
    CARGO_HOME="$tmp/script-home" proxy --offline -Zscript script.rs --help -- -Zother >script-out 2>script-log
    grep -Fxq -- '--help|--|-Zother' script-out
    grep -Fq '"backend":"cranelift"' script-log
    mkdir -p script-config/.cargo
    printf '[unstable]\nscript = true\n' >script-config/.cargo/config.toml
    cp script.rs script-config/
    CARGO_HOME="$tmp/script-home" proxy -C script-config -Zunstable-options --offline \
        script.rs --config app.toml >configured-out 2>configured-log
    grep -Fxq -- '--config|app.toml' configured-out
    grep -Fq '"backend":"cranelift"' configured-log
    cp script.rs tool
    CARGO_UNSTABLE_SCRIPT=true CARGO_HOME="$tmp/script-home" proxy --offline ./tool arg >tool-out 2>tool-log
    grep -Fxq arg tool-out
    grep -Fq '"backend":"cranelift"' tool-log
    proxy --offline new --lib --vcs none consumer
    cat >>consumer/Cargo.toml <<'TOML'
[dev-dependencies]
hello = { path = "../hello", artifact = "bin" }
TOML
    cat >consumer/src/lib.rs <<'RS'
#[test]
fn binary_artifact() {
    let out = std::process::Command::new(env!("CARGO_BIN_FILE_HELLO")).output().unwrap();
    assert!(out.status.success());
    assert_eq!(out.stdout, b"Hello, world!\n");
}
RS
    proxy --offline -Zbindeps test --lib -m consumer/Cargo.toml >artifact-out 2>artifact-log
    grep -Fq 'binary_artifact ... ok' artifact-out
    proxy --offline install --path hello --root "$tmp/local prefix" >install-out 2>install-log
    grep -Fq '"backend":"cranelift"' install-log
    grep -Fq '"llvm":false' install-log
    "$tmp/local prefix/bin/hello" | grep -Fxq 'Hello, world!'
    proxy --offline install --list --root "$tmp/local prefix" >installed
    grep -Fq 'hello v0.1.0' installed
    proxy --offline uninstall --root "$tmp/local prefix" hello
    test ! -e "$tmp/local prefix/bin/hello"
    mkdir library
    proxy --offline init --lib --vcs none library
    test -s library/src/lib.rs
    printf '%s\n' 'pub fn value() -> u32 { let mut n = 12; n }' >library/src/lib.rs
    proxy --offline fix --allow-no-vcs --all-targets --manifest-path library/Cargo.toml \
        >fix-out 2>fix-log
    grep -Fq 'let n = 12;' library/src/lib.rs
    # Cargo recompiles the extracted crate during verification.
    proxy --offline package --manifest-path library/Cargo.toml --target-dir "$tmp/dist" \
        >package-out 2>package-log
    test -s "$tmp"/dist/rustle/*/package/library-0.1.0.crate
    grep -Fq '"backend":"cranelift"' package-log
    grep -Fq '"llvm":false' package-log
    grep -Fq '"llvm_items":0' package-log
    cd hello
    proxy --offline generate-lockfile
    proxy --offline info hello >info-log
    grep -Fxq hello info-log
    proxy --offline -Zunstable-options --config build.jobs=2 rustle config get build.jobs >config-log
    grep -Fxq "build.jobs = 2" config-log
    proxy --offline pkgid | grep -Fq 'hello'
    proxy --offline add --path ../library 2>add-log
    grep -q '^library =' Cargo.toml
    proxy --offline rustle update -p library 2>update-log
    grep -Fxq 'name = "library"' Cargo.lock
    proxy --offline remove library 2>remove-log
    if grep -q '^library =' Cargo.toml; then exit 1; fi
    proxy --offline run >stdout 2>run-log
    grep -Fxq 'Hello, world!' stdout
)
# Resolve only a local Git dependency, then rebuild with a fresh Cargo home
# and the original repository out of reach. The vendor config must suffice.
(
    cd "$tmp/library"
    git init -q
    git add Cargo.toml src
    git -c user.name=fixture -c user.email=fixture@example.invalid \
        commit --no-gpg-sign -qm fixture
    url=$(python3 -c 'from pathlib import Path; print(Path.cwd().as_uri())')
    cd "$tmp/hello"
    printf '\n[dependencies.library]\ngit = "%s"\n' "$url" >>Cargo.toml
    mkdir .cargo
    export CARGO_HOME="$tmp/vendor-home"
    proxy vendor "offline sources" >.cargo/sources.toml 2>vendor-log
    test -s "offline sources/library/.cargo-checksum.json"
    mv .cargo/sources.toml .cargo/config.toml
    mv "$tmp/library" "$tmp/original"
    export CARGO_HOME="$tmp/fresh-home"
    proxy --frozen run >stdout 2>vendor-run-log
    grep -Fxq 'Hello, world!' stdout
    grep -Fq '"backend":"cranelift"' vendor-run-log
)
if RUSTLE_MODE=invalid proxy build --offline >stdout 2>mode-log; then
    echo 'Toolchain ignored the requested Rustle mode' >&2
    exit 1
fi
grep -Fq 'unknown RUSTLE_MODE' mode-log
if [[ -f $host/lib/rustlib/rustle-clippy.json ]]; then
    (
        cd "$tmp"
        proxy clippy --version >version 2>version-log
        grep -Eq '^clippy [0-9]' version
        proxy clippy --help >help 2>help-log
        grep -Fq -- '--fix' help
        proxy clippy --explain bool_comparison >explanation 2>explanation-log
        grep -Fq 'What it does' explanation
    )
    proxy clippy --offline --all-targets -- -D clippy::bool_comparison >stdout 2>clippy-log
fi
source "$repo/tools/check-shared-std.sh"
rustle_check_shared_std proxy "$product" "$tmp"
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
proxy --offline --color never --config build.jobs=1 run -- 'two words' >stdout 2>run-log
grep -Fxq 'two words' stdout
rm build.rs probe.c
# Resolve both build-std graphs with an empty registry cache, without
# recompiling core and std in this registration smoke test.
for kind in core std; do
    CARGO_HOME="$tmp/empty-home" proxy --offline -Zunstable-options -Z "build-std=$kind" \
        build --unit-graph >graph.json 2>graph-log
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
# ARM64 supports the standard mcount hook but has no fentry ABI.
instrument_logs=(instrument-log)
if [[ $(uname -m) == aarch64 ]]; then
    if proxy rustc --offline --message-format=json -- -Zinstrument-mcount=fentry \
        >artifacts.jsonl 2>fentry-log; then
        echo 'ARM64 unexpectedly accepted fentry' >&2
        exit 1
    fi
    grep -Fq 'Cranelift does not support this fentry mode' fentry-log
else
    # A separate mode inserts the hook before the prologue. Verify both the
    # Cargo flag gate and the linked executable, including register preservation.
    proxy rustc --offline --message-format=json -- -Zinstrument-mcount=fentry \
        >artifacts.jsonl 2>fentry-log
    binary=$(artifact)
    gcc-nm -u "$binary" >imports
    grep -Fq __fentry__ imports
    "$binary"
    instrument_logs+=(fentry-log)
fi
# Only the registered compiler has the staged Host image path. Verify
# Cargo caches an unchanged image but relinks on a same-path replacement.
(
    mkdir -p "$tmp/openmp/src"
    cp Cargo.toml "$tmp/openmp/"
    cd "$tmp/openmp"
    export CARGO_INCREMENTAL=0
    python3 - "$repo/tools/test-offload-query.py" <<'PYTHON' 2>fixture-log
import runpy
import sys
from pathlib import Path
fixture = runpy.run_path(sys.argv[1])
for path, key in (("src/main.rs", "LAUNCH"), ("runtime.c", "RUNTIME"), ("host.c", "HOST_RUNTIME")):
    Path(path).write_text(fixture[key])
PYTHON
    gcc -fPIC -shared host.c -o libomptarget.so 2>host-log
    gcc -fPIC -c runtime.c -o runtime.o 2>runtime-log
    echo 'int stub;' | gcc -fPIC -shared -x c - -o libomp.so 2>stub-log
    image="$PWD/device image.elf"
    for stage in initial cached replaced; do
        if [[ $stage != cached ]]; then
            cat libomp.so >replacement
            printf '%s' "$stage" >>replacement
            mv replacement "$image"
            cp "$image" reference.elf
        fi
        proxy rustc --offline --target-dir "$PWD/target" --message-format=json -- \
            -Zunstable-options -Csymbol-mangling-version=v0 "-Zoffload=Host=$image" \
            "-Lnative=$PWD" "-Zpre-link-arg=$PWD/runtime.o" "-Clink-arg=-Wl,-rpath,$PWD" \
            >artifacts.jsonl 2>cargo-log
        if ! python3 - "$stage" <<'PYTHON' 2>artifact-log
import json
import sys
from pathlib import Path
fresh = [row["fresh"] for line in Path("artifacts.jsonl").read_text().splitlines()
         if (row := json.loads(line)).get("executable")]
sys.exit(fresh != [sys.argv[1] == "cached"])
PYTHON
        then
            echo "Unexpected Cargo OpenMP image freshness ($stage)" >&2
            exit 1
        fi
        if [[ $stage != cached ]]; then
            grep -Fq '"backend":"cranelift"' cargo-log
            grep -Fq '"llvm":false' cargo-log
            grep -Fq '"llvm_items":0' cargo-log
        fi
        binary=$(artifact 2>artifact-log)
        LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" "$binary" >events 2>program-log
        diff -q <(printf 'register\nunregister\n') events >/dev/null
    done
)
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
# Distinguish callbacks in the rustdoc-generated executable from those
# in the Cargo-built library. Both must receive the runner's flags.
cat >>src/lib.rs <<'RS'
/// ```
/// #[unsafe(no_mangle)]
/// #[inline(never)]
/// fn rustle_doc_snippet(value: usize) -> usize { std::hint::black_box(value) }
/// for n in 0..137 { assert_eq!(rustle_doc_snippet(n), n); }
/// for n in 0..233 { assert_eq!(toolchain_test::rustle_doc_library(n), n); }
/// ```
#[unsafe(no_mangle)]
#[inline(never)]
pub fn rustle_doc_library(value: usize) -> usize { std::hint::black_box(value) }
RS
doctests=(cargo +rustle test --doc --offline --target-dir "$tmp/docs")
LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" \
    python3 "$repo/tools/xray.py" -o "$tmp/doc.json" -- \
    "${doctests[@]}" >stdout 2>doc-trace-log
grep -Fq '2 passed; 0 failed' stdout
for mode in generate use; do
    LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" \
        python3 "$repo/tools/pgo.py" "$mode" "$tmp/doc.pgo" -- \
        "${doctests[@]}" >stdout 2>"doc-pgo-$mode-log"
    grep -Fq '2 passed; 0 failed' stdout
done
python3 - "$tmp/doc.json" "$tmp/doc.pgo" <<'PYTHON'
from collections import Counter
import json
from pathlib import Path
import struct
import sys

trace, profile = map(Path, sys.argv[1:])
counts = Counter((event["name"], event["cat"]) for event in json.loads(trace.read_bytes())["traceEvents"])
for symbol, calls in (("rustle_doc_snippet", 137), ("rustle_doc_library", 233)):
    if counts[symbol, "entry"] != calls or counts[symbol, "return"] != calls:
        raise SystemExit("Missing or duplicated native doctest trace callbacks")
data = profile.read_bytes()
if not data.startswith(b"RUSTPGO1"):
    raise SystemExit("Unexpected native doctest profile format")
entries = {hits for _, block, hits in struct.iter_unpack("<QQQ", data[8:]) if block == 0}
if not {137, 233} <= entries:
    raise SystemExit("Missing native doctest PGO entry counts")
PYTHON
# Force the standalone stdin route in this 2024 crate. The second snippet
# triggers automatic extern crate injection and the generated main wrapper.
# The opening fence is line 2. rustdoc inserts one crate attribute and
# preserves the explicit main, giving a signed line adjustment of +1.
cat >src/lib.rs <<'RS'
/// Standalone branch coverage.
/// ```
/// fn main() {
///     if std::hint::black_box(true) {
///         std::hint::black_box(42);
///     }
///     fn _doctest_main_user_23_0() { std::hint::black_box(47); }
///     _doctest_main_user_23_0();
/// }
/// ```
///
/// ```
/// assert_eq!(toolchain_test::library_marker(), 47);
/// ```
pub fn library_marker() -> u8 { 47 }
RS
LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" \
    python3 "$repo/tools/coverage.py" --standalone-doctests --source-root . --level branch \
    -o "$tmp/standalone.info" -- \
    cargo +rustle test --doc --offline --target-dir "$tmp/docs" >stdout 2>standalone-log
grep -Fq '2 passed; 0 failed' stdout
grep -Fxq 'SF:src/lib.rs' "$tmp/standalone.info"
grep -Eq '^FNDA:1,.*::main@3$' "$tmp/standalone.info"
grep -Eq '^FNDA:1,.*::_doctest_main_user_23_0@7$' "$tmp/standalone.info"
grep -Eq '^FNDA:1,.*::_doctest_main@12$' "$tmp/standalone.info"
grep -Fxq 'DA:5,1' "$tmp/standalone.info"
grep -Fxq 'BRDA:4,0,0,1' "$tmp/standalone.info"
grep -Fxq 'BRDA:4,0,1,0' "$tmp/standalone.info"
grep -Fxq 'DA:13,1' "$tmp/standalone.info"
grep -Fxq 'FNDA:1,toolchain_test::library_marker' "$tmp/standalone.info"
for log in standalone-log doc-trace-log doc-pgo-generate-log doc-pgo-use-log \
        doc-log default-log run-log test-log coverage-log pgo-generate-log pgo-use-log "${instrument_logs[@]}"; do
    grep -Fq '"backend":"cranelift"' "$log"
    grep -Fq '"llvm":false' "$log"
    grep -Fq '"llvm_items":0' "$log"
done
# The explicit selector must not mask missing observations on the automatic route.
python3 "$repo/tools/audit-registered.py" "$tmp/automatic" "$tmp/logs"
echo 'Toolchain registration, argument forwarding, tests and loader checks passed.'
