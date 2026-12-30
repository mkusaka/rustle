#!/usr/bin/env bash
# Force the package back to the host when Cargo requests another triple.
# Only the host needs a standard library. Verify both target tool maps.
set -euo pipefail
root=$(realpath -e "${1:?expected a host toolchain}")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
export RUSTC="$root/bin/rustc" CARGO_HOME="$work/home" CARGO_TARGET_DIR="$work/out"
export CARGO_BUILD_JOBS=1 CARGO_INCREMENTAL=0 CARGO_PROFILE_TEST_DEBUG=0
export PATH="$work/bin:$PATH" LINK_RECORD="$work/linked"
host=$("$RUSTC" -vV | sed -n 's/^host: //p')
test -n "$host"
mkdir bin src
cat >bin/verify-gcc <<'SCRIPT'
#!/usr/bin/env bash
set -eu
touch "$LINK_RECORD"
exec gcc "$@" -fuse-ld=bfd
SCRIPT
cat >bin/verify-runner <<'SCRIPT'
#!/usr/bin/env bash
set -eu
export VIA_PACKAGE_RUNNER=1
exec "$@"
SCRIPT
chmod +x bin/verify-gcc bin/verify-runner
ln -s "$(command -v as)" bin/verify-as
cat >Cargo.toml <<TOML
cargo-features = ["per-package-target"]
[package]
name = "package_tools"
version = "0.1.0"
edition = "2024"
forced-target = "$host"
[workspace]
TOML
cat >src/main.rs <<'RS'
fn main() {}
#[test]
fn uses_target_runner() {
    assert_eq!(std::env::var("VIA_PACKAGE_RUNNER").as_deref(), Ok("1"));
}
RS
other=aarch64-unknown-linux-gnu
if [[ "$host" == "$other" ]]; then other=x86_64-unknown-linux-gnu; fi
"$root/bin/cargo" test --offline --target "$other" --workspace --bin package_tools \
    --config "target.$host.linker='verify-gcc'" --config "target.$host.runner='verify-runner'"
test -e "$LINK_RECORD"
