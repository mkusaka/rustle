#!/usr/bin/env bash
# Install the same verified test tools in both GitHub Actions jobs.
set -euo pipefail
work=$(mktemp -d "${RUNNER_TEMP:?}/rustle-install.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cd "$work"
case ${1:-} in
    nextest)
        case $(uname -m) in
            aarch64)
                url=https://github.com/nextest-rs/nextest/releases/download/cargo-nextest-0.9.154/cargo-nextest-0.9.154-aarch64-unknown-linux-gnu.tar.gz
                digest=991bd6d0abb41769429936b95e3ae3f925e61a6098cc205d73aca3b1bffabe80
                ;;
            x86_64)
                url=https://get.nexte.st/0.9.154/linux
                digest=4168dffaa1d41dd9490c7027e4f59fe654d0a139cebcc96bf418d42c7c4b0e31
                ;;
            *) echo 'Expected an x86-64 or ARM64 Linux runner' >&2; exit 2 ;;
        esac
        curl -fsSL --connect-timeout 20 --speed-limit 1024 --speed-time 45 --max-time 300 --retry 3 --retry-max-time 450 "$url" -o "nextest.tgz"
        echo "$digest  nextest.tgz" | sha256sum --check
        tar -xzf "nextest.tgz" -C "$RUNNER_TEMP" cargo-nextest
        ;;
    ohm)
        version=ohm-1.100.0-18
        curl -fsSL --connect-timeout 20 --speed-limit 1024 --speed-time 45 --max-time 300 --retry 3 --retry-max-time 450 -o ohm.tgz "https://labs.astral.sh/ohm/releases/$version/$version-x86_64-unknown-linux-gnu.tar.gz"
        echo "6309c570aa970ced9ab285fd41d84716cee404fc5056f23d0d933699d57acda7  ohm.tgz" | sha256sum --check
        tar -xzf ohm.tgz
        OHM_STAGED_INSTALL=1 sh rust-1.100.0-dev-x86_64-unknown-linux-gnu/install.sh --prefix="$RUNNER_TEMP/ohm" --disable-ldconfig > /dev/null
        rustup toolchain link ohm "$RUNNER_TEMP/ohm"
        rustc +ohm -V
        ;;
    *) exit 2 ;;
esac
