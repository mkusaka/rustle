#!/usr/bin/env python3
"""Compare unit tests embedded in the pinned std source on x86-64 GNU/Linux."""
import argparse
import json
import os
from pathlib import Path
import re
import resource
import runpy
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
suite = runpy.run_path(str(ROOT / "tools/test-rust-library.py"))
audit = suite["audit"]
TARGET = audit["BENCH"]["TARGET"]
NIGHTLY = audit["NIGHTLY"]
require = audit["require"]


def prepare(root, library):
    # The upstream cfg(test) code links against the real std for lang items.
    for name in ("backtrace", "core", "alloc", "portable-simd", "stdarch"):
        (root / name).symlink_to(library / name, target_is_directory=True)
    (root / "stdunit").mkdir()
    shutil.copytree(library / "std/src", root / "stdunit/src")
    shutil.copy(library / "std/build.rs", root / "stdunit")
    (root / ".cargo").mkdir()
    (root / ".cargo/config.toml").write_text(
        '[source.crates-io]\nreplace-with="vendor"\n[source.vendor]\ndirectory='
        + json.dumps(str(library / "vendor")) + '\n')
    (root / "Cargo.toml").write_text(
        '[workspace]\nmembers=["stdunit"]\nresolver="3"\n'
        '[profile.test]\ndebug=0\nincremental=false\ncodegen-units=16\n')
    (root / "stdunit/Cargo.toml").write_text(
        '[package]\nname="stdunit"\nversion="0.0.0"\nedition="2024"\n'
        '[dev-dependencies]\nrand={version="0.9.0", default-features=false, features=["alloc"]}\n'
        'rand_xorshift="0.4.0"\n')


def flags(sysroot):
    directory = sysroot / "lib/rustlib" / TARGET / "lib"
    args = ["-Awarnings", "-Zcrate-attr=cfg_attr(test,feature(rustc_private))"]
    for name in ("alloc", "libc", "unwind", "std_detect", "hashbrown", "cfg_if", "rustc_demangle"):
        # rustc-dev installs extra metadata. Select the matching rmeta
        # explicitly because these rlibs only contain metadata stubs.
        archive, = directory.glob(f"lib{name}-*.rlib")
        for path in (archive, archive.with_suffix(".rmeta")):
            require(path.is_file(), f"missing std unit-test dependency {name}")
            args.extend(("--extern", f"{name}={path}"))
    return "\x1f".join(args)


def inventory_of(text):
    # Include filtered tests and benchmarks: comparing only the successful
    # subset could hide a missing cfg(test) module in one compiler.
    entries = sorted(re.findall(r"^([a-zA-Z0-9_:]+): (test|benchmark)$", text, re.M))
    require(len(entries) == len({name for name, _ in entries}) == 476
            and sum(kind == "benchmark" for _, kind in entries) == 6,
            "unexpected pinned std unit test inventory")
    return entries


def offline_case(name):
    # Avoid TCP/UDP, host lookups and binding AF_UNIX names. Anonymous
    # socket pairs, numeric address conversions and local copies work
    # on sandboxed Linux without a configured network.
    if name.startswith("os::unix::net::tests::"):
        return name.rsplit("::", 1)[1] in {
            "abstract_namespace_not_allowed_connect", "abstract_socket_addr_debug",
            "datagram_pair", "pair", "sock_addr_from_pathname",
            "sock_addr_pathname_fills_sun_path", "sock_addr_without_trailing_nul",
            "test_abstract_name_too_long", "test_abstract_no_pathname_and_not_unnamed",
            "test_send_vectored_fds_unix_stream", "vectored",
        }
    return not name.startswith(("net::tcp::", "net::udp::", "os::net::linux_ext::")) and name not in {
        "net::socket_addr::tests::bind_udp_socket_bad",
        "net::socket_addr::tests::to_socket_addr_str",
        "net::socket_addr::tests::to_socket_addr_str_u16",
        "sys::net::connection::socket::tests::no_lookup_host_duplicates",
        "sys::io::kernel_copy::linux::tests::bench_file_to_socket_copy",
        "sys::io::kernel_copy::linux::tests::bench_socket_pipe_socket_copy",
    }


def outcomes_json(text, selected):
    # A few tests let their children write directly to stdout.
    rows = []
    summaries = []
    for line in text.splitlines():
        if not line.startswith("{"):
            continue
        value = json.loads(line)
        if value.get("event") == "started":
            continue
        if value.get("type") == "suite":
            summaries.append(value)
        elif value.get("type") == "test":
            require(value.get("event") in ("ok", "ignored"), "std unit test failed")
            rows.append((value["name"], value["event"]))
    require(sorted(name for name, _ in rows) == sorted(selected), "incomplete std test execution")
    require(len(summaries) == 1 and summaries[0].get("event") == "ok"
            and summaries[0].get("failed") == 0
            and summaries[0].get("passed") == suite["expected_count"](rows, "ok")
            and summaries[0].get("ignored") == suite["expected_count"](rows, "ignored"),
            "invalid std test totals")
    return sorted(rows)


def run_tests(messages, reference=None, *, network=False):
    artifacts = [json.loads(line) for line in messages.splitlines() if line.startswith("{")]
    exe, = [a["executable"] for a in artifacts if a.get("executable")
            and a["target"]["name"] == "stdunit" and a["profile"]["test"]]
    # Process tests inspect and mutate their environment. Keep the build
    # environment out of the harness and never print raw subprocess logs.
    with tempfile.TemporaryDirectory() as tmp:
        def invoke(*args):
            child = dict(PATH="/usr/bin:/bin", LC_ALL="C", HOME=tmp, TMPDIR=tmp, RUST_BACKTRACE="0")
            if reference is not None:
                logs = Path(tmp) / ("list" if "--list" in args else "run")
                logs.mkdir()
                child.update(LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(logs / "loader"))
            result = subprocess.run(
                ["env", "--default-signal=INT", "timeout", "-k", "10s", "600s", exe, *args],
                cwd=tmp, env=child,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", start_new_session=True)
            if result.returncode:
                errors = re.findall(r'"event"\s*:\s*"failed",\s*"name"\s*:\s*"([a-zA-Z0-9_:]+)"', result.stdout)
                raise RuntimeError(f"std unit tests failed ({result.returncode}): {errors[:8]}")
            if reference is not None:
                audit["audit_loader"](logs, True, runtime_program=Path(exe).name)
            return result.stdout

        inventory = inventory_of(invoke("--list"))
        require(reference is None or reference == inventory, "std unit test inventories differ")
        selected = [name for name, _ in inventory if network or offline_case(name)]
        require(len(selected) == (476 if network else 387), "unexpected pinned std selection")
        output = invoke("--test-threads=1", "-Zunstable-options", "--format=json", "--exact", *selected)
        return inventory, outcomes_json(output, selected)


def compare(host, product, network=False):
    control = {k: v for k, v in os.environ.items() if not k.startswith(
        ("RUSTC", "RUSTDOC", "RUSTLE_", "CARGO_BUILD_", "CARGO_PROFILE_", "CARGO_ENCODED_"))
        and k not in ("RUSTFLAGS", "CARGO_TARGET_DIR")}
    stock = Path(subprocess.check_output(
        ["rustc", NIGHTLY, "--print", "sysroot"], env=control, text=True).strip())
    rustle = suite["environment"](host, product, False)
    rustle.update(AUDIT_CARGO=str(host / "bin/cargo"), CI="1", CARGO_INCREMENTAL="0",
                  RUSTC_BOOTSTRAP="1", CARGO_ENCODED_RUSTFLAGS=flags(product / "sysroot"))
    args = ["test", "--target", TARGET, "--lib", "--no-run", "--message-format=json"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        prepare(root, stock / "lib/rustlib/src/rust/library")
        control.update(RUSTC_BOOTSTRAP="1", CARGO_ENCODED_RUSTFLAGS=flags(stock) + "\x1f-Zcodegen-backend=llvm",
                       CARGO_TARGET_DIR=str(root / "control"))
        result = subprocess.run(["cargo", NIGHTLY, *args, "--offline"], cwd=root, env=control,
                                text=True, capture_output=True, timeout=1200)
        require(result.returncode == 0, "LLVM std unit test compilation failed")
        inventory, expected = run_tests(result.stdout, network=network)
        messages, row = audit["run"](root, rustle, args, strict=True, timeout=3600)
        require(run_tests(messages, inventory, network=network)[1] == expected, "std unit test names or outcomes differ")
    print(json.dumps(dict(suite="stdunit", network=network, passed=suite["expected_count"](expected, "ok"),
                          ignored=suite["expected_count"](expected, "ignored"), **row)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    parser.add_argument("--network", action="store_true",
                        help="include socket, hostname and kernel-copy tests on a normal Linux host")
    options = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    compare(options.host.resolve(strict=True), options.portable.resolve(strict=True), options.network)
