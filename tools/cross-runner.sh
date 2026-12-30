#!/usr/bin/env bash
# Source this file from cross probes before starting the loader audit.
rustle_test_cross_runner() {
    local runner=$1 arch=$2 work=$3
    # Ubuntu 24.04 ARM runners ship QEMU 8.2.2. Its x86 emulator can
    # segfault on /proc/self/maps (qemu-project/qemu#2168). Only replace
    # the CI default. Use the same runner for Cargo, rustdoc and nextest.
    if [[ $arch == x86_64 && ${GITHUB_ACTIONS:-} == true && -z ${!runner:-} ]] &&
        [[ $(uname -m) == aarch64 ]] &&
        [[ $(qemu-x86_64 --version) == "qemu-x86_64 version 8."* ]]; then
        local deb="$work/qemu.deb"
        local sha=c73711af02b97cd5e2667e735d9c06890c57165517110ca4e646c95a7083158d
        curl -fsSL --retry 3 --max-time 300 -o "$deb" \
            https://deb.debian.org/debian/pool/main/q/qemu/qemu-user_10.0.13+ds-0+deb13u1_arm64.deb || return 1
        echo "$sha  $deb" | sha256sum --status -c - || return 1
        dpkg-deb --fsys-tarfile "$deb" | tar -C "$work" -xf - ./usr/bin/qemu-x86_64 || return 1
        rm -f -- "$deb"
        "$work/usr/bin/qemu-x86_64" --version || return 1
        export "$runner=$work/usr/bin/qemu-x86_64 -L /usr/x86_64-linux-gnu"
    fi
    export "$runner=${!runner:-qemu-$arch -L /usr/$arch-linux-gnu}"
}
