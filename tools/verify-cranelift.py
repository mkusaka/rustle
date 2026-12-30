#!/usr/bin/env python3
"""Audit clean Cargo executions on glibc Linux. No compiler logs or local paths are exported."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BENCH = runpy.run_path(str(ROOT / "tools/bench-crate.py"))
NATIVE = runpy.run_path(str(ROOT / "tools/audit-native.py"))
llvm_program = NATIVE["llvm_program"]
NIGHTLY = BENCH["TOOLCHAIN"]
HOST_TARGET = NATIVE["ARM64"] if os.uname().machine == "aarch64" else BENCH["TARGET"]
BENCH["PACKAGES"]["rustc-demangle"] = (
    "0.1.28", "b74b56ffa8bb2830709a538c2cbcae9aa062db0d2a42563bfb09bdaae44020eb", [["test"]])
EXPECTED = {"hosted": 4, "features": 8, "shlex": 8, "cfg-if": 4, "autocfg": 21, "rustc-demangle": 62, "rustfilt": 7}
DEFAULT_PACKAGES = tuple(EXPECTED)
# The ARM64 builds select one NEON implementation instead of the two
# x86-64 vector paths. Pulp additionally selects an architecture test module.
ARM_EXPECTED = {"pulp": 6, "simdutf8": 12, "memchr": 112}
# More expensive or hardware-specific suites require an explicit selection.
OPTIONAL = {
    "quote": ("1.0.45", "41f2619966050689382d2b44f664f4bc593e129785a36d6ee376ddf37259b924",
              41, ["test", "--test", "test"]),
    "proc-macro2": ("1.0.106", "8fd00f0bb2e90d81d1044c2b32617f68fcb9fa3bb7640c23e9c748e53fb30934",
                    51, ["test", "--test", "test", "--features", "span-locations",
                         "--test", "comments", "--test", "test_fmt"]),
    "darling": ("0.20.11", "fc7f46116c46ff9ab3eb1597a45688b6715c6e628b5c133e288e709a29bcb4ee",
                42, ["test", "--test", "from_meta", "--test", "happy_path", "--test", "flatten",
                     "--test", "generics", "--test", "defaults", "--test", "from_variant",
                     "--test", "hash_map"]),
    "rustversion": ("1.0.22", "b39cdef0fa800fc44525c84ccb54a029961a8215f9619753635a9c0d2538d46d",
                    2, ["test", "--test", "test_eval", "--test", "test_const", "--test", "test_parse"]),
    "async-trait": ("0.1.89", "9035ad2d096bed7955a320ee7e2230574d28fd3c3a0f186cbea1ff3c7eed5dbb",
                    4, ["test", "--test", "test"]),
    "anyhow": ("1.0.103", "2a4385e2e34eb35d6b3efe798b9eb88096925d87726c0798709bf56d9ed84af3",
               36, ["test", "--test", "test_autotrait", "--test", "test_boxed", "--test", "test_chain",
                    "--test", "test_context", "--test", "test_downcast", "--test", "test_fmt",
                    "--test", "test_repr"]),
    "tempfile": ("3.23.0", "2d31c77bdf42a745371d260a26ca7163f1e0924b64afa0b688e61b5a9fa02f16",
                 28, ["test", "--test", "tempdir", "--test", "spooled"]),
    "serde_json": ("1.0.145", "402a6f66d8c709116cf22f558eab210f5a50187f702eb4d7e5ef38d9a7f1c79c",
                   94, ["test", "--test", "test", "--test", "stream",
                        "--features", "raw_value,float_roundtrip"]),
    "thiserror": ("2.0.17", "f63587ca0f12b72a0600bcba1d40081f830876000bb46dd2337a3051618f4fc8",
                  39, ["test", "--test", "test_display", "--test", "test_from",
                       "--test", "test_source", "--test", "test_transparent"]),
    "pulp": ("0.22.3", "046aa45b989642ec2e4717c8e72d677b13edd831a4d3b6cf37d9a3e54912496a",
             17, ["test", "--lib"]),
    "wide": ("1.7.1", "d920ac99c3c8edce110cb8d07dbb324d6d026011dce85b1e9355b70f0adacc4f",
             182, ["test", "--test", "tests"]),
    "safe_arch": ("1.2.0", "42c6efa15875e6ecb39ca61fb0b0c1a40b84fac5a5ffe71eef7d1000c8eb3f5f",
                  227, ["test", "--test", "integration"]),
    "simdutf8": ("0.1.5", "e3a9fe34e3e7a50316060351f37187a3f546bce95496156754b601a5fa71b76e",
                 13, ["test", "--test", "tests", "--features", "public_imp"]),
    "aho-corasick": ("1.1.4", "ddd31a130427c27518df266943a5308ed92d4b226cc639f5a8f1002816174301",
                     163, ["test", "--lib"]),
    "memchr": ("2.8.4", "4566d79b1fa17cb1520b5ec00f8d8865b2121b8e2e27a6ebbac504f45d86eb36",
               142, ["test", "--lib"]),
    "clru": ("0.6.3", "197fd99cb113a8d5d9b6376f3aa817f32c1078f2343b714fff7d2ca44fdf67d5",
             51, ["test"]),
}
DERIVES = {"anyhow": "thiserror-impl", "thiserror": "thiserror-impl",
           "serde_json": "serde_derive", "darling": "darling_macro",
           "rustversion": "rustversion", "async-trait": "async-trait"}
for name, (version, checksum, count, command) in OPTIONAL.items():
    BENCH["PACKAGES"][name] = (version, checksum, [command])
    EXPECTED[name] = count


def require(value, message):
    if not value:
        raise RuntimeError(message)


def failure_summary(result, reference=()):
    # Emit only classifications and test identifiers already present in the
    # trusted control. Compiler messages, panic payloads and paths stay local.
    failed = set(re.findall(r"^test (.+) \.\.\. FAILED$", result.stdout, re.M))
    names = sorted(name for name, _ in reference if name in failed
                   and re.fullmatch(r"[a-zA-Z0-9_]+(?:::[a-zA-Z0-9_]+)*", name))
    kinds = {
        "tests": "running " in result.stdout and " tests" in result.stdout,
        "compiler": "could not compile" in result.stderr,
        "ice": "internal compiler error" in result.stderr,
        "link": "linking with" in result.stderr,
        "abort": "SIGABRT" in result.stderr,
        "segfault": "SIGSEGV" in result.stderr,
        "stack_overflow": "overflowed its stack" in result.stderr,
        "disk_full": "No space left on device" in result.stderr,
        "killed": "SIGKILL" in result.stderr,
    }
    return json.dumps(dict(exit=result.returncode, failed=len(failed), tests=names[:20],
                           stages=[k for k, v in kinds.items() if v]))


def audit_loader(logs, strict, *, rebuilding=False, doctest_pid=None, doctest_tools=None, stages=None,
                 runtime_program=None, build_script=None):
    # Read actual loads and process starts. Search paths may contain an
    # LLVM installation even if none of its artifacts were used.
    objects = set()
    programs = set()
    ran_build_script = False
    ran_doctest = False
    observed = set()
    if doctest_pid is not None:
        require(doctest_tools is not None, "missing staged doctest tools")
        rustc, driver, backend = (Path(tool).resolve(strict=True) for tool in doctest_tools)
    for path in logs.glob("loader.*"):
        # glibc appends the process ID to LD_DEBUG_OUTPUT. The build
        # assigns a separate prefix per phase so other child processes
        # cannot satisfy a missing compiler or CLI observation.
        phase = path.name.rpartition(".")[0].removeprefix("loader.")
        expected = (stages or {}).get(phase, {})
        # Forked children can inherit the same open LD_DEBUG file. Match
        # each executable only with libraries loaded by that process.
        processes = {}
        compiler = False
        libraries = set()
        with path.open(errors="replace") as lines:
            for line in lines:
                for marker, names in (("calling init:", objects), ("initialize program:", programs)):
                    if marker in line:
                        raw = line.split(marker, 1)[1].strip()
                        name = raw.rsplit("/", 1)[-1]
                        names.add(name)
                        if build_script and names is programs:
                            # Cargo 1.100 introduced per-unit build directories.
                            # Keep the package boundary exact in both layouts.
                            package = re.escape(build_script)
                            if re.search(r"(?:^|/)build/" + package +
                                         r"(?:/[0-9a-f]+/out/build_script_build|-[0-9a-f]+/build-script-build)\Z",
                                         raw):
                                ran_build_script = True
                        if stages is not None or doctest_pid is not None:
                            pid = line.partition(":")[0].strip()
                            require(pid.isdecimal(), "invalid loader process ID")
                            started, loaded = processes.setdefault(pid, (set(), set()))
                            if names is programs:
                                require(name != "rustup", "unexpected rustup in staged build")
                                if name in ("cargo", "rustc", "rustdoc") and "/" in raw:
                                    require(Path(raw).resolve().name != "rustup",
                                            "unexpected rustup proxy in staged build")
                                started.add(name)
                            else:
                                loaded.add(name)
                        if doctest_pid is not None:
                            require(path.name == f"loader.{pid}",
                                    "inconsistent doctest trace PID")
                            if names is programs and name == "rust_out" and int(pid) == doctest_pid:
                                ran_doctest = True
                            if names is programs and name == "rustc":
                                require(Path(raw).is_absolute() and Path(raw).resolve() == rustc,
                                        "unexpected doctest compiler")
                                compiler = True
                            if names is objects and name.startswith(("librustc_driver", "librustc_codegen_cranelift")):
                                require(Path(raw).is_absolute(), "unresolved doctest library")
                                libraries.add(Path(raw).resolve())
                        break
        for started, loaded in processes.values():
            for program in started & expected.keys():
                if all(any(name.startswith(prefix) for name in loaded) for prefix in expected[program]):
                    observed.add((phase, program))
        # rustdoc itself loads both libraries. Its observations must not
        # mask a different compiler or incomplete tracing in the child.
        if compiler:
            require(libraries == {driver, backend}, "unexpected doctest compiler libraries")
    if build_script:
        require(ran_build_script, "missing package build script execution")
    for phase, requirements in (stages or {}).items():
        for program in requirements:
            require((phase, program) in observed, f"missing {phase} loader observation for {program}")
    required = ["librustc_driver", "librustc_codegen_cranelift"]
    if runtime_program is not None:
        require(strict and not rebuilding and stages is None and doctest_pid is None,
                "runtime-only audit requires separate loader logs")
        require(runtime_program in programs, "missing test executable loader observation")
        required = []
    elif doctest_pid is not None:
        require(not rebuilding, "doctest requires a separate loader trace")
        require({"rustdoc", "rustc"} <= programs, "missing doctest compiler observations")
        require(ran_doctest, "missing generated doctest process observation")
    elif rebuilding:
        # The bootstrap creates the Rustle plugin. Only consumer builds load it.
        require({"cargo", "rustc", "rustdoc"} <= programs, "missing staged program observations")
    else:
        required.append("librustc_codegen_rustle")
    for prefix in required:
        require(any(obj.startswith(prefix) for obj in objects), "incomplete dynamic loader observations")
    # LLD and Clang can be standalone executables with LLVM linked statically.
    found = {prefix for prefix in NATIVE["LLVM_LIBS"] if any(name.startswith(prefix) for name in objects)}
    for name in programs:
        if label := llvm_program(name):
            found.add(label)
    if strict and found:
        # Only fixed labels are safe for public build logs.
        raise RuntimeError("compiler subprocess used LLVM, Clang or LLD (" + ", ".join(sorted(found)) + ")")
    return bool(found)


# Pinned source lines distinguish compile_fail examples from runnable ones.
# The edition 2018/2021 root proc macros build for the host, so their doc
# tests have no target Rustle trace. Audit them separately from --test.
MACRO_DOCS = {
    "rustversion": ((113, 130, 144, 157, 167), ()),
    "async-trait": ((64, 142, 200), (15, 179)),
}


def macro_results(root, name, stdout):
    run, fail = MACRO_DOCS[name]
    expected = [f"src/lib.rs - (line {line})" for line in run]
    expected.extend(f"src/lib.rs - (line {line}) - compile fail" for line in fail)
    prefix = str(root.resolve()) + "/"
    results = [label.removeprefix(prefix) for label in re.findall(r"^test (.+) \.\.\. ok$", stdout, re.M)]
    summaries = re.findall(r"^test result: ok\. (\d+) passed; 0 failed; 0 ignored;", stdout, re.M)
    require(sorted(results) == sorted(expected) and sum(map(int, summaries)) == len(expected),
            "unexpected root proc-macro doctest results")
    return len(results)


def macro_stages(prefix):
    compiler = ("librustc_driver", "librustc_codegen_cranelift")
    return {"cargo-rustle": (), "rustdoc": compiler, "rustc": (*compiler, prefix), "rust_out": ()}


def run(root, env, args, data="", *, strict=False, timeout=900, reference=(), proc_macro=None,
        build_script=None, docs=False):
    with tempfile.TemporaryDirectory() as tmp:
        logs = Path(tmp)
        child = dict(env, LD_DEBUG="libs", LD_DEBUG_OUTPUT=str(logs / "loader"))
        cargo = [env["AUDIT_CARGO"]] if "AUDIT_CARGO" in env else ["cargo", NIGHTLY]
        # Cargo flags must precede any libtest arguments.
        split = args.index("--") if "--" in args else len(args)
        result = subprocess.run([*cargo, "rustle", *args[:split], "--offline", "--locked", *args[split:]],
                                text=True, input=data, capture_output=True, cwd=root, env=child,
                                timeout=timeout)
        if result.returncode and not env.get("CI"):
            print(result.stderr[-3000:])
        if result.returncode:
            raise RuntimeError("Rustle build or execution failed " + failure_summary(result, reference))
        # Unprefixed LD_DEBUG_OUTPUT creates loader.PID traces. A dependency
        # in the lockfile alone does not prove the driver ran its derive macro.
        stages = None
        if proc_macro:
            prefix = "lib" + proc_macro.replace("-", "_") + "-"
            stages = {"loader": {"rustc": ("librustc_driver", prefix)}}
        if docs:
            require(proc_macro in MACRO_DOCS, "unknown root proc macro")
            stages["loader"]["rustc"] += ("librustc_codegen_rustle",)
            stages["docs"] = macro_stages(prefix)
            doc = subprocess.run([*cargo, "rustle", "test", "--doc", "--offline", "--locked",
                                  "--manifest-path", root.resolve() / "Cargo.toml"],
                                 text=True, capture_output=True, cwd=root, timeout=timeout,
                                 env=dict(child, LD_DEBUG_OUTPUT=str(logs / "loader.docs")))
            require(doc.returncode == 0 and "rustle-clif: rustdoc" in doc.stderr,
                    "root proc-macro doctest failed")
        llvm = audit_loader(logs, strict, stages=stages, build_script=build_script)
    traces = [json.loads(line[8:]) for line in result.stderr.splitlines() if line.startswith("rustle: {")]
    require(traces and all(t["backend"] == "cranelift" and t["llvm"] is False and t["llvm_items"] == 0
                           for t in traces), "wrong codegen backend")
    row = dict(llvm_loaded=llvm, quick=sum(t["rattle_functions"] for t in traces),
               cranelift_items=sum(t["cranelift_items"] for t in traces))
    if docs:
        row["doctests"] = macro_results(root, proc_macro, doc.stdout)
    return result.stdout, row


def fingerprint(root):
    return {p.relative_to(root): hashlib.sha256(p.read_bytes()).digest()
            for p in root.rglob("*") if p.is_file() and "target" not in p.relative_to(root).parts}


def llvm_control(src, args, *, rustflags=None, stock=None, data=""):
    # The LLVM control must never share Cargo artifacts with the audited run.
    with tempfile.TemporaryDirectory() as target:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("RUSTC", "RUSTLE_", "CARGO_BUILD_", "RUSTDOC", "CARGO_ENCODED_"))
               and k != "RUSTFLAGS"}
        env["RUSTFLAGS"] = ((rustflags or "") + " -Zcodegen-backend=llvm").strip()
        env["RUSTDOCFLAGS"] = "-Zcodegen-backend=llvm"
        command = ["cargo", NIGHTLY]
        if stock:
            command = [stock / "bin/cargo"]
            env.update(PATH=f"{stock}/bin:/usr/bin:/bin", RUSTC=str(stock / "bin/rustc"),
                       RUSTDOC=str(stock / "bin/rustdoc"), CARGO_INCREMENTAL="0",
                       CARGO_PROFILE_DEV_DEBUG="0", CARGO_PROFILE_TEST_DEBUG="0",
                       LD_LIBRARY_PATH=f"{stock}/lib:{stock}/lib/rustlib/{HOST_TARGET}/lib")
        control = subprocess.run([*command, *args, "--offline", "--locked"],
                                 cwd=src, input=data, text=True, capture_output=True, timeout=400,
                                 env=dict(env, CARGO_TARGET_DIR=target))
        require(control.returncode == 0, "LLVM control failed")
        return control.stdout


def compare_tests(src, stdout, skip_unwind, args, *, rustflags=None, stock=None):
    output = llvm_control(src, args, rustflags=rustflags, stock=stock)

    def names(output):
        return sorted(re.findall(r"^test (.+) \.\.\. (ok|ignored|FAILED)", output, re.M))
    expected = names(output)
    if skip_unwind:
        expected.remove(("tests::destructor_on_unwind", "ok"))
    require(expected and expected == names(stdout), "test names or outcomes differ from LLVM")
    return len(expected)


def validate(opts):
    arm = HOST_TARGET == NATIVE["ARM64"]
    ohm = getattr(opts, "ohm", None)
    require(not (arm and ohm), "Ohm requires x86-64 Linux")
    stock = getattr(opts, "control_host", None)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("RUSTC", "CARGO_BUILD_", "RUSTLE_"))
           and k not in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "CARGO_TARGET_DIR", "RUSTDOCFLAGS")}
    env["PATH"] = os.pathsep.join([str(ROOT / "bin"), str(ROOT / "target/tools"), env["PATH"]])
    for name in ("BACKEND", "MIR_ADAPTER", "CLIF_BACKEND", "SYSROOT", "TOOLCHAIN"):
        key = "RUSTLE_" + name
        if key in os.environ:
            env[key] = os.environ[key] if name == "TOOLCHAIN" else str(Path(os.environ[key]).resolve())
    env.update(RUSTLE_ENGINE="cranelift", RUSTLE_TRACE="1")
    if arm:
        env.pop("RUSTLE_MIR_ADAPTER", None)
        env["RUSTLE_CLIF_ONLY"] = "1"
    if ohm:
        host = ohm.resolve(strict=True)
        target = BENCH["TARGET"]
        tools = runpy.run_path(str(ROOT / "tools/bench-ohm-host.py"))
        with tempfile.TemporaryDirectory() as probe:
            tools["host"](host, host / "lib/rustle/librustc_codegen_rustle.so", Path(probe))
            if stock:
                stock = stock.resolve(strict=True)
                tools["host"](stock, None, Path(probe))
        # Only the installed CLI may select the plugin and driver. Use the
        # existing registry cache, with no inherited compiler or wrapper.
        env = dict(HOME=os.environ["HOME"], PATH=f"{host}/bin:/usr/bin:/bin",
                   RUSTC_BOOTSTRAP="1", LC_ALL="C", RUSTLE_TRACE="1", CI="1",
                   CARGO_HOME=str(Path(os.getenv("CARGO_HOME", Path.home() / ".cargo")).absolute()),
                   CARGO_INCREMENTAL="0", CARGO_PROFILE_TEST_DEBUG="0", CARGO_PROFILE_DEV_DEBUG="0",
                   AUDIT_CARGO=str(host / "bin/cargo"),
                   LD_LIBRARY_PATH=f"{host}/lib:{host}/lib/rustlib/{target}/lib")
        require(shutil.which("cargo-rustle", path=env["PATH"]) == str(host / "bin/cargo-rustle"),
                "missing installed Ohm CLI")
        opts.strict_host = True
    elif opts.portable:
        host = opts.host.resolve(strict=True)
        product = opts.portable.resolve(strict=True)
        # Invoke the staged Cargo directly. No rustup override, global defaults
        # or system rustc should participate in the audited builds.
        for name in ("RUSTLE_TOOLCHAIN", "RUSTLE_CLIF_BACKEND", "RUSTUP_TOOLCHAIN",
                     "RUSTUP_TOOLCHAIN_SOURCE", "RUSTDOC", "CARGO"):
            env.pop(name, None)
        env.update(RUSTLE_ROOT=str(ROOT), AUDIT_CARGO=str(host / "bin/cargo"),
                   RUSTLE_SYSROOT=str(product / "sysroot"),
                   RUSTLE_BACKEND=str(product / "librustc_codegen_rustle.so"),
                   PATH=os.pathsep.join(map(str, [product, host / "bin", env["PATH"]])),
                   LD_LIBRARY_PATH=os.pathsep.join(map(str, [host / "lib",
                       host / "lib/rustlib" / HOST_TARGET / "lib"])))
        if env.get("CARGO_HOME"):
            env["CARGO_HOME"] = str(Path(env["CARGO_HOME"]).absolute())
        if not arm:
            env["RUSTLE_MIR_ADAPTER"] = str(ROOT / "target/tools/rustle-mir-adapter")
        env.pop("CARGO_ALIAS_RUSTLE", None)
        require(shutil.which("cargo-rustle", path=env["PATH"]) == str(product / "cargo-rustle"),
                "missing staged cargo-rustle")
        opts.strict_host = True
        source = product / "sysroot" / "rustle-sysroot.json"
        require(source.is_file(), "missing Cranelift sysroot manifest")
        producer = json.loads(source.read_bytes())
        require(producer["backend"] == "cranelift" and producer["panic"] == "unwind",
                "expected a Cranelift sysroot with panic unwinding")
    if opts.strict_host and not ohm:
        require(env.get("RUSTLE_SYSROOT"), "strict audit requires a rebuilt sysroot")
    if opts.portable and opts.compare and not opts.package and not arm:
        # The control object is built outside the audited Cargo invocation.
        subprocess.run([sys.executable, ROOT / "tools/test-vectorcall-interop.py",
                        "--host", host, "--portable", product], check=True)
    for name in opts.package or DEFAULT_PACKAGES:
        if arm and name == "safe_arch":
            raise RuntimeError("safe_arch integration tests require x86-64 AVX2 and SSE4.2")
        package_env = env
        if not arm and name in ("safe_arch", "simdutf8"):
            # Detect support outside the binary compiled with these features.
            flags = [line.split() for line in Path("/proc/cpuinfo").read_text().splitlines()
                     if line.startswith("flags")]
            require(flags and all("avx2" in cpu and "sse4_2" in cpu for cpu in flags),
                    f"{name} requires AVX2 and SSE4.2 on every CPU")
            package_env = dict(env, RUSTFLAGS="-Ctarget-feature=+avx2,+sse4.2")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            if name in ("hosted", "features"):
                src = root / name
                shutil.copytree(ROOT / "examples" / name, src, ignore=shutil.ignore_patterns("target"))
            else:
                if (opts.portable or ohm) and opts.fetch:
                    # Cargo may query rustc while resolving dependencies. Pin
                    # both commands here without overriding the Rustle CLI's
                    # own compiler selection during the measured build.
                    cargo = Path(env["AUDIT_CARGO"])
                    require(cargo.is_file() and os.access(cargo, os.X_OK), "missing staged Cargo")
                    fetch_env = dict(env, RUSTC=str(host / "bin/rustc"), RUSTDOC=str(host / "bin/rustdoc"),
                                     RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
                    archive = BENCH["package"](name, root, fetch_env, True, cargo=(str(cargo),),
                                               target=HOST_TARGET)
                else:
                    archive = BENCH["package"](name, root, env if opts.portable or ohm else dict(os.environ), opts.fetch,
                                               target=HOST_TARGET)
                with tarfile.open(archive) as tar:
                    tar.extractall(root, filter="data")
                src = root / archive.stem
            before = fingerprint(src)
            # autocfg 1.5.0's rustflags test assumes the pre-1.100 Cargo layout.
            # It fails with the stock compiler too. Identify the selected targets.
            args = ["test"]
            if name == "autocfg":
                args += ["--lib", "--test", "no_std", "--test", "tests"]
            elif arm and name == "simdutf8":
                args = ["test", "--test", "tests", "--features", "public_imp,aarch64_neon"]
            elif name in OPTIONAL:
                args = OPTIONAL[name][3]
            # memchr runs generated packed-pair tests after an optimized build.
            script = None
            if name == "pulp" or (ohm and name in ("anyhow", "serde_json", "quote", "proc-macro2", "rustversion")):
                script = name
            stdout, row = run(src, package_env, args, strict=opts.strict_host,
                              timeout=1800 if name == "memchr" else 900,
                              proc_macro=DERIVES.get(name) if ohm else None,
                              build_script=script, docs=bool(ohm and name in MACRO_DOCS))
            if name == "autocfg":
                row["targets"] = ["lib", "no_std", "tests"]
            elif "--test" in args:
                row["targets"] = [args[i + 1] for i, arg in enumerate(args) if arg == "--test"]
                if ohm and name in DERIVES:
                    row["proc_macro_loaded"] = DERIVES[name]
                if script:
                    row["build_script"] = script
                if "--features" in args:
                    row["features"] = args[args.index("--features") + 1].split(",")
                required = {
                    "quote": ("test_quote_spanned_impl", "test_duplicate_name_repetition_no_copy"),
                    "proc-macro2": ("test_use_span_after_invalidation - should panic", "source_text", "test_fmt_group"),
                    "darling": ("recursive_flattening", "expansion", "parse_map"),
                    "rustversion": ("test", "test_parse"),
                    "async-trait": ("issue45::tracing", "issue57::test", "drop_order::test_drop_order", "issue199::test"),
                    "serde_json": ("test_roundtrip_f64", "test_borrowed_raw_value", "test_json_stream_newlines"),
                    "anyhow": ("test_large_alignment", "test_boxed_thiserror", "test_null_pointer_optimization"),
                    "safe_arch": ("avx_tests::test_convert_to_i32_m256i_from_m256",
                                  "avx_tests::test_add_horizontal_m256",
                                  "avx_tests::test_round_m256d",
                                  "ssse3_tests::test_mul_u8i8_add_horizontal_saturating_m128i",
                                  "sse4_2_tests::test_cmp_gt_mask_i64_m128i"),
                    "wide": ("simd::test_shuffle", "simd_integer::test_saturating_add",
                             "simd_integer::test_widening_mul", "simd_float::test_round_ties_even",
                             "simd_float::test_mul_add"),
                    "tempfile": ("test_rm_tempdir_threading", "dont_double_panic", "test_sparse_write_rollover"),
                }
                for test in required.get(name, ()):
                    require(f"test {test} ... ok" in stdout, f"missing {name} integration test")
            elif "--lib" in args:
                row["targets"] = ["lib"]
                if name == "pulp":
                    row["build_script"] = script
                    module = "aarch64" if arm else "x86"
                    tests = (("test_cplx64_mul", "test_cplx32_mul", "test_rotate", "test_interleave",
                              "test_mul_add", "test_negate_mul_add") if arm else
                             ("test_interleave", "test_mul_add", "test_partial", "test_widening_mul_i32"))
                    for test in tests:
                        require(f"test {module}::tests::{test} ... ok" in stdout, f"missing pulp test {test}")
                if arm and name == "memchr":
                    for test in ("memchr::tests::forward_one", "packedpair::tests::forward_packedpair"):
                        require(f"test arch::aarch64::neon::{test} ... ok" in stdout, f"missing NEON test {test}")
            if opts.portable:
                row["paired_sysroot"] = (product / "sysroot" / "rustle-consumer.json").is_file()
            summary = re.findall(r"test result: ok\. (\d+) passed; 0 failed; (\d+) ignored;", stdout)
            row.update(package=src.name, passed=sum(int(n) for n, _ in summary))
            unwind = "tests::destructor_on_unwind ... ok" in stdout
            if name == "features":
                if opts.portable or ohm:
                    require(unwind, "missing catch_unwind and Drop test")
                row.update(unwind=unwind)
            expected = ARM_EXPECTED.get(name, EXPECTED[name]) if arm else EXPECTED[name]
            require(row["passed"] == expected + int(name == "features" and unwind),
                    "unexpected libtest results")
            if ohm:
                row["compiler"] = "ohm"
            if ohm or arm:
                require(not row["quick"] and row["cranelift_items"], "expected only Cranelift code")
            elif name in ("simdutf8", "memchr", "wide", "safe_arch", "pulp"):
                # These SIMD builds can have no functions eligible for Rattle.
                require(row["cranelift_items"], "expected Cranelift SIMD code")
            else:
                require(row["quick"] and row["cranelift_items"], "expected both code generators")
            if name == "safe_arch":
                row.update(target_features=["avx2", "sse4.2"])
            if name == "simdutf8":
                for feature in (("neon",) if arm else ("avx2", "sse42")):
                    require(f"test test_{feature}_chunked_panic - should panic ... ok" in stdout,
                            f"missing {feature} streaming test")
                row["target_features"] = ["neon"] if arm else ["avx2", "sse4.2"]
            if opts.compare:
                row["matched_llvm"] = compare_tests(src, stdout, name == "features" and not unwind, args,
                                                    rustflags=package_env.get("RUSTFLAGS"), stock=stock)
                if "doctests" in row:
                    control = llvm_control(src, ["test", "--doc", "--manifest-path", src.resolve() / "Cargo.toml"],
                                           stock=stock)
                    row["matched_llvm_doctests"] = macro_results(src, name, control)
            if name == "rustfilt":
                # Exercise the release binary with several lines, including
                # ordinary text. The control builds into an independent target.
                data = "_ZN3foo3barE\nplain text\n_ZN3bar3bazE\n"
                command = ["run", "--release"]
                stdout, release = run(src, env, command, data, strict=opts.strict_host)
                if ohm or arm:
                    require(not release["quick"] and release["cranelift_items"], "expected Cranelift release code")
                require(stdout == "foo::bar\nplain text\nbar::baz\n", "incorrect demangling")
                if opts.compare:
                    expected = llvm_control(src, command, stock=stock, data=data)
                    require(stdout == expected, "release stdout differs from LLVM")
                    row["release_matched_llvm"] = True
                row["release_run"] = True
            require(fingerprint(src) == before, "package changed")
            print(json.dumps(row), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", action="store_true", help="check test names and outcomes against a separate LLVM build")
    parser.add_argument("--fetch", action="store_true")
    staged = parser.add_mutually_exclusive_group()
    staged.add_argument("--ohm", type=Path, help="audit the installed Ohm driver and cargo rustle CLI")
    staged.add_argument("--portable", type=Path, help="use a Rustle product from build-portable.sh and require a clean host")
    parser.add_argument("--host", type=Path, default=ROOT / "target/host", help="compiler directory for --portable")
    parser.add_argument("--strict-host", action="store_true", help="fail if the dynamic loader observes libLLVM")
    parser.add_argument("--package", choices=tuple(EXPECTED), action="append")
    parser.add_argument("--control-host", type=Path, help="explicit pinned nightly for --ohm --compare")
    opts = parser.parse_args()
    if opts.control_host and not (opts.ohm and opts.compare):
        parser.error("--control-host requires --ohm --compare")
    for package in opts.package or ():
        if package in OPTIONAL and not opts.compare:
            parser.error(f"--package {package} requires --compare for test parity")
    validate(opts)
