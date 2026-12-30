#!/usr/bin/env bash
# Keep both Cargo's installation records and its executables inside the fixture.
set -euo pipefail
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
export CARGO_HOME="$work/cargo-home"
mkdir -p "local app"/{src,.cargo} caller/.cargo
cat >"local app/Cargo.toml" <<'TOML'
[package]
name = "install_probe"
edition = "2024"
version = "0.1.0"
[workspace]
TOML
echo "build.target='$PROBE_TARGET'" >"local app/.cargo/config.toml"
echo "build.target='unsupported-caller-target'" >caller/.cargo/config.toml
echo 'fn main() { println!("{}", std::env::consts::ARCH); }' >"local app/src/main.rs"
cd caller
runner="CARGO_TARGET_${PROBE_TARGET^^}_RUNNER"
runner=${runner//-/_}
read -ra run <<<"${!runner:-}"
for cli in "$RUSTLE_ROOT/crates/cli/target/debug/cargo-rustle" "$RUSTLE_ROOT/bin/rustle-cli.py"; do
    prefix="root ${cli##*/}"
    if "$cli" rustle install --offline --root "$prefix" install_probe >stdout 2>log; then
        echo 'Unexpected registry install' >&2
        exit 1
    fi
    grep -Fq 'requires a single local --path' log
    test ! -e "$prefix"
    "$cli" rustle install --offline --path "../local app" --root "$prefix" \
        --target-dir "output ${cli##*/}" >stdout 2>log || { cat log >&2; exit 1; }
    test -s "$prefix/.crates2.json"
    python3 "$RUSTLE_ROOT/tools/audit-cross-trace.py" log
    test "$("${run[@]}" "$prefix/bin/install_probe")" = "$PROBE_ARCH"
    test -d "output ${cli##*/}/rustle"
    "$cli" rustle install --offline --list --root "$prefix" >installed
    grep -Fq 'install_probe v0.1.0' installed
    "$cli" rustle uninstall --offline --root "$prefix" install_probe
    test ! -e "$prefix/bin/install_probe"
    echo "$PROBE_ARCH ${cli##*/} installed, ran and removed local executable"
done

# A local install always selects the root package at --path.
mkdir -p ../install-ws/{src,member/src}
cp "../local app/src/main.rs" ../install-ws/src/
printf '[package]\nname="member"\nversion="0.1.0"\nedition="2024"\n' >../install-ws/member/Cargo.toml
echo 'fn main() {}' >../install-ws/member/src/main.rs
for key in default-target forced-target; do
    cat >../install-ws/Cargo.toml <<TOML
cargo-features = ["per-package-target"]
[package]
name = "workspace_app"
edition = "2024"
version = "0.1.0"
$key = "$PROBE_TARGET"
[workspace]
members = ["member"]
default-members = ["member"]
TOML
    flags=()
    if [[ $key == forced-target ]]; then flags+=(--target host-tuple); fi
    for cli in "$RUSTLE_ROOT/crates/cli/target/debug/cargo-rustle" "$RUSTLE_ROOT/bin/rustle-cli.py"; do
        prefix="$key ${cli##*/}"
        "$cli" rustle install --offline --debug --path ../install-ws --root "$prefix" "${flags[@]}" \
            >stdout 2>log || { cat log >&2; exit 1; }
        test "$("${run[@]}" "$prefix/bin/workspace_app")" = "$PROBE_ARCH"
        python3 - "$prefix/.crates2.json" "$PROBE_TARGET" <<'PY'
import json
from pathlib import Path
import sys

record, = json.loads(Path(sys.argv[1]).read_text())["installs"].values()
assert record["target"] == sys.argv[2], record
PY
        "$cli" rustle uninstall --offline --root "$prefix" workspace_app
        test ! -e "$prefix/bin/workspace_app"
    done
done
