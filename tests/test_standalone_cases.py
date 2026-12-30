"""Standalone Rust UI discovery must keep upstream tests intact."""
import hashlib
import io
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

runner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/test-rust-run-pass.py"))


class Discovery(unittest.TestCase):
    def test_elf_runner_checks_status_streams_and_stack_probe_counts(self):
        tools = Path(runner["__file__"]).parent
        stage = runpy.run_path(str(tools / "test-cross-aux.py"))["stage_elf"]

        def fake_build(*args):
            program = args[-1]
            program.write_text("#!/bin/sh\n"
                               "echo \"thread 'worker' ($$) has overflowed its stack\"\n" * 2)
            program.chmod(0o755)

        suite = {"cross_cases": lambda arch, sources: ["abi/stack-probes.rs:aarch64"]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "elf"
            with patch("subprocess.check_output", return_value="/sysroot"), \
                    patch.dict(stage.__globals__, execute=fake_build):
                stage(root, "aarch64", Path("plugin"), {}, suite)
            script = root / "run.sh"
            subprocess.run([script], capture_output=True, check=True)
            program = root / "0/Rustle/program"
            original = program.read_text()
            for change in ("echo extra", "echo diagnostic >&2", "exit 1"):
                program.write_text(original + change + "\n")
                self.assertNotEqual(subprocess.run([script], capture_output=True).returncode, 0)
            for engine in ("Rustle", "LLVM"):
                (root / "0" / engine / "program").write_text("#!/bin/sh\nexit 0\n")
            self.assertNotEqual(subprocess.run([script], capture_output=True).returncode, 0)

    def test_cross_checked_results_verify_both_output_streams(self):
        tools = Path(runner["__file__"]).parent
        module = runpy.run_path(str(tools / "test-cross-aux.py"))
        suite = runpy.run_path(str(tools / "rust-ui-results.py"))
        name = "numbers-arithmetic/apfloat-modulo-wrong.rs"
        sources = {"ui/" + name: b"//@ run-pass\n//@ check-run-results\n"}
        for stdout, stderr in ((b"", b""), (b"unexpected", b""), (b"", b"unexpected")):
            def run(command, **kwargs):
                if command[1] == "build":
                    trace = b"Running rustc --crate-name ui_probe -Zcodegen-backend=llvm"
                    return subprocess.CompletedProcess(command, 0, b"", trace)
                return subprocess.CompletedProcess(command, 0, stdout, stderr)

            with tempfile.TemporaryDirectory() as folder, patch("subprocess.run", side_effect=run):
                args = (Path(folder), "aarch64", name, sources, "llvm", Path("compiler"), suite)
                if stdout or stderr:
                    with self.assertRaisesRegex(RuntimeError, "differs from the upstream fixture"):
                        module["execute"](*args)
                else:
                    self.assertEqual(module["execute"](*args), (b"", b""))

    def test_cross_revisions_exclude_only_explicit_cross_ignores(self):
        module = runpy.run_path(str(Path(runner["__file__"]).with_name("test-cross-aux.py")))
        sources = {"ui/a.rs": b"//@ ignore-cross-compile requires aux-bin\n",
                   "ui/b.rs": b"//@ needs-subprocess\n"}
        suite = {"CASES": ["a.rs", "b.rs"], "expand": lambda _: ["a.rs:x", "b.rs:y", "b.rs:z"]}
        self.assertEqual(module["cases"](suite, sources), ["b.rs:y", "b.rs:z"])

    def test_cross_aux_compiles_host_and_target_with_selected_backend(self):
        module = runpy.run_path(str(Path(runner["__file__"]).with_name("test-cross-aux.py")))
        name = "proc-macro/custom-attr-only-one-derive.rs"
        sources = {"ui/" + name: b"//@ run-pass\n//@ proc-macro: custom-attr-only-one-derive.rs\n",
                   "ui/proc-macro/auxiliary/custom-attr-only-one-derive.rs": b"extern crate proc_macro;"}
        for backend in (b"candidate", b"llvm"):
            def run(command, *, cwd, env, **kwargs):
                if command[1] == "build":
                    self.assertIn("--locked", command)
                    self.assertIn("--offline", command)
                    self.assertIn('host.rustflags=["-Zcodegen-backend=candidate"]', command)
                    self.assertIn("-Zcodegen-backend=candidate", env["CARGO_ENCODED_RUSTFLAGS"])
                    self.assertIn("proc-macro=true", (cwd / "helpers/custom_attr_only_one_derive/Cargo.toml").read_text())
                    trace = (b"Running rustc --crate-name helper -Zcodegen-backend=" + backend +
                             b"\nRunning rustc --crate-name ui_probe -Zcodegen-backend=candidate")
                    return subprocess.CompletedProcess(command, 0, b"", trace)
                return subprocess.CompletedProcess(command, 0, b"yes", b"")

            with tempfile.TemporaryDirectory() as folder, patch("subprocess.run", side_effect=run):
                args = (Path(folder), "aarch64", name, sources, "candidate", Path("compiler"))
                if backend == b"candidate":
                    self.assertEqual(module["execute"](*args), (b"yes", b""))
                else:
                    with self.assertRaisesRegex(RuntimeError, "missing backend"):
                        module["execute"](*args)

    def test_compile_flag_combinations(self):
        options = runner["options"]
        prefix = b"//@ run-pass\n//@ compile-flags:"
        flags = b"-g -g -O -O -C opt-level=3 -Zvalidate-mir -Cdebug-assertions=no"
        self.assertEqual(options(prefix + flags, ""), ("2015", flags.decode().split()))
        for unknown in (b"", b"-O -Cno-such-option", b"-Zmir-opt-level=20", b"-O-g",
                        b"-Copt-level=2 -Zunknown", b"-C codegen-units=0"):
            with self.subTest(unknown=unknown), self.assertRaises(RuntimeError):
                options(prefix + unknown, "")

    def test_curated_suites_do_not_repeat_drivers(self):
        # Expand dynamic case lists and compare paths across suites.
        # Revisions of one driver belong to the same suite.
        owners = {case.partition(":")[0]: "main"
                  for case in [*runner["CASES"], *runner["MODULES"], *runner["AUXILIARY"]]}
        for group in ("aux", "build", "elf", "libtest", "options", "results", "revisions"):
            suite = runpy.run_path(str(runner["ROOT"] / f"tools/rust-ui-{group}.py"))
            for case in suite["CASES"]:
                name = case.partition(":")[0]
                self.assertEqual(owners.setdefault(name, group), group, name)

    def test_mir_runtime_uses_only_pinned_sources_and_settings(self):
        suite = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-options.py"))
        name = "mir-opt/coroutine/async_fn.rs"
        source = (b"//@ skip-filecheck\n//@ compile-flags: -Zmir-opt-level=0\n"
                  b"//@ needs-unwind\n//@ edition: 2024\n")
        options = suite["runtime_options"]
        self.assertEqual(options(name, source, ""), ("2024", ["-Zmir-opt-level=0"]))
        for case, body in ((name, source + b"//@ compile-flags: -O\n"),
                           ("mir-opt/unselected.rs", source)):
            with self.assertRaises(RuntimeError):
                options(case, body, "")

        def extract(archive, members):
            self.assertIn(name, members)
            self.assertNotIn("ui/" + name, members)
            self.assertIn("ui/command/command-exec.rs", members)
            return {member: source if member == name else b"" for member in members}

        read = runner["read_cases"]
        with patch.dict(read.__globals__, extract_sources=extract):
            files = read(None, [name, "command/command-exec.rs"], suite)
        self.assertEqual(files["ui/" + name], source)

    def test_mir_consumers_use_the_upstream_library(self):
        suite = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-options.py"))
        for name, consumer in suite["CONSUMERS"].items():
            self.assertIn(name, suite["MIR_RUNTIME"])
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                manifest = root / "Cargo.toml"
                manifest.write_text('[[bin]]\npath="consumer.rs"\n')
                member = "ui/" + name
                source = root / member
                source.parent.mkdir(parents=True)
                source.write_bytes(b"pub fn api() {}")
                suite["stage"](root, name, {member: source.read_bytes()})
                self.assertIn(f'[lib]\nname="fixture"\npath="{member}"', manifest.read_text())
                self.assertEqual((root / "consumer.rs").read_text(), consumer)
                self.assertEqual(source.read_bytes(), b"pub fn api() {}")

    def test_trait_object_dispatch_requires_the_override(self):
        check = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-options.py"))["check"]
        name = "mir-opt/inline/inline_trait_method.rs"
        check(name, {}, [(b"2\n", b"")], "test")
        with self.assertRaises(RuntimeError):
            check(name, {}, [(b"1\n", b"")], "test")

    def test_cross_target_directives(self):
        options = runner["options"]
        asm = (b"//@ run-pass\n//@ revisions: aarch64 riscv64 x86_64\n"
               b"//@[aarch64] only-aarch64\n//@[riscv64] only-riscv64\n"
               b"//@[x86_64] only-x86_64\n")
        for arch in ("aarch64", "riscv64", "x86_64"):
            self.assertEqual(options(asm, arch, target_arch=arch), ("2015", ["--cfg=" + arch]))
        with self.assertRaises(RuntimeError):
            options(asm, "aarch64")
        for directive in (b"only-x86_64", b"ignore-aarch64"):
            with self.assertRaises(RuntimeError):
                options(b"//@ run-pass\n//@ " + directive + b"\n", "", target_arch="aarch64")

    def test_target_runtime_only_for_dylibs(self):
        for libdirs, expected in ((["deps"], "deps:target-lib:host-lib"), ([], "host-lib")):
            with self.subTest(libdirs=libdirs), patch("subprocess.run") as run:
                run.side_effect = [
                    subprocess.CompletedProcess([], 0, b'{"executable":"probe"}', b""),
                    subprocess.CompletedProcess([], 0, b"", b""),
                ]
                env = {"LD_LIBRARY_PATH": "host-lib"}
                runner["build_and_run"](Path("."), ["cargo", "rustle"], env,
                                        messages=lambda *_: libdirs, target_libdir=Path("target-lib"))
                build, execute = run.call_args_list
                self.assertEqual(build.kwargs["env"]["LD_LIBRARY_PATH"], "host-lib")
                self.assertEqual(execute.kwargs["env"]["LD_LIBRARY_PATH"], expected)
                self.assertEqual(env["LD_LIBRARY_PATH"], "host-lib")

    def test_pinned_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "tests.tar.xz"
            body = b"//@ run-pass\nfn main(){}"
            with tarfile.open(archive, "w:xz") as data:
                for name, source in (
                    ("pass.rs", body),
                    ("arm.rs", b"//@ only-aarch64\n" + body),
                    ("rv.rs", b"//@ only-riscv64\n" + body),
                    ("module.rs", b"//@ run-pass\nmod extra;"),
                    ("auxiliary/x.rs", body),
                    ("dependency.rs", b"//@ run-pass\n//@ aux-build: helper.rs"),
                    (runner["CASES"][0], body),
                    ("compile.rs", b"//@ check-pass\nfn main(){}"),
                ):
                    member = tarfile.TarInfo("rustc-nightly-src/tests/ui/" + name)
                    member.size = len(source)
                    data.addfile(member, io.BytesIO(source))
            discover = runner["discover"]
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                discover(archive)
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            with patch.dict(discover.__globals__, SHA256=digest):
                self.assertEqual(discover(archive), {"ui/pass.rs": body})
                for arch, test in [("aarch64", "arm.rs"), ("riscv64", "rv.rs")]:
                    self.assertEqual(set(discover(archive, target_arch=arch)), {"ui/pass.rs", "ui/" + test})

    def test_cross_ui_requires_fresh_executable(self):
        compare = runpy.run_path(str(Path(runner["__file__"]).with_name("test-cross-ui.py")))["compare"]
        source = b"//@ run-pass\nfn main(){}"
        executed = []

        def run(command, *, cwd, **kwargs):
            program = Path(cwd, "program")
            if "./x.rs" in command:
                self.assertFalse(program.exists())
                self.assertEqual(Path(cwd, "./x.rs").read_bytes(), source)
                if "-Zcodegen-backend=llvm" in command:
                    program.write_bytes(b"control")
            else:
                executed.append(program.read_bytes())
                Path(cwd, "./x.rs").write_bytes(b"modified")
            return subprocess.CompletedProcess(command, 0, b"", b"")

        with patch("subprocess.check_output", return_value="sysroot"), \
                patch("subprocess.run", side_effect=run), patch("builtins.print") as report:
            failures = compare("candidate", "aarch64", {"ui/x.rs": source}, ["x.rs"])
        self.assertEqual(failures, ["aarch64/x.rs"])
        self.assertEqual(executed, [b"control"])
        self.assertIn("compiler produced no executable", str(report.call_args_list))

    def test_cross_ui_recreates_module_trees_for_each_backend(self):
        cross = runpy.run_path(str(Path(runner["__file__"]).with_name("test-cross-ui.py")))
        name = runner["MULTIFILE"]
        self.assertIn(name, cross["COMMON"])
        files = {"ui/" + name: b"//@ run-pass\nfn main() {}"}
        files.update({member: b"// original" for member in runner["module_files"](name)})
        builds = []

        def run(command, *, cwd, **kwargs):
            if "-o" in command:
                builds.append(command[1])
                for member in runner["module_files"](name):
                    self.assertEqual((cwd / member).read_bytes(), files[member])
                    (cwd / member).unlink()
                (cwd / "program").touch()
            return subprocess.CompletedProcess(command, 0, b"", b"")

        with patch("subprocess.check_output", return_value="sysroot"), \
                patch("subprocess.run", side_effect=run):
            self.assertEqual(cross["compare"]("candidate", "aarch64", files, [name]), [])
        self.assertEqual(builds, ["./ui/imports/issue-26873-multifile.rs"] * 2)

    def test_cross_libtest_checks_listing_against_upstream(self):
        tools = Path(runner["__file__"]).parent
        compare = runpy.run_path(str(tools / "test-cross-ui.py"))["compare"]
        harness = runpy.run_path(str(tools / "rust-ui-libtest.py"))
        name = "test-attrs/tests-listing-format-default.rs"
        src = b"//@ run-pass\n//@ compile-flags: --test -O\n//@ run-flags: --list\n//@ check-run-results\n"
        files = {"ui/" + name: src, "ui/" + name[:-3] + ".run.stdout": b"expected"}
        invocations = []

        def run(command, *, cwd, **kwargs):
            if "-o" in command:
                self.assertEqual(command[1], "ui/" + name)
                self.assertEqual((cwd / command[1]).read_bytes(), src)
                self.assertIn("--test", command)
                self.assertIn("-O", command)
                (cwd / "program").touch()
            else:
                invocations.append(command[-1])
            return subprocess.CompletedProcess(command, 0, b"same wrong listing", b"")

        with patch("subprocess.check_output", return_value="sysroot"), \
                patch("subprocess.run", side_effect=run), patch("builtins.print") as report:
            failures = compare("candidate", "aarch64", files, [name], harness=harness)
        self.assertEqual(failures, ["aarch64/" + name])
        self.assertEqual(invocations, ["--list", "--list"])
        self.assertIn("libtest output differs", str(report.call_args_list))

    def test_no_runtime_child_failure_is_not_a_matching_result(self):
        compare = runpy.run_path(str(Path(runner["__file__"]).with_name("test-cross-ui.py")))["compare"]
        name = "runtime/running-with-no-runtime.rs"

        def run(command, *, cwd, env, **kwargs):
            if "./running-with-no-runtime.rs" in command:
                Path(cwd, "program").touch()
            else:
                self.assertEqual(env["PATH"], str(Path(cwd, "empty-path")))
            return subprocess.CompletedProcess(command, 0, b"child failed", b"")

        with patch("subprocess.check_output", return_value="sysroot"), \
                patch("subprocess.run", side_effect=run), patch("builtins.print") as report:
            failures = compare("candidate", "aarch64", {"ui/" + name: b"//@ run-pass\nfn main(){}"}, [name])
        self.assertEqual(failures, ["aarch64/" + name])
        self.assertIn("no-runtime subprocess failed", str(report.call_args_list))

    def test_cross_panic_requires_status_and_ordered_diagnostics_on_both_backends(self):
        compare = runpy.run_path(str(Path(runner["__file__"]).with_name("test-cross-ui.py")))["compare"]
        source = b"//@ run-fail\n//@ error-pattern: first\n//@ error-pattern: second\nfn main(){}"
        for status, stderr, expected in ((101, b"first second", []), (0, b"first second", ["aarch64/x.rs"]),
                                         (101, b"second first", ["aarch64/x.rs"])):
            def run(command, *, cwd, **kwargs):
                if "./x.rs" in command:
                    self.assertEqual(Path(cwd, "x.rs").read_bytes(), source)
                    Path(cwd, "program").touch()
                    return subprocess.CompletedProcess(command, 0)
                return subprocess.CompletedProcess(command, status, b"", stderr)

            with self.subTest(status=status, stderr=stderr), patch("subprocess.check_output", return_value="sysroot"), \
                    patch("subprocess.run", side_effect=run), patch("sys.stderr"), patch("builtins.print"):
                self.assertEqual(compare("candidate", "aarch64", {"ui/x.rs": source}, ["x.rs"]), expected)

    def test_subprocess_partition(self):
        select = runpy.run_path(str(Path(runner["__file__"]).with_name("test-cross-ui.py")))["select_process_cases"]
        files = {"ui/a.rs": b"//@ run-pass\n//@ needs-subprocess\n",
                 "ui/b.rs": b"// needs-subprocess\n//@ run-pass\n"}
        self.assertEqual(select(files, "all"), files)
        self.assertEqual(list(select(files, "only")), ["ui/a.rs"])
        self.assertEqual(list(select(files, "exclude")), ["ui/b.rs"])

    def test_cross_shards_are_complete_and_disjoint(self):
        shard = runpy.run_path(str(Path(runner["__file__"]).with_name("test-cross-ui.py")))["shard"]
        files = {f"ui/{name}.rs": b"" for name in "cbafedg"}
        groups = [shard(files, index, 3) for index in range(1, 4)]
        self.assertEqual(groups[0], ["a.rs", "d.rs", "g.rs"])
        self.assertCountEqual(sum(groups, []), [name[3:] for name in files])
        for index, count in ((0, 1), (1, 0), (2, 1), (1, 8)):
            with self.assertRaises(ValueError):
                shard(files, index, count)


    def test_only_worker_interleaving_is_ignored(self):
        match = runner["same_output"]
        parking = "std/park-timeout-wakeup-59020.rs"
        grouped = [(b"Parking1\n" * 100 + b"Parking2\n" * 100, b"")]
        self.assertTrue(match(parking, grouped, [(b"Parking1\nParking2\n" * 100, b"")]))
        self.assertFalse(match(parking, grouped, [(b"Parking1\nParking2\n" * 99, b"")]))
        self.assertFalse(match(parking, grouped, [(grouped[0][0], b"error")]))
        self.assertFalse(match("other.rs", grouped, [(b"Parking1\nParking2\n" * 100, b"")]))
        name = "threads-sendsync/task-comm-14.rs"
        values = [f"{n}\n".encode() for n in range(10, 0, -1)]
        suffix = b"main thread exiting\n"
        expected = [(b"".join(values * 3) + suffix, b"")]
        valid = [(b"".join(x * 2 for x in values) + b"".join(values) + suffix, b"")]
        self.assertTrue(match(name, expected, valid))
        unordered = [(b"".join(x * 3 for x in values) + suffix, b"")]
        self.assertFalse(match(name, expected, unordered))
        self.assertFalse(match(name, unordered, unordered))

    def test_racing_panic_hooks(self):
        match = runner["same_output"]
        name = "panics/panic-handler-flail-wildly.rs"
        note = b"note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace\n"

        def panic(tid, line=24):
            return (f"\nthread '<unnamed>' ({tid}) panicked at src/main.rs:{line}:5:\nexplicit panic\n"
                    .encode() + (note if tid == 0 else b""))

        usual = b"".join(panic(i) for i in range(100))
        control = [(b"", usual)]
        racing = [(b"hello yes this is a\nhello yes this is a part 2\n", panic(0, 34) + panic(1))]
        self.assertTrue(match(name, racing, control))
        path = b"./panic-handler-flail-wildly.rs"
        cross = [(b"", usual.replace(b"src/main.rs", path))]
        self.assertTrue(match(name, cross, cross, source_path=path))
        self.assertFalse(match(name, cross, control, source_path=path))
        self.assertFalse(match(name, cross, cross))
        self.assertFalse(match(name, cross, cross, source_path=path.replace(b".rs", b"Xrs")))
        self.assertFalse(match("other.rs", racing, control))
        for invalid in [(b"unexpected\n", usual), (b"", usual + panic(100)),
                        (b"hello yes this is a\n" * 101, usual), (b"", panic(0, 25)),
                        (b"", panic(0) + panic(1) + panic(1)), (b"", panic(0) + note),
                        (b"", panic(0)[:-1]), (b"", usual.replace(b"explicit panic", b"error"))]:
            self.assertFalse(match(name, [invalid], control))
            self.assertFalse(match(name, control, [invalid]))

    def test_addresses_and_embedded_child_ids(self):
        match = runner["same_output"]
        good = [(b"q = 100, r = 110\n", b"")]
        self.assertTrue(match("binop/binops.rs", good, [(b"q = 220, r = 180\n", b"")]))
        for invalid in [b"q = 100, r = 108\n", b"q = 220, r = 181\n", b"q = 220, r = 220\n"]:
            self.assertFalse(match("binop/binops.rs", good, [(invalid, b"")]))
        case = "runtime/rt-explody-panic-payloads.rs"
        msg = b"\\nthread 'main' (123) panicked at example.rs:20:17"
        self.assertTrue(match(case, [(msg, b"")], [(msg.replace(b"123", b"456"), b"")]))
        self.assertFalse(match(case, [(msg, b"")], [(msg.replace(b"17", b"18"), b"")]))

    def test_panic_patterns(self):
        source = b"//@ run-fail\n//@ error-pattern: first\n//@ error-pattern: second\n"
        parsed, patterns = runner["panic_requirements"](source)
        self.assertEqual(runner["options"](parsed, ""), ("2015", []))
        self.assertEqual(patterns, (b"first", b"second"))
        check = runner["check_panic"]
        check(101, b"first\nextra\nsecond\n", patterns)
        for code in (0, 1, -6, -11):
            with self.assertRaises(RuntimeError):
                check(code, b"first second", patterns)
        for msg in (b"first", b"second first", b""):
            with self.assertRaises(RuntimeError):
                check(101, msg, patterns)
        with self.assertRaises(RuntimeError):
            runner["panic_requirements"](b"//@ run-fail\n")

    def test_bounds_index_depends_on_address(self):
        case = "array-slice-vec/vec-index-bounds-check-overflow.rs"
        def failure(base, idx):
            stdout = (f"ov1 base = 0x{base:x}\nov1 idx = 0x{idx:x}\nov1 sizeof::<usize>() = 0x8\n"
                      f"ov1 idx * sizeof::<usize>() = 0x{base:x}\n")
            stderr = f"index out of bounds: the len is 3 but the index is {idx}\n"
            return [(stdout.encode(), stderr.encode())]
        check = runner["same_output"]
        self.assertTrue(check(case, failure(80, 10), failure(88, 11)))
        self.assertFalse(check(case, failure(80, 10), failure(88, 10)))
        self.assertFalse(check(case, failure(80, 10), failure(8, 1)))

    def test_shared_simd_levels(self):
        flags = "flags : sse2 avx avx512f avx512bw\n"
        with patch.object(Path, "read_text", return_value=flags + "flags : sse2 avx\n"):
            self.assertEqual(runner["simd_levels"](), ["sse", "avx"])
        with patch.object(Path, "read_text", return_value=flags):
            self.assertEqual(runner["simd_levels"](), ["sse", "avx", "avx512"])

    def test_thread_yields_and_sysroot_diagnostics(self):
        match = runner["same_output"]
        case = "threads-sendsync/yield.rs"
        ordered = [(b"1\n2\n3\n4\n5\n6\n", b"")]
        self.assertTrue(match(case, ordered, [(b"4\n5\n1\n2\n6\n3\n", b"")]))
        self.assertFalse(match(case, ordered, [(b"4\n5\n2\n1\n6\n3\n", b"")]))
        case = "std/linux-getrandom-fallback.rs"
        diag = b"thread 'main' (1) panicked at build/std/src/sys/random/linux.rs:127:25:\nerrno=12"
        other = diag.replace(b"build/", b"alternative/")
        self.assertTrue(match(case, [(b"", diag)], [(b"", other)]))
        for bad in (other.replace(b"127", b"128"), other.replace(b"errno=12", b"errno=13"),
                    other.replace(b"linux.rs", b"other.rs")):
            self.assertFalse(match(case, [(b"", diag)], [(b"", bad)]))

    def test_overflow_panic_locations(self):
        match = runner["same_output"]
        for case, path in [
            ("numbers-arithmetic/overflowing-neg-nonzero.rs", b"core/src/num/nonzero.rs"),
            ("collections/hashmap/hashmap-capacity-overflow.rs", b"hashbrown-0.17.1/src/raw.rs"),
        ]:
            diag = b"thread 'main' panicked at registry/" + path + b":36:40:\noverflow"
            other = diag.replace(b"registry/", b"vendor/")
            self.assertTrue(match(case, [(b"", diag)], [(b"", other)]))
            for bad in (other.replace(b"36:", b"39:"), other.replace(path, b"other.rs"),
                        other.replace(b"overflow", b"unexpected")):
                self.assertFalse(match(case, [(b"", diag)], [(b"", bad)]))

    def test_checked_overflow_preserves_each_location(self):
        match = runner["same_output"]
        case = "std/overflow-check-ops.rs"
        diag = (b"thread 'main' panicked at build/core/src/num/mod.rs:12:6:\nadd\n"
                b"thread 'main' panicked at build/core/src/num/int_macros.rs:54:1:\nsub\n")
        other = diag.replace(b"build/", b"alternative/")
        self.assertTrue(match(case, [(b"", diag)], [(b"", other)]))
        for bad in (other.replace(b"int_macros", b"uint_macros"),
                    other.replace(b":54:", b":50:"), other.replace(b"sub", b"mul")):
            self.assertFalse(match(case, [(b"", diag)], [(b"", bad)]))

    def test_hashmap_debug_output(self):
        match = runner["same_output"]
        case = "collections/hashmap/hashmap-debug-format.rs"
        diagnostic = b'Found {"two": 2, "one": 1}, but expected {"one": 1, "two": 2}\n'
        self.assertTrue(match(case, [(b"", b"")], [(diagnostic, b"")]))
        self.assertFalse(match(case, [(b"", b"")], [(diagnostic * 2, b"")]))
        self.assertFalse(match(case, [(b"", b"")], [(diagnostic, b"warning")]))

    def test_mixed_revisions_require_the_pinned_positive_and_negative_tags(self):
        suite = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-revisions.py"))
        name = "traits/vtable/empty-supertrait-with-nonempty-supersupertrait.rs"
        source = b"//@ revisions: run dump\n//@[run] run-pass\n//@[dump] check-fail\n"
        self.assertEqual(suite["matrix"](source, name), {"run": ("2015", ["--cfg=run"])})
        for bad in (source.replace(b"dump", b"other"), source.replace(b"run-pass", b"check-fail"),
                    source.replace(b"check-fail", b"run-pass"), source + b"//@[dump] compile-flags: -o tmp\n"):
            with self.assertRaises(RuntimeError):
                suite["matrix"](bad, name)
        with self.assertRaises(RuntimeError):
            suite["matrix"](source)
        with self.assertRaises(RuntimeError):
            suite["options"](source, "dump", name)

    def test_async_closure_checks_output_and_executor(self):
        suite = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-results.py"))
        case = "async-await/async-closures/drop.rs"
        source = b"//@ aux-build:block-on.rs\n//@ check-run-results\n//@ run-pass\n"
        self.assertEqual(runner["options"](suite["driver"](case, source), ""), ("2015", []))
        with self.assertRaises(RuntimeError):
            suite["driver"](case, source.replace(b"block-on", b"extra"))
        output, executor = suite["files"](case)
        self.assertEqual(executor, "ui/async-await/async-closures/auxiliary/block-on.rs")
        self.assertEqual(output, "ui/async-await/async-closures/drop.run.stdout")
        sources = {output: b"first\nsecond\n"}
        suite["check"](case, sources, [(sources[output], b"")], "test")
        for pair in [(b"second\nfirst\n", b""), (sources[output], b"extra")]:
            with self.assertRaises(RuntimeError):
                suite["check"](case, sources, [pair], "test")

    def test_drop_order_editions_use_original_sources(self):
        suite = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-revisions.py"))
        source = (b"//@ revisions: e2021 e2024\n//@[e2021] edition: 2021\n"
                  b"//@[e2021] run-rustfix\n//@[e2021] rustfix-only-machine-applicable\n"
                  b"//@[e2024] edition: 2024\n//@ run-pass\n")
        self.assertEqual(suite["matrix"](source, suite["DROP_ORDER"]), {
            "e2021": ("2021", ["--cfg=e2021"]), "e2024": ("2024", ["--cfg=e2024"])})
        with self.assertRaises(RuntimeError):
            suite["matrix"](source)
        with self.assertRaises(RuntimeError):
            suite["matrix"](source.replace(b"[e2021] run-", b"[e2024] run-"), suite["DROP_ORDER"])

    def test_float_classification_revisions(self):
        matrix = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-revisions.py"))["matrix"]
        check = "--check-cfg=cfg(target_has_reliable_f16,target_has_reliable_f128)"
        source = (b"//@ run-pass\n//@ revisions: opt noopt ctfe\n"
                  b"//@[opt] compile-flags: -O\n//@[noopt] compile-flags: -Zmir-opt-level=0\n"
                  b"//@ min-llvm-version: 23\n//@ compile-flags: " + check.encode())
        self.assertEqual(matrix(source), {
            "opt": ("2015", ["--cfg=opt", "-O", check]),
            "noopt": ("2015", ["--cfg=noopt", "-Zmir-opt-level=0", check]),
            "ctfe": ("2015", ["--cfg=ctfe", check]),
        })
        with self.assertRaises(RuntimeError):
            matrix(source.replace(b"version: 23", b"version: 24"))

    def test_iterator_revisions_and_warning_counts(self):
        suite = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-revisions.py"))
        name = suite["ARRAY_ITER"]
        source = (b"//@ edition:2015..2021\n//@ run-pass\n//@ run-rustfix\n"
                  b"//@ rustfix-only-machine-applicable\n")
        self.assertEqual(suite["matrix"](source, name), {"@2015": ("2015", []), "@2018": ("2018", [])})
        for other in ("", suite["ENUM_DISCR"], suite["SELF_PATH"]):
            with self.assertRaises(RuntimeError):
                suite["matrix"](source, other)
        with self.assertRaises(RuntimeError):
            suite["matrix"](source + b"//@ compile-flags:--extern edition_lint_paths", name)
        warning = dict(reason="compiler-message", message=dict(level="warning", code=dict(code="array_into_iter")))
        suite["messages"](name, [warning] * 4, "test")
        for events in ([warning] * 3, [warning] * 5, [dict(warning, reason="compiler-artifact")] * 4):
            with self.assertRaises(RuntimeError):
                suite["messages"](name, events, "test")

    def test_revision_matrix(self):
        matrix = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-revisions.py"))["matrix"]
        self.assertEqual(matrix(b"//@ run-pass\n//@ edition: 2015..2021\n"), {
            "@2015": ("2015", []), "@2018": ("2018", [])})
        base = b"//@ run-pass\n//@ revisions: old mir-opt\n"
        self.assertEqual(matrix(base + b"//@[mir-opt] compile-flags: -O\n"), {
            "old": ("2015", ["--cfg=old"]), "mir-opt": ("2015", ["--cfg=mir_opt", "-O"])})
        for invalid in (b"//@[other] run-pass", b"//@ compile-flags: -o tmp",
                        b"//@ edition: 2024..2015", b"//@ revisions: new"):
            with self.assertRaises(RuntimeError):
                matrix(base + invalid)

    def test_cross_build_pass_checks_target_and_entry_segment(self):
        import struct
        build = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-build.py"))
        sources = {"ui/a.rs": b"//@ only-x86_64\n", "ui/b.rs": b"//@ only-x86_64-unknown-linux-gnu\n",
                   "ui/c.rs": b"//@ needs-asm-support\n"}
        naked = "asm/naked-functions/target-feature.rs"
        sources["ui/" + naked] = b"//@ needs-asm-support"
        cases = ["a.rs", "b.rs", "c.rs", naked]
        self.assertEqual(build["eligible"](cases, sources, "aarch64"), ["c.rs", naked])
        self.assertEqual(build["eligible"](cases, sources, "riscv64"), ["c.rs"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "probe"
            buf = bytearray(124)
            buf[:7] = b"\x7fELF\x02\x01\x01"
            struct.pack_into("<HH", buf, 54, 56, 1)
            for machine, arch, other in ((183, "aarch64", "riscv64"), (243, "riscv64", "aarch64")):
                struct.pack_into("<HHIQQ", buf, 16, 3, machine, 1, 4096, 64)
                for flags, size, valid in ((5, 4, True), (4, 4, False), (5, 8, False)):
                    struct.pack_into("<II6Q", buf, 64, 1, flags, 120, 4096, 4096, size, size, 4)
                    path.write_bytes(buf)
                    path.chmod(0o700)
                    self.assertEqual(build["linked"](path, arch), valid)
                    self.assertFalse(build["linked"](path, other))
                    self.assertFalse(build["linked"](path))

    def test_build_pass_preserves_pinned_mir_and_solver_settings(self):
        options = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-build.py"))["options"]
        base = b"//@ build-pass\n//@ edition:2018\n"
        for flags in ("-Z mir-opt-level=4", "-Zmir-opt-level=3", "-Zmir-enable-passes=+GVN",
                      "-Zassumptions-on-binders -Znext-solver=globally"):
            source = base + b"//@ compile-flags:" + flags.encode() + b"\n"
            self.assertEqual(options(source, ""), ("2018", flags.split()))
            for extra in (b"//@ compile-flags: -Znext-solver", b"//@ compile-flags: --emit=mir"):
                with self.assertRaises(RuntimeError):
                    options(source + extra, "")
        with self.assertRaises(RuntimeError):
            options(base + b"//@ compile-flags: -Zmir-opt-level=3 --emit=mir", "")

    def test_build_pass_requires_one_fresh_executable(self):
        from sys import executable
        verify = runpy.run_path(str(runner["ROOT"] / "tools/rust-ui-build.py"))["verify"]
        binary = dict(reason="compiler-artifact", fresh=False, executable=executable,
                      target=dict(name="ui_probe", kind=["bin"]))
        verify([binary], "test")
        for events in ([], [binary, binary], [dict(binary, fresh=True)],
                       [dict(binary, executable=__file__)], [dict(binary, executable=None)]):
            with self.assertRaises(RuntimeError):
                verify(events, "test")


if __name__ == "__main__":
    unittest.main()
