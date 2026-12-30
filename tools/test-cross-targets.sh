#!/usr/bin/env bash
# Compare configured and explicit targets in the same workspace and cache.
set -euo pipefail
target=${PROBE_TARGET:?}
arch=${PROBE_ARCH:?}
host=$(uname -m)
repo=${RUSTLE_ROOT:?}
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir src
cat > Cargo.toml <<'TOML'
[package]
name = "multi_target"
edition = "2024"
version = "0.1.0"
[workspace]
TOML
cat > src/main.rs <<'RUST'
fn main() { println!("{}", std::env::consts::ARCH); }
RUST
for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
    export CARGO_TARGET_DIR="$work/$(basename "$cli")"
    "$cli" rustle build --offline --target host-tuple --target="$target"
    for triple in "$host-unknown-linux-gnu" "$target"; do
        test -x "$CARGO_TARGET_DIR"/rustle/*/"$triple"/debug/multi_target
    done
    CARGO_BUILD_TARGET=host-tuple "$cli" rustle run --offline --target "$target" >stdout
    grep -Fx "$arch" stdout
    CARGO_BUILD_TARGET="$target" "$cli" rustle run --offline >stdout
    grep -Fx "$arch" stdout
    "$cli" rustle run --offline --config "build.target='$target'" >stdout
    grep -Fx "$arch" stdout
    mkdir -p .cargo
    printf "[build]\ntarget = '%s'\n" "$target" >.cargo/config.toml
    "$cli" rustle run --offline >stdout
    grep -Fx "$arch" stdout
    # The host must win when requested, even with a project cross default.
    RUSTLE_CLIF_ONLY=1 "$cli" rustle run --offline --target=host-tuple >stdout
    grep -Fx "$host" stdout
    CARGO_BUILD_TARGET=host-tuple RUSTLE_CLIF_ONLY=1 "$cli" rustle run --offline >stdout
    grep -Fx "$host" stdout
    RUSTLE_CLIF_ONLY=1 "$cli" rustle run --offline --config "build.target='host-tuple'" >stdout
    grep -Fx "$host" stdout
    rm .cargo/config.toml
    # The same target set must reuse one isolated report/cache directory,
    # regardless of argument order or the source of the target settings.
    test "$(find "$CARGO_TARGET_DIR/rustle" -mindepth 1 -maxdepth 1 -type d | wc -l)" -eq 3
    printf "build.target = ['%s']\n" "$target" >.cargo/cross.toml
    printf "include = ['cross.toml']\nbuild.target = ['host-tuple']\n" >.cargo/config.toml
    "$cli" rustle build --offline
    rm .cargo/config.toml
    "$cli" rustle build --offline --config "build.target=['$target', 'host-tuple', ]"
    test "$(find "$CARGO_TARGET_DIR/rustle" -mindepth 1 -maxdepth 1 -type d | wc -l)" -eq 3
done

# Rustle must not override Cargo's package default with its usual host target.
(
    mkdir -p package-target/src
    cp src/main.rs package-target/src/
    cd package-target
    for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
        export CARGO_TARGET_DIR="$work/pkg-$(basename "$cli")"
        cat >Cargo.toml <<TOML
cargo-features = ["per-package-target"]
[package]
name = "package_target"
edition = "2024"
version = "0.1.0"
default-target = "$target"
[workspace]
TOML
        "$cli" rustle run --offline >stdout
        grep -Fx "$arch" stdout
        RUSTLE_CLIF_ONLY=1 "$cli" rustle run --offline --config "build.target='host-tuple'" >stdout
        grep -Fx "$host" stdout
        sed -i 's/^default-target/forced-target/' Cargo.toml
        "$cli" rustle run --offline --target=host-tuple -- --target=host-tuple >stdout
        grep -Fx "$arch" stdout
        "$cli" rustle run --offline --config "build.target='host-tuple'" >stdout
        grep -Fx "$arch" stdout
        "$cli" rustle rustc --offline --target host-tuple -- --print=cfg >stdout
        grep -Fx "target_arch=\"$arch\"" stdout
    done
)

# A virtual workspace can select different architectures for different members.
(
    mkdir -p mixed-targets/{guest,host}/src
    cp src/main.rs mixed-targets/guest/src/
    cp src/main.rs mixed-targets/host/src/
    echo "#[cfg(not(target_arch = \"$arch\"))] compile_error!(\"wrong target for guest\");" >>mixed-targets/guest/src/main.rs
    cd mixed-targets
    mkdir unpaired
    cat >unpaired/cargo <<'SCRIPT'
#!/usr/bin/env bash
set -eu
for arg in "$@"; do
    if [[ $arg == --unit-graph ]]; then echo graph >>"$GRAPH_LOG"; fi
done
exec "$REAL_CARGO" "$@"
SCRIPT
    chmod +x unpaired/cargo
    cat >Cargo.toml <<'TOML'
[workspace]
members = ["host", "guest"]
default-members = ["guest"]
resolver = "3"
TOML
    cat >guest/Cargo.toml <<TOML
cargo-features = ["per-package-target"]
[package]
name = "guest"
edition = "2024"
version = "0.1.0"
default-target = "$target"
TOML
    cat >host/Cargo.toml <<'TOML'
[package]
name = "host"
edition = "2024"
version = "0.1.0"
TOML
    for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
        export CARGO_TARGET_DIR="$work/mixed-$(basename "$cli")"
        "$cli" rustle run --offline >stdout
        grep -Fx "$arch" stdout
        "$cli" rustle run --offline -p guest@0.1.0 --bin guest \
            --config 'unstable.allow-features=["per-package-target"]' >stdout
        grep -Fx "$arch" stdout
        : >graphs
        REAL_CARGO="${CARGO:-cargo}" GRAPH_LOG="$PWD/graphs" CARGO="$PWD/unpaired/cargo" \
            RUSTUP_TOOLCHAIN_SOURCE=environment "$cli" rustle check --offline -p guest@0.1 \
                --config 'unstable.allow-features=["per-package-target"]'
        test ! -s graphs
        REAL_CARGO="${CARGO:-cargo}" GRAPH_LOG="$PWD/graphs" CARGO="$PWD/unpaired/cargo" \
            RUSTUP_TOOLCHAIN_SOURCE=environment "$cli" rustle check --offline -p 'gue*' \
                --config 'unstable.allow-features=["per-package-target"]'
        REAL_CARGO="${CARGO:-cargo}" GRAPH_LOG="$PWD/graphs" CARGO="$PWD/unpaired/cargo" \
            RUSTUP_TOOLCHAIN_SOURCE=environment "$cli" rustle check --offline -p 'gue*' -p guest@0.1 --bin 'g*' \
                --config 'unstable.allow-features=["per-package-target"]'
        REAL_CARGO="${CARGO:-cargo}" GRAPH_LOG="$PWD/graphs" CARGO="$PWD/unpaired/cargo" \
            RUSTUP_TOOLCHAIN_SOURCE=environment "$cli" rustle check --offline --workspace --exclude host --bin 'g*' \
                --config 'unstable.allow-features=["per-package-target"]'
        test ! -s graphs
        # Only the guest matches this target pattern.
        REAL_CARGO="${CARGO:-cargo}" GRAPH_LOG="$PWD/graphs" CARGO="$PWD/unpaired/cargo" \
            RUSTUP_TOOLCHAIN_SOURCE=environment "$cli" rustle check --offline --workspace --bin 'gue*' \
                --config 'unstable.allow-features=["per-package-target"]'
        test ! -s graphs
        # A target pattern spanning both platforms still needs the graph.
        REAL_CARGO="${CARGO:-cargo}" GRAPH_LOG="$PWD/graphs" CARGO="$PWD/unpaired/cargo" \
            RUSTUP_TOOLCHAIN_SOURCE=environment "$cli" rustle check --offline --workspace --bin '*'
        test "$(wc -l <graphs)" -eq 1
        : >graphs
        for mode in --list --no-verify; do
            REAL_CARGO="${CARGO:-cargo}" GRAPH_LOG="$PWD/graphs" CARGO="$PWD/unpaired/cargo" \
                RUSTLE_CLIF_ONLY=1 RUSTUP_TOOLCHAIN_SOURCE=environment "$cli" rustle package --offline --no-metadata \
                --allow-dirty -p guest@0.1 "$mode" >stdout
        done
        test ! -s graphs
        "$cli" rustle package --offline --no-metadata --allow-dirty -p guest@0.1.0
        "$cli" rustle package --offline --no-metadata --allow-dirty --workspace
        "$cli" rustle fix --offline --allow-no-vcs -p guest@0.1
        if [[ -n ${CARGO:-} && -x "${CARGO%/*}/clippy-driver" ]]; then
            "$cli" rustle clippy --offline -p guest -- -Dwarnings
        fi
        "$cli" rustle build --offline --workspace --message-format=json >artifacts
        python3 - "$arch" "$host" <<'PYTHON'
import json
import sys
from pathlib import Path

machines = {"x86_64": 62, "aarch64": 183, "riscv64": 243, "s390x": 22}
actual = {}
for line in Path("artifacts").read_text().splitlines():
    item = json.loads(line)
    if binary := item.get("executable"):
        with Path(binary).open("rb") as f:
            header = f.read(20)
        assert header.startswith(b"\x7fELF")
        actual[item["target"]["name"]] = int.from_bytes(header[18:20], "little" if header[5] == 1 else "big")
assert actual == {"guest": machines[sys.argv[1]], "host": machines[sys.argv[2]]}, actual
PYTHON
        # Cargo-side --print queries the requested target without resolving
        # a package graph. Compiler-side --print follows the package.
        RUSTLE_CLIF_ONLY=1 "$cli" rustle rustc --offline -Zunstable-options -p guest@0.1 --print cfg >stdout
        grep -Fx "target_arch=\"$host\"" stdout
        RUSTLE_CLIF_ONLY=1 "$cli" rustle rustc --offline -Zunstable-options -p guest --print=cfg >stdout
        grep -Fx "target_arch=\"$host\"" stdout
        "$cli" rustle rustc --offline -p guest -- --print=cfg >stdout
        grep -Fx "target_arch=\"$arch\"" stdout
        guest_id=$("$cli" rustle pkgid --offline --locked -p guest)
        "$cli" rustle check --offline --locked -p "$guest_id" \
            --config 'unstable.allow-features=["per-package-target"]'
        "$cli" rustle build --offline --workspace --exclude host:0.1.0 \
            --config 'unstable.allow-features=["per-package-target"]'
        sed -i 's/^default-target/forced-target/' guest/Cargo.toml
        "$cli" rustle test --offline -p guest --target host-tuple
        sed -i 's/^forced-target/default-target/' guest/Cargo.toml
        RUSTLE_CLIF_ONLY=1 "$cli" rustle run --offline -p host >stdout
        grep -Fx "$host" stdout
        cp guest/src/main.rs original.rs
        cat >guest/src/main.rs <<'RS'
#![warn(semicolon_in_expressions_from_macros)]
macro_rules! value { () => { 42; } }
fn main() { let _ = value!(); }
RS
        "$cli" rustle check --offline --future-incompat-report >stdout 2>log || { cat log >&2; exit 1; }
        "$cli" rustle report future-incompatibilities --offline -p guest@0.1.0 >stdout
        grep -Fq 'trailing semicolon in macro' stdout
        if RUSTLE_CLIF_ONLY=1 "$cli" rustle report future-incompatibilities --offline --target host-tuple >stdout 2>log; then
            echo 'guest report leaked into the host cache' >&2
            exit 1
        fi
        grep -Fq 'no reports' log
        mv original.rs guest/src/main.rs
    done

    # Cargo asks for cfg and file names for every per-package target,
    # including unselected members. Only the guest needs code generation.
    mkdir guest/tests
    echo "#[test] fn selected_arch() { assert_eq!(std::env::consts::ARCH, \"$arch\"); }" >guest/tests/verify.rs
    sed -i '1i cargo-features = ["per-package-target"]' host/Cargo.toml
    mkdir host/benches
    touch host/benches/skip.rs
    cat >>host/Cargo.toml <<'TOML'
forced-target = "wasm32-unknown-unknown"
[[bin]]
name = "host"
bench = false
[[bench]]
name = "skip"
bench = false
TOML
    for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
        export CARGO_TARGET_DIR="$work/mixed-$(basename "$cli")"
        "$cli" rustle test --offline --workspace --test 'ver*' \
            --config 'unstable.allow-features=["per-package-target","panic-abort-tests"]' >stdout
        grep -Fq 'selected_arch ... ok' stdout
        # The aggregate selector supersedes names of its own kind.
        "$cli" rustle check --offline --workspace --benches --bench=skip \
            --config 'unstable.allow-features=["per-package-target","panic-abort-tests"]'
        if "$cli" rustle check --offline --workspace --bench=skip >stdout 2>log; then
            echo 'unexpected explicitly selected board benchmark' >&2
            exit 1
        fi
        grep -Fq 'unsupported target' log
        if "$cli" rustle check --offline --workspace --tests >stdout 2>log; then
            echo 'unexpected unsupported board compilation' >&2
            exit 1
        fi
        grep -Fq 'unsupported target' log
    done
)

if [[ $arch == aarch64 ]]; then
    # Exercise the exact absolute GNU driver path with a threaded static binary.
    cat > src/main.rs <<'RUST'
fn main() {
    let sum = std::thread::spawn(|| (1..=10).sum::<i32>()).join().unwrap();
    println!("{} {} {}", std::env::consts::ARCH, cfg!(target_feature = "crt-static"), sum);
}
RUST
    linker=$(command -v aarch64-linux-gnu-gcc)
    for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
        export CARGO_TARGET_DIR="$work/static-$(basename "$cli")"
        "$cli" rustle run --offline --target "$target" --config "target.$target.linker='$linker'" \
            --config "target.$target.rustflags=['-Ctarget-feature=+crt-static','-Crelocation-model=pie','-Ccode-model=small','-Cstrip=symbols']" >stdout
        grep -Fx 'aarch64 true 55' stdout
        LC_ALL=C readelf -WhSl "$CARGO_TARGET_DIR"/rustle/*/"$target"/debug/multi_target >segments
        grep -Eq 'Type: +DYN' segments
        if grep -Fq '.symtab' segments; then
            echo 'unexpected symbol table in stripped AArch64 binary' >&2
            exit 1
        fi
        if grep -q 'INTERP' segments; then
            echo 'unexpected interpreter in static AArch64 binary' >&2
            exit 1
        fi
    done
fi

# Cargo links overrides let cross builds consume an existing C archive
# instead of running a package's host-side native build script.
if [[ "$arch" == aarch64 ]]; then
    (
        mkdir -p native/src native/lib native/include native/probe/src
        cd native
        cat > Cargo.toml <<'TOML'
[package]
name = "native_consumer"
edition = "2024"
version = "0.1.0"
[dependencies]
probe = { path = "probe" }
[workspace]
TOML
        cat > build.rs <<'RUST'
fn main() {
    let root = std::path::PathBuf::from(std::env::var_os("DEP_NATIVEPROBE_ROOT").unwrap());
    for (key, dir) in [("INCLUDE", "include"), ("LIBDIR", "lib")] {
        let path = std::env::var_os(format!("DEP_NATIVEPROBE_{key}")).unwrap();
        assert_eq!(std::path::Path::new(&path), root.join(dir));
        assert!(root.join(dir).is_dir());
    }
}
RUST
        echo 'fn main() { println!("{} {}", std::env::consts::ARCH, probe::value()); }' > src/main.rs
        cat > probe/Cargo.toml <<'TOML'
[package]
name = "probe"
links = "nativeprobe"
edition = "2024"
version = "0.1.0"
[lints.rust]
unexpected_cfgs = { level = "deny", check-cfg = ["cfg(vendored)"] }
TOML
        echo 'fn main() { panic!("build script was not overridden"); }' >probe/build.rs
        cat > probe/src/lib.rs <<'RUST'
#[cfg(not(vendored))]
compile_error!("missing native configuration");
unsafe extern "C" { fn probe() -> i32; }
pub fn value() -> i32 { unsafe { probe() } }
RUST
        echo 'int probe(void) { return 123; }' | aarch64-linux-gnu-gcc -xc - -c -o probe.o
        aarch64-linux-gnu-ar rcs lib/libprobe.a probe.o
        cat > prebuilt.toml <<TOML
[target.$target.nativeprobe]
rustc-link-lib = ["static=probe"]
rustc-link-search = ["native=$PWD/lib"]
root = "$PWD"
include = "$PWD/include"
libdir = "$PWD/lib"
TOML
        for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
            export CARGO_TARGET_DIR="$work/native-$(basename "$cli")"
            "$cli" rustle run --offline --target "$target" --config prebuilt.toml \
                --config "target.$target.nativeprobe.rustc-cfg=['vendored']" >stdout
            grep -Fx 'aarch64 123' stdout
        done
    )
fi

# A target proc macro must coexist with the host library used for expansion.
mkdir -p generator/src
cat >> Cargo.toml <<'TOML'
[dependencies]
generator = { path = "generator" }
TOML
cat > generator/Cargo.toml <<'TOML'
[package]
name = "generator"
version = "0.1.0"
edition = "2024"
[lib]
proc-macro = true
TOML
cat > generator/src/lib.rs <<'RUST'
#[proc_macro]
pub fn source(_: proc_macro::TokenStream) -> proc_macro::TokenStream {
    format!("{:?}", std::env::consts::ARCH).parse().unwrap()
}
RUST
cat > src/main.rs <<'RUST'
fn main() { println!("{} {}", generator::source!(), std::env::consts::ARCH); }
RUST
for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
    export CARGO_TARGET_DIR="$work/$(basename "$cli")"
    "$cli" rustle run --offline --target "$target" --config unstable.dual-proc-macros=true >stdout
    grep -Fx "$host $arch" stdout
    for profile in debug "$target/debug"; do
        find "$CARGO_TARGET_DIR"/rustle/*/"$profile" -name 'libgenerator-*.so' -print -quit | grep -q .
    done
done

# A build script executes a host tool and embeds a target binary. The
# integration test must receive the package binary for that same target.
mkdir -p tests
cat >> Cargo.toml <<'TOML'
[build-dependencies]
helper = { path = "helper", artifact = "bin" }
payload = { path = "payload", artifact = "bin", target = "target" }
TOML
for name in helper payload; do
    mkdir -p "$name/src"
    cat > "$name/Cargo.toml" <<TOML
[package]
name = "$name"
version = "0.1.0"
edition = "2024"
TOML
    echo 'fn main() { print!("{}", std::env::consts::ARCH); }' > "$name/src/main.rs"
done
cat > build.rs <<'RUST'
use std::{env, process::Command};
fn main() {
    let tool = Command::new(env::var_os("CARGO_BIN_FILE_HELPER").unwrap()).output().unwrap();
    assert!(tool.status.success());
    assert_eq!(tool.stdout, env::consts::ARCH.as_bytes());
    println!("cargo::rustc-env=PAYLOAD={}", env::var("CARGO_BIN_FILE_PAYLOAD").unwrap());
}
RUST
cat > tests/artifacts.rs <<'RUST'
#[test]
fn cross_artifacts() {
    let app = std::fs::read(env!("CARGO_BIN_EXE_multi_target")).unwrap();
    let payload = include_bytes!(env!("PAYLOAD"));
    assert_eq!(&app[..4], b"\x7fELF");
    assert_eq!(&payload[..20], &app[..20]);
    assert_eq!(u16::from_ne_bytes([app[18], app[19]]), match std::env::consts::ARCH {
        "x86_64" => 62, "aarch64" => 183, "riscv64" => 243, "s390x" => 22,
        other => panic!("unexpected target {other}"),
    });
}
RUST
for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
    export CARGO_TARGET_DIR="$work/$(basename "$cli")"
    "$cli" rustle test --offline --target "$target" --config unstable.bindeps=true --test artifacts >stdout
    grep -Fq 'cross_artifacts ... ok' stdout
done
