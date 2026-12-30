"""The integration tests use a real toolchain when RUSTLE_RATTLE is configured."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
CLI = BIN / "rustle-cli.py"
NIGHTLY = "nightly-2026-11-13"
API = runpy.run_path(str(CLI))
TRIPLE = API["TARGET"]
REAL = bool(os.getenv("RUSTLE_RATTLE"))
OHM = REAL and shutil.which("rustup") and subprocess.run(
    ["rustup", "which", "--toolchain", "ohm", "rustc"], capture_output=True
).returncode == 0


class WrapperTests(unittest.TestCase):
    def launch(self, flags, **extra):
        env = {"RUSTLE_BACKEND": "backend.so", **extra}
        with patch.dict(os.environ, env, clear=True), patch("os.execvp") as invoke:
            API["wrapper"](["rustc", *flags])
            return invoke.call_args.args[1][1:]

    def test_doctor_auto_selection(self):
        seen = []
        hooks = {"installed": lambda: False, "configure": lambda env, doctor: seen.append(env),
                 "probe": lambda env: None}
        base = {"CARGO": "cargo", "RUSTUP_TOOLCHAIN_SOURCE": "default"}
        with patch.dict(API["main"].__globals__, hooks):
            for extra, engine, pin in [
                    ({"RUSTLE_ENGINE": "auto"}, "cranelift", NIGHTLY),
                    ({"RUSTLE_CLIF_ONLY": "1"}, "cranelift", NIGHTLY),
                    ({"RUSTLE_ENGINE": "auto", "RUSTLE_TOOLCHAIN": "custom"}, "cranelift", "custom"),
                    ({"RUSTLE_ENGINE": "direct"}, "direct", None),
                    ({"RUSTLE_OHM_MIR": "1"}, None, None), ({}, None, None)]:
                with patch.dict(os.environ, {**base, **extra}, clear=True):
                    API["main"](["rustle", "doctor"])
                    self.assertEqual(seen[-1].get("RUSTLE_ENGINE"), engine)
                    self.assertEqual(seen[-1].get("RUSTLE_TOOLCHAIN"), pin)

    def test_host_tools_unchanged(self):
        for flags in (["--crate-name", "build_script_build", "--crate-type", "bin"],
                      ["--crate-name", "derive", "--crate-type", "proc-macro"],
                      ["--target", TRIPLE, "--crate-name", "___", "--print=file-names"]):
            self.assertEqual(self.launch(flags), flags)

    def test_target(self):
        for kind in ("bin", "lib", "rlib"):
            flags = ["--crate-name", "target", "--target", TRIPLE, "--crate-type", kind]
            generated = self.launch(flags)
            self.assertEqual(generated[:len(flags)], flags)
            self.assertIn("-Zcodegen-backend=backend.so", generated)
            self.assertIn("-Zalways-encode-mir", generated)
            self.assertIn("-Cpanic=abort", generated)

    def test_bridge_rejects_target_library(self):
        with self.assertRaisesRegex(API["Error"], "single target binary"):
            self.launch(["--crate-name", "x", "--target", TRIPLE, "--crate-type", "lib"],
                        RUSTLE_OHM_MIR="1")

    def test_invalid_profiles_targets_and_wrapper_conflicts(self):
        for flags, env in [(["--release"], {"RUSTLE_MODE": "daemon"}), (["--profile=bench"], {}),
                           (["--target=wasm32-unknown-unknown"], {}),
                           (["--tests"], {}), ([], {"RUSTC_WRAPPER": "other"})]:
            with self.subTest(flags=flags), self.assertRaises(API["Error"]):
                API["plan"]("build", flags, dict(env, RUSTLE_ENGINE="direct"))

    def test_version_mismatch_rejected_before_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "bad.so"
            plugin.write_bytes(API["MARKER"] + b"wrong\n\0")
            with patch.dict(API["configure"].__globals__,
                            {"output": lambda *a, **kw: "host: " + TRIPLE}):
                with self.assertRaisesRegex(API["Error"], "mismatch"):
                    API["configure"]({"RUSTLE_BACKEND": str(plugin)})

    def test_unstable_and_config_groups_are_independent(self):
        prefix = ["-Z", "unstable-options", "--config=build.jobs=1", "-Zhint-msrv"]
        for inner in (["-Z", "fine-grain-locking"], ["-vZfine-grain-locking"]):
            args = [*prefix, "build", *inner]
            API["cargo_globals"](args)
            self.assertEqual(args, ["build", prefix[2], *inner])
        args = [*prefix, "run", "--config=build.jobs=2", "input", "-Zfoo"]
        API["cargo_globals"](args)
        self.assertEqual(args, ["run", *prefix[:2], prefix[3], "--config=build.jobs=2", "input", "-Zfoo"])

    def test_inner_config_replaces_outer_group(self):
        prefix = ["--config", "missing.toml", "--offline", "--config=build.jobs=1"]
        for command in ("run", "metadata", "build", "rustdoc"):
            args = [*prefix, command, "--config", "inner.toml", "--", "--config=child"]
            API["cargo_globals"](args)
            self.assertEqual(args, [command, "--offline", "--config", "inner.toml", "--", "--config=child"])
        for command in ("run", "rustc", "rustdoc"):
            args = [*prefix, command, "input", "--config=child"]
            API["cargo_globals"](args)
            self.assertEqual(args, [command, *prefix, "input", "--config=child"])

    def test_global_config_snapshot_and_child_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build = root / "build options.toml"
            build.write_text("[build]\njobs=1\n")
            runner = root / "runner.toml"
            runner.write_text("[profile.default]\nretries=0\n")
            child = ["--config", str(root / "missing.toml"), "--config=child", "--help"]
            for command in (["run", "input"], ["run", "--"], ["nextest", "-P", "default",
                            "--config-file", str(runner), "list", "--"]):
                with self.subTest(command=command[0]):
                    args = ["--config", str(build), "--config=build.jobs=2", *command, *child]
                    API["cargo_globals"](args)
                    flags, tail = API["split_arguments"](args[0], args[1:])
                    expanded = API["expand_config_files"](flags, False)
                    self.assertEqual(list(API["option_values"](expanded, "--config")),
                                     ["build.jobs=1", "build.jobs=2"])
                    if args[0] == "nextest":
                        self.assertEqual(API["option"](expanded, "--config-file"), str(runner))
                    self.assertEqual(tail, ["--", *(["input"] if "input" in command else []), *child])

    def test_remap_path_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ci.toml"
            for key in ("build.rustflags", "build.rustdocflags", f"target.{TRIPLE}.rustflags"):
                for flags in ("--remap-path-prefix=src=crate --remap-path-scope=diagnostics,macro",
                              ["--remap-path-prefix", "source dir=docs"], ["--remap-path-prefix=src="]):
                    setting = key + "=" + json.dumps(flags)
                    path.write_text(setting)
                    self.assertEqual(API["expand_config_files"](["--config", str(path)], False),
                                     ["--config=" + setting])
                for bad in (["--remap-path-prefix=src"], ["--remap-path-prefix", "@file=src"],
                            ["--remap-path-prefix", "-Zcodegen-backend=other"],
                            ["--remap-path-scope=macro,"], ["--remap-path-scope", "unknown"]):
                    self.assertFalse(API["inline_config_allowed"](key + "=" + json.dumps(bad)))

    def test_lint_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ci.toml"
            for key in ("build.rustflags", "build.rustdocflags", f"target.{TRIPLE}.rustflags"):
                for flags in ("-Dwarnings -W rust-2018-idioms --cfg ci",
                              "-Dwarnings --cap-lints warn", ["--cap-lints=allow"],
                              ["-F", "unsafe_code", "--deny=rustdoc::broken_intra_doc_links"],
                              ["--force-warn", "clippy::pedantic", "-Aunused"]):
                    setting = key + "=" + json.dumps(flags)
                    path.write_text(setting)
                    self.assertTrue(API["inline_config_allowed"](setting))
                    self.assertEqual(API["expand_config_files"](["--config", str(path)], False),
                                     ["--config=" + setting])
                for bad in (["--cap-lints"], ["--cap-lints=force-warn"], ["--cap-lints", "@file"],
                            ["-Whelp"], ["-D"], ["-A", "@file"], ["--warn", "clippy::"],
                            ["--deny", "-Zcodegen-backend=other"], ["--allow=warnings\x1f-Zbad"]):
                    self.assertFalse(API["inline_config_allowed"](key + "=" + json.dumps(bad)))

    def test_feature_unification_modes(self):
        key = "resolver.feature-unification="
        for mode in ('"workspace"', '"selected"', '"package"'):
            self.assertTrue(API["inline_config_allowed"](key + mode))
        for invalid in ('"all"', "true", '["workspace"]'):
            self.assertFalse(API["inline_config_allowed"](key + invalid))

    def test_version_resolution_policy(self):
        key = "resolver.incompatible-rust-versions"
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "policy.toml"
            for value in ("allow", "fallback"):
                config.write_text(f'[resolver]\nincompatible-rust-versions="{value}"\n')
                self.assertEqual(API["expand_config_files"](["--config", str(config)]),
                                 [f'--config={key}="{value}"'])
            for value in ('"deny"', "true", '["fallback"]', '"fallback"\nterm.quiet=true'):
                self.assertFalse(API["inline_config_allowed"](key + "=" + value))

    def test_cfg_rustflags(self):
        options = ["--cfg", 'flavor="some value"', "--check-cfg", 'cfg(flavor, values("some value"))']
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "app.toml"
            file.write_text("[build]\nrustflags=" + json.dumps(options) + "\n")
            direct = '--config=build.rustflags="--cfg probe --check-cfg=cfg(probe)"'
            API["check_inline_configs"]([direct])
            expanded = API["expand_config_files"]([direct, "--config", str(file)], False)
            self.assertEqual(expanded, [direct, "--config=build.rustflags=" + json.dumps(options)])
            for bad in (["--cfg"], ["--cfg", "@args"], ["--cfg", "ok", "-Clto"],
                        ["--cfg=ok", "-Zcodegen-backend=other"], ["--cfg", "x\x1f-Zbad"],
                        ["--check-cfg", "-Cpanic=abort"], [1]):
                file.write_text("build.rustflags=" + json.dumps(bad))
                with self.subTest(bad=bad), self.assertRaises(API["Error"]):
                    API["expand_config_files"](["--config", str(file)], False)

    def test_quoted_target_linkers(self):
        allowed = API["inline_config_allowed"]
        self.assertTrue(allowed("target.s390x-unknown-linux-gnu.linker='s390x-linux-gnu-gcc'"))
        self.assertFalse(allowed("target.s390x-unknown-linux-gnu.linker='riscv64-linux-gnu-gcc'"))
        for key in ("riscv64gc-unknown-linux-gnu", "'riscv64gc-unknown-linux-gnu'"):
            self.assertTrue(allowed(f"target.{key}.linker='riscv64-linux-gnu-gcc'"))
            self.assertFalse(allowed(f"target.{key}.linker='gcc'"))
        self.assertTrue(allowed(f"target.'{TRIPLE}'.linker='gcc'"))
        self.assertFalse(allowed(f"target.'{TRIPLE}'.linker='riscv64-linux-gnu-gcc'"))

    def test_target_predicate_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "targets.toml"
            for expr in ("cfg(unix)", 'cfg(all(target_os = "linux", target_arch = "x86_64"))'):
                for field in ("rustflags", "rustdocflags"):
                    key = f"target.'{expr}'.{field}"
                    for flags in ("--cfg probe", ["--cfg", "probe"]):
                        setting = key + "=" + json.dumps(flags)
                        self.assertTrue(API["inline_config_allowed"](setting))
                        config.write_text(setting)
                        expanded = API["expand_config_files"](["--config", str(config)], False)
                        self.assertEqual(expanded, ["--config=target." + json.dumps(expr) +
                                                    "." + field + "=" + json.dumps(flags)])
                    for flags in (["@file"], ["--cfg=ok", "-Zcodegen-backend=other"]):
                        setting = key + "=" + json.dumps(flags)
                        self.assertFalse(API["inline_config_allowed"](setting))
                        config.write_text(setting)
                        with self.assertRaises(API["Error"]):
                            API["expand_config_files"](["--config", str(config)], False)
                self.assertTrue(API["inline_config_allowed"](f"target.'{expr}'.runner='program'"))

    def test_target_cfg_rustflags(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "targets.toml"
            for triple in (TRIPLE, *API["CROSS_LINKERS"]):
                for quoted in (f"'{triple}'", json.dumps(triple)):
                    key = f"target.{quoted}.rustflags"
                    self.assertTrue(API["inline_config_allowed"](key + '=["--cfg=probe"]'))
                    self.assertFalse(API["inline_config_allowed"](key + '=["-Zcodegen-backend=other"]'))
                key = f"target.{triple}.rustflags"
                for value in ("--cfg probe", ["--cfg", "probe", "--check-cfg=cfg(probe)"]):
                    assignment = key + "=" + json.dumps(value)
                    config.write_text(assignment)
                    self.assertEqual(API["expand_config_files"](["--config", str(config)], False),
                                     ["--config=" + assignment])
                for bad in (["--cfg", "@file"], ["--cfg=ok", "-Clto"], ["-Zcodegen-backend=other"],
                            ["--cfg", "ok\x1f-Zbad"], ["--check-cfg"]):
                    assignment = key + "=" + json.dumps(bad)
                    config.write_text(assignment)
                    self.assertFalse(API["inline_config_allowed"](assignment))
                    with self.assertRaises(API["Error"]):
                        API["expand_config_files"](["--config", str(config)], False)
            self.assertFalse(API["inline_config_allowed"]('target.unknown.rustflags=["--cfg=probe"]'))

    def test_cpu_and_stack_settings(self):
        allowed = API["inline_config_allowed"]
        for key in ("build.rustflags", "build.rustdocflags"):
            for flags in ("-Ctarget-cpu=native -C target-feature=+sse4.2,-avx",
                          "-Cforce-frame-pointers --codegen=force-unwind-tables=on",
                          ["--codegen", "force-frame-pointers=no", "-C", "force-unwind-tables"],
                          ["--codegen=target-cpu=x86-64-v3", "--codegen", "target-feature=+aes"]):
                self.assertTrue(allowed(key + "=" + json.dumps(flags)))
            for arg in ("target-cpu=help", "target-cpu=@file", "target-feature=avx",
                        "force-frame-pointers=bogus", "force-unwind-tables=",
                        "force-frame-pointers=yes -Clinker=other",
                        "target-feature=+sse2,", "target-feature=+sse2 -Clinker=other",
                        "codegen-backend=llvm", "linker=other"):
                self.assertFalse(allowed(key + "=" + json.dumps(["-C", arg])))

    def test_documentation_flags_are_rustdoc_only(self):
        allowed = API["inline_config_allowed"]
        for flags in (["--document-private-items", "--default-theme", "ayu"],
                      ["-Zunstable-options", "--document-hidden-items", "--sort-modules-by-appearance"],
                      "-Z unstable-options --display-doctest-warnings",
                      "--default-theme=dark --document-private-items", "--default-theme=light"):
            for key in ("build", "target.'cfg(unix)'"):
                self.assertTrue(allowed(key + ".rustdocflags=" + json.dumps(flags)))
                self.assertFalse(allowed(key + ".rustflags=" + json.dumps(flags)))
        for flags in (["--document-private-items=1"], ["--document-private-items", "--test-builder=other"],
                      ["-Zunstable-options", "--document-hidden-items=1"], ["-Z", "codegen-backend=llvm"],
                      ["-Zunstable-options", "--test-builder=other"], ["--default-theme"], ["--default-theme", "@file"]):
            self.assertFalse(allowed("build.rustdocflags=" + json.dumps(flags)))

    def test_doctest_args_only_for_rustdoc(self):
        allowed = API["inline_config_allowed"]
        for flags in (["--test-args", "--ignored"], "--test-args=--list",
                      ["-Zunstable-options", "--merge-doctests", "no", "--no-run"],
                      "-Zunstable-options --merge-doctests=auto --no-capture",
                      "-Zunstable-options --merge-doctests=yes"):
            for key in ("build", "target.'cfg(unix)'"):
                self.assertTrue(allowed(key + ".rustdocflags=" + json.dumps(flags)))
                self.assertFalse(allowed(key + ".rustflags=" + json.dumps(flags)))
        for flags in (["--test-args"], ["--test-args", "@file"], ["--test-args=@file"],
                      ["--merge-doctests"], ["--merge-doctests=always"], ["--no-run=true"],
                      ["--merge-doctests", "--test-builder=other"],
                      ["--test-args=--ignored", "--test-builder=other"]):
            self.assertFalse(allowed("build.rustdocflags=" + json.dumps(flags)))

    def test_runtime_environment(self):
        allowed = API["inline_config_allowed"]
        for setting in ('env.RUST_TEST_THREADS="2"', "env.RUST_TEST_THREADS.force=true",
                        "env.RAYON_NUM_THREADS='0'", "env.RAYON_NUM_THREADS.value='2'", "env.RAYON_NUM_THREADS.force=true",
                        "env.QUICKCHECK_TESTS.value='5'", "env.QUICKCHECK_MAX_TESTS='10'",
                        "env.QUICKCHECK_MIN_TESTS_PASSED='0'", "env.QUICKCHECK_GENERATOR_SIZE.force=true",
                        "env.TERM='xterm-256color'", "env.COLORTERM='24bit'",
                        "env.NO_COLOR='1'", "env.CLICOLOR.force=false", "env.CLICOLOR_FORCE.value=''",
                        "env.RUST_TEST_NOCAPTURE.value='1'", "env.RUST_BACKTRACE='full'",
                        "env.RUST_LIB_BACKTRACE='0'"):
            self.assertTrue(allowed(setting))
        for setting in ("env.NO_COLOR='full'", "env.RUST_TEST_THREADS='0'", "env.RUST_TEST_THREADS=2",
                        "env.RAYON_NUM_THREADS=2", "env.RAYON_NUM_THREADS=''", "env.RAYON_NUM_THREADS='-1'",
                        "env.RAYON_NUM_THREADS='18446744073709551616'", "env.RAYON_NUM_THREADS.relative=true",
                        "env.QUICKCHECK_TESTS='-1'", "env.QUICKCHECK_TESTS=5", "env.QUICKCHECK_OTHER.force=true",
                        "env.TERM='../term'", "env.COLORTERM='full'",
                        "env.RUST_BACKTRACE.relative=true", "env.RUST_TEST_NOCAPTURE='full'",
                        "env.RUSTC.force=true", "env.RUSTFLAGS='1'", "env.RUSTLE_BACKEND.value='1'",
                        "env.RUST_BACKTRACE='1'\nenv.RUSTC='1'"):
            self.assertFalse(allowed(setting))

    def test_standard_library_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "stdlib.toml"
            for field in ("build-std", "build-std-features"):
                for value in ([], ["core", "alloc"], ["compiler-builtins-mem"]):
                    assignment = "unstable." + field + "=" + json.dumps(value)
                    config.write_text(assignment)
                    self.assertEqual(API["expand_config_files"](["--config", str(config)], False),
                                     ["--config=" + assignment])
                for bad in ("true", "'core'", "[1]", "['']", "['--cfg=bad']"):
                    self.assertFalse(API["inline_config_allowed"]("unstable." + field + "=" + bad))

    def test_docsrs_flag_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "docs.toml"
            for key in ("build.rustdocflags", f"target.{TRIPLE}.rustdocflags"):
                for flags in ("--cfg=docsrs", ["--cfg", "docsrs", "--check-cfg", "cfg(docsrs)"]):
                    assignment = key + "=" + json.dumps(flags)
                    config.write_text(assignment)
                    self.assertEqual(API["expand_config_files"](["--config", str(config)], False),
                                     ["--config=" + assignment])
                for bad in ("-Zcodegen-backend=other", "--test-builder=other", "@file"):
                    setting = key + "=" + json.dumps(["--cfg=docsrs", bad])
                    self.assertFalse(API["inline_config_allowed"](setting))
                    config.write_text(setting)
                    with self.assertRaises(API["Error"]):
                        API["expand_config_files"](["--config", str(config)], False)
            self.assertFalse(API["inline_config_allowed"]('target.other.rustdocflags=["--cfg=docsrs"]'))

    def test_auto_manifest_permissions_and_lint_settings(self):
        permissions = ["--config=unstable . profile-rustflags=true", "--config=unstable.bindeps=true"]
        lint = '--config=build.rustflags=["-Dwarnings"]'
        directory = '--config=build.target-dir="other"'
        probes = []

        def metadata(*args, **kwargs):
            probes.append([a for a in args if a.startswith("--config=")])
            base = "other" if directory in args else "target"
            return json.dumps({"workspace_root": ".", "packages": [], "target_directory": base})

        mocked = {"configure": lambda env: "key", "output": metadata}
        with patch.dict(API["plan"].__globals__, mocked):
            for command in ("build", "run", "watch"):
                for extra in ([], [lint, directory]):
                    with self.subTest(command=command, extra=extra):
                        probes.clear()
                        flags = [*permissions, *extra]
                        env = dict(RUSTLE_ENGINE="auto", RUSTLE_CLIF_PANIC="unwind", RUSTFLAGS="")
                        cmd, _, target = API["plan"](command, [*flags, "--", "--config=child"], env)
                        self.assertEqual(probes, [permissions, flags] if extra else [permissions])
                        self.assertEqual(target, Path("other" if extra else "target"))
                        self.assertEqual(lint in cmd, bool(extra))
                        self.assertEqual(cmd[-2:], ["--", "--config=child"])
            probes.clear()
            with self.assertRaisesRegex(API["Error"], "unsupported inline --config"):
                API["plan"]("watch", ["--config=unstable.bindeps=invalid"], {"RUSTLE_ENGINE": "auto"})
            self.assertEqual(probes, [])

    def test_explicit_hosted_config_still_reaches_cargo(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "extra.toml"
            config.write_text('[build]\nrustflags=["-C", "debuginfo=1"]\n')
            args = ["--target", TRIPLE, f"--config={config}", "--", "--config=app"]
            def metadata(*args, **kwargs):
                self.assertIn(f"--config={config}", args)
                return json.dumps({"workspace_root": tmp, "target_directory": tmp})

            mocked = {"configure": lambda env: "key", "output": metadata}
            with patch.dict(API["plan"].__globals__, mocked), patch("sys.stderr"):
                cmd, _, _ = API["plan"]("run", args, {"RUSTLE_ENGINE": "hosted"})
                self.assertIn(f"--config={config}", cmd)
                self.assertEqual(cmd[-2:], ["--", "--config=app"])
                # The same file is validated and expanded for auto and Cranelift.
                self.assertEqual(API["expand_config_files"]([f"--config={config}"]),
                                 ['--config=build.rustflags=["-C", "debuginfo=1"]'])
                for flags in (["-C", "debuginfo=3"], ["-Clto"]):
                    config.write_text("[build]\nrustflags=" + json.dumps(flags) + "\n")
                    for engine in ("auto", "cranelift"):
                        with self.assertRaisesRegex(API["Error"], "unsupported inline --config"):
                            API["plan"]("run", args, {"RUSTLE_ENGINE": engine})

    def test_config_file_directories_and_manifest_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "profiles" / "ci.toml"
            config.parent.mkdir()
            manifest = root / "project" / "member" / "Cargo.toml"
            inline = "--config=build.build-dir='caller dir'"
            for directory in ("{workspace-root}/cache", "{cargo-cache-home}/cache/{workspace-path-hash}",
                              "cache/{workspace-path-hash}"):
                config.write_text(f'[build]\ntarget-dir="output"\nbuild-dir="{directory}"\n')
                expected = directory if directory.startswith("{") else str(root / directory)
                file_flags = ["--config=build.target-dir=" + json.dumps(str(root / "output")),
                              "--config=build.build-dir=" + json.dumps(expected)]
                for first in (True, False):
                    with self.subTest(directory=directory, file_first=first):
                        flags = ["--config", str(config)]
                        flags.insert(len(flags) if first else 0, inline)
                        before = ["--manifest-path", str(manifest)]
                        expanded = API["expand_config_files"](before + flags, False)
                        order = [*file_flags, inline] if first else [inline, *file_flags]
                        self.assertEqual(expanded, before + order)

    def test_explicit_config_file_with_equals(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "os=linux.toml"
            config.write_text("build.jobs=1")
            inline = "--config=build.target-dir='ci/out'"
            expand = API["expand_config_files"]
            predicate = """--config=target.'cfg(a/b)'.rustflags=["--cfg","demo"]"""
            self.assertEqual(expand([predicate]), [predicate])
            for flags in (["--config", str(config)], [f"--config={config}"]):
                self.assertEqual(expand([*flags, inline]), ["--config=build.jobs=1", inline])
            config.write_text('build.rustc-wrapper="other"')
            with self.assertRaisesRegex(API["Error"], "inline --config"):
                expand(["--config", str(config)])

    def test_dep_info_paths_are_forwarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "ci/options.toml"
            config.parent.mkdir()
            config.write_text('[build]\ndep-info-basedir="project root"\n')
            expanded = API["expand_config_files"](["--config", str(config)])
            key = "build.dep-info-basedir"
            self.assertEqual(expanded, ["--config=" + key + "=" + json.dumps(str(Path(tmp) / "project root"))])
            self.assertFalse(API["directory_assignment"](expanded[0][len("--config="):]))
            for bad in ('""', '["."]', "true"):
                self.assertFalse(API["inline_config_allowed"](key + "=" + bad))

    def test_cargo_options_stop_before_child_arguments(self):
        # Only verify routing. Cargo, rustc or the test runner validates its own arguments.
        child = ["--", "--target-dir", "child", "--artifact-dir=child", "--config",
                 "build.rustc-wrapper='other'", "--config=build.target-dir='child'",
                 "--target-dir=child", "--artifact-dir", "child", "--help"]
        prefix = ["--target", TRIPLE, "--target-dir", "caller", "--config", "build.jobs=1",
                  "--config=build.build-dir='intermediate'"]

        def metadata(*args, env, cwd):
            self.assertEqual(env["CARGO_TARGET_DIR"], "caller")
            self.assertEqual([a for a in args if a.startswith("--config=")],
                             ["--config=build.jobs=1", "--config=build.build-dir='intermediate'"])
            return json.dumps({"workspace_root": ".", "target_directory": "caller",
                               "build_directory": "intermediate"})

        mocked = {"configure": lambda env: "key", "output": metadata}
        for command in ("test", "bench", "rustc", "nextest run", "nextest r", "nextest list"):
            action, *sub = command.split()
            env = dict(CARGO="cargo", RUSTLE_ENGINE="cranelift", RUSTLE_CLIF_PANIC="abort", RUSTFLAGS="")
            with self.subTest(command=command), patch.dict(API["plan"].__globals__, mocked), \
                    patch("shutil.which", return_value="cargo-nextest"):
                cmd, _, _ = API["plan"](action, [*sub, *prefix, *child], env)
                split = cmd.index("--")
                self.assertEqual(cmd[split:], child)
                self.assertNotIn("--config=build.build-dir='intermediate'", cmd[:split])
                if action == "nextest":
                    self.assertNotIn("--target-dir", cmd[:split])
                    target, build = env["CARGO_TARGET_DIR"], env["CARGO_BUILD_BUILD_DIR"]
                else:
                    self.assertNotIn("CARGO_TARGET_DIR", env)
                    self.assertNotIn("CARGO_BUILD_BUILD_DIR", env)
                    target = cmd[cmd[:split].index("--target-dir") + 1]
                    build, = [json.loads(arg.split("=", 2)[2]) for arg in cmd[:split]
                              if arg.startswith("--config=build.build-dir=")]
                self.assertTrue(Path(target).is_relative_to(Path("caller/rustle").resolve()))
                self.assertTrue(Path(build).is_relative_to(Path("intermediate/rustle").resolve()))

    def test_directory_precedes_project_selection(self):
        class Forwarded(Exception):
            pass

        with patch("os.chdir") as change, patch("os.execvpe", side_effect=Forwarded) as launch, \
                patch.dict(os.environ, {"CARGO": "cargo"}, clear=True):
            for directory in (["-C", "my project"], ["-C=my project"], ["-Cmy project"]):
                with self.assertRaises(Forwarded):
                    API["main"](["rustle", "--offline", *directory, "metadata",
                                 "--manifest-path", "member/Cargo.toml", "-Zunstable-options"])
                change.assert_called_once_with("my project")
                change.reset_mock()
                self.assertEqual(launch.call_args.args[1], [
                    "cargo", "metadata", "--offline", "--manifest-path",
                    "member/Cargo.toml", "-Zunstable-options"])
            for flags in (["-C", "project", "r", "input", "-Zunstable-options"],
                          ["-C", "project", "rustc", "--", "-Zunstable-options"],
                          ["-C", "project", "-Cother", "build", "-Zunstable-options"],
                          ["-C"], ["-C="]):
                with self.subTest(flags=flags), self.assertRaises(API["Error"]):
                    API["main"](["rustle", *flags])
                change.assert_not_called()

    def test_implicit_compiler_argument_boundary(self):
        for action, options in (("rustc", ["--print", "cfg", "--crate-type", "lib"]),
                                ("rustdoc", ["--output-format", "html"])):
            flags = ["-m", "member/Cargo.toml", "--test", "unit", "--target-dir", "out", *options]
            child = ["input", "--help", "--config", "missing.toml", "--target-dir", "child", "--"]
            for sep in ([], ["--"]):
                args = [*flags, *sep, *child]
                self.assertEqual(API["split_arguments"](action, args), (flags, ["--", *child]))
                with self.assertRaisesRegex(API["Error"], "requires -Zunstable-options"):
                    API["main"](["rustle", "-C.", action, *flags, *sep, "input", "-Zunstable-options"])

    def test_clustered_directory_and_unstable_options(self):
        args = ["-C.", "-qZunstable-options", "locate-project"]
        self.assertEqual(API["cargo_globals"](args), ".")
        self.assertEqual(args, ["locate-project", "-q", "-Zunstable-options"])
        args = ["-vvC=project", "-Zunstable-options", "r", "--", "-qCchild"]
        self.assertEqual(API["cargo_globals"](args), "project")
        self.assertEqual(args, ["r", "-vv", "-Zunstable-options", "--", "-qCchild"])
        args = ["-vZ", "bindeps", "nextest", "run"]
        API["cargo_globals"](args)
        self.assertEqual(args, ["nextest", "run", "--cargo-verbose", "-Z", "bindeps"])

    def test_change_directory_alias_order(self):
        class Forwarded(Exception):
            pass

        with patch("os.chdir") as change, patch("os.execvpe", side_effect=Forwarded):
            for alias, action in zip(("b", "c", "d", "r", "t", "rm"),
                                     ("build", "check", "doc", "run", "test", "remove")):
                with self.subTest(alias=alias):
                    args = ["rustle", "-C.", "--offline"]
                    tail = ["--manifest-path", "member/Cargo.toml", "-Zunstable-options", "--help"]
                    with self.assertRaisesRegex(API["Error"], "requires -Zunstable-options"):
                        API["main"]([*args, alias, *tail])
                    change.assert_not_called()
                    for flags in ([action, *tail], ["-Z", "unstable-options", alias, "--help"]):
                        with self.assertRaises(Forwarded):
                            API["main"]([*args, *flags])
                        change.assert_called_once_with(".")
                        change.reset_mock()

    def test_direct_script_arguments(self):
        for path in ("my script.rs", "./tool", "dir.with.dots/file"):
            for prefix in (["-Zscript"], ["-Z", "script"], ["--config", "unstable.script=true"], []):
                tail = ["--help", "--", "--config", "child", "-Zscript"]
                args = [*prefix, path, *tail]
                API["cargo_globals"](args)
                self.assertEqual(args, ["run", *prefix, "--manifest-path=" + path, "--", *tail])
        for path in ("./Cargo.toml", "dir/", "./tool.txt"):
            with self.assertRaises(API["Error"]):
                API["cargo_globals"](["-Zscript", path])

    def test_alias_before_script(self):
        aliases = {"demo.rs": "test --help", "bad.rs": "metadata", "nested.rs": "missing.rs"}
        result = subprocess.CompletedProcess([], 0, json.dumps({"alias": aliases}))
        with patch("subprocess.run", return_value=result) as query:
            args = ["--offline", "demo.rs", "--locked"]
            API["cargo_globals"](args)
            self.assertIn('--config=alias.""=""', query.call_args.args[0])
            self.assertEqual(args, ["test", "--offline", "--help", "--locked"])
            for name in ("bad.rs", "nested.rs"):
                with self.assertRaises(API["Error"]):
                    API["cargo_globals"](["-Zscript", name])
        absent = subprocess.CompletedProcess([], 0, json.dumps({"alias": {"": ""}}))
        for reply in (result, absent):
            with patch("subprocess.run", return_value=reply):
                args = ["-Zscript", "plain.rs", "--help"]
                API["cargo_globals"](args)
                self.assertEqual(args, ["run", "-Zscript", "--manifest-path=plain.rs", "--", "--help"])
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 101, b"", b"error")):
            with self.assertRaises(API["Error"]):
                API["cargo_globals"](["-Zscript", "demo.rs"])

    def test_build_aliases_stay_in_rustle(self):
        aliases = {"unit": ["t", "--manifest-path", "some app/Cargo.toml"],
                   "demo.rs": "start", "missing-script": "unknown.rs",
                   "ci.test": "unit --locked", "ci..test": "run", "ci.-test": "run",
                   "ci": "unit --locked", "start": ["run", "--", "--frozen", "some text"],
                   "outer": "--offline start trailing", "short": "--locked r -- fixed",
                   "compact": "-qZunstable-options test --lib",
                   "split": ["-vvZ", "unstable-options", "test", "--lib"],
                   "chained": "--config build.jobs=1 split", "malformed": "-qZ -- test",
                   "configured": ["--config", "profile.dev.debug=true", "--color", "never", "-Zscript", "run"],
                   "lint": "clippy", "repair": "lint --fix", "info-doc": "rustdoc --lib",
                   "bad": ["--config", "--", "run"], "bad-color": "--color=other test",
                   "loop": "again", "again": "loop", "tool": "+nightly test",
                   "edit": "fix --allow-no-vcs", "foreign": "!other", "empty": []}

        def query(argv, *, capture_output, cwd):
            if argv[1] == '--config=alias.""=""':
                self.assertEqual(argv[-1], "alias")
                argv = [argv[0], *argv[2:]]
            self.assertEqual(argv[:-1], ["cargo", "config", "get", "-Zunstable-options",
                                         "--offline", "--format=json"])
            if argv[-1] == "alias":
                return subprocess.CompletedProcess(argv, 0, json.dumps({"alias": aliases}))
            key = argv[-1].removeprefix("alias.")
            self.assertTrue(capture_output)
            self.assertEqual(cwd, "project")
            return subprocess.CompletedProcess(argv, int(key not in aliases),
                                               json.dumps({"alias": {key: aliases.get(key)}}))

        with patch.dict(os.environ, {"CARGO": "cargo"}, clear=True), patch("subprocess.run", query):
            args = ["-Cproject", "-Zunstable-options", "--offline", "ci", "--frozen", "--", "-q"]
            self.assertEqual(API["cargo_globals"](args), "project")
            self.assertEqual(args, ["t", "-Zunstable-options", "--offline", "--manifest-path",
                                    "some app/Cargo.toml", "--locked", "--frozen", "--", "-q"])
            args = ["-Cproject", "-Zunstable-options", "start", "--locked"]
            API["cargo_globals"](args)
            self.assertEqual(args, ["run", "-Zunstable-options", "--", "--frozen", "some text", "--locked"])
            self.assertEqual(API["build_alias"]("outer", "project"),
                             ["run", "--", "--frozen", "some text", "trailing"])
            self.assertEqual(API["build_alias"]("short", "project"), ["r", "--", "fixed"])
            self.assertEqual(API["build_alias"]("compact", "project"), ["test", "-qZunstable-options", "--lib"])
            self.assertEqual(API["build_alias"]("chained", "project"), ["test", "-vvZ", "unstable-options", "--lib"])
            with self.assertRaises(API["Error"]):
                API["build_alias"]("malformed", "project")
            self.assertEqual(API["build_alias"]("configured", "project"),
                             ["run", "--config", "profile.dev.debug=true", "--color", "never", "-Zscript"])
            for args in (["repair"], ["lint", "--fix"]):
                with self.assertRaisesRegex(API["Error"], "clippy --fix directly"):
                    API["cargo_globals"](["-Cproject", "-Zunstable-options", *args])
            self.assertEqual(API["build_alias"]("info-doc", "project"), ["rustdoc", "--lib"])
            self.assertEqual(API["build_alias"]("ci.test", "project"), API["build_alias"]("ci", "project"))
            self.assertEqual(API["build_alias"]("demo.rs", "project"), API["build_alias"]("start", "project"))
            args = ["-Cproject", "-Zunstable-options", "-Zscript", "standalone.rs", "--", "--help"]
            API["cargo_globals"](args)
            self.assertEqual(args, ["run", "-Zunstable-options", "-Zscript", "--manifest-path=standalone.rs",
                                    "--", "--", "--help"])
            with self.assertRaises(API["Error"]):
                API["build_alias"]("missing-script", "project")
            for name in ("missing", "loop", "tool", "edit", "foreign", "empty", "bad", "bad-color",
                         "ci..test", "ci.-test"):
                with self.subTest(name=name), self.assertRaises(API["Error"]):
                    API["cargo_globals"](["-Cproject", "-Zunstable-options", name])

    def test_clustered_help_before_planning(self):
        class Forwarded(Exception):
            pass

        with patch("os.execvpe", side_effect=Forwarded) as launch, \
                patch.dict(os.environ, {"CARGO": "cargo"}, clear=True):
            for option in ("-vh", "-vvh", "-qh"):
                with self.assertRaises(Forwarded):
                    API["main"](["rustle", "--offline", "b", "--manifest-path", "app/Cargo.toml", option])
                self.assertEqual(launch.call_args.args[1], ["cargo", "build", option])
                self.assertEqual(API["split_arguments"]("run", ["arg", option]), ([], ["--", "arg", option]))

    def test_short_alias_queries_require_success(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"CARGO_HOME": tmp}, clear=True):
            Path(tmp, "config.toml").touch()
            missing = subprocess.CompletedProcess([], 0, b'{"alias":{"":""}}')
            with patch("subprocess.run", return_value=missing) as query:
                self.assertEqual(API["build_alias"]("rm", tmp), ["rm"])
                self.assertEqual(query.call_args.args[0][-1], "alias")
                self.assertIn('--config=alias.""=""', query.call_args.args[0])
                with patch.dict(os.environ, {"CARGO_ALIAS_RM": "build"}):
                    with self.assertRaisesRegex(API["Error"], "could not determine Cargo alias"):
                        API["build_alias"]("rm", tmp)
                    self.assertEqual(query.call_args.args[0][-1], "alias.rm")
            failed = subprocess.CompletedProcess([], 101, b"", b"error: config value `alias.rm` is not set")
            with patch("subprocess.run", return_value=failed):
                with self.assertRaisesRegex(API["Error"], "could not determine Cargo alias"):
                    API["build_alias"]("rm", tmp)

    def test_failed_alias_query_never_removes_dependencies(self):
        with patch.dict(os.environ, {"CARGO_ALIAS_RM": "check"}), \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([], 101, b"", b"error")), \
                patch("os.execvpe") as launch:
            with self.assertRaisesRegex(API["Error"], "could not determine Cargo alias"):
                API["main"](["rustle", "rm", "dependency"])
            launch.assert_not_called()

    def test_global_options_precede_project_commands(self):
        class Forwarded(Exception):
            pass

        with patch.dict(os.environ, {"CARGO": "cargo"}, clear=True), \
                patch("os.execvpe", side_effect=Forwarded) as launch:
            for action in ("fetch", "metadata", "tree", "vendor", "install", "rm", "uninstall"):
                with self.subTest(action=action):
                    flags = ["--offline", "--color", "never"]
                    tail = ["--list"] if action == "install" else []
                    with self.assertRaises(Forwarded):
                        API["main"](["rustle", *flags, action, *tail])
                    canonical = "remove" if action == "rm" else action
                    self.assertEqual(launch.call_args.args[1], ["cargo", canonical, *tail, *flags])

        for action in ("d", "build", "package", "report", "watch", "fix"):
            args = ["--config", "build.jobs=2", "--offline", action, "--", "-q"]
            API["cargo_globals"](args)
            self.assertEqual(args, [action, "--config", "build.jobs=2", "--offline", "--", "-q"])

    def test_run_arguments_and_target_directory(self):
        env = {"CARGO": "cargo", "RUSTLE_ENGINE": "direct"}
        mocked = {"configure": lambda env: "key",
                  "output": lambda *a, **kw: json.dumps({"workspace_root": ".", "target_directory": "target"})}
        args = ["--manifest-path", "app/Cargo.toml", "--target-dir=other", "--", "--release", "two words"]
        with patch.dict(API["plan"].__globals__, mocked):
            cmd, _, _ = API["plan"]("run", args, env)
        self.assertEqual(cmd[-3:], args[-3:])
        self.assertEqual(cmd[:4], ["cargo", "run", "--manifest-path", "app/Cargo.toml"])
        self.assertEqual(Path(env["CARGO_TARGET_DIR"]), Path("other/rustle/key").resolve())


@unittest.skipUnless(REAL, "set RUSTLE_RATTLE and build the plugin for real Cargo tests")
class CargoIntegration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(os.environ)
        self.env["PATH"] = str(BIN) + os.pathsep + os.environ["PATH"]
        for var in ["CARGO_TARGET_DIR", "RUSTLE_TOOLCHAIN", "RUSTLE_OHM_MIR", "RUSTLE_MIR_OUT",
                    "RUSTLE_MODE", "RUSTLE_SOCKET", "RUSTC", "RUSTDOC", "RUSTC_WRAPPER"]:
            self.env.pop(var, None)

    def fixture(self, name):
        shutil.copytree(ROOT / "examples" / name, self.root, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("target"))

    def cargo(self, *args, expected=0, toolchain=NIGHTLY):
        process = subprocess.run(["cargo", "+" + toolchain, "rustle", *args],
                                 env=self.env, cwd=self.root, capture_output=True,
                                 text=True, timeout=60)
        errors = process.stderr.replace(str(self.root), "<workspace>")
        self.assertEqual(process.returncode, expected, "Cargo integration failed" if os.environ.get("CI") else errors)
        return process

    def test_doctor(self):
        self.assertIn("ELF execution: ok (42)", self.cargo("doctor").stdout)

    def check_python_dump(self, toolchain, count):
        self.env["RUSTLE_PYTHON"] = "1"
        for name in ("first.json", "second.json"):
            self.env["RUSTLE_MIR_OUT"] = name
            self.cargo("run", "--offline", toolchain=toolchain, expected=42)
            graph = json.loads((self.root / name).read_text())
            self.assertIn(graph["entry"], graph["functions"])
            self.assertEqual(len(graph["functions"]), count)

    def test_python_dump_workspace(self):
        self.fixture("workspace")
        self.check_python_dump(NIGHTLY, 3)

    @unittest.skipUnless(OHM, "Ohm required")
    def test_python_dump_ohm(self):
        self.fixture("ohm")
        self.env["RUSTLE_OHM_MIR"] = "1"
        self.check_python_dump("ohm", 2)

    def test_workspace(self):
        self.fixture("workspace")
        self.cargo("run", "--locked", "--", "--release", expected=42)
        # Require Cargo to reuse all target and host units when the input is identical.
        report = self.cargo("build", "--message-format=json")
        units = [u for u in map(json.loads, report.stdout.splitlines())
                 if u["reason"] == "compiler-artifact"]
        self.assertTrue({"demo", "middle", "leaf", "rustle_macro"} <= {u["target"]["name"] for u in units})
        self.assertTrue(all(u["fresh"] for u in units))
        app = self.root / "app/src/main.rs"
        app.write_text(app.read_text().replace("middle::dispatch", "1 ^ middle::dispatch"))
        report = self.cargo("run", "--message-format=json", expected=43)
        units = {u["target"]["name"]: u["fresh"] for u in map(json.loads, report.stdout.splitlines())
                 if u["reason"] == "compiler-artifact"}
        self.assertTrue(units["leaf"] and units["middle"])
        self.assertFalse(units["demo"])
        self.cargo("run", "--features", "alternate", expected=41)
        leaf = self.root / "leaf/src/lib.rs"
        original = leaf.read_text()
        leaf.write_text(original.replace("else { 3 }", "else { 7 }"))
        self.cargo("run", expected=47)
        self.cargo("run", "--target-dir", "clean", expected=47)
        leaf.write_text(original.replace("type Byte = u8", "type Byte = bool"))
        self.cargo("build", expected=101)
        leaf.write_text(original.replace("choose", "removed"))
        self.cargo("build", expected=101)
        leaf.write_text(original)
        self.cargo("run", expected=43)

    def test_cross_crate_edits_against_clean_builds(self):
        self.fixture("workspace")
        self.env.update(RUSTLE_MODE="daemon", RUSTLE_TRACE="1",
                        RUSTLE_SOCKET=str(self.root / "ipc" / "d"))
        self.cargo("run", expected=42)
        self.addCleanup(self.cargo, "daemon", "stop")
        leaf = self.root / "leaf/src/lib.rs"
        middle = self.root / "lib/src/lib.rs"

        def compare(tag, expected, *flags):
            self.cargo("run", *flags, expected=expected)
            self.env["RUSTLE_MODE"] = "oneshot"
            self.cargo("run", "--target-dir", "clean-" + tag, *flags, expected=expected)
            self.env["RUSTLE_MODE"] = "daemon"

        compare("feature", 40, "--features", "alternate")
        leaf.write_text("#![no_std]\npub type Byte = bool;\n"
                        "pub fn choose(x: Byte) -> Byte { !x }\n")
        middle.write_text("#![no_std]\npub fn dispatch(x: u8) -> u8 { "
                          "if leaf::choose(x > 9) { 1 } else { 7 } }\n")
        compare("signature", 7)
        middle.write_text("#![no_std]\npub fn dispatch(x: u8) -> u8 { x }\n")
        leaf.write_text("#![no_std]\n")
        compare("removed", 41)

    def graph_stats(self, report):
        # Hosted dependency traces can precede the executable's graph.
        rows = [json.loads(line[len("rustle: "):]) for line in report.stderr.splitlines()
                if line.startswith("rustle: {")]
        graphs = [row for row in rows if "sent" in row]
        self.assertEqual(len(graphs), 1)
        return graphs[0]

    def test_daemon_leaf_edit(self):
        self.fixture("workspace")
        self.env.update(RUSTLE_MODE="daemon", RUSTLE_TRACE="1",
                        RUSTLE_SOCKET=str(self.root / "socket" / "daemon.sock"))
        self.cargo("daemon", "start")
        self.addCleanup(self.cargo, "daemon", "stop")
        self.cargo("run", expected=42)
        leaf = self.root / "leaf/src/lib.rs"
        leaf.write_text(leaf.read_text().replace("else { 3 }", "else { 7 }"))
        report = self.cargo("run", expected=46)
        stats = self.graph_stats(report)
        self.assertEqual((stats["sent"], stats["reused"]), (1, 2))
        self.assertEqual((stats["link"], stats["publish"]), ("incremental", "patch"))
        self.assertGreater(stats["patch_bytes"], 0)
        # Use only the private daemon started by this test.
        pid = json.loads(self.cargo("daemon", "status").stdout)["pid"]
        os.kill(pid, 9)
        leaf.write_text(leaf.read_text().replace("else { 7 }", "else { 3 }"))
        recovered = self.cargo("run", expected=42)
        stats = self.graph_stats(recovered)
        self.assertEqual((stats["sent"], stats["link"]), (3, "full"))

    @unittest.skipUnless(OHM, "Ohm required")
    def test_ohm_cargo_nightly_compiler(self):
        self.fixture("workspace")
        self.env["RUSTLE_TOOLCHAIN"] = NIGHTLY
        self.cargo("run", toolchain="ohm", expected=42)

    @unittest.skipUnless(OHM, "Ohm required")
    def test_ohm_text_bridge(self):
        self.fixture("ohm")
        self.env["RUSTLE_OHM_MIR"] = "1"
        self.cargo("doctor", toolchain="ohm")
        self.cargo("run", toolchain="ohm", expected=42)


if __name__ == "__main__":
    unittest.main()
