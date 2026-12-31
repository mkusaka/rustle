"""Cranelift isolation and Cargo coverage, including host tools and doctests."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

from test_hosted import ROOT, PLUGIN, CLI, NIGHTLY


class WorkspaceSelection(unittest.TestCase):
    def test_allowed_unstable_features(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for value in ("[]", "['trait_alias','bindeps']"):
            self.assertTrue(allowed("unstable.allow-features=" + value))
        for value in ("true", "'trait_alias'", "['trait_alias',1]", "['-Zbindeps']"):
            self.assertFalse(allowed("unstable.allow-features=" + value))

    def test_per_package_target_precedence(self):
        package = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["package_target"]
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "Cargo.toml"
            target = "aarch64-unknown-linux-gnu"
            args = ["-m", str(manifest)]
            for key, forced in (("default-target", False), ("forced-target", True)):
                text = f"cargo-features=['per-package-target']\n[package]\nname='app'\n{key}='{target}'\n"
                manifest.write_text(text)
                self.assertEqual(package(args, None, False), target)
                self.assertEqual(package(args, None, True), target if forced else None)
                for arg in ("--workspace", "--all", "-vpother", "--package=other"):
                    self.assertIsNone(package([*args, arg], None, False))
                manifest.write_text(text + "[workspace]\ndefault-members=['other']\n")
                self.assertIsNone(package(args, None, False))
                self.assertEqual(package([], manifest.parent, False), target)
                self.assertEqual(package([], manifest.parent, True), target if forced else None)

    def test_fix_graph_options(self):
        project = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["selection_graph_flags"]
        flags = "--allow-no-vcs -p guest@1 --features a --offline --broken-code --config net.offline=true"
        self.assertEqual(" ".join(project(flags.split())),
                         "-p guest@1 --features a --offline --config net.offline=true")

    def test_nextest_graph_options(self):
        project = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["selection_graph_flags"]
        flags = "-P ci run --locked -p guest@1 --features a -Zbindeps --offline --target=host-tuple -E all() --config net.offline=true"
        self.assertEqual(" ".join(project(flags.split())),
                         "--locked -p guest@1 --features a -Zbindeps --offline --target=host-tuple --config net.offline=true")

    def test_workspace_target_defaults(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        with tempfile.TemporaryDirectory() as tmp:
            target = "riscv64gc-unknown-linux-gnu"
            host = cli["TARGET"]
            manifest = Path(tmp) / "Cargo.toml"
            header = "cargo-features=['per-package-target']\n[package]\nname='guest'\n"
            manifest.write_text(header + f"default-target='{target}'\n")
            data = {"packages": [{"name": "guest", "id": "g", "manifest_path": str(manifest)},
                                 {"name": "host", "id": "h"}], "workspace_default_members": ["g"]}

            def platforms(*args, targets=(), action="build"):
                return cli["workspace_platforms"](action, args, {"CARGO": "/nonexistent"}, data, targets)

            self.assertEqual(platforms(), [target])
            self.assertEqual(platforms("--workspace"), sorted([host, target]))
            self.assertEqual(platforms("--workspace", "--exclude=host"), [target])
            self.assertEqual(platforms("-phost"), [host])
            self.assertEqual(platforms("-pgue*"), [target])
            self.assertEqual(platforms("--workspace", "--exclude=h[o]st"), [target])
            self.assertEqual(platforms("-p", "guest", targets=[host]), [])
            manifest.write_text(header + f"forced-target='{target}'\n")
            self.assertEqual(platforms("--package=guest", targets=[host]), [target])
            data["packages"][0]["version"] = "0.1.0"
            self.assertEqual(platforms("-p", "guest@0.1.0", "--bin", "guest"), [target])
            self.assertEqual(platforms("-pguest@0.1", "--bin=g*", targets=[host]), [target])
            self.assertEqual(platforms("-pg?est", "--bin=g*", targets=[host]), [target])
            self.assertEqual(platforms("-pgue*", "-pguest@0.1", "--bin=g*", targets=[host]), [target])
            self.assertEqual(platforms("--workspace", "--exclude=host", "--bin=g*", targets=[host]), [target])
            self.assertEqual(platforms("--example", "demo-*"), [target])
            self.assertEqual(platforms("--workspace", "--exclude=guest@0.1.0"), [host])
            self.assertEqual(platforms("-p", "guest@0.1"), [target])
            self.assertEqual(platforms("--workspace", "--exclude=guest:0"), [host])
            data["packages"].append(dict(data["packages"][0], name="guest2", id="g2"))
            self.assertEqual(platforms("-pgue*"), [target])
            self.assertEqual(platforms("-pgue*", "--bin=g*"), [target])
            self.assertEqual(platforms("--workspace", "--exclude=h*", "--bin=g*"), [target])
            data["packages"].pop()
            data["packages"][0]["targets"] = [{"kind": ["bin"], "name": "guest-app"},
                                               {"kind": ["example"], "name": "demo-board"}]
            data["packages"][1]["targets"] = [{"kind": ["bin"], "name": "host-tool"}]
            self.assertEqual(platforms("--workspace", "--bin=g*"), [target])
            self.assertEqual(platforms("--workspace", "--example=demo-*"), [target])
            self.assertEqual(platforms("--workspace", "--bin=h*"), [host])
            data["packages"][0]["targets"].extend([{"kind": ["rlib"], "name": "guest"},
                                                   {"kind": ["test"], "name": "verify"},
                                                   {"kind": ["bench"], "name": "measure"}])
            data["packages"][1]["targets"].append({"kind": ["custom-build"], "name": "build-script-build"})
            for flag in ("--test=ver*", "--bench=measure", "--lib", "--examples"):
                self.assertEqual(platforms("--workspace", flag), [target])
            self.assertEqual(platforms("--workspace", "--lib", "--bin=host-tool"), sorted([target, host]))
            self.assertEqual(platforms("--workspace", "--test=verify", "--tests"), sorted([target, host]))
            for item in data["packages"][1]["targets"]:
                item.update(test=False, doctest=False)
            self.assertEqual(platforms("--workspace", "--tests"), [target])
            self.assertEqual(platforms("--workspace", "--doc"), [target])
            self.assertEqual(platforms("--workspace", action="test"), [target])
            targets = data["packages"][1]["targets"]
            targets.append({"kind": ["rlib"], "name": "host", "doctest": False, "test": False})
            self.assertEqual(platforms("--workspace", action="test"), [target])
            self.assertEqual(platforms("--workspace", "--doc", action="test"), sorted([target, host]))
            targets[-1]["kind"] = ["cdylib"]
            self.assertEqual(platforms("--workspace", "--doc", action="test"), [target])
            targets[-1]["kind"] = ["example"]
            self.assertEqual(platforms("--workspace", action="test"), sorted([target, host]))
            targets.pop()
            self.assertEqual(platforms("--workspace", "--tests", "--bins"), sorted([target, host]))
            self.assertEqual(platforms("--workspace", "--all-targets"), sorted([target, host]))
            other = Path(tmp) / "host/Cargo.toml"
            other.parent.mkdir()
            other.write_text("[[bin]]\nname='host-tool'\nbench=false\n[lib]\nbench=false\n")
            data["packages"][1].update(manifest_path=str(other))
            data["packages"][1]["targets"].extend([{"kind": ["cdylib"], "name": "host"},
                                                   {"kind": ["test"], "name": "suite"}])
            self.assertEqual(platforms("--workspace", "--benches"), [target])
            self.assertEqual(platforms("--workspace", action="bench"), [target])
            self.assertEqual(platforms("--workspace", "--benches", "--test=suite"), sorted([target, host]))
            other.write_text(other.read_text() + "[[test]]\nname='suite'\nbench=true\n")
            self.assertEqual(platforms("--workspace", "--benches"), sorted([target, host]))
            pkgid = "path+file:///example/guest#0.1.0"
            data["packages"][0]["id"] = pkgid
            self.assertEqual(platforms("--package=" + pkgid), [target])
            for spec in ("file:///example/guest", "path+file:///example/guest#0.1",
                         "file:///example/guest#guest:0"):
                self.assertEqual(platforms("-p", spec), [target])
            data["packages"][0]["id"] = "path+file:///example/tool#guest@0.1.0"
            self.assertEqual(platforms("-p", "file:///example/tool#guest@0.1"), [target])
            for spec in ("file:///example/tool", "file:///example/tool#0.1", "file:///example/tool#guest@0.10"):
                self.assertEqual(platforms("-p", spec), [])
            self.assertEqual(platforms("--workspace", "--exclude", "guest:0.1.0"), [host])
            data["packages"][0]["version"] = "1.23.4+build.1"
            for spec in ("1", "1.23", "1.23.4", "1.23.4+build.1"):
                self.assertEqual(platforms("-p", "guest@" + spec), [target])
            data["packages"][0]["version"] = "1.23.4-beta.5+build.1"
            self.assertEqual(platforms("-p", "guest@1.23.4-beta.5"), [target])

    def test_workspace_platform_feature_gates(self):
        platforms = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["workspace_platforms"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Cargo.toml"
            path.write_text("cargo-features=['per-package-target']\n[package]\nname='board'\n"
                            "forced-target='wasm32-unknown-unknown'\n")
            board = dict(id="b", name="board", dependencies=[], manifest_path=str(path),
                         features={"full": ["boot"], "boot": []},
                         targets=[{"kind": ["custom-build"], "name": "build-script-build"},
                                  {"kind": ["bin"], "name": "board", "required-features": ["boot"]}])
            guest = dict(id="g", name="guest", dependencies=[], targets=[dict(kind=["bin"], name="demo")])
            target = "aarch64-unknown-linux-gnu"
            both = [target, "wasm32-unknown-unknown"]

            members = [guest, board]

            def selected(*args, action="check"):
                return platforms(action, ["--workspace", *args], {}, {"packages": members}, [target])

            for flags in ([], ["--all-targets"], ["--bins"], ["--tests"]):
                self.assertEqual(selected(*flags), [target])
                self.assertEqual(selected(*flags, "--features=board/full"), both)
            for command in ("clippy", "doc", "fix", "nextest"):
                self.assertEqual(selected("--bins", action=command), [target])
                self.assertEqual(selected("--bins", "-Fboard/full", action=command), both)
            board["features"]["default"] = ["full"]
            self.assertEqual(selected("--bins"), both)
            self.assertEqual(selected("--bins", "--no-default-features"), [target])
            util = Path(tmp) / "tools"
            members.append(dict(id="u", name="util", manifest_path=str(util / "Cargo.toml"), dependencies=[],
                                targets=[dict(kind=["lib"], name="util")]))
            guest["dependencies"].append(dict(name="util", rename="helper", path=str(util)))
            self.assertEqual(selected("--bins", "--no-default-features"), [target])
            guest["dependencies"].append(dict(name="board", path=tmp, features=["full"]))
            self.assertEqual(selected("--bins", "--no-default-features"), both)
            guest["dependencies"][-1] = dict(name="external")
            self.assertEqual(selected("--bins", "--no-default-features"), both)

    def test_read_only_workspace_target_probe(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        flags = ("- --crate-name ___ --print=file-names --target wasm32-unknown-unknown "
                 "--crate-type bin --crate-type rlib --crate-type dylib --crate-type cdylib "
                 "--crate-type staticlib --crate-type proc-macro --print=sysroot --print=split-debuginfo "
                 "--print=crate-name --print=cfg -Wwarnings").split()
        self.assertEqual(cli["check_clif_flags"](flags, {}), ("wasm32-unknown-unknown", False))
        for extra in ("--emit=obj", "--print=link-args", "@args"):
            with self.assertRaises(cli["Error"]):
                cli["check_clif_flags"]([*flags, extra], {})
        for extra in ('-Dwarnings --cfg foo --cfg=feature="arm"',
                      "--check-cfg=cfg(foo) -A dead_code --cap-lints warn",
                      "--deny=warnings -Funsafe_code --force-warn missing_docs",
                      "-Copt-level=2 -C debuginfo=0 -Cdebug-assertions=no",
                      "--codegen=overflow_checks=yes --codegen codegen-units=1",
                      "-Cpanic=abort -Cstrip=symbols -O",
                      "-Cforce-frame-pointers=yes -C force_unwind_tables=on",
                      "-Csplit-debuginfo=off -Csymbol-mangling-version=v0 -Cembed-bitcode=no"):
            query = [*flags[:4], *extra.split(), *flags[4:]]
            self.assertEqual(cli["check_clif_flags"](query, {}), (flags[5], False))
        for extra in ("-Cforce-frame-pointers=bogus",
                      "-Cforce-unwind-tables=@args",
                      "-Csplit-debuginfo=packed",
                      "-Csymbol-mangling-version=legacy",
                      "-Cembed-bitcode=yes",
                      "-Copt-level=4", "-C", "-C @args", "-Clink-arg=-fuse-ld=bfd",
                      "-Ctarget-feature=+neon", "--codegen=profile-use=data", "-Zcodegen-backend=other",
                      "--cfg", "--cfg=", "-W", "--cfg @args", "--cfg --emit=obj",
                      "--cfg foo --print=link-args", "--target fake", "--emit=obj", "input.rs", "@args"):
            with self.assertRaises(cli["Error"]):
                cli["check_clif_flags"]([*flags[:4], *extra.split(), *flags[4:]], {})
        for system in ("none", "nuttx"):
            for profile, abi in (("base", "eabi"), ("main", "eabi"), ("main", "eabihf")):
                flags[5] = f"thumbv8m.{profile}-{system}-{abi}"
                self.assertEqual(cli["check_clif_flags"](flags, {}), (flags[5], False))
        for name in ("custom.json", "thumbv8m.main-custom.json", "thumbv8m.base-../x", "arm.fake-none"):
            flags[5] = name
            with self.assertRaises(cli["Error"]):
                cli["check_clif_flags"](flags, {})

    def test_artifact_manifest_opt_in(self):
        enabled = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["manifest_opt_in"]
        for args in (["-Z", "bindeps"], ["-Z=bindeps"], ["-vZbindeps"]):
            self.assertTrue(enabled(args, "bindeps"))
        for args in (["-Z", "other", "bindeps"], ["-pZbindeps"], ["-Zbindeps=no"]):
            self.assertFalse(enabled(args, "bindeps"))

    def test_native_archive_flags(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for flag in ("-Lnative=/tmp/native libs", "--library-path=native=/tmp/native libs"):
            self.assertTrue(allowed(f"build.rustdocflags=['{flag}']"))
        self.assertFalse(allowed("build.rustflags=['--library-path=native=/lib']"))
        self.assertFalse(allowed("build.rustdocflags=['--library-path=dependency=/lib']"))
        for flags in ("['-Lnative=/tmp/native libs','-ldylib=probe']",
                      "['-Lnative=/tmp/native libs','-lstatic=probe']",
                      "['-L','native=/tmp/native libs','-l','static=probe']"):
            self.assertTrue(allowed("build.rustflags=" + flags))
            self.assertFalse(allowed("build.rustdocflags=" + flags))
        for flag in ("-L", "-Lnative=relative", "-Ldependency=/tmp", "-L@args", "-l", "-lstatic=",
                     "-lstatic=-other", "-lstatic=../probe", "-ldylib=../probe", "-ldylib=@other",
                     "-lstatic:+whole-archive=probe", "-l@args"):
            self.assertFalse(allowed(f"build.rustflags=['{flag}']"))

    def test_checksum_freshness_inputs(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        allowed = cli["inline_config_allowed"]
        self.assertTrue(allowed("build.fingerprint='mtime'"))
        self.assertTrue(allowed("build.fingerprint='content'"))
        self.assertFalse(allowed("build.fingerprint='hash'"))
        self.assertTrue(allowed("unstable.checksum-freshness=true"))
        self.assertTrue(allowed("unstable.checksum-freshness=false"))
        self.assertFalse(allowed("unstable.checksum-freshness='true'"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "value.rs"
            source.write_text("41")
            before = cli["fingerprint"](root, [])
            changed = source.with_suffix(".new")
            changed.write_text("42")
            stamp = source.stat().st_mtime_ns
            os.utime(changed, ns=(stamp, stamp))
            changed.replace(source)
            self.assertNotEqual(before, cli["fingerprint"](root, []))

    def test_diagnostic_settings(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        self.assertTrue(allowed("unstable.rustc-unicode=true"))
        self.assertTrue(allowed("unstable.root-dir='../repo root'"))
        self.assertFalse(allowed("unstable.rustc-unicode='true'"))
        self.assertFalse(allowed("unstable.root-dir=''"))
        self.assertFalse(allowed("unstable.root-dir=false"))

    def test_cache_settings(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        self.assertTrue(allowed("unstable.mtime-on-use=true"))
        self.assertTrue(allowed("unstable.mtime-on-use=false"))
        self.assertFalse(allowed("unstable.mtime-on-use=1"))

    def test_fine_grain_locking_setting(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        self.assertTrue(allowed("unstable.fine-grain-locking=true"))
        self.assertTrue(allowed("unstable.fine-grain-locking=false"))
        self.assertFalse(allowed("unstable.fine-grain-locking=1"))

    def test_build_analysis_boolean(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        self.assertTrue(allowed("build.analysis.enabled=true"))
        self.assertTrue(allowed("build.analysis.enabled=false"))
        self.assertFalse(allowed("build.analysis.enabled=1"))
        self.assertFalse(allowed("build.analysis.path=\"out\""))

    def test_build_exports_and_warnings(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for text in ("build.artifact-dir='export dir'", "build.warnings='allow'",
                     "build.warnings='warn'", "build.warnings='deny'"):
            self.assertTrue(allowed(text))
        for text in ("build.artifact-dir=''", "build.artifact-dir=['out']", "build.warnings=true",
                     "build.warnings='error'", "build.artifact-dir='out'\nbuild.rustc='other'"):
            self.assertFalse(allowed(text))

    def test_directory_and_terminal_overrides(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for text in ("'build' . 'target-dir' = 'here'", "term.color='never'", "term.quiet=true",
                     "term.hyperlinks=false", "term.unicode=true", "term.progress.term-integration=false",
                     "term.verbose=false", "term.progress.when='always'", "term.progress.width=80"):
            self.assertTrue(allowed(text))
        for text in ("'build.target-dir'='out'", "build.'target-dir'='out' # comment", "term.color='true'",
                     "term.hyperlinks='false'", "term.unicode=0", "term.progress.term-integration='auto'",
                     "term.quiet='false'", "term.progress.width=0", "term.progress.when='never'\nbuild.rustc='other'"):
            self.assertFalse(allowed(text))

    def test_include_snapshot(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "entry.toml"
            flags = ["--config", str(config)]
            (root / "base.toml").write_text("build.target=['host-tuple']")
            config.write_text("include=['base.toml']\nbuild.target=['aarch64-unknown-linux-gnu']")
            tracked = []
            snapshot = cli["expand_config_files"](flags, tracked.append)
            self.assertEqual(tracked, [config, root / "base.toml"])
            self.assertEqual(snapshot, ['--config=build.target=["host-tuple"]',
                                        '--config=build.target=["aarch64-unknown-linux-gnu"]'])
            (root / "link.toml").symlink_to(root / "base.toml")
            for spec in ("['link.toml']", "['missing.toml']", "['base.toml','base.toml']",
                         "[{path='missing',optional=true}]", "[{path='missing.toml',optional=1}]"):
                config.write_text("include=" + spec)
                with self.assertRaises(cli["Error"]):
                    cli["expand_config_files"](flags, False)

    def test_abort_test_setting(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        self.assertTrue(allowed("unstable.panic-abort-tests=true"))
        self.assertTrue(allowed("unstable.panic-abort-tests=false"))
        self.assertFalse(allowed("unstable.panic-abort-tests='true'"))

    def test_panic_and_codegen_unit_settings(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for key in ("build.rustflags", "target.aarch64-unknown-linux-gnu.rustflags", "target.'cfg(unix)'.rustflags"):
            self.assertTrue(allowed(f"{key}=['-Cpanic=abort','-Ccodegen-units=1']"))
            self.assertTrue(allowed(f"{key}=['-C','panic=unwind','--codegen=codegen-units=2']"))
            for arg in ("panic=immediate-abort", "panic=abort -Clinker=other", "codegen-units=0", "codegen-units=-1"):
                self.assertFalse(allowed(f"{key}=['-C{arg}']"))
        for key in ("profile.dev.rustflags", "host.rustflags", "build.rustdocflags",
                    "target.aarch64-unknown-linux-gnu.rustdocflags"):
            self.assertFalse(allowed(f"{key}=['-Cpanic=abort']"))

    def test_trim_path_settings(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for scope in ("profile.dev", "profile.test.package.dep", "profile.release.build-override"):
            for value in ("'none'", "'object'", "'all'"):
                self.assertTrue(allowed(f"{scope}.trim-paths={value}"))
            for value in ("true", "['all']", "'diagnostics'"):
                self.assertFalse(allowed(f"{scope}.trim-paths={value}"))

    def test_gnu_linker_options(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for key in ("build.rustflags", "build.rustdocflags"):
            self.assertTrue(allowed(f"{key}='-Clinker-flavor=gcc -Clinker-features=-lld -Clto=off -Cembed-bitcode=no'"))
            self.assertTrue(allowed(f"{key}=['-C','link-self-contained=no','--codegen=link-arg=-fuse-ld=bfd']"))
            for arg in ("lto", "embed-bitcode=yes", "linker-flavor=lld", "linker-features=+lld,-lld",
                        "link-self-contained=yes", "link-arg=-fuse-ld=lld", "link-args=-fuse-ld=bfd -Wl,other"):
                self.assertFalse(allowed(f"{key}=['-C{arg}']"))

    def test_symbol_options(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for key in ("build.rustflags", "target.aarch64-unknown-linux-gnu.rustdocflags"):
            self.assertTrue(allowed(f"{key}='-Csymbol-mangling-version=v0 -Clink-dead-code=yes'"))
            for arg in ("symbol-mangling-version=unknown", "symbol-mangling-version=v0 -Clinker=other",
                        "link-dead-code=@file"):
                self.assertFalse(allowed(f"{key}=['-C{arg}']"))

    def test_dynamic_linking_options(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        self.assertTrue(allowed("profile.dev.rpath=true"))
        for setting in ("profile.dev.package.lib.rpath=true", "profile.dev.build-override.rpath=true",
                        "profile.dev.rpath='yes'", "build.rustflags=['-Crpath=-Wl,other']",
                        "build.rustflags=['-Cprefer-dynamic=@args']"):
            self.assertFalse(allowed(setting))

    def test_std_doc_map(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for value in ("local", "remote", "https://std.invalid/"):
            self.assertTrue(allowed(f"doc.extern-map.std='{value}'"))
        for value in ("file:///tmp", "https://", "https://std.invalid/ --cfg=other"):
            self.assertFalse(allowed(f"doc.extern-map.std='{value}'"))
        flag = "['--extern-html-root-takes-precedence']"
        self.assertTrue(allowed("build.rustdocflags=" + flag))
        self.assertFalse(allowed("build.rustflags=" + flag))

    def test_debug_option_boundaries(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for short in ("-g", "-O"):
            self.assertTrue(allowed(f'build.rustflags=["{short}"]'))
            self.assertFalse(allowed(f'build.rustdocflags=["{short}"]'))
        for key in ("build.rustflags", "build.rustdocflags"):
            self.assertTrue(allowed(f'{key}=["-Cdebuginfo=line-tables-only","-C","split-debuginfo=packed"]'))
            for bad in ("-Cdebuginfo=3", "-Csplit-debuginfo=unpacked -Cstrip=none"):
                self.assertFalse(allowed(f'{key}=["{bad}"]'))

    def test_codegen_underscore_spellings(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for key in ("build.rustflags", "target.aarch64-unknown-linux-gnu.rustflags", "build.rustdocflags"):
            self.assertTrue(allowed(f'{key}=["-Cdebug_assertions=no","--codegen","codegen_units=1",'
                                    '"-C","relocation_model=pic","--codegen=force_frame_pointers=yes"]'))
            for arg in ("target_cpu=help", "linker_features=+lld", "link_arg=-fuse-ld=lld", "codegen_units=0"):
                self.assertFalse(allowed(f'{key}=["-C{arg}"]'))

    def test_profile_input_flags(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for key in ("build.rustflags", "target.aarch64-unknown-linux-gnu.rustflags", "target.'cfg(unix)'.rustflags"):
            for args in ('["-Cprofile-sample-use=/data/arm sample=1.prof"]',
                         '["--codegen","profile_use=../host.prof"]', '["-C","profile_sample_use=sample.txt"]'):
                self.assertTrue(allowed(f"{key}={args}"))
            for arg in ("profile-use=", "profile-sample-use=@args", "profile-use=-Clinker=other",
                        "profile-generate=logs", r"profile-use=data\u001f-Clinker=other"):
                self.assertFalse(allowed(f'{key}=["-C{arg}"]'))
        for key in ("host.rustflags", "profile.dev.rustflags", "build.rustdocflags",
                    "target.aarch64-unknown-linux-gnu.rustdocflags"):
            self.assertFalse(allowed(f"{key}=['-Cprofile-use=input']"))

    def test_relocation_and_strip_options(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for key in ("build.rustflags", "target.aarch64-unknown-linux-gnu.rustdocflags"):
            for flags in ('"-Crelocation-model=pie -Ccode-model=small -Cstrip=symbols"',
                          '["--codegen","code-model=large","-C","relocation-model=static","-Cstrip=debuginfo"]'):
                self.assertTrue(allowed(f"{key}={flags}"))
            for flag in ("code-model=tiny", "relocation-model=pic -Clinker=other", "strip=all"):
                self.assertFalse(allowed(f'{key}=["-C","{flag}"]'))

    def test_target_tool_defaults(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        self.assertTrue(allowed("env.CC_riscv64gc_unknown_linux_gnu='riscv64-linux-gnu-gcc'"))
        self.assertTrue(allowed("env.AR_riscv64gc-unknown-linux-gnu.value='riscv64-linux-gnu-ar'"))
        for setting in ("CC='gcc'", "CC_unknown='gcc'", "AR_riscv64gc_unknown_linux_gnu='ar'",
                        "CC_riscv64gc_unknown_linux_gnu='aarch64-linux-gnu-gcc'",
                        "CC_riscv64gc_unknown_linux_gnu.force=true", "AR_riscv64gc_unknown_linux_gnu.relative=true"):
            self.assertFalse(allowed("env." + setting))

    def test_prebuilt_library_settings(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        key = "target.aarch64-unknown-linux-gnu.nativeprobe"
        for item in ("rustc-link-lib=['static=probe','m']", "rustc-link-search=['native=/opt/lib']",
                     "rustc-cfg=['vendored']", "root='/opt/native'", "include='/opt/native/include'",
                     "libdir='/opt/native/lib'"):
            self.assertTrue(allowed(f"{key}.{item}"))
        for item in ("root='relative'", "include=['/headers']", r'libdir="/opt/lib\nRUSTC=other"',
                     "rustc-link-lib='m'", "rustc-link-lib=['@args']", "rustc-link-search=['native=relative']",
                     "rustc-cfg=['-Clinker=other']", "rustc-flags=['-Cpanic=abort']", "rustc-env.RUSTC='other'"):
            self.assertFalse(allowed(f"{key}.{item}"))

    def test_cfg_flag_assignments(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        for args in ('"--cfg project_ci --check-cfg=cfg(project_ci)"',
                     '["--cfg=project_ci","--check-cfg","cfg(project_ci)"]'):
            self.assertTrue(allowed("build.rustflags=" + args))
            self.assertTrue(allowed("target.aarch64-unknown-linux-gnu.rustdocflags=" + args))
        for args in ('"--cfg"', '["--cfg","@flags"]', '["--cfg","-Clinker=other"]',
                     '["--cfg=ok","-Zcodegen-backend=llvm"]', '["--cfg=ok"]\nbuild.rustc="other"',
                     '["--cfg=ok","--check-cfg"]', '["--cfg=ok\\u001f-Zcodegen-backend=llvm"]'):
            self.assertFalse(allowed("build.rustflags=" + args))

    def test_runner_assignments(self):
        allowed = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["inline_config_allowed"]
        key = "target.aarch64-unknown-linux-gnu.runner="
        for value in ('"qemu-aarch64 -L /guest"', '["./run","arg with spaces"]'):
            self.assertTrue(allowed(key + value))
        for value in ('""', '[]', '["ok", 1]', '"ok"\nbuild.rustc="other"', '"ok" # comment'):
            self.assertFalse(allowed(key + value))
        self.assertFalse(allowed('target.bad.runner="wrapper"'))

    def test_run_arguments_after_cargo_options(self):
        parse = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["run_argument_start"]
        for prefix in ([], ["-vqF", "feat", "-j", "-1", "--profile=dev", "-mCargo.toml"],
                       ["--color", "never", "-rZ", "bindeps", "--example=demo"],
                       ["-vp", "member", "--config", "build.jobs=1", "--bin", "app"],
                       ["--manifest-path", "Cargo.toml", "--target-dir", "-", "--target", "host-tuple"]):
            self.assertEqual(parse(prefix), len(prefix))
            self.assertEqual(parse([*prefix, "-", "--target", "app"]), len(prefix))

    def test_short_manifest_selection(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        parse = cli["manifest_path"]
        for args in (["-m", "member/Cargo.toml"], ["-vm=member/Cargo.toml"],
                     ["-rm", "member/Cargo.toml"], ["-pmember", "-mmember/Cargo.toml"]):
            self.assertEqual(parse(args), "member/Cargo.toml")
        self.assertIsNone(parse(["-pmember"]))
        with self.assertRaises(cli["Error"]):
            parse(["-m"])

    def test_project_target_precedence(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp) / "workspace/member"
            local = cwd / ".cargo"
            local.mkdir(parents=True)
            home = Path(tmp) / "home"
            home.mkdir()
            env = {"CARGO_HOME": str(home)}
            target = "aarch64-unknown-linux-gnu"
            (home / "config.toml").write_text("build.target='host-tuple'")
            (local / "config.toml").write_text("build.target='other'")
            (local / "config").write_text("include=['cross.toml']")
            (local / "cross.toml").write_text(f"build.target='{target}'")
            self.assertEqual(cli["project_targets"](cwd, env), [target])
            tracked = set()
            self.assertEqual(cli["project_targets"](cwd, env, tracked.add), [target])
            self.assertIn(home / "config.toml", tracked)
            self.assertNotIn(local / "config.toml", tracked)
            tracked.clear()
            self.assertEqual(cli["cargo_targets"](["--target=host-tuple"], env, cwd, tracked.add),
                             ["host-tuple"])
            self.assertIn(local / "cross.toml", tracked)
            env["CARGO_BUILD_TARGET"] = "host-tuple"
            self.assertEqual(cli["project_targets"](cwd, env), ["host-tuple"])
            (local / "cross.toml").write_text(f"build.target=['{target}']")
            (home / "config.toml").write_text("build.target=['riscv64gc-unknown-linux-gnu']")
            self.assertCountEqual(cli["project_targets"](cwd, env),
                                  ["host-tuple", target, "riscv64gc-unknown-linux-gnu"])

    def test_missing_target_arguments(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        parse = cli["cargo_targets"]
        for args in (["--target"], ["--target="], ["--target", "--lib"]):
            with self.assertRaises(cli["CargoUsageError"]):
                parse(args, {})
        args = ["--target", "--target", "host-tuple", "--target"]
        self.assertEqual(parse(args, {}), ["host-tuple"])
        self.assertEqual(cli["run_argument_start"](args), len(args))
        with self.assertRaises(cli["CargoUsageError"]):
            parse(args, {}, report=True)

    def test_configured_cargo_targets(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        parse = cli["cargo_targets"]
        arm = "aarch64-unknown-linux-gnu"
        env = {"CARGO_BUILD_TARGET": arm}
        self.assertEqual(parse([], env), [arm])
        self.assertEqual(parse(["--config", "'build' . 'target' = 'host-tuple'"], env), ["host-tuple"])
        self.assertEqual(parse(["--target=host-tuple"], env), ["host-tuple"])
        self.assertEqual(parse(["--config", "build.target='host-tuple'"], env), ["host-tuple"])
        self.assertEqual(parse(["--config=build.target=['host-tuple']"], env), [arm, "host-tuple"])
        self.assertEqual(parse(["--config", f"build.target=['host-tuple', '{arm}', ]"], {}), ["host-tuple", arm])
        for value in ("[]", "['host-tuple',,]", "'host-tuple','host-tuple'", "['host-tuple','other']"):
            with self.assertRaises(cli["Error"]):
                parse(["--config", f"build.target={value}"], {})

    def test_target_directory_arguments(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        parse = cli["target_directory"]
        for flags in (["--target-dir"], ["--target-dir", "--no-run"],
                      ["--target-dir", "--exclude", "bad"], ["--target-dir=a", "--target-dir", "b"]):
            with self.assertRaises(cli["Error"]):
                parse(flags)
        self.assertEqual(parse(["--target-dir="]), ".")
        self.assertEqual(parse(["--target-dir", "-"]), "-")
        self.assertEqual(parse(["--target-dir=--no-run"]), "--no-run")

    def test_inline_targets_do_not_silently_override_cross_builds(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        for strict in (False, True):
            check = cli["check_inline_configs"]
            check(["--config", "build.target=['host-tuple']", "--config=build.target=['host-tuple']"],
                  targets_only=strict)
            check(["--config=build.target=['host-tuple','x86_64-unknown-linux-gnu', ]"], targets_only=strict)
            for value in ('build.target=["host-tuple","aarch64-unknown-linux-gnu"]',
                          "build.target='aarch64-unknown-linux-gnu'"):
                if strict:
                    with self.assertRaises(cli["Error"]):
                        check(["--config", value], targets_only=True)
                else:
                    check(["--config", value])
            for value in ('build.target=[]', "build.target=['host-tuple',,'host-tuple']",
                          'build . "target" = ["host-tuple","other"]'):
                with self.assertRaises(cli["Error"]):
                    check(["--config", value], targets_only=strict)

    def test_nested_comments_before_entry(self):
        bare = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["bare_root"]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "main.rs"
            src.write_text("/* 説明 /* extern fn main() */ */\n#![no_std]\n/* multi\nline */ #![no_main]\nfn entry() {}")
            self.assertTrue(bare([str(src)]))
            for header in ('#![doc = concat!(\']\', \'[\', \'"\')] #![no_main]',
                           '#![doc = concat!(\'\\\'\', \']\', \'"\')] #![no_main]',
                           '# ! [no_main]',
                           '#! /* c */ [no_main]',
                           '#![r#no_main]',
                           '#![no_std] #![no_main] fn entry() {}',
                           '#![\n /* attr */ no_main // entry\n] fn entry() {}',
                           '#![doc = "多行\n] #![no_main]"] #![no_main]',
                           '#![doc = r##"a"] // #![no_main]"##] #![no_main]',
                           '#![allow(\n dead_code,\n)]\n#![no_main]'):
                src.write_text(header)
                self.assertTrue(bare([str(src)]), header)
            for header in ('#![doc = "多行\n] #![no_main]"] fn main() {}',
                           '#![doc = r##"a"] // #![no_main]"##] fn main() {}',
                           '#![cfg_attr(any(), no_main)] fn main() {}',
                           '#![no_std] /* #![no_main] */ fn main() {}',
                           '#![no_main_extra] fn main() {}'):
                src.write_text(header)
                self.assertFalse(bare([str(src)]), header)
            for header in ("/* #![no_main] */ fn main() {}", "/* open\n#![no_main]"):
                src.write_text(header)
                self.assertFalse(bare([str(src)]))

    def test_foreign_entry_tokens(self):
        bare = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["bare_root"]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "main.rs"
            for text, expected in (
                ('#![no_main]\nfn externfnmain() {} fn entry() {}', True),
                ('#![no_main]\nconst B: &[u8] = br#"text "extern fn main()"#; fn entry() {}', True),
                ('#![no_main]\n/* extern fn main() {} */ fn entry() {}', True),
                ('#![no_main]\n#[doc = "extern fn main()"] fn entry() {}', True),
                ('#![no_main]\nconst TEXT: &str = r#"#[unsafe(export_name="main")]"#; fn entry() {}', True),
                ('#![no_main]\n/* outer /* #[export_name="main"] */ */ fn entry() {}', True),
                ('#![no_main]\nextern /* comment */ "C" fn main() {}', False),
                ('#![no_main]\n#[unsafe(export_name /* ... */ = r#"main"#)] extern fn start() {}', False),
            ):
                src.write_text(text)
                self.assertEqual(bare([str(src)]), expected, text)

    def test_foreign_main_requires_build_script_and_no_entry(self):
        bare = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["bare_project"]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "main.rs"
            targets = [{"name": "app", "kind": ["bin"], "src_path": str(src)}]
            data = {"workspace_default_members": ["app"],
                    "packages": [{"name": "app", "id": "app", "targets": targets}]}
            callback = '#![no_main]\n#[no_mangle] pub extern "C" fn helper() {}'
            src.write_text(callback)
            self.assertTrue(bare(data, []))
            targets.append({"name": "build-script-build", "kind": ["custom-build"]})
            self.assertFalse(bare(data, []))
            src.write_text(callback + "\npub fn entry() -> u8 { 42 }")
            self.assertTrue(bare(data, []))

    def test_required_features_on_bare_binary(self):
        bare = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["bare_project"]
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "main.rs"
            src.write_text("#![no_main]")
            data = {"workspace_default_members": ["app"], "packages": [{
                "name": "app", "id": "app", "features": {"boot": [], "extra": [], "default": ["boot"],
                    "full": ["alias"], "alias": ["full", "boot", "extra"]},
                "targets": [{"kind": ["lib"], "name": "app"}, {"kind": ["bin"], "name": "boot",
                             "required-features": ["boot", "extra"], "src_path": str(src)}],
            }]}
            for args in ([], ["--features", "boot"], ["--no-default-features", "-Fextra"], ["-mFextra"]):
                self.assertFalse(bare(data, args), args)
            for args in (["--features", "extra"], ["--no-default-features", "--features=boot,extra"],
                         ["-qFextra"], ["-vF=extra"], ["-rF", "app/extra"],
                         ["-F", "app/extra"], ["--all-features"], ["--no-default-features", "-Ffull"]):
                self.assertTrue(bare(data, args), args)

    def test_optional_dependency_feature_selection(self):
        enabled = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["enabled_bin"]
        package = {
            "name": "app",
            "dependencies": [{"name": "wire", "rename": "codec", "optional": True}],
            "features": {"codec": ["dep:codec"], "full": ["codec/json"],
                         "weak": ["codec?/json"], "activate": ["dep:codec"]},
        }

        def selected(features, required):
            return enabled(["--features", features], package, {"required-features": [required]})

        for features in ("codec/json", "full", "app/full"):
            self.assertTrue(selected(features, "codec"))
            self.assertTrue(selected(features, "codec/json"))
        self.assertFalse(selected("weak", "codec"))
        self.assertFalse(selected("weak", "codec/json"))
        self.assertTrue(selected("weak,codec", "codec/json"))
        self.assertTrue(selected("activate,weak", "codec/json"))
        self.assertFalse(selected("activate", "codec"))
        package["dependencies"][0]["optional"] = False
        self.assertFalse(selected("codec/json", "codec"))

    def test_bare_workspace_exclusions(self):
        bare = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["bare_project"]
        with tempfile.TemporaryDirectory() as tmp:
            packages = []
            for name in ("bare", "host", "other"):
                source = Path(tmp) / f"{name}.rs"
                source.write_text("#![no_main]" if name == "bare" else "fn main() {}")
                packages.append({"name": name, "targets": [{"kind": ["bin"], "src_path": str(source)}]})
            data = {"packages": packages}
            flags = ["--workspace", "--exclude=host"]
            self.assertFalse(bare(data, flags))
            flags.extend(["--exclude", "other"])
            self.assertTrue(bare(data, flags))
            self.assertFalse(bare(data, [*flags, "--exclude=bare"]))

    def test_bare_member_does_not_force_unrelated_hosted_graph(self):
        classify = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["classify_bare"]
        with tempfile.TemporaryDirectory() as tmp:
            packages = []
            for name in ("bare", "host"):
                src = Path(tmp) / f"{name}.rs"
                src.write_text("#![no_main]" if name == "bare" else "fn main() {}")
                packages.append({"name": name, "version": "0.1.0", "id": name,
                                 "targets": [{"kind": ["bin"], "name": name, "src_path": str(src)}]})
            data = {"packages": packages, "workspace_root": tmp, "workspace_default_members": ["host"]}
            for flags in (["-p", "host@0.1.0"], ["--package=host:0.1"], ["--workspace", "--exclude=bare@0"],
                          ["-phost@0.1", "--bin=h*"]):
                for harness in (None, "test"):
                    self.assertEqual(classify(data, flags, harness=harness), (False, False))
            self.assertEqual(classify(data, ["-pbare:0.1"], running=True), (True, False))
            self.assertEqual(classify(data, ["-pb*", "--lib"]), (False, False))
            for flags in (["-ph*t"], ["--workspace", "--exclude=b*"], ["--bin=h*"],
                          ["-ph?st"], ["-ph*s*t"], ["--workspace", "--exclude=b??e"], ["--bin=h*?t"],
                          ["-ph[ao]st"], ["--workspace", "--exclude=[a-d]are"], ["--bin=h[!a-n]st"]):
                self.assertEqual(classify(data, flags), (False, False))
            self.assertEqual(classify(data, ["--example=demo-*"]), (False, False))

    def test_transitive_artifact_requires_cargo(self):
        requires = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["may_build_artifact"]

        def selected(p):
            return p["name"] == "app"

        members = [{"name": "app", "manifest_path": "/app/Cargo.toml", "dependencies": [{"path": "/dep"}]},
                   {"name": "dep", "manifest_path": "/dep/Cargo.toml", "dependencies": [{"path": "/app"}]}]
        self.assertFalse(requires(members, selected))
        members[1]["dependencies"][0]["artifact"] = {"kinds": ["bin"]}
        self.assertTrue(requires(members, selected))
        members[1]["dependencies"] = [{"path": "/external"}]
        self.assertTrue(requires(members, selected))

    def test_aggregate_package_and_target_selection(self):
        bare = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["bare_project"]
        with tempfile.TemporaryDirectory() as tmp:
            def target(name, kind, is_bare):
                src = Path(tmp) / (name + ".rs")
                src.write_text("#![no_main]" if is_bare else "fn main() {}")
                return {"kind": [kind], "name": name, "src_path": str(src)}

            targets = [target("bare", "bin", True)]
            data = {"packages": [{"name": "bare", "targets": targets},
                                 {"name": "host", "targets": [target("host", "bin", False)]}]}
            for args in (["-p", "bare", "-p", "host"], ["--package=bare", "-phost"],
                         ["-vpbare", "--package", "host"], ["-pbare", "-ph*"],
                         ["-pbare", "--package=host@0.1.0"]):
                self.assertFalse(bare(data, args), args)
            self.assertTrue(bare(data, ["-vpbare"]))
            for package in data["packages"]:
                package["id"] = package["name"]
            data["packages"].append({"name": "lib", "id": "lib",
                                     "targets": [{"kind": ["lib"], "name": "lib"}]})
            data["workspace_default_members"] = ["bare", "lib"]
            self.assertFalse(bare(data, []))
            self.assertTrue(bare(data, [], running=True))
            self.assertFalse(bare(data, ["-pbare", "-plib"]))
            self.assertTrue(bare(data, ["-pbare", "-plib", "--bins"]))
            self.assertFalse(bare(data, ["--workspace", "--exclude=host"]))
            targets.extend([target("hosted", "bin", False), target("normal", "example", False),
                            target("minimal", "example", True)])
            for args in (["--bin=bare", "--bin", "hosted"], ["--bin=bare", "--example", "normal"],
                         ["--example=minimal", "--example=normal"], ["--bins", "--example=minimal"]):
                self.assertFalse(bare(data, ["-pbare", *args]), args)
            self.assertTrue(bare(data, ["-pbare", "--bin", "bare", "--example=minimal"]))
            data["packages"][0]["default_run"] = "bare"
            self.assertTrue(bare(data, ["-pbare"], running=True))
            data["workspace_default_members"] = ["bare", "host"]
            self.assertTrue(bare(data, [], running=True))
            data["packages"][1]["default_run"] = "host"
            self.assertFalse(bare(data, [], running=True))
            self.assertFalse(bare(data, ["-pbare"]))
            self.assertFalse(bare(data, ["-pbare", "--bin=hosted"], running=True))
            self.assertFalse(bare(data, ["-pbare", "--example=normal"], running=True))


class WatchProfiles(unittest.TestCase):
    def test_local_replacements_outside_the_workspace(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            app = base / "app"
            (app / ".cargo").mkdir(parents=True)
            (app / "Cargo.toml").write_text("[patch.crates-io]\nfoo.path='../foo'")
            config = app / ".cargo/config.toml"
            config.write_text("paths=['../bar']")
            for name in ("foo", "bar", "baz"):
                (base / name).mkdir()
                (base / name / "Cargo.toml").write_text("")
            setting = "--config=patch.crates-io.baz.path=" + json.dumps(str(base / "baz"))
            paths = cli["local_overrides"](app, [setting], [config])
            sources = cli["dependency_sources"]({"workspace_root": str(app)}, set(), overrides=paths)
            self.assertEqual(sources, {base / name / "src" for name in ("foo", "bar", "baz")})

    def test_binary_artifact_entry_files(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            dep = base / "tool"
            dep.mkdir()
            (dep / "Cargo.toml").write_text(
                "[[bin]]\npath='main.rs'\n[[bin]]\npath='tools/foo.rs'\n[[bin]]\npath='../other.rs'")
            metadata = {"workspace_root": str(base / "app"),
                        "packages": [{"dependencies": [{"path": str(dep)}]}]}
            inputs = set()
            cli["dependency_sources"](metadata, inputs)
            self.assertIn(dep / "main.rs", inputs)
            self.assertIn(dep / "tools/foo.rs", inputs)
            self.assertNotIn(dep / "../other.rs", inputs)

    def test_same_package_tracks_each_target_independently(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            records = root / "profiles"
            env = {"RUSTLE_WATCH_PROFILES": str(records), "CARGO_MANIFEST_DIR": str(root)}
            host, guest = root / "host", root / "guest"
            host.write_text("host")
            guest.write_text("guest")
            cold = cli["ProfileRegistry"](records)
            record = cli["remember_profiles"]
            record(["-Cprofile-use=legacy"], env)
            record(["--target=guest", f"-Cprofile-use={guest}"], env)
            record(["--target", "host", f"-Cprofile-use={host}"], env)
            self.assertEqual(cold.poll(), 0)
            self.assertEqual(set(cold.inputs), {str(host), str(guest)})
            warm = cli["ProfileRegistry"](records)
            guest.unlink()
            self.assertEqual(cold.poll(), 1)
            self.assertEqual(warm.poll(), 1)
            before = records.stat()
            record(["--target", "guest"], env)
            os.utime(records, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertEqual(warm.poll(), 1)
            self.assertEqual(set(warm.inputs), {str(host)})
            host.unlink()
            self.assertEqual(warm.poll(), 2)

    def test_watch_final_cargo_config_inputs(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            records = cli["profile_directory"](root / "target", root)
            self.assertNotEqual(records, cli["profile_directory"](root / "target", root / "moved"))
            self.assertNotEqual(records, cli["profile_directory"](root / "copied", root))
            env = {"RUSTLE_WATCH_PROFILES": str(records), "CARGO_MANIFEST_DIR": str(root)}
            cold = cli["ProfileRegistry"](records)
            profile = root / "samples input"
            profile.write_text("valid")
            cli["remember_profiles"](["-C", f"profile-sample-use={profile}"], env)
            self.assertEqual(cold.poll(), 0)
            stamp = cli["profile_stamp"](records)
            cli["remember_profiles"](["-C", f"profile-sample-use={profile}"], env)
            self.assertEqual(cli["profile_stamp"](records), stamp)
            warm = cli["ProfileRegistry"](records)
            other = profile.with_name("new")
            other.write_text("other")
            self.assertEqual(warm.poll(), 0)
            other.replace(profile)
            self.assertEqual(cold.poll(), 1)
            self.assertEqual(warm.poll(), 1)
            cli["remember_profiles"]([], env)
            profile.unlink()
            self.assertEqual(warm.poll(), 1)

    def test_input_outside_workspace_members(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "target").mkdir()
            packages = []
            for member in ("first", "second"):
                (root / member).mkdir()
                packages.append({"manifest_path": str(root / member / "Cargo.toml")})
            metadata = {"packages": packages}
            profile = root / "target" / "samples input"
            env = {"RUSTFLAGS": "-Cprofile-use=ignore",
                   "CARGO_ENCODED_RUSTFLAGS": "-C\x1fprofile_sample_use=../target/samples input"}
            inputs = cli["profile_inputs"](env, metadata)
            self.assertEqual(len(inputs), 2)
            self.assertEqual({p.resolve() for p in inputs}, {profile})
            self.assertEqual(cli["profile_inputs"]({"RUSTFLAGS": f"-Cprofile-use={root}/data"}, metadata),
                             {root / "data"})

            def state():
                return cli["fingerprint"](root, set(), inputs)

            before = state()
            profile.write_text("first")
            self.assertNotEqual(before, state())
            before = state()
            other = profile.with_name("new")
            other.write_text("other")
            self.assertEqual(before, state())
            other.replace(profile)
            self.assertNotEqual(before, state())


class RustdocFlags(unittest.TestCase):
    @unittest.skipUnless(CLI.is_file(), "build the native CLI first")
    def test_native_rustdoc_matches_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool = root / "record-args"
            tool.write_text('#!/bin/bash\nprintf "%s\\0" "$@"\n')
            tool.chmod(0o755)
            # A silent fall back to Python must fail this comparison.
            blocker = root / "python3"
            blocker.write_text("#!/bin/bash\nexit 91\n")
            blocker.chmod(0o755)
            env = dict(PATH=os.environ["PATH"], RUSTLE_WRAPPING="1",
                       RUSTLE_ENGINE="cranelift", RUSTLE_CLIF_BACKEND="selected clif",
                       RUSTLE_CLIF_VERSION=("Cranelift version: X (rustle-lto-v1) (rustle-aarch64-lto-v1) "
                                            "(rustle-dylib-lto-v1) (rustle-proc-lto-v1)"),
                       RUSTLE_REAL_RUSTDOC=str(tool), RUSTLE_SYSROOT="test sysroot",
                       RUSTLE_TRACE="1", RUSTLE_CLIF_PANIC="abort")
            native = dict(env, RUSTLE_NATIVE_RUSTDOC=str(CLI),
                          PATH=tmp + os.pathsep + env["PATH"])
            child = "--doctest-build-arg"
            for args in [
                ["-vV"], ["--test", "a file.rs"], ["--crate-name", "doc"],
                ["--test", "-Cembed-bitcode=no", child, "-C", child + "=lto=thin"],
                ["--test", "-Clto=fat", child + "=-Cembed-bitcode=off", child, "--cfg=x"],
                ["--test", child], ["--test-builder=other"], ["-Clto=thin"],
                ["--test", "--test-args", "--skip", "--test-args", "--"],
                ["--test", "--test-args", "--doctest-build-arg=-Copt-level=2"],
                ["--test", "--test-args"], ["--test", "--test-args", "@args"],
                [child + "=-Zcodegen-backend=other"], [child, "--sysroot=other"],
                [child, "-C", child, "panic=unwind"], [child, "--emit=llvm-ir"],
                ["--test", child, "-Z", child + "=llvm_writable=yes"],
                ["--test", "-Zinline-llvm=no"], ["-Zllvm-writable=no", "-Zinline-llvm=yes"],
                # A valid outer linker cannot hide a conflicting split child option.
                [child, "-C", "-Clinker=gcc", child + "=linker=clang"],
                ["-C", child + "=-Clinker=gcc", "linker=clang"],
                ["--test", child + "=-Z", "--cfg=example", child, "codegen_backend=other"],
                ["--target=other", "-Zcodegen-backend=other"],
                [child, "--target=other", child, "-Zcodegen-backend=other"],
                ["--test", "--crate-type=rlib", "-Clinker-plugin-lto"],
                ["--emit=link", "--crate-type=proc-macro", "-Clto=thin"],
                ["--emit=link", "--crate-type=proc-macro,rlib", "-Clto", "-Zdylib-lto"],
                ["--emit=link", "--crate-type=proc-macro", "--crate-type", "proc-macro",
                 "-Clto", "-Zdylib-lto"],
                [child, "--crate-type=proc-macro", child, "-Clto=thin"],
                [child, "--crate-type=proc-macro", child, "--crate-type=proc-macro",
                 child, "-Clto=thin", child, "-Zdylib-lto"],
            ]:
                with self.subTest(args=args):
                    def run(path, environ):
                        result = subprocess.run([ROOT / path, *args], env=environ,
                                                capture_output=True, timeout=10)
                        return result.returncode, result.stdout, result.stderr

                    self.assertEqual(run("bin/selected/rustdoc", native),
                                     run("bin/rustle-rustdoc", env))

    def test_bare_rustdoc_uses_the_same_backend(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = root / "lib/rustlib" / cli["TARGET"] / "codegen-backends/librustc_codegen_cranelift.so"
            plugin.parent.mkdir(parents=True)
            plugin.touch()
            backend = root / "rustle.so"
            backend.write_bytes(b"RUSTLE_CLIF_V1\0\0")
            compiler_body = 'if [[ $1 == --print ]]; then echo "$PROBE"; else printf "%s\\n" "$@"; fi'
            for name, body in (("bin/rustc", compiler_body), ("bin/rustdoc", 'printf "%s\\n" "$@"'),
                               ("shadow/rustdoc", "exit 87")):
                tool = root / name
                tool.parent.mkdir(exist_ok=True)
                tool.write_text("#!/usr/bin/env bash\nprintenv CARGO_BIN_EXE_my-program >/dev/null || exit 86\n"
                                + body + "\n")
                tool.chmod(0o755)
            (root / "shadow/rustc").symlink_to("../bin/rustc")
            for selected in ("", "custom"):
                env = dict(PATH=os.pathsep.join((str(root / "shadow"), str(root / "bin"), os.environ["PATH"])),
                           RUSTLE_TOOLCHAIN=selected, PROBE=tmp, RUSTC="rustc")
                env["CARGO_BIN_EXE_my-program"] = "probe"
                cli["configure_clif"](env, hashlib.sha256(), "rustc", "test", backend)
                self.assertTrue(env["RUSTC"] == str(root / "shadow/rustc"))
                # Reusing this PATH must not chain the proxy back into itself.
                cli["configure_clif"](env, hashlib.sha256(), "rustc", "test", backend)
                self.assertTrue(env["RUSTC"] == str(root / "bin/rustc"))
                proxy = env["RUSTLE_RUSTC_PROXY"]
                self.assertTrue(Path(proxy).is_absolute())
                portable = dict(env, RUSTLE_FORWARDED_BACKEND="stale")
                cli["configure_clif"](portable, hashlib.sha256(), "rustc", "Cranelift version: test", backend)
                self.assertFalse({"RUSTLE_RUSTC_PROXY", "RUSTLE_CARGO_RUSTC",
                                  "RUSTLE_FORWARDED_BACKEND"} & portable.keys())
                env.update(RUSTLE_WRAPPING="1", RUSTLE_ENGINE="cranelift", RUSTC=proxy)
                shim = root / "forward"
                shim.write_text('#!/usr/bin/env bash\nexec rustc "$@"\n')
                shim.chmod(0o755)
                env["RUSTLE_CARGO_RUSTC"] = str(shim)
                for argv in (["rustc"], [proxy], [ROOT / "bin/rustle-cli.py", proxy],
                             [ROOT / "bin/rustle-cli.py", shim]):
                    flags = subprocess.check_output([*argv, "-vV"], env=env, timeout=10, text=True)
                    self.assertEqual(flags.splitlines().count("-Zcodegen-backend=" + str(plugin.resolve())), 1)
                    self.assertEqual(flags.splitlines().count("-Clinker-features=-lld"), 1)
                denied = subprocess.run(["rustc", "-Zcodegen-backend=llvm"], env=env,
                                        timeout=10, capture_output=True)
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn(b"conflicting backend", denied.stderr)
                for tool in ("rustc", "rustdoc", env["RUSTDOC"]):
                    denied = subprocess.run([tool, "-Zllvm-writable=yes"], env=env,
                                            timeout=10, capture_output=True)
                    self.assertNotEqual(denied.returncode, 0)
                    self.assertIn(b"Cranelift does not support `llvm-writable`", denied.stderr)
                for tool in ("rustdoc", env["RUSTDOC"]):
                    denied = subprocess.run([tool, "--test", "--doctest-build-arg=-Z",
                                             "--doctest-build-arg=inline_llvm=no"], env=env,
                                            timeout=10, capture_output=True)
                    self.assertNotEqual(denied.returncode, 0)
                    self.assertIn(b"Cranelift does not support `inline-llvm`", denied.stderr)
                    result = subprocess.run([tool, "--test", "demo.rs"], env=env,
                                            text=True, capture_output=True, timeout=10)
                    self.assertEqual(result.returncode, 0)
                    self.assertTrue("-Zcodegen-backend=" + str(plugin.resolve()) in result.stdout.splitlines())
                    self.assertTrue("-Clinker-features=-lld" in result.stdout.splitlines())

    def test_bare_compiler_flags(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        env = dict(RUSTLE_CLIF_ONLY="1", RUSTLE_CLIF_BACKEND="clif", RUSTLE_BACKEND="clif",
                   RUSTLE_CLIF_VERSION="Cranelift version: X (rustle-bare-bfd-v1)")
        for target, linker in cli["BARE_LINKERS"].items():
            args = ["--target", target, "--crate-type=bin"]
            flags = list(args)
            cli["clif_flags"](flags, dict(env, RUSTLE_MODE="daemon"))
            self.assertEqual(flags[-2:], ["-Clinker=" + linker, "-Clinker-flavor=ld"])
            self.assertNotIn("-Clink-arg=-fuse-ld=bfd", flags)
            for key in ("RUSTLE_CLIF_ONLY", "RUSTLE_CLIF_VERSION"):
                with self.assertRaises(cli["Error"]):
                    cli["clif_flags"](list(args), {**env, key: ""})
            with self.assertRaises(cli["Error"]):
                cli["clif_flags"](list(args), env, rustdoc=True)
            for bad in ("-Clinker=gcc", "-Clinker-flavor=gcc", "-Clink-arg=-fuse-ld=bfd"):
                with self.assertRaises(cli["Error"]):
                    cli["clif_flags"]([*args, bad], env)

    def test_static_arm_musl_only(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        target = "aarch64-unknown-linux-musl"
        base = ["--target", target]
        env = dict(RUSTLE_CLIF_ONLY="1", RUSTLE_CLIF_BACKEND="clif", RUSTLE_BACKEND="adapter",
                   RUSTLE_CLIF_VERSION="Cranelift version: X (rustle-tls-exec-v1)")
        flags = [*base, "-Ctarget-feature=+crt-static", "-Clink-self-contained=yes"]
        cli["clif_flags"](flags, env)
        self.assertIn("-Clinker=aarch64-linux-gnu-gcc", flags)
        allowed = cli["inline_config_allowed"]
        self.assertTrue(allowed(f"target.{target}.linker='aarch64-linux-gnu-gcc'"))
        self.assertFalse(allowed(f"env.CC_{target}='aarch64-linux-gnu-gcc'"))
        for bad in ("-Clinker=gcc", "-Clink-self-contained=no", "-Clink-self-contained=-linker",
                    "-Ctarget-feature=-crt-static", "--codegen=target_feature=+neon,-crt-static",
                    "-Ztls-model=initial-exec"):
            with self.subTest(bad=bad), self.assertRaises(cli["Error"]):
                cli["clif_flags"]([*base, bad], env)
            with self.subTest(child=bad), self.assertRaises(cli["Error"]):
                cli["clif_flags"]([*base, "--doctest-build-arg", bad], env, rustdoc=True)

    def test_doctest_inherits_target_for_linker_and_tls(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        env = dict(RUSTLE_CLIF_BACKEND="clif", RUSTLE_CLIF_ONLY="1",
                   RUSTLE_CLIF_VERSION="Cranelift version: X (rustle-tls-exec-v1)")
        target = "aarch64-unknown-linux-gnu"
        linker = cli["CROSS_LINKERS"].get(target, "gcc")
        base = ["--test", "--target", target]
        flags = [*base, "--doctest-build-arg=-Clinker=" + linker]
        cli["clif_flags"](flags, env, rustdoc=True)
        self.assertIn("--doctest-build-arg=-Clinker=" + linker, flags)
        self.assertFalse(any(s.startswith("--doctest-build-arg=--target") for s in flags))
        for bad in ("-Clinker=riscv64-linux-gnu-gcc", "-Ztls-model=initial-exec",
                    "--target=riscv64gc-unknown-linux-gnu"):
            with self.subTest(bad=bad), self.assertRaises(cli["Error"]):
                cli["clif_flags"]([*base, "--doctest-build-arg", bad], env, rustdoc=True)

    def test_doctest_lto_options(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        env = dict(RUSTLE_CLIF_BACKEND="clif",
                   RUSTLE_CLIF_VERSION="Cranelift version: X (rustle-lto-v1) (rustle-aarch64-lto-v1)")
        arg = "--doctest-build-arg"
        for outer, inner in [(["-Cembed-bitcode=no"], ["-C", "lto=thin"]),
                             (["-Clto=fat"], ["-C", "embed_bitcode=off"]),
                             ([], ["-Clto=thin", "--codegen=embed-bitcode=no"])]:
            for split in (False, True):
                with self.subTest(outer=outer, inner=inner, split=split):
                    args = ["--test", *outer]
                    for item in [*inner, "--cfg=example"]:
                        args.extend([arg, item] if split else [arg + "=" + item])
                    cli["clif_flags"](args, env, rustdoc=True)
                    self.assertFalse(any("embed-bitcode=" in s or "embed_bitcode=" in s for s in args))
                    self.assertTrue(any("lto=" in s for s in args))
                    self.assertTrue(any("--cfg=example" in s for s in args))
        args = ["--test", arg + "=-Cembed-bitcode=no", arg + "=-Clto=off"]
        cli["clif_flags"](args, env, rustdoc=True)
        self.assertIn(arg + "=-Cembed-bitcode=no", args)
        for bad in ("-Cembed-bitcode=yes", "-Zcodegen-backend=llvm", "--emit=llvm-ir"):
            with self.subTest(bad=bad), self.assertRaises(cli["Error"]):
                cli["clif_flags"](["--test", "-Clto=fat", arg + "=" + bad], env, rustdoc=True)

    def test_child_compiler_options(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        env = dict(RUSTLE_CLIF_BACKEND="clif", RUSTLE_CLIF_PANIC="abort")
        arg = "--doctest-build-arg"
        for flags in ([arg], [arg + "=-Zcodegen-backend=other"],
                      [arg + "=-C", arg + "=linker_features=-lld,+lld"],
                      [arg + "=-Clinker=gcc", arg + "=-Clinker=clang"],
                      [arg + "=-Clink-self-contained=+linker"],
                      [arg + "=-Z", arg + "=codegen_backend=other"],
                      [arg, "--codegen", arg, "linker=other"],
                      [arg + "=--codegen=instrument-coverage"],
                      [arg + "=-Z", arg + "=stack_protector=all"],
                      [arg + "=-Cpasses=sancov-module"],
                      [arg + "=-Cpanic=unwind"], [arg + "=--sysroot=other"], [arg + "=@file"]):
            with self.subTest(flags=flags), self.assertRaises(cli["Error"]):
                cli["clif_flags"](flags, env, rustdoc=True)
        flags = [arg + "=--cfg=example", arg + "=-C", arg + "=linker_features=-lld",
                 arg + "=-Clink-self-contained=no", arg + "=-Clink-arg=-fuse-ld=bfd"]
        cli["clif_flags"](flags, env, rustdoc=True)
        self.assertIn(arg + "=--cfg=example", flags)
        self.assertIn(arg + "=-Clink-self-contained=no", flags)
        self.assertIn("-Zcodegen-backend=clif", flags)


@unittest.skipUnless(CLI.is_file() and PLUGIN.is_file(), "build CLI and backend first")
class CraneliftCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_", "CARGO_PROFILE_"))
                    and k not in ("CARGO_TARGET_DIR", "RUSTFLAGS", "RUSTDOCFLAGS", "RUSTDOC",
                                  "CARGO_ENCODED_RUSTFLAGS", "CARGO_ENCODED_RUSTDOCFLAGS")}
        self.env.update(PATH=str(ROOT / "bin") + os.pathsep + self.env["PATH"],
                        RUSTLE_BACKEND=str(PLUGIN.resolve()), RUSTLE_TRACE="1",
                        RUSTLE_ENGINE="cranelift")
        for key in ("RUSTLE_MIR_ADAPTER", "RUSTLE_SYSROOT", "RUSTLE_CLIF_BACKEND"):
            if os.getenv(key):
                self.env[key] = str(Path(os.environ[key]).resolve())
        (self.root / "src").mkdir()
        (self.root / "Cargo.toml").write_text(
            '[package]\nname="clif_app"\nversion="0.1.0"\nedition="2021"\n')
        (self.root / "src/main.rs").write_text('fn main(){ println!("ok"); }\n')

    def invoke(self, *args, ok=True, **extra):
        split = args.index("--") if "--" in args else len(args)
        if args and args[0] in ("run", "r"):
            split = 1  # --offline must precede the first app argument.
        result = subprocess.run(["cargo", NIGHTLY, "rustle", *args[:split], "--offline", *args[split:]],
                                env={**self.env, **extra}, cwd=self.root, timeout=100,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode == 0, ok, "unexpected CLI status"
                         if os.getenv("CI") else result.stderr)
        return result

    @unittest.skipUnless((ROOT / "target/tools/rustle-mir-adapter").is_file(), "bootstrap the checkout")
    def test_checkout_adapter_without_path_setup(self):
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        self.env["PATH"] = os.pathsep.join(d for d in self.env["PATH"].split(os.pathsep)
                                           if not (Path(d) / "rustle-mir-adapter").exists())
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_ENGINE="", RUSTLE_PYTHON=item)
                self.invoke("build", **env)
                self.invoke("build", RUSTLE_MIR_ADAPTER="missing-adapter", ok=False, **env)

    def test_missing_or_incompatible_choices(self):
        for item in ("0", "1"):
            for variable, value, reason in (
                ("RUSTLE_CLIF_BACKEND", "missing.so", "RUSTLE_CLIF_BACKEND"),
                ("RUSTLE_OHM_MIR", "1", "native rustc plugin"),
            ):
                with self.subTest(python=item, option=variable):
                    result = self.invoke("build", ok=False, RUSTLE_PYTHON=item, **{variable: value})
                    self.assertTrue(reason in result.stderr, "missing rejection diagnostic")
        self.assertFalse((self.root / "target/rustle").exists())

    def require_clif(self):
        if not self.env.get("RUSTLE_MIR_ADAPTER") and not shutil.which("rustle-mir-adapter"):
            self.skipTest("build the MIR adapter")
        if "RUSTLE_CLIF_BACKEND" not in self.env:
            path = Path(subprocess.check_output(["rustc", NIGHTLY, "--print", "sysroot"],
                                                text=True).strip())
            if not list(path.glob("lib/rustlib/*/codegen-backends/librustc_codegen_cranelift*.so")):
                self.skipTest("install the matching Cranelift component")

    def test_no_main_with_c_entry_point(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text(
            '#![no_main]\n#[no_mangle] pub extern "C"\nfn main() -> i32 { 7 }\n')
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke("build", "--message-format=json", RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                                     CARGO_TARGET_DIR=str(self.root / ("target" + item)))
                artifacts = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
                exe = next(row["executable"] for row in artifacts if row.get("executable"))
                self.assertEqual(subprocess.run([exe], timeout=10).returncode, 7)

    def test_legacy_and_system_startup_symbols(self):
        self.require_clif()
        for signature in ('extern fn main', 'extern "system" fn r#main'):
            (self.root / "src/main.rs").write_text(
                '#![no_main]\n#[allow(missing_abi)]\n#[no_mangle]\npub ' + signature
                + '() -> i32 { println!("started"); 0 }')
            for item in ("0", "1"):
                with self.subTest(python=item, signature=signature):
                    result = self.invoke("run", RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item)
                    self.assertEqual(result.stdout.strip(), "started")

    def test_raw_exported_main(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text(
            '#![no_main]\n#[unsafe(export_name = r#"main"#)]\n'
            'pub extern "C" fn boot() -> i32 { println!("started"); 0 }')
        for item in ("0", "1"):
            result = self.invoke("run", RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item)
            self.assertEqual(result.stdout.strip(), "started")

    @unittest.skipUnless(shutil.which("cc"), "requires a C compiler")
    def test_host_config_and_build_script_metadata(self):
        self.require_clif()
        child = self.root / "dep"
        (child / "src").mkdir(parents=True)
        (child / "Cargo.toml").write_text('[package]\nname="meta-child"\nversion="0.1.0"\nedition="2021"\n')
        (child / "src/lib.rs").write_text("pub fn value() -> i32 { 1 }")
        (child / "build.rs").write_text('fn main() { println!("cargo::metadata=val=42"); }')
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\nmeta-child={path="dep"}\n')
        (self.root / "build.rs").write_text(
            'fn main() { assert!(cfg!(host_probe)); '
            'println!("cargo::rustc-env=CHILD_VALUE={}", std::env::var("CARGO_DEP_META_CHILD_VAL").unwrap()); }')
        (self.root / "src/main.rs").write_text(
            '#![allow(unexpected_cfgs)] fn main() { assert!(!cfg!(host_probe)); '
            'println!("metadata {} child {}", env!("CHILD_VALUE"), meta_child::value()); }')
        host = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["TARGET"]
        gcc = shutil.which("gcc", path=self.env["PATH"])
        self.assertTrue(gcc and os.path.isabs(gcc))
        flags = '["--cfg=host_probe","--check-cfg=cfg(host_probe)"]'
        (self.root / "host.toml").write_text(
            'target-applies-to-host=false\n[unstable]\nhost-config=true\ntarget-applies-to-host=true\n'
            'any-build-script-metadata=true\n[host]\nlinker=' + json.dumps(gcc) + '\nrustflags=' + flags + '\n')
        for item, args in (("0", ["--config", "host.toml"]),
                           ("1", ["-Ztarget-applies-to-host", "--config=unstable.host-config=true",
                                  "--config=target-applies-to-host=false", "-Zany-build-script-metadata",
                                  f"--config=host.{host}.linker=" + json.dumps(gcc),
                                  f"--config=host.{host}.rustflags=" + flags])):
            with self.subTest(python=item):
                out = self.root / ("host-" + item)
                result = self.invoke("run", "-vv", "--target-dir", str(out), *args, RUSTLE_PYTHON=item)
                self.assertIn("metadata 42 child 1", result.stdout)
                self.assertTrue(any("--crate-name build_script_build" in line and f"linker={gcc}" in line
                                    for line in result.stderr.splitlines()))
                bad = self.invoke("check", "--config", "host.unknown.linker='gcc'", ok=False, RUSTLE_PYTHON=item)
                self.assertIn("unsupported inline --config", bad.stderr)

    def test_native_libraries_without_build_script(self):
        self.require_clif()
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        target = self.env.get("CARGO_BUILD_TARGET", cli["TARGET"])
        gcc = cli["CROSS_LINKERS"].get(target, "gcc")
        ar = gcc.removesuffix("gcc") + "ar"
        native = self.root / "native libs"
        native.mkdir()
        (native / "value.c").write_text("unsigned value(void) { return RESULT; }")
        subprocess.run([gcc, "-DRESULT=42", "-c", "value.c", "-o", "value.o"], cwd=native, env=self.env, check=True)
        subprocess.run([gcc, "-DRESULT=43", "-shared", "-fPIC", "value.c", "-o", "libprobe.so"],
                       cwd=native, env=self.env, check=True)
        self.env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, (str(native), self.env.get("LD_LIBRARY_PATH"))))
        subprocess.run([ar, "rcs", "libprobe.a", "value.o"], cwd=native, env=self.env, check=True)
        (self.root / "src/main.rs").write_text(
            'extern "C" { fn value() -> u32; } fn main() { println!("{}", unsafe { value() }); }')
        key = f"target.{target}.rustflags="
        (self.root / "archive.toml").write_text(key + json.dumps([f"-Lnative={native}", "-lstatic=probe"]))
        inline = key + json.dumps(["-L", f"native={native}", "-l", "static=probe"])
        for item, setting in (("0", "archive.toml"), ("1", inline)):
            with self.subTest(python=item):
                result = self.invoke("run", "--config", setting, "--target-dir", "out-" + item, RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "42")
                # Same name and cache, but changing the library kind must relink.
                shared = key + json.dumps([f"-Lnative={native}", "-ldylib=probe"])
                result = self.invoke("run", "--config", shared, "--target-dir", "out-" + item, RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "43")

        (self.root / "src/lib.rs").write_text("""
/// ```
/// #[link(name = "probe", kind = "static")]
/// unsafe extern "C" { fn value() -> u32; }
/// assert_eq!(unsafe { value() }, 42);
/// ```
pub fn native_library() {}
""")
        for item, option in (("0", "-L"), ("1", "--library-path")):
            with self.subTest(python=item, action="doctest"):
                setting = "build.rustdocflags=" + json.dumps([option, f"native={native}"])
                result = self.invoke("test", "--doc", "--config", setting, RUSTLE_PYTHON=item)
                self.assertIn("1 passed; 0 failed", result.stdout)

    def test_gnu_build_script_tools(self):
        self.require_clif()
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        target = self.env.get("CARGO_BUILD_TARGET", cli["TARGET"])
        gcc = cli["CROSS_LINKERS"].get(target, "gcc")
        ar = gcc.removesuffix("gcc") + "ar"
        suffix = target.replace("-", "_")
        for tool in ("CC", "AR"):
            self.env.pop(f"{tool}_{suffix}", None)
        (self.root / "value.c").write_text("unsigned value(void) { return 42; }")
        (self.root / "src/main.rs").write_text(
            'extern "C" { fn value() -> u32; } fn main() { println!("{}", unsafe { value() }); }')
        (self.root / "build.rs").write_text("""
use std::{env, path::PathBuf, process::Command};
fn main() {
    let target = env::var("TARGET").unwrap().replace('-', "_");
    let cc = env::var(format!("CC_{target}")).unwrap();
    let ar = env::var(format!("AR_{target}")).unwrap();
    let dir = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let object = dir.join("value.o");
    assert!(Command::new(cc).args(["-c", "value.c", "-o"]).arg(&object).status().unwrap().success());
    assert!(Command::new(ar).arg("rcs").arg(dir.join("libvalue.a")).arg(&object).status().unwrap().success());
    println!("cargo:rustc-link-search=native={}", dir.display());
    println!("cargo:rustc-link-lib=static=value");
}
""")
        (self.root / "tools.toml").write_text(f'[env]\nCC_{suffix}="{gcc}"\nAR_{suffix}="{ar}"\n')
        for item, args in (("0", ["--config", "tools.toml"]),
                           ("1", [f"--config=env.CC_{suffix}='{gcc}'", f"--config=env.AR_{suffix}='{ar}'"])):
            with self.subTest(python=item):
                result = self.invoke("run", "--target-dir", "build-" + item, *args, RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "42")

    def test_build_script_nested_cargo(self):
        self.require_clif()
        helper = self.root / "helper"
        (helper / "src").mkdir(parents=True)
        (helper / "Cargo.toml").write_text('[package]\nname="helper"\nversion="0.1.0"\nedition="2021"\n')
        (helper / "src/main.rs").write_text('fn main(){ println!("{}", std::env::consts::ARCH); }')
        (self.root / "build.rs").write_text("""
use std::{env, process::Command};
fn main() {
    // Reject a leaked lock before the child can block on it.
    assert!(env::var_os("CARGO_BUILD_BUILD_DIR").is_none());
    assert!(env::var_os("CARGO_TARGET_DIR").is_none());
    let target = env::var("TARGET").unwrap();
    let child = Command::new(env::var_os("CARGO").unwrap())
        .args(["run", "--offline", "--manifest-path", "helper/Cargo.toml",
               "--target-dir", "helper/cache", "--target", &target])
        .output().unwrap();
    assert!(child.status.success(), "{}", String::from_utf8_lossy(&child.stderr));
    let out = std::path::PathBuf::from(env::var_os("OUT_DIR").unwrap());
    std::fs::write(out.join("helper.trace"), &child.stderr).unwrap();
    println!("cargo:rustc-env=HELPER_ARCH={}", String::from_utf8(child.stdout).unwrap().trim());
}
""")
        (self.root / "src/main.rs").write_text(
            'fn main() { assert_eq!(env!("HELPER_ARCH"), std::env::consts::ARCH); println!("ok"); }')
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke("run", "--target-dir", "outer " + item,
                                     "--config=build.build-dir='intermediate " + item + "'", RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "ok")
                self.assertTrue(any((helper / "cache").rglob("debug/helper")))
                trace, = (self.root / ("intermediate " + item)).rglob("helper.trace")
                rows = [json.loads(line[8:]) for line in trace.read_text().splitlines()
                        if line.startswith("rustle: {")]
                self.assertTrue(rows and all(row["backend"] == "cranelift" and not row["llvm"]
                                             and not row["llvm_items"] for row in rows))
                shutil.rmtree(helper / "cache")

    def test_build_script_linked_c_main(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text(
            '#![no_main]\n#[unsafe(no_mangle)]\n'
            'pub extern "C" fn rust_start() -> i32 { println!("callback"); 0 }')
        (self.root / "start.c").write_text("extern int rust_start(void);\nint main(void) { return rust_start(); }\n")
        (self.root / "build.rs").write_text("""
fn main() {
    let obj = std::path::PathBuf::from(std::env::var_os("OUT_DIR").unwrap()).join("start.o");
    assert!(std::process::Command::new("cc").args(["-c", "start.c", "-o"])
        .arg(&obj).status().unwrap().success());
    println!("cargo:rustc-link-arg={}", obj.display());
}
""")
        for item in ("0", "1"):
            result = self.invoke("run", RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item)
            self.assertEqual(result.stdout.strip(), "callback")

    def test_build_script_callback_keeps_rustle_entry(self):
        self.require_clif()
        rattle = os.getenv("RUSTLE_RATTLE") or shutil.which("rattle") or ROOT / "target/tools/rattle"
        if not Path(rattle).is_file():
            self.skipTest("install Rattle")
        (self.root / "build.rs").write_text("fn main() {}")
        (self.root / "src/main.rs").write_text("""
#![no_std]
#![no_main]
#[no_mangle] pub extern "C" fn helper() -> u8 { 41 }
pub fn entry() -> u8 { 42 }
#[panic_handler] fn panic(_: &core::panic::PanicInfo) -> ! { loop {} }
""")
        for item in ("0", "1"):
            result = self.invoke("run", ok=False, RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                                 CARGO_TARGET_DIR=str(self.root / ("callback" + item)),
                                 RUSTLE_RATTLE=str(Path(rattle).resolve()))
            self.assertEqual(result.returncode, 42)
            self.assertIn("rustle-clif: host", result.stderr)

    def test_bare_entry_proc_macro_uses_host_backend(self):
        self.require_clif()
        rattle = os.getenv("RUSTLE_RATTLE") or shutil.which("rattle") or ROOT / "target/tools/rattle"
        if not Path(rattle).is_file():
            self.skipTest("install Rattle")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write("[lib]\nproc-macro=true\n")
        (self.root / "src/lib.rs").write_text("""
extern crate proc_macro;
use proc_macro::TokenStream;
#[proc_macro] pub fn answer(_: TokenStream) -> TokenStream { "42".parse().unwrap() }
""")
        (self.root / "src/main.rs").write_text("""
#![no_std]
#![no_main]
pub fn entry() -> u8 { clif_app::answer!() }
#[panic_handler] fn panic(_: &core::panic::PanicInfo) -> ! { loop {} }
""")
        for item in ("0", "1"):
            result = self.invoke("run", ok=False, RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                                 CARGO_TARGET_DIR=str(self.root / ("macro" + item)),
                                 RUSTLE_RATTLE=str(Path(rattle).resolve()))
            self.assertEqual(result.returncode, 42)
            self.assertIn("rustle-clif: host", result.stderr)

    def test_external_transitive_binary_artifact(self):
        self.require_clif()
        # No [workspace]. Cargo metadata --no-deps omits both path packages.
        for name in ("support", "bare"):
            dep = self.root / name
            (dep / "src").mkdir(parents=True)
            (dep / "Cargo.toml").write_text(f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2021"\n')
        (self.root / "support/src/lib.rs").write_text("")
        (self.root / "support/build.rs").write_text("fn main() {}")
        (self.root / "bare/src/main.rs").write_text("#![no_main]\npub fn entry() -> u8 { 42 }")
        with (self.root / "support/Cargo.toml").open("a") as manifest:
            manifest.write('[build-dependencies]\nbare={path="../bare",artifact="bin"}\n')
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\nsupport={path="support"}\n')
        for item in ("0", "1"):
            for args in (("-Zbindeps",), ("--config", "unstable.bindeps=true")):
                with self.subTest(python=item, args=args):
                    result = self.invoke("build", *args, RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                                         RUSTLE_CLIF_ONLY="1", ok=False)
                    self.assertIn("cannot produce a Rustle entry binary", result.stderr)

        config = self.root / ".cargo"
        config.mkdir(exist_ok=True)
        (config / "config.toml").write_text("include=['artifacts.toml']")
        (config / "artifacts.toml").write_text("[unstable]\nbindeps=true")
        for item in ("0", "1"):
            for action in ("build", "test"):
                with self.subTest(python=item, config=True, action=action):
                    result = self.invoke(action, "--target=host-tuple", RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                                         RUSTLE_CLIF_ONLY="1", ok=False)
                    self.assertIn("cannot produce a Rustle entry binary", result.stderr)

    def test_hosted_build_runs_bare_artifact(self):
        self.require_clif()
        rattle = os.getenv("RUSTLE_RATTLE") or shutil.which("rattle") or ROOT / "target/tools/rattle"
        if not Path(rattle).is_file():
            self.skipTest("install Rattle")
        dep = self.root / "answer"
        (dep / "src").mkdir(parents=True)
        (dep / "Cargo.toml").write_text('[package]\nname="answer"\nversion="0.1.0"\nedition="2021"\n')
        (dep / "src/lib.rs").write_text('#![no_std]\n#[inline(never)] pub fn value() -> u8 { 42 }')
        bare = self.root / "bare"
        (bare / "src").mkdir(parents=True)
        (bare / "Cargo.toml").write_text('[package]\nname="bare"\nversion="0.1.0"\nedition="2021"\n')
        with (bare / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\nanswer={path="../answer"}\n')
        (bare / "src/main.rs").write_text("""
#![no_std]
#![no_main]
pub fn entry() -> u8 { answer::value() }
#[panic_handler] fn panic(_: &core::panic::PanicInfo) -> ! { loop {} }
""")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[build-dependencies]\nbare={path="bare",artifact="bin"}\n')
        (self.root / "build.rs").write_text("""
fn main() {
    let tool = std::env::var_os("CARGO_BIN_FILE_BARE").unwrap();
    let status = std::process::Command::new(tool).status().unwrap();
    println!("cargo:rustc-env=ANSWER={}", status.code().unwrap());
}
""")
        (self.root / "src/main.rs").write_text('fn main() { println!("{}", env!("ANSWER")); }')
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke("run", "-Zbindeps", RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                                     RUSTLE_RATTLE=str(Path(rattle).resolve()))
                self.assertEqual(result.stdout.strip(), "42")

    def test_bare_entry_artifact_dependencies(self):
        self.require_clif()
        rattle = os.getenv("RUSTLE_RATTLE") or shutil.which("rattle") or ROOT / "target/tools/rattle"
        if not Path(rattle).is_file():
            self.skipTest("install Rattle")
        dep = self.root / "tool"
        (dep / "src").mkdir(parents=True)
        (dep / "Cargo.toml").write_text(
            '[package]\nname="tool"\nversion="0.1.0"\nedition="2021"\n'
            '[lib]\ncrate-type=["cdylib","staticlib"]\n')
        (dep / "src/main.rs").write_text('fn main() { println!("artifact ready"); }')
        (dep / "src/lib.rs").write_text('#[no_mangle] pub extern "C" fn answer() -> u32 { 42 }')
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\ntool={path="tool",artifact=["bin","cdylib","staticlib"],optional=true}\n'
                           'bare={path="bare",artifact="bin"}\n')
        bare = self.root / "bare"
        (bare / "src").mkdir(parents=True)
        (bare / "Cargo.toml").write_text('[package]\nname="bare"\nversion="0.1.0"\nedition="2021"\n')
        (bare / "src/main.rs").write_text("""
#![no_std]
#![no_main]
pub fn entry() -> u8 { 1 }
#[panic_handler] fn panic(_: &core::panic::PanicInfo) -> ! { loop {} }
""")
        (self.root / "src/main.rs").write_text("""
#![no_std]
#![no_main]
#[cfg(feature="tool")] const _: [&str; 3] = [
    env!("CARGO_BIN_FILE_TOOL"), env!("CARGO_CDYLIB_FILE_TOOL"), env!("CARGO_STATICLIB_FILE_TOOL")
];
#[cfg(feature="tool")] pub fn entry() -> u8 { 42 }
#[cfg(not(feature="tool"))] pub fn entry() -> u8 { 41 }
#[panic_handler] fn panic(_: &core::panic::PanicInfo) -> ! { loop {} }
""")
        for item in ("0", "1"):
            for flags, expected in (([], 41), (["-Ftool"], 42)):
                with self.subTest(python=item, flags=flags):
                    result = self.invoke("run", "-Zbindeps", *flags, ok=False, RUSTLE_ENGINE="auto",
                                         RUSTLE_PYTHON=item, CARGO_TARGET_DIR=str(self.root / ("out" + item)),
                                         RUSTLE_RATTLE=str(Path(rattle).resolve()))
                    self.assertEqual(result.returncode, expected, result.stderr[-800:] if not os.getenv("CI") else "")
                    self.assertEqual("Cranelift target" in result.stderr, bool(flags))
                    self.assertEqual('"backend":"cranelift"' in result.stderr, bool(flags))

    def test_bare_example_uses_dev_proc_macro(self):
        self.require_clif()
        rattle = os.getenv("RUSTLE_RATTLE") or shutil.which("rattle") or ROOT / "target/tools/rattle"
        if not Path(rattle).is_file():
            self.skipTest("install Rattle")
        dep = self.root / "macros"
        (dep / "src").mkdir(parents=True)
        (dep / "Cargo.toml").write_text(
            '[package]\nname="macros"\nversion="0.1.0"\nedition="2021"\n[lib]\nproc-macro=true\n')
        (dep / "src/lib.rs").write_text(
            'use proc_macro::TokenStream; #[proc_macro] pub fn answer(_: TokenStream) -> TokenStream {'
            '"42".parse().unwrap() }')
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dev-dependencies]\nmacros={path="macros"}\n')
        bare = """#![no_std]
#![no_main]
pub fn entry() -> u8 { 41 }
#[panic_handler] fn panic(_: &core::panic::PanicInfo) -> ! { loop {} }
"""
        (self.root / "src/main.rs").write_text(bare)
        (self.root / "examples").mkdir()
        (self.root / "examples/consumer.rs").write_text(bare.replace("41", "macros::answer!()"))
        for item in ("0", "1"):
            for flags, expected in (([], 41), (["--example", "consumer"], 42)):
                with self.subTest(python=item, flags=flags):
                    result = self.invoke("run", *flags, ok=False, RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                                         CARGO_TARGET_DIR=str(self.root / ("out" + item)),
                                         RUSTLE_RATTLE=str(Path(rattle).resolve()))
                    self.assertEqual(result.returncode, expected)
                    self.assertEqual("rustle-clif: host" in result.stderr, bool(flags))

    def test_feature_gated_host_dependency_of_bare_entry(self):
        self.require_clif()
        rattle = os.getenv("RUSTLE_RATTLE") or shutil.which("rattle") or ROOT / "target/tools/rattle"
        if not Path(rattle).is_file():
            self.skipTest("install Rattle")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\nbridge={path="bridge",optional=true}\n')
        for name, settings in (("bridge", '[dependencies]\nmacros={path="../macros"}'),
                               ("macros", "[lib]\nproc-macro=true")):
            dep = self.root / name
            (dep / "src").mkdir(parents=True)
            (dep / "Cargo.toml").write_text(
                f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2021"\n{settings}\n')
        (self.root / "macros/src/lib.rs").write_text("""
extern crate proc_macro;
use proc_macro::TokenStream;
#[proc_macro] pub fn answer(_: TokenStream) -> TokenStream { "42".parse().unwrap() }
""")
        (self.root / "bridge/src/lib.rs").write_text("#![no_std]\npub use macros::answer;")
        (self.root / "src/main.rs").write_text("""
#![no_std]
#![no_main]
#[cfg(feature="bridge")] pub fn entry() -> u8 { bridge::answer!() }
#[cfg(not(feature="bridge"))] pub fn entry() -> u8 { 41 }
#[panic_handler] fn panic(_: &core::panic::PanicInfo) -> ! { loop {} }
""")
        for item in ("0", "1"):
            for flags, expected in (([], 41), (["-Fbridge"], 42)):
                with self.subTest(python=item, flags=flags):
                    result = self.invoke("run", *flags, ok=False, RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                                         CARGO_TARGET_DIR=str(self.root / ("out" + item)),
                                         RUSTLE_RATTLE=str(Path(rattle).resolve()))
                    self.assertEqual(result.returncode, expected)
                    self.assertEqual("rustle-clif: host" in result.stderr, bool(flags))

    def test_no_std_exported_main_with_custom_harnesses(self):
        self.require_clif()
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write("""
[profile.dev]
panic = "abort"
[profile.release]
panic = "abort"
[[bin]]
name = "boot"
path = "src/main.rs"
test = false
bench = false
[[test]]
name = "runner"
path = "tests/runner.rs"
harness = false
[[bench]]
name = "measure"
path = "benches/measure.rs"
harness = false
""")
        (self.root / "src/lib.rs").write_text("#![no_std]\npub fn value() -> i32 { 7 }")
        (self.root / "src/main.rs").write_text("""
#![no_std]
#![no_main]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }
#[link(name="c")]
extern "C" {}
#[unsafe(export_name =
    "main")]
pub extern "C" fn boot() -> i32 { clif_app::value() }
""")
        for name in ("tests/runner.rs", "benches/measure.rs"):
            source = self.root / name
            source.parent.mkdir()
            source.write_text('fn main(){ assert_eq!(clif_app::value(), 7); println!("ran"); }')
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                           CARGO_TARGET_DIR=str(self.root / ("target" + item)))
                result = self.invoke("build", "--message-format=json", **env)
                artifacts = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
                exe = next(row["executable"] for row in artifacts if row.get("executable"))
                self.assertEqual(subprocess.run([exe], timeout=10).returncode, 7)
                self.invoke("build", "--all-targets", **env)
                for command, flag, name in (("test", "--test", "runner"), ("bench", "--bench", "measure")):
                    run = self.invoke(command, flag, name, **env)
                    self.assertEqual(run.stdout.strip(), "ran")

    def test_workspace_unified_feature_selects_bare_entry(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "Cargo.toml").write_text('[workspace]\nmembers=["fw","host"]\nresolver="2"\n')
        for name in ("fw", "host"):
            member = self.root / name
            (member / "src").mkdir(parents=True)
            (member / "Cargo.toml").write_text(
                f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2021"\n')
        (self.root / "fw/src/lib.rs").touch()
        (self.root / "fw/src/main.rs").write_text("#![no_main]")
        with (self.root / "fw/Cargo.toml").open("a") as f:
            f.write('[features]\ndriver=[]\n[[bin]]\nname="bare"\npath="src/main.rs"\nrequired-features=["driver"]\n')
        (self.root / "host/src/main.rs").write_text("fn main() {}")
        with (self.root / "host/Cargo.toml").open("a") as f:
            f.write('[dependencies]\nboard={package="fw",path="../fw",features=["driver"]}\n')
        for item in ("0", "1"):
            env = dict(RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
            (self.root / "mode.toml").write_text(
                '[unstable]\nfeature-unification=true\n[resolver]\nfeature-unification="workspace"\n')
            for args in ([], ["--workspace", "--bins"], ["-pfw", "-phost"],
                         ["-pfw", "--config=mode.toml"],
                         ["-pfw", "-Zfeature-unification", '--config=resolver.feature-unification="workspace"']):
                with self.subTest(python=item, args=args):
                    result = self.invoke("build", "-Zunstable-options", "--unit-graph", *args, ok=False, **env)
                    self.assertIn("cannot produce a Rustle entry binary", result.stderr)
            for args, expected in ((["--workspace", "--exclude", "host"], ["fw"]),
                                   (["-pfw", "-Zfeature-unification",
                                     '--config=resolver.feature-unification="selected"'], ["fw"]),
                                   (["--workspace", "-Zfeature-unification",
                                     '--config=resolver.feature-unification="package"'], ["fw", "host"])):
                with self.subTest(python=item, args=args):
                    result = self.invoke("build", "-Zunstable-options", "--unit-graph", *args, **env)
                    graph = json.loads(result.stdout)
                    self.assertCountEqual([graph["units"][i]["target"]["name"] for i in graph["roots"]], expected)

    def test_bare_with_ffi_library(self):
        self.require_clif()
        rattle = os.getenv("RUSTLE_RATTLE") or shutil.which("rattle") or ROOT / "target/tools/rattle"
        if not Path(rattle).is_file():
            self.skipTest("install Rattle")
        (self.root / "src/main.rs").write_text("""
/* Firmware /* bare executable */ */
#![no_std]
#![no_main]
pub fn entry() -> u8 { 42 }
#[panic_handler] fn panic(_: &core::panic::PanicInfo) -> ! { loop {} }
""")
        (self.root / "src/lib.rs").write_text(
            '#[no_mangle] pub extern "C" fn exported() -> i32 { std::hint::black_box(42) }')
        manifest = self.root / "Cargo.toml"
        base = manifest.read_text() + "[lib]\n"
        for item in ("0", "1"):
            for types, suffixes in ((["staticlib"], {".a"}), (["cdylib", "rlib"], {".so", ".rlib"})):
                with self.subTest(python=item, types=types):
                    manifest.write_text(base + "crate-type=" + json.dumps(types) + "\n")
                    build = self.invoke("build", "--message-format=json", RUSTLE_ENGINE="auto",
                                        RUSTLE_PYTHON=item, RUSTLE_RATTLE=str(Path(rattle).resolve()))
                    outputs = [json.loads(line) for line in build.stdout.splitlines()]
                    artifacts = [msg for msg in outputs if msg["reason"] == "compiler-artifact"]
                    library = next(msg for msg in artifacts if msg["target"]["kind"] == types)
                    self.assertTrue(suffixes <= {Path(file).suffix for file in library["filenames"]})
                    exe = next(msg["executable"] for msg in artifacts if msg["executable"])
                    self.assertEqual(subprocess.run([exe], timeout=10).returncode, 42)

    def test_no_main_library_example(self):
        self.require_clif()
        (self.root / "examples").mkdir()
        (self.root / "examples/ffi.rs").write_text(
            '#![no_main]\n#[no_mangle] pub extern "C" fn exported() -> i32 { 42 }')
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[[example]]\nname="ffi"\ncrate-type=["cdylib"]\n')
        for item, args in (("0", ["--examples"]), ("1", ["--example=ffi"])):
            with self.subTest(python=item):
                build = self.invoke("build", *args, "--message-format=json",
                                    RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item)
                outputs = [json.loads(line) for line in build.stdout.splitlines()]
                example = next(msg for msg in outputs if msg["reason"] == "compiler-artifact"
                               and msg["target"]["name"] == "ffi")
                self.assertTrue(any(Path(f).suffix == ".so" for f in example["filenames"]))

    def test_bare_binary_for_integration_test(self):
        self.require_clif()
        rattle = os.getenv("RUSTLE_RATTLE") or shutil.which("rattle") or ROOT / "target/tools/rattle"
        if not Path(rattle).is_file():
            self.skipTest("install Rattle")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[[bin]]\nname="clif_app"\npath="src/main.rs"\ntest=false\nbench=false\n')
        (self.root / "src/main.rs").write_text("""
#![no_std]
#![no_main]
pub fn entry() -> u8 { 42 }
#[panic_handler] fn panic(_: &core::panic::PanicInfo) -> ! { loop {} }
""")
        (self.root / "tests").mkdir()
        (self.root / "tests/smoke.rs").write_text("""
#[test] fn entry() {
    let status = std::process::Command::new(env!("CARGO_BIN_EXE_clif_app")).status().unwrap();
    assert_eq!(status.code(), Some(42));
}
""")
        for item, selection in (("0", "--tests"), ("1", "--all-targets")):
            with self.subTest(python=item, selection=selection):
                build = self.invoke("build", selection, "--message-format=json", RUSTLE_ENGINE="auto",
                                    RUSTLE_PYTHON=item, RUSTLE_RATTLE=str(Path(rattle).resolve()))
                outputs = [json.loads(line) for line in build.stdout.splitlines()]
                exe = next(msg["executable"] for msg in outputs if msg["reason"] == "compiler-artifact"
                           and msg["target"]["name"] == "smoke")
                result = subprocess.run([exe], timeout=30, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn("1 passed", result.stdout)
                tested = self.invoke("test", "--test", "smoke", "--", "--exact", "entry",
                                     RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                                     RUSTLE_RATTLE=str(Path(rattle).resolve()))
                self.assertIn("1 passed", tested.stdout)

    def test_failed_unit_graph_keeps_cargo_status(self):
        (self.root / "src/main.rs").write_text("#![no_main]")
        (self.root / "src/lib.rs").touch()
        for item in ("0", "1"):
            with self.subTest(python=item):
                failed = self.invoke("build", "--bin", "missing-*", RUSTLE_ENGINE="auto",
                                     RUSTLE_PYTHON=item, ok=False)
                self.assertEqual(failed.returncode, 101)
                self.assertEqual(failed.stderr.count("missing-*"), 1)
                self.assertNotIn("--unit-graph", failed.stderr)

    def test_workspace_glob_entry_selection(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "Cargo.toml").write_text('[workspace]\nmembers=["fw","lib"]\nresolver="2"\n')
        for name in ("fw", "lib"):
            member = self.root / name
            (member / "src").mkdir(parents=True)
            (member / "Cargo.toml").write_text(
                f'[package]\nname="board-{name}"\nversion="0.5.0"\nedition="2024"\n')
        (self.root / "fw/src/main.rs").write_text("#![no_main]")
        (self.root / "lib/src/lib.rs").touch()
        for item in ("0", "1"):
            for args, mixed in ((["-pboard-fw@0.5"], False), (["--package=*-fw"], False),
                                (["--workspace", "--exclude", "*-lib"], False),
                                (["--bin", "board-f*"], False), (["--package", "board-*"], True)):
                with self.subTest(python=item, args=args):
                    result = self.invoke("build", "-Zunstable-options", "--unit-graph", *args,
                                         RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1",
                                         RUSTLE_PYTHON=item, ok=False)
                    message = ("cannot produce a Rustle entry binary" if mixed else
                               "requires the Cranelift engine")
                    self.assertIn(message, result.stderr)

    def test_direct_harness_ignores_bare_binary(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text("#![no_main]")
        for src in ("src/lib.rs", "src/bin/host.rs", "examples/demo.rs"):
            path = self.root / src
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#[test] fn smoke() {}")
        for item in ("0", "1"):
            for target in ("--lib", "--bin=host", "--example=demo"):
                with self.subTest(python=item, target=target):
                    test = self.invoke("test", target, "--config", 'unstable.allow-features=["panic-abort-tests"]',
                                       RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                    self.assertIn("smoke ... ok", test.stdout)

    def test_default_harness_ignores_disabled_binary(self):
        self.require_clif()
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[[bin]]\nname="firmware"\npath="src/main.rs"\ntest=false\nbench=false\n')
        (self.root / "src/main.rs").write_text("#![no_main]")
        (self.root / "src/lib.rs").write_text("#[test] fn smoke() {}")
        for src in ("src/bin/host.rs", "examples/demo.rs"):
            path = self.root / src
            path.parent.mkdir()
            path.write_text("fn main() {}")
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                policy = ["--config", 'unstable.allow-features=["panic-abort-tests"]']
                test = self.invoke("test", *policy, **env)
                self.assertIn("smoke ... ok", test.stdout)
                for target in ("--tests", "--benches"):
                    self.invoke("build", target, *policy, **env)
                for target in ("--bin=host", "--example=demo", "--examples"):
                    self.invoke("build", "--tests", target, *policy, **env)
                for target in ("--all-targets", "--bin=firmware"):
                    rejected = self.invoke("build", "--tests", target, ok=False, **env)
                    self.assertIn("cannot produce a Rustle entry binary", rejected.stderr)

    def test_disabled_integration_does_not_select_bare_binary(self):
        self.require_clif()
        manifest = self.root / "Cargo.toml"
        with manifest.open("a") as stream:
            stream.write('[[bin]]\nname="fw"\npath="src/main.rs"\ntest=false\nbench=false\n'
                         '[[test]]\nname="extra"\ntest=false\n')
        (self.root / "src/main.rs").write_text("#![no_main]")
        (self.root / "src/lib.rs").write_text("#[test] fn smoke() {}")
        for src in ("tests/extra.rs", "benches/perf.rs"):
            path = self.root / src
            path.parent.mkdir()
            path.touch()
        policy = ["--config", 'unstable.allow-features=["panic-abort-tests"]']
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                for flags in ([], ["--tests"]):
                    result = self.invoke("test", *flags, *policy, **env)
                    self.assertIn("smoke ... ok", result.stdout)
                self.invoke("build", "--tests", *policy, **env)
                failed = self.invoke("test", "--test=extra", ok=False, **env)
                self.assertIn("cannot produce a Rustle entry binary", failed.stderr)
        with manifest.open("a") as stream:
            stream.write('[[bench]]\nname="perf"\ntest=true\n')
        for item in ("0", "1"):
            with self.subTest(python=item, benchmark=True):
                failed = self.invoke("test", ok=False, RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1",
                                     RUSTLE_PYTHON=item)
                self.assertIn("cannot produce a Rustle entry binary", failed.stderr)

    def test_disabled_benchmark_does_not_select_bare_binary(self):
        self.require_clif()
        manifest = self.root / "Cargo.toml"
        with manifest.open("a") as stream:
            stream.write('[[bin]]\nname="fw"\npath="src/main.rs"\ntest=false\nbench=false\n'
                         '[[bench]]\nname="perf"\nbench=false\n')
        (self.root / "src/main.rs").write_text("#![no_main]")
        (self.root / "src/lib.rs").write_text("#[test] fn smoke() {}")
        for src in ("tests/extra.rs", "benches/perf.rs"):
            path = self.root / src
            path.parent.mkdir()
            path.touch()
        policy = ["--config", 'unstable.allow-features=["panic-abort-tests"]']
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                self.invoke("bench", "--no-run", *policy, **env)
                self.invoke("build", "--benches", *policy, **env)
                self.invoke("build", "--benches", "--bench=perf", *policy, **env)
                for args in (["--bench=perf"], ["--benches", "--test=extra"]):
                    failed = self.invoke("build", *args, ok=False, **env)
                    self.assertIn("cannot produce a Rustle entry binary", failed.stderr)
        with manifest.open("a") as stream:
            stream.write('[[test]]\nname="extra"\nbench=true\n')
        for item in ("0", "1"):
            with self.subTest(python=item, integration=True):
                failed = self.invoke("build", "--benches", ok=False, RUSTLE_ENGINE="auto",
                                     RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                self.assertIn("cannot produce a Rustle entry binary", failed.stderr)

    def test_harness_binaries_are_package_local(self):
        self.require_clif()
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[workspace]\nmembers=["board"]\n')
        (self.root / "src/main.rs").write_text("fn main() {}")
        for src in ("tests/verify.rs", "benches/measure.rs"):
            path = self.root / src
            path.parent.mkdir()
            path.write_text("#[test] fn smoke() {}")
        board = self.root / "board"
        (board / "src").mkdir(parents=True)
        (board / "tests").mkdir()
        (board / "tests/extra.rs").touch()
        (board / "Cargo.toml").write_text(
            '[package]\nname="board"\nversion="0.1.0"\nedition="2021"\n'
            '[[bin]]\nname="fw"\npath="src/main.rs"\ntest=false\nbench=false\n'
            '[[test]]\nname="extra"\ntest=false\n')
        (board / "src/main.rs").write_text("#![no_main]")
        policy = ["--workspace", "--config", 'unstable.allow-features=["panic-abort-tests"]']
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                for target in ("--test=ver*", "--bench=measure", "--tests"):
                    result = self.invoke("test", target, *policy, **env)
                    self.assertIn("smoke ... ok", result.stdout)
                self.invoke("build", "--tests", *policy, **env)
                rejected = self.invoke("test", "--workspace", "--test=extra", ok=False, **env)
                self.assertIn("cannot produce a Rustle entry binary", rejected.stderr)

    def test_unselected_bare_example(self):
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/lib.rs").touch()
        (self.root / "examples").mkdir()
        (self.root / "examples/firmware.rs").write_text("#![no_main]")
        for item in ("0", "1"):
            for flags in (["-pclif_app@0.1", "--bin=clif_*"], ["-pclif_*", "--lib"]):
                with self.subTest(python=item, flags=flags):
                    self.invoke("build", *flags, "--config", "unstable.allow-features=[]",
                                RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)

    def test_filtered_harness_ignores_bare_example(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text("fn main() {}")
        (self.root / "examples").mkdir()
        (self.root / "examples/firmware.rs").write_text("#![no_main]")
        (self.root / "tests").mkdir()
        (self.root / "tests/check.rs").write_text("#[test] fn selected() {}")
        policy = ["--config", 'unstable.allow-features=["panic-abort-tests"]']
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                for target in ("--tests", "--test=check"):
                    result = self.invoke("test", target, *policy, **env)
                    self.assertIn("selected ... ok", result.stdout)
                self.invoke("build", "--tests", *policy, **env)
                self.invoke("bench", "--no-run", *policy, **env)
                for command in (["test"], ["build", "--all-targets"], ["build", "--tests", "--examples"]):
                    failed = self.invoke(*command, ok=False, **env)
                    self.assertIn("cannot produce a Rustle entry binary", failed.stderr)

    def test_auto_hosted_member_with_restricted_unstable_features(self):
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[workspace]\nmembers=["bare"]\n[dependencies]\nhelper={path="helper"}\n')
        helper = self.root / "helper"
        (helper / "src").mkdir(parents=True)
        (helper / "Cargo.toml").write_text('[package]\nname="helper"\nversion="0.1.0"\nedition="2021"\n')
        (helper / "src/lib.rs").write_text("pub fn smoke() {}")
        member = self.root / "bare"
        (member / "src").mkdir(parents=True)
        (member / "Cargo.toml").write_text(
            '[package]\nname="bare"\nversion="0.1.0"\nedition="2021"\n')
        (member / "src/main.rs").write_text("#![no_main]")
        (self.root / "src/main.rs").write_text('fn main() { println!("ok"); }\n#[test] fn smoke() { helper::smoke(); }')
        # The stock Cranelift component needs panic-abort-tests, but
        # Cargo's unstable-options must remain disabled.
        for item, selection in (("0", ["-pclif_app@0.1"]), ("1", ["--workspace", "--exclude=bare:0.1"])):
            with self.subTest(python=item):
                env = dict(RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                self.invoke("build", "-pclif_app@0.1", "--bin=clif_*", "--config", "unstable.allow-features=[]", **env)
                self.invoke("build", "-pclif_*", "--config", "unstable.allow-features=[]", **env)
                source = self.root.resolve().as_uri()
                self.invoke("build", "-p", source + "#clif_app@0.1", "--config", "unstable.allow-features=[]", **env)
                self.invoke("build", "--workspace", "--exclude=path+" + source + "/bare#0.1",
                            "--config", "unstable.allow-features=[]", **env)
                mismatch = self.invoke("build", "-p", source + "#clif_app@0.10", "--config",
                                       "unstable.allow-features=[]", ok=False, **env)
                self.assertEqual(mismatch.returncode, 101)
                self.assertIn("did not match any packages", mismatch.stderr)
                self.invoke("build", "-pc*i*_app", "--bin=cl?f_?pp", "--config", "unstable.allow-features=[]", **env)
                self.invoke("build", "--workspace", "--exclude=b??e", "--config", "unstable.allow-features=[]", **env)
                self.invoke("build", "-pcl[i-z]f_app", "--bin=cl[!o]f_a[p]p",
                            "--config", "unstable.allow-features=[]", **env)
                self.invoke("build", "--workspace", "--exclude=[a-d]are", "--config", "unstable.allow-features=[]", **env)
                policy = ["--config", 'unstable.allow-features=["panic-abort-tests"]']
                ran = self.invoke("run", "-p", "clif_app@0.1.0", *policy, **env)
                self.assertEqual(ran.stdout.strip(), "ok")
                tested = self.invoke("test", *selection, *policy, **env)
                self.assertIn("smoke ... ok", tested.stdout)
                absent = self.invoke("build", "-pbare@0.10", "--config", "unstable.allow-features=[]",
                                     ok=False, **env)
                self.assertEqual(absent.returncode, 101)
                self.assertIn("package ID specification `bare@0.10` did not match", absent.stderr)

        # An ordinary dependency outside --no-deps metadata cannot pull
        # in a binary artifact when bindeps is disabled.
        manifest = self.root / "Cargo.toml"
        original = manifest.read_text()
        manifest.write_text(original.replace("[workspace]", '[workspace]\nexclude=["helper"]'))
        for item in ("0", "1"):
            with self.subTest(python=item, external=True):
                tested = self.invoke("test", "-pclif_app@0.1", *policy, RUSTLE_ENGINE="auto",
                                     RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                self.assertIn("smoke ... ok", tested.stdout)
        manifest.write_text(original)

        # An artifact dependency of the helper can still select the bare
        # binary even when the harness explicitly names a hosted package.
        (helper / "build.rs").write_text("fn main() {}")
        with (helper / "Cargo.toml").open("a") as manifest:
            manifest.write('[build-dependencies]\nbare={path="../bare", artifact="bin"}\n')
        for item in ("0", "1"):
            with self.subTest(python=item, artifact=True):
                for action in ("build", "test"):
                    rejected = self.invoke(action, "-Zbindeps", "-pclif_app@0.1", ok=False,
                                           RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                    self.assertIn("cannot produce a Rustle entry binary", rejected.stderr)

    def test_versioned_run_keeps_default_binary(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "Cargo.toml").write_text('[workspace]\nmembers=["board"]\nresolver="2"\n')
        member = self.root / "board"
        (member / "src/bin").mkdir(parents=True)
        (member / "Cargo.toml").write_text(
            '[package]\nname="board"\nversion="0.5.1"\nedition="2024"\ndefault-run="firmware"\n')
        (member / "src/bin/firmware.rs").write_text("#![no_main]")
        (member / "src/bin/hosted.rs").write_text("fn main() {}")
        for item in ("0", "1"):
            for args in (["run", "-pboard@0.5"], ["r", "--package=board:0.5.1"],
                         ["watch", "--run", "--package", "board@0.5.1"]):
                with self.subTest(python=item, args=args):
                    result = self.invoke(*args, "--", "--bin", "hosted", RUSTLE_ENGINE="auto",
                                         RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item, ok=False)
                    self.assertIn("requires the Cranelift engine", result.stderr)

    def test_dependency_gated_entry_uses_cargo_cfg(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/main.rs").write_text("#![no_main]")
        (self.root / "src/lib.rs").touch()
        wire = self.root / "wire"
        (wire / "src").mkdir(parents=True)
        (wire / "src/lib.rs").touch()
        (wire / "Cargo.toml").write_text(
            '[package]\nname="wire"\nversion="0.1.0"\nedition="2021"\n[features]\njson=[]\n')
        manifest = self.root / "Cargo.toml"
        package = manifest.read_text()
        for cfg, active in (('all(unix,not(any(windows,target_os="none")))', True),
                            ('any(windows,all(unix,not(target_os="linux")))', False)):
            manifest.write_text(package + f"""
[[bin]]
name = "boot"
path = "src/main.rs"
required-features = ["codec/json"]
[target.'cfg({cfg})'.dependencies]
codec = {{ package = "wire", path = "wire", features = ["json"] }}
""")
            for item in ("0", "1"):
                with self.subTest(cfg=cfg, python=item):
                    result = self.invoke("build", "-Zunstable-options", "--unit-graph", "--target=host-tuple",
                                         RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item,
                                         ok=not active)
                    if active:
                        self.assertIn("cannot produce a Rustle entry binary", result.stderr)
                    else:
                        graph = json.loads(result.stdout)
                        self.assertFalse(any(u["target"]["name"] == "boot" for u in graph["units"]))

    def test_feature_gated_entry_and_linkable_library(self):
        self.require_clif()
        rattle = os.getenv("RUSTLE_RATTLE") or shutil.which("rattle") or ROOT / "target/tools/rattle"
        if not Path(rattle).is_file():
            self.skipTest("install Rattle")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write("""
[[bin]]
name = "boot"
path = "src/main.rs"
required-features = ["boot"]
[features]
boot = []
alias = ["boot"]
full = ["alias"]
""")
        (self.root / "src/lib.rs").write_text("""
#![no_std]
#[inline(never)]
pub fn compute(x: u8) -> u8 { x.wrapping_add(2) }
""")
        (self.root / "src/main.rs").write_text("""
#![no_std]
#![no_main]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }
pub fn entry() -> u8 { clif_app::compute(40) }
""")
        consumer = self.root / "consumer.rs"
        consumer.write_text("fn main() { assert_eq!(clif_app::compute(40), 42); }")
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item, RUSTLE_RATTLE=str(Path(rattle).resolve()),
                           CARGO_TARGET_DIR=str(self.root / ("target" + item)))
                result = self.invoke("build", "--features=full", "--message-format=json", **env)
                artifacts = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
                exe = next(row["executable"] for row in artifacts if row.get("executable"))
                self.assertEqual(subprocess.run([exe], timeout=10).returncode, 42)
                lib = next(Path(f) for row in artifacts for f in row.get("filenames", []) if f.endswith(".rlib"))
                # The upstream preview is abort-only. Rustc must reject an
                # unwind consumer there, while patched Cranelift permits both.
                abort_only = "Cranelift panic=abort, no catch_unwind recovery" in result.stderr
                self.assertTrue(lib.is_file() and lib.with_suffix(".rmeta").is_file(),
                                "missing rlib or metadata")
                for panic in ("abort", "unwind"):
                    with self.subTest(panic=panic):
                        args = ["rustc", NIGHTLY, "--edition=2021", f"-Cpanic={panic}",
                                "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                                "--extern", f"clif_app={lib}", "--extern", f"clif_app={lib.with_suffix('.rmeta')}"]
                        if "RUSTLE_SYSROOT" in self.env:
                            args.extend(["--sysroot", self.env["RUSTLE_SYSROOT"]])
                        binary = self.root / ("consumer-" + panic)
                        compiled = subprocess.run([*args, str(consumer), "-o", str(binary)], env=self.env,
                                                  capture_output=True, timeout=30)
                        errors = compiled.stderr
                        mismatch = (b"requires panic strategy `abort`" in errors and
                                    b"strategy of `unwind`" in errors)
                        codes = re.findall(rb"error\[(E[0-9]{4})\]", errors)
                        reason = ("panic strategy" if mismatch else
                                  codes[0].decode() if codes else
                                  "linker" if b"linking with" in errors else "rustc")
                        if abort_only and panic == "unwind":
                            self.assertTrue(compiled.returncode != 0 and mismatch,
                                            f"expected incompatible panic strategies ({reason})")
                        else:
                            self.assertEqual(compiled.returncode, 0, f"consumer failed ({reason})")
                            self.assertEqual(subprocess.run([str(binary)], timeout=10).returncode, 0)
                result = self.invoke("build", "--features=full", RUSTFLAGS="-Cpanic=unwind", ok=False, **env)
                self.assertIn("panic=unwind", result.stderr)

        # Include both kinds of executable in a single Cargo invocation.
        (self.root / "src/bin").mkdir()
        (self.root / "src/bin/host.rs").write_text(consumer.read_text())
        (self.root / "examples").mkdir()
        shutil.copyfile(self.root / "src/main.rs", self.root / "examples/bootdemo.rs")
        for item in ("0", "1"):
            for flags, expected in (
                ([], {"boot": 42, "host": 0}),
                (["--lib", "--bin=boot"], {"boot": 42}),
                (["--lib", "--bins", "--examples"], {"boot": 42, "bootdemo": 42, "host": 0}),
            ):
                with self.subTest(python=item, flags=flags):
                    result = self.invoke("build", *flags, "--features=full", "--message-format=json",
                                         RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                                         RUSTLE_RATTLE=str(Path(rattle).resolve()),
                                         CARGO_TARGET_DIR=str(self.root / ("mixed" + item)))
                    artifacts = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
                    outputs = {row["target"]["name"]: subprocess.run([row["executable"]], timeout=10).returncode
                               for row in artifacts if row.get("executable")}
                    self.assertEqual(outputs, expected)

    def test_native_build_script_defaults(self):
        self.require_clif()
        # Exercise the automatic checkout path without portable activation.
        self.env.pop("RUSTLE_ENGINE")
        for key in ("CC", "CXX", "AR", "RANLIB", "NM"):
            self.env.pop(key, None)
        (self.root / "answer.c").write_text("int answer(void) { return 42; }")
        (self.root / "build.rs").write_text("""
use std::{env, path::PathBuf, process::Command};
fn main() {
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    for (key, name) in [("CC", "gcc"), ("CXX", "g++"), ("AR", "gcc-ar"),
                        ("RANLIB", "gcc-ranlib"), ("NM", "gcc-nm")] {
        assert_eq!(env::var(key).unwrap(), name);
    }
    assert!(Command::new(env::var_os("CC").unwrap())
        .args(["-c", "answer.c", "-o"]).arg(out.join("answer.o")).status().unwrap().success());
    assert!(Command::new(env::var_os("AR").unwrap()).current_dir(&out)
        .args(["crs", "libanswer.a", "answer.o"]).status().unwrap().success());
    println!("cargo:rustc-link-search=native={}", out.display());
    println!("cargo:rustc-link-lib=static=answer");
}
""")
        (self.root / "src/main.rs").write_text(
            'extern "C" { fn answer() -> i32; } fn main() { println!("{}", unsafe { answer() }); }')
        for python in ("0", "1"):
            with self.subTest(python=python):
                result = self.invoke("run", RUSTLE_PYTHON=python)
                self.assertEqual(result.stdout.strip(), "42")
                self.assertIn('"backend":"cranelift"', result.stderr)

    def test_direct_plugin_rejects_clif_only_conflicts(self):
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        self.env.update(RUSTLE_CLIF_ONLY="1", RUSTLE_HOSTED="1")
        for change in ({"RUSTLE_MIR_ADAPTER": "unexpected-adapter"},
                       {"RUSTLE_MIR_ADAPTER": "", "RUSTLE_MODE": "daemon"},
                       {"RUSTLE_ENGINE": "hosted"}, {"RUSTLE_HOSTED": "0"},
                       {"RUSTLE_OHM_MIR": "1"}, {"RUSTLE_CLIF_ONLY": "yes"}):
            with self.subTest(change=change):
                result = subprocess.run(
                    ["rustc", NIGHTLY, f"-Zcodegen-backend={PLUGIN.resolve()}", "--print=cfg"],
                    cwd=self.root, env={**self.env, **change}, capture_output=True, timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"RUSTLE_CLIF_ONLY", result.stderr)
                self.assertNotIn(b"internal compiler error", result.stderr)

    def test_inherited_llvm_output_rejected(self):
        self.require_clif()
        for python in ("0", "1"):
            for name, flags in (("CARGO_ENCODED_RUSTFLAGS", "--emit=link,llvm-bc=ignored.bc"),
                                ("RUSTFLAGS", "--emit llvm-ir=ignored.ll")):
                with self.subTest(python=python, variable=name):
                    result = self.invoke("build", ok=False, RUSTLE_PYTHON=python, **{name: flags})
                    self.assertIn("Cranelift cannot emit LLVM IR or bitcode", result.stderr)
                    self.assertFalse((self.root / flags.rsplit("=", 1)[1]).exists())

    def test_inherited_llvm_options_with_explicit_target(self):
        self.require_clif()
        for python in ("0", "1"):
            for variable, flags, option in (
                ("RUSTFLAGS", "-Zllvm-writable=yes", "llvm-writable"),
                ("CARGO_ENCODED_RUSTFLAGS", "-Z\x1finline_llvm=no", "inline-llvm"),
            ):
                with self.subTest(python=python, variable=variable):
                    result = self.invoke("build", "--target", "x86_64-unknown-linux-gnu",
                                         ok=False, RUSTLE_PYTHON=python, **{variable: flags})
                    self.assertIn(f"Cranelift does not support `{option}`", result.stderr)

    def configure_direct_clif(self):
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        if "RUSTLE_CLIF_BACKEND" not in self.env:
            sysroot = Path(subprocess.check_output(["rustc", NIGHTLY, "--print", "sysroot"],
                                                   text=True).strip())
            backend = next(sysroot.glob("lib/rustlib/*/codegen-backends/librustc_codegen_cranelift*.so"), None)
            if backend is None:
                self.skipTest("install the matching Cranelift component")
            self.env["RUSTLE_CLIF_BACKEND"] = str(backend)
        self.env.update(RUSTLE_CLIF_ONLY="1", RUSTLE_HOSTED="1")

    def test_autocfg_stdin_probe_is_disposable_only(self):
        self.configure_direct_clif()
        env = dict(self.env, RUSTLE_WRAPPING="1", RUSTUP_TOOLCHAIN=NIGHTLY.removeprefix("+"))
        out = self.root / "probe output"
        out.mkdir()
        probe = ["--crate-name", "autocfg_0123456789abcdef_2", "--crate-type=lib",
                 "--out-dir", str(out), "--emit=llvm-ir", "--edition", "2021",
                 "--target", "x86_64-unknown-linux-gnu", "-Cpanic=abort"]
        for wrapper in (CLI, ROOT / "bin/rustle-cli.py"):
            with self.subTest(wrapper=wrapper.name):
                def run(extra, source="#![no_std]\npub fn step(x: u32) -> u32 { x + 1 }"):
                    return subprocess.run([wrapper, "rustc", *probe, *extra, "-"],
                                          input=source, cwd=self.root, env=env,
                                          capture_output=True, text=True, timeout=30)

                # The real autocfg probe uses the status of a stdin compile.
                # Its IR is disposable, but invalid source must still fail.
                self.assertEqual(run([]).returncode, 0)
                invalid = run([], "#![no_std]\npub fn step() { missing_item(); }")
                self.assertNotEqual(invalid.returncode, 0)
                self.assertIn("missing_item", invalid.stderr)
                for extra in (["-o", "requested.ll"], ["-orequested.ll"],
                              ["--emit=metadata"], ["--emit", "llvm-bc=out.bc"]):
                    blocked = run(extra)
                    self.assertNotEqual(blocked.returncode, 0)
                    self.assertIn("Cranelift cannot emit LLVM IR or bitcode", blocked.stderr)
                self.assertFalse(list(out.iterdir()))
                self.assertFalse((self.root / "requested.ll").exists())
                self.assertFalse((self.root / "out.bc").exists())

    def test_direct_plugin_rejects_llvm_outputs_before_metadata(self):
        out = self.root / "out"
        out.mkdir()
        command = ["rustc", NIGHTLY, f"-Zcodegen-backend={PLUGIN.resolve()}", "-Cpanic=abort",
                   "-Zalways-encode-mir", "-Zunstable-options", "--crate-type=rlib",
                   "--out-dir", out, "src/main.rs"]
        for hosted in (False, True):
            if hosted:
                self.configure_direct_clif()
            for kind in ("llvm-ir", "llvm-bc", "thin-link-bitcode"):
                with self.subTest(hosted=hosted, kind=kind):
                    (self.root / "outputs.args").write_text(
                        f"--emit=metadata\n--emit\n{kind}=out/requested\n")
                    result = subprocess.run([*command, "@outputs.args"], cwd=self.root, env=self.env,
                                            text=True, capture_output=True, timeout=30)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"--emit={kind} is not supported by Rustle", result.stderr)
                    self.assertFalse(list(out.iterdir()))
            # A destination named after a rejected kind is still a metadata request.
            metadata = out / "llvm-ir"
            good = subprocess.run([*command, f"--emit=metadata={metadata}"], cwd=self.root,
                                  env=self.env, text=True, capture_output=True, timeout=30)
            self.assertEqual(good.returncode, 0, "metadata-only compilation failed")
            self.assertGreater(metadata.stat().st_size, 0)
            metadata.unlink()

    def test_direct_plugin_without_quick(self):
        self.configure_direct_clif()
        (self.root / "leaf.rs").write_text("#![no_std]\npub fn leaf(x: u32) -> u32 { x.wrapping_add(1) }\n")
        for mode in ("oneshot", "daemon"):
            with self.subTest(mode=mode):
                output = self.root / f"lib{mode}.rlib"
                result = subprocess.run(
                    ["rustc", NIGHTLY, f"-Zcodegen-backend={PLUGIN.resolve()}", "-Cpanic=abort",
                     "-Cembed-bitcode=no", "--crate-type=rlib", "leaf.rs", "-o", output],
                    cwd=self.root, env={**self.env, "RUSTLE_MODE": mode}, text=True,
                    capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 0, "direct Cranelift compilation failed")
                self.assertTrue(output.is_file())
                rows = [json.loads(line[8:]) for line in result.stderr.splitlines()
                        if line.startswith("rustle: {")]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["backend"], "cranelift")
                self.assertGreater(rows[0]["cranelift_items"], 0)
                self.assertEqual(rows[0]["rattle_functions"], 0)
                self.assertFalse(rows[0]["llvm"])

    def test_target_sysroot_cannot_authorize_unstamped_backend(self):
        # Exercise the plugin itself, independently of the two CLI checks.
        directory = self.root / "lib/rustlib/x86_64-unknown-linux-gnu/codegen-backends"
        directory.mkdir(parents=True)
        fake = directory / "librustc_codegen_cranelift.so"
        fake.touch()
        result = subprocess.run(
            ["rustc", NIGHTLY, "--sysroot", str(self.root), f"-Zcodegen-backend={PLUGIN.resolve()}",
             "--print=cfg"], cwd=self.root, capture_output=True, timeout=30, text=True,
            env={**self.env, "RUSTLE_HOSTED": "1", "RUSTLE_CLIF_BACKEND": str(fake)})
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue("expected the matching Cranelift component" in result.stderr)

    def daemon_links(self):
        self.require_clif()
        links = self.root / "links"
        self.env.update(RUSTLE_MODE="daemon", RUSTLE_SOCKET=str(self.root / "ipc/d"),
                        CARGO_PROFILE_DEV_DEBUG="0", RUSTLE_LINK_TRACE=str(links))
        self.addCleanup(subprocess.run, [ROOT / "bin/rustle-driver", "daemon", "stop"],
                        env=self.env, capture_output=True, timeout=15)
        return links

    def test_daemon_delta(self):
        links = self.daemon_links()
        self.env["CARGO_INCREMENTAL"] = "0"
        source = self.root / "src/main.rs"
        app = ('#[inline(never)] pub fn transform(x:u8)->u8 { x ^ 3 }\n'
               '#[inline(never)] pub fn unchanged(x:u8)->u8 { x ^ 9 }\n'
               'fn main(){println!("value {} {}", transform(41), unchanged(0));}')
        for idx, (code, expected) in enumerate([
                (app, "value 42 9"),
                (app.replace("^ 3", "^ 1"), "value 40 9"),
                (app.replace("value", "other"), "other 42 9")]):
            source.write_text(code)
            result = self.invoke("run")
            self.assertEqual(result.stdout.strip(), expected)
            leaves = [json.loads(line.split(": ", 1)[1]) for line in result.stderr.splitlines()
                      if line.startswith("rustle-leaves: ")]
            self.assertTrue(leaves, "missing leaf events" if os.getenv("CI") else result.stderr)
            if idx == 1:
                self.assertIn({"sent": 1, "reused": 1}, leaves)
            self.assertTrue(links.exists())
            event = json.loads(links.read_text().splitlines()[-1])
            if idx != 1:
                self.assertFalse(event["hit"])
            elif event["hit"]:
                self.assertEqual(event["changed"], 1)

    def test_watch_daemon_quick_cast_edits(self):
        self.require_clif()
        source = self.root / "src/main.rs"
        adapter = self.env.get("RUSTLE_MIR_ADAPTER") or shutil.which("rustle-mir-adapter")
        subprocess.run(["cargo", NIGHTLY, "generate-lockfile", "--offline"], env=self.env,
                       cwd=self.root, check=True, capture_output=True, timeout=30)
        # Changing only the signedness of the intermediate cast (opcode 24)
        # must invalidate one body. Reverting should reuse both cached bodies.
        original = """#[inline(never)]
fn widen(x: u64) -> i64 { x as i8 as i64 }
#[inline(never)]
fn zero(x: u64) -> bool { (x as u8) < 1 }
fn main() { println!("casts {} {} {}", widen(255), widen(384), zero(256)); }
"""
        edits = ((original, "casts -1 -128 true", 2),
                 (original.replace("as i8", "as u8"), "casts 255 128 true", 1),
                 (original, "casts -1 -128 true", 0))
        cases = [("0", "0"), ("1", "0")]
        if CLI.with_name("rustle-rustc").is_file():
            cases.append(("0", "1"))
        for item, resident in cases:
            with self.subTest(python=item, resident=resident), tempfile.TemporaryDirectory() as temp:
                # Keep daemon traffic and the log outside the watched tree.
                state = Path(temp)
                log = state / "log"
                starts = state / "workers"
                wrapper = state / "adapter"
                wrapper.write_text('#!/bin/sh\nif [ "$1" = --leaves-server ]; then\n'
                                   '    echo started >> "$TEST_WORKERS"\nfi\n'
                                   'exec "$TEST_ADAPTER" "$@"\n')
                wrapper.chmod(0o700)
                env = dict(self.env, RUSTLE_PYTHON=item, RUSTLE_MODE="daemon",
                           RUSTLE_RESIDENT=resident,
                           RUSTLE_MIR_ADAPTER=str(wrapper), RUSTLE_SOCKET=str(state / "ipc/d"),
                           TEST_ADAPTER=str(Path(adapter).resolve()), TEST_WORKERS=str(starts),
                           CARGO_INCREMENTAL="0", CARGO_PROFILE_DEV_DEBUG="0", CARGO_TERM_COLOR="never")
                source.write_text(original)
                with log.open("w") as stream:
                    watch = subprocess.Popen(
                        ["cargo", NIGHTLY, "rustle", "watch", "--run", "--locked", "--offline"],
                        cwd=self.root, env=env, stdout=stream, stderr=subprocess.STDOUT,
                        start_new_session=True)
                marker = "rustle: cargo run exit status: 0, waiting for edits"
                try:
                    for index, (code, expected, sent) in enumerate(edits):
                        if index:
                            source.write_text(code)
                        deadline = time.monotonic() + 90
                        while time.monotonic() < deadline and watch.poll() is None:
                            runs = log.read_text(errors="replace").split(marker)
                            if len(runs) > index + 1:
                                break
                            if any(s.startswith("rustle: cargo run exit status: ")
                                   and s.endswith(", waiting for edits") for s in runs[-1].splitlines()):
                                self.fail(f"cast build failed at edit {index}")
                            time.sleep(0.05)
                        else:
                            self.fail(f"missing cast watch result at edit {index}")
                        lines = runs[index].splitlines()
                        self.assertEqual([s for s in lines if s.startswith("casts ")], [expected])
                        if resident == "1":
                            self.assertTrue(any("resident compiler status 0" in s for s in lines))
                        leaves = [json.loads(s.split(": ", 1)[1]) for s in lines
                                  if s.startswith("rustle-leaves: ")]
                        self.assertEqual(leaves, [{"sent": sent, "reused": 2 - sent}])
                        traces = [json.loads(s[8:]) for s in lines if s.startswith("rustle: {")]
                        self.assertEqual(sum(t["rattle_functions"] for t in traces), 2)
                        self.assertTrue(all(t["backend"] == "cranelift" and not t["llvm"]
                                            and not t["llvm_items"] for t in traces))
                    self.assertEqual(starts.read_text().splitlines(), ["started"])
                finally:
                    if watch.poll() is None:
                        os.killpg(watch.pid, signal.SIGTERM)
                    watch.wait(timeout=15)
                    subprocess.run([ROOT / "bin/rustle-driver", "daemon", "stop"],
                                   env=env, capture_output=True, timeout=15)

    def test_daemon_libtest_and_doctest_after_edit(self):
        links = self.daemon_links()
        (self.root / "src/main.rs").unlink()
        library = self.root / "src/lib.rs"
        original = """/// ```
/// assert_eq!(clif_app::flip(41), 42);
/// ```
#[inline(never)] pub fn flip(x:u8)->u8 { x ^ 3 }
#[test] fn same_value() { assert_eq!(flip(41), 42); }
"""

        def passing(code):
            library.write_text(code)
            result = self.invoke("test")
            self.assertTrue("same_value ... ok" in result.stdout)
            self.assertTrue("src/lib.rs - flip" in result.stdout)
            self.assertEqual(result.stdout.count("1 passed"), 2)
            self.assertTrue("rustle-clif: rustdoc" in result.stderr)
            self.assertTrue("rustle-leaves: " in result.stderr)
            traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
                      if line.startswith("rustle: {")]
            self.assertTrue(traces and all(t["backend"] == "cranelift" and
                                          not t["llvm"] and not t["llvm_items"] for t in traces))

        passing(original)
        self.assertTrue(links.is_file())
        before = len(links.read_text().splitlines())
        edited = original.replace("^ 3", "^ 1")
        library.write_text(edited)
        failed = self.invoke("test", ok=False)
        self.assertTrue("same_value ... FAILED" in failed.stdout and "left: 40" in failed.stdout)
        events = links.read_text().splitlines()[before:]
        self.assertTrue(events)
        event = json.loads(events[-1])
        if event["hit"]:
            self.assertEqual(event["changed"], 1)

        # Cargo stops at a failing libtest. Run rustdoc separately against
        # the same changed rlib before updating either expectation.
        doc = self.invoke("test", "--doc", ok=False)
        self.assertTrue("src/lib.rs - flip" in doc.stdout and "left: 40" in doc.stdout)
        passing(edited.replace("42", "40"))
        rejected = self.invoke("test", "--doc", ok=False,
                               RUSTDOCFLAGS="-Zunstable-options --doctest-build-arg=-Zcodegen-backend=other")
        self.assertTrue("conflicting backend or linker" in rejected.stderr)

    def test_mtime_on_use(self):
        self.require_clif()
        for item in ("0", "1"):
            with self.subTest(python=item):
                output = self.root / ("cache-" + item)

                def check(enabled):
                    result = self.invoke("check", "--target-dir", str(output), "--message-format=json",
                                         "--config=unstable.mtime-on-use=" + enabled, RUSTLE_PYTHON=item)
                    event, = [row for line in result.stdout.splitlines()
                              if (row := json.loads(line))["reason"] == "compiler-artifact"]
                    return event["fresh"]

                self.assertFalse(check("false"))
                stamp, = output.rglob("fingerprint/bin-clif_app")
                # Simulate an old cache entry without waiting for the filesystem clock.
                os.utime(stamp, (1_000_000_000, 1_000_000_000))
                before = stamp.stat().st_mtime_ns
                self.assertTrue(check("false"))
                self.assertEqual(stamp.stat().st_mtime_ns, before)
                self.assertTrue(check("true"))
                self.assertGreater(stamp.stat().st_mtime_ns, before)

    def test_split_build_directory(self):
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/main.rs").write_text("fn main() {}\n#[test] fn probe() {}")
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1",
                           CARGO_BUILD_BUILD_DIR="{workspace-root}/intermediate dir")

                def artifact(target, *args):
                    result = self.invoke(*args, "--target-dir", target, "--message-format=json", **env)
                    event, = [row for line in result.stdout.splitlines()
                              if (row := json.loads(line))["reason"] == "compiler-artifact"
                              and row["executable"]]
                    return Path(event["executable"]), event["fresh"]

                binary, _ = artifact("final", "build", "--config=unstable.fine-grain-locking=true")
                self.assertTrue(binary.is_relative_to(self.root / "final/rustle"))
                intermediate = self.root / "intermediate dir/rustle"
                self.assertTrue(any(intermediate.rglob("build/clif_app/*/.lock")))
                self.assertFalse(any((self.root / "final/rustle").rglob("build/clif_app/*/.lock")))
                first, fresh = artifact("final", "test", "--no-run")
                self.assertFalse(fresh)
                self.assertTrue(first.is_relative_to(self.root / "intermediate dir/rustle"))
                self.assertEqual(artifact("final", "test", "--no-run"), (first, True))
                other, fresh = artifact("elsewhere", "test", "--no-run")
                self.assertFalse(fresh)
                self.assertNotEqual(first, other)
                self.assertEqual(artifact("final", "test", "--no-run"), (first, True))
                result = self.invoke("test", "--target-dir", "final", **env)
                self.assertIn("probe ... ok", result.stdout)

    def test_build_directory_config_precedence(self):
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        config = self.root / ".cargo/config.toml"
        config.parent.mkdir()
        config.write_text('[build]\ntarget-dir="results"\nbuild-dir="{workspace-root}/configured"\n')
        for item in ("0", "1"):
            with self.subTest(python=item):
                def check(folder, *args, **extra):
                    run = self.invoke("t", "--no-run", "--message-format=json",
                                      "--config=build.jobs=1", *args, RUSTLE_PYTHON=item,
                                      RUSTLE_CLIF_ONLY="1", **extra)
                    event, = [row for line in run.stdout.splitlines()
                              if (row := json.loads(line))["reason"] == "compiler-artifact"
                              and row["executable"]]
                    self.assertTrue(Path(event["executable"]).is_relative_to(self.root / folder / "rustle"))

                check("configured", "--target-dir", "separate")
                check("from env", CARGO_BUILD_BUILD_DIR="from env")
                check("inline", "--config", "build.build-dir='inline'", CARGO_BUILD_BUILD_DIR="from env")
                check("other", '--config=build.build-dir="{workspace-root}/other"')
                check("quoted", "--config", "build . 'build-dir'='quoted'", "--config=term.color='never'",
                      "--config=term.hyperlinks=false", "--config=term.unicode=true",
                      "--config=term.progress.term-integration=false",
                      "--config=term.progress.when='never'", "--config=term.quiet=true")
        self.assertTrue((self.root / "results/rustle").is_dir())

    def test_target_directory_config_precedence(self):
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        config = self.root / ".cargo/config.toml"
        config.parent.mkdir()
        config.write_text('[build]\ntarget-dir="shared"\nbuild-dir="shared"\n')
        for item in ("0", "1"):
            with self.subTest(python=item):
                def check(folder, *args, **extra):
                    result = self.invoke(*args, "--message-format=json", RUSTLE_PYTHON=item,
                                         RUSTLE_CLIF_ONLY="1", **extra)
                    artifact, = [row for line in result.stdout.splitlines()
                                 if (row := json.loads(line))["reason"] == "compiler-artifact"
                                 and row["executable"]]
                    self.assertTrue(Path(artifact["executable"]).is_relative_to(self.root / folder / "rustle"))

                inline = "--config=build.target-dir='inline dir'"
                check("inline dir", "b", inline, CARGO_BUILD_TARGET_DIR="from build env")
                check("from env", "b", inline, CARGO_TARGET_DIR="from env")
                check("quoted", "b", '--config="build" . target-dir="quoted"')
                check("explicit", "b", "--config", "'build'.'target-dir'='quoted'", "--target-dir=explicit")
                check("explicit", "b", "--config", "build.target-dir='inline dir'",
                      "--target-dir=explicit", CARGO_TARGET_DIR="from env")
                check("shared", "t", "--no-run", "--target-dir=explicit")
                check("temp", "t", "--no-run", inline, "--config", "build.build-dir='temp'")

    def test_watch_new_path_dependency(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        with tempfile.TemporaryDirectory() as outer:
            dep = Path(outer) / "dep"
            (dep / "src").mkdir(parents=True)
            (dep / "Cargo.toml").write_text('[package]\nname="dep"\nversion="0.1.0"\nedition="2021"\n')
            source = dep / "src/lib.rs"
            app = self.root / "src/main.rs"
            manifest = self.root / "Cargo.toml"
            package = manifest.read_text()
            for item in ("0", "1"):
                with self.subTest(python=item), tempfile.NamedTemporaryFile() as log:
                    manifest.write_text(package)
                    app.write_text('fn main(){ println!("initial run"); }')
                    source.write_text("pub const VALUE: u32 = 41;")
                    self.invoke("generate-lockfile")
                    env = dict(self.env, RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                    proc = subprocess.Popen(
                        ["cargo", NIGHTLY, "rustle", "watch", "--run", "--offline"],
                        cwd=self.root, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)

                    def wait_for(marker):
                        deadline = time.monotonic() + 100
                        while time.monotonic() < deadline and proc.poll() is None:
                            if marker in Path(log.name).read_text(errors="replace"):
                                return
                            time.sleep(0.05)
                        self.fail(f"missing watch output: {marker}")

                    try:
                        wait_for("initial run")
                        manifest.write_text("[package")
                        wait_for("invalid workspace, waiting for edits")
                        app.write_text('fn main(){ println!("newdep {}", dep::VALUE); }')
                        manifest.write_text(package + '[dependencies]\ndep={path=' + json.dumps(str(dep)) + '}\n')
                        wait_for("workspace manifest changed")
                        wait_for("newdep 41")
                        source.write_text("pub const VALUE: u32 = 42;")
                        wait_for("newdep 42")
                    finally:
                        if proc.poll() is None:
                            os.killpg(proc.pid, signal.SIGTERM)
                        proc.wait(timeout=15)

    def test_watch_external_path_dependency(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        with tempfile.TemporaryDirectory() as outer:
            leaf = Path(outer) / "leaf"
            (leaf / "src").mkdir(parents=True)
            (leaf / "Cargo.toml").write_text('[package]\nname="leaf"\nversion="0.1.0"\nedition="2021"\n')
            nested = leaf / "src/lib.rs"
            nested.write_text("pub const VALUE: u32 = 45;")
            (Path(outer) / "Cargo.toml").write_text(
                '[workspace]\nmembers=["dep","leaf"]\nresolver="2"\n[workspace.dependencies]\nleaf={path="leaf"}\n')
            dependency = '[dependencies]\nleaf.workspace=true\n'
            dep = Path(outer) / "dep"
            (dep / "src").mkdir(parents=True)
            package = '[package]\nname="dep"\nversion="0.1.0"\nedition="2021"\n'
            (dep / "Cargo.toml").write_text(package + dependency)
            (dep / "src/lib.rs").write_text("pub mod detail;")
            source = dep / "src/detail.rs"
            with (self.root / "Cargo.toml").open("a") as manifest:
                manifest.write('[dependencies]\ndep={path=' + json.dumps(str(dep)) + '}\n')
            (self.root / "src/main.rs").write_text('fn main() {println!("external {}", dep::detail::VALUE);}')
            self.invoke("generate-lockfile")
            for item in ("0", "1"):
                with self.subTest(python=item), tempfile.NamedTemporaryFile() as log:
                    if item == "1":
                        (dep / "Cargo.toml").rename(dep / "metadata.toml")
                        (dep / "Cargo.toml").symlink_to("metadata.toml")
                    (dep / "Cargo.toml").write_text(package + dependency)
                    source.write_text("pub const VALUE: u32 = 41;")
                    nested.write_text("pub const VALUE: u32 = 45;")
                    env = dict(self.env, RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                    proc = subprocess.Popen(
                        ["cargo", NIGHTLY, "rustle", "watch", "--run", "--locked", "--offline",
                         "--config=unstable.checksum-freshness=true", "--config=build.fingerprint='content'"],
                        cwd=self.root, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                    try:
                        for value in (41, 42, 43, 44, 45, 46):
                            if value == 42:
                                changed = source.with_suffix(".new")
                                changed.write_text("pub const VALUE: u32 = 42;")
                                stamp = source.stat().st_mtime_ns
                                os.utime(changed, ns=(stamp, stamp))
                                changed.replace(source)
                            elif value in (43, 44):
                                (dep / "generate.rs").write_text(
                                    'fn main() { println!("cargo:rustc-env=DEP_VALUE=' + str(value) + '"); }')
                                if value == 43:
                                    (dep / "entry.rs").write_text(
                                        'pub mod detail { pub const VALUE: &str = env!("DEP_VALUE"); }')
                                    (dep / "Cargo.toml").write_text(
                                        package + 'build="generate.rs"\n[lib]\npath="entry.rs"\n' + dependency)
                            elif value == 45:
                                # In-place edits can preserve both the inode and mtime.
                                entry = dep / "entry.rs"
                                before = entry.stat()
                                entry.write_text("pub mod detail { pub use leaf::VALUE; }".ljust(before.st_size))
                                os.utime(entry, ns=(before.st_atime_ns, before.st_mtime_ns))
                            elif value == 46:
                                nested.write_text("pub const VALUE: u32 = 46;")
                            deadline = time.monotonic() + 100
                            while time.monotonic() < deadline and proc.poll() is None:
                                if f"external {value}" in Path(log.name).read_text(errors="replace"):
                                    break
                                time.sleep(0.05)
                            else:
                                self.fail(f"missing output for dependency value {value}")
                    finally:
                        if proc.poll() is None:
                            os.killpg(proc.pid, signal.SIGTERM)
                        proc.wait(timeout=15)

    def test_watch_external_config_include(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/main.rs").write_text(
            'fn main() { println!("watch profile {} cfg {}", cfg!(debug_assertions), cfg!(project_cfg)); }')
        project = self.root / ".cargo/config.toml"
        project.parent.mkdir()
        for item in ("0", "1"):
            with self.subTest(python=item), tempfile.TemporaryDirectory() as outer, tempfile.NamedTemporaryFile() as log:
                # A scalar settles target selection. An implicit include
                # below it can still change the cache and compiler flags.
                defaults = Path(outer) / "defaults.toml"
                defaults.write_text('build.rustflags=["--check-cfg=cfg(project_cfg)"]\n')
                project.write_text(f'build.target="host-tuple"\ninclude=[{json.dumps(str(defaults))}]\n')
                config = Path(outer) / "ci/flags.toml"
                config.parent.mkdir()
                config.write_text('include=[{path="profile.toml",optional=true}]\n')
                included = config.with_name("profile.toml")
                env = dict(self.env, RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                proc = subprocess.Popen(
                    ["cargo", NIGHTLY, "rustle", "watch", "--run", "--offline", "--config", str(config)],
                    cwd=self.root, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)

                def wait_for(marker):
                    deadline = time.monotonic() + 100
                    while time.monotonic() < deadline and proc.poll() is None:
                        if marker in Path(log.name).read_text(errors="replace"):
                            return
                        time.sleep(0.05)
                    details = "" if os.getenv("CI") else Path(log.name).read_text(errors="replace")[-800:]
                    self.fail(f"missing watch result: {marker} {details}")

                try:
                    wait_for("watch profile true")
                    included.write_text('build.target-dir="cache"\nprofile.dev.debug-assertions=false\n')
                    wait_for("watch profile false")
                    self.assertTrue((Path(outer) / "cache/rustle").is_dir())
                    changed = defaults.with_suffix(".new")
                    changed.write_text('build.build-dir="{workspace-root}/separate"\n'
                                       'build.rustflags=["--check-cfg=cfg(project_cfg)","--cfg=project_cfg"]\n')
                    changed.replace(defaults)
                    wait_for("watch profile false cfg true")
                    self.assertTrue((self.root / "separate/rustle").is_dir())
                    # Restore the timestamp and keep both file size and inode.
                    before = included.stat()
                    included.write_text(included.read_text().replace("false", "true "))
                    os.utime(included, ns=(before.st_atime_ns, before.st_mtime_ns))
                    wait_for("watch profile true cfg true")
                    # Atomic replacement must revalidate before starting Cargo.
                    disabled = config.with_name("bad.toml")
                    disabled.write_text('build.rustc="other"\n')
                    disabled.replace(included)
                    self.assertNotEqual(proc.wait(timeout=30), 0)
                    self.assertIn("unsupported inline --config", Path(log.name).read_text(errors="replace"))
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=15)

    def test_workspace_config_watch(self):
        self.require_clif()
        if not CLI.with_name("rustle-rustc").is_file():
            self.skipTest("build CLI with resident support")
        member = self.root / "member"
        member.mkdir()
        for name in ("Cargo.toml", "src"):
            (self.root / name).rename(member / name)
        (self.root / "Cargo.toml").write_text('[workspace]\nmembers=["member"]\nresolver="2"\n')
        (self.root / ".cargo").mkdir()
        (self.root / ".cargo/config.toml").write_text(
            '[build]\ntarget-dir="member/../output dir"\n'
            'rustflags=["--cfg", "workspace_cfg", "--check-cfg=cfg(workspace_cfg)"]\n')
        source = member / "src/main.rs"
        program = 'fn main(){println!("workspace flag {} 41", cfg!(workspace_cfg));}'
        source.write_text(program)
        env = dict(self.env, RUSTLE_RESIDENT="1", CARGO_PROFILE_DEV_DEBUG="0",
                   CARGO_BUILD_BUILD_DIR="{workspace-root}/separate build",
                   PATH=str(CLI.parent) + os.pathsep + self.env["PATH"])
        subprocess.run(["cargo", NIGHTLY, "generate-lockfile", "--offline"], env=env,
                       cwd=member, check=True, capture_output=True, timeout=30)
        with tempfile.NamedTemporaryFile() as log:
            proc = subprocess.Popen(
                ["cargo", NIGHTLY, "rustle", "watch", "--run", "--offline", "--locked",
                 "--config=build.jobs=1"],
                cwd=member, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                for generation in (1, 2):
                    deadline = time.monotonic() + 100
                    while time.monotonic() < deadline and proc.poll() is None:
                        text = Path(log.name).read_text(errors="replace")
                        if text.count("cargo run exit status: 0") >= generation:
                            break
                        time.sleep(0.05)
                    else:
                        self.fail("missing configured watch result")
                    self.assertTrue(f"workspace flag true {40 + generation}" in text)
                    self.assertEqual(text.count("resident compiler status 0"), generation)
                    if generation == 1:
                        source.write_text(program.replace("41", "42"))
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=15)
        self.assertTrue((self.root / "output dir/rustle").is_dir())
        self.assertTrue((self.root / "separate build/rustle").is_dir())
        self.assertFalse((self.root / "target").exists())

    def test_embedded_rlib_metadata(self):
        self.require_clif()
        producer = self.root / "producer"
        (producer / "src").mkdir(parents=True)
        (producer / "Cargo.toml").write_text(
            '[package]\nname="simple_lib"\nversion="0.1.0"\nedition="2021"\n')
        (producer / "src/lib.rs").write_text("pub fn value() -> u32 {42}")
        (self.root / "src/main.rs").write_text('fn main(){ println!("value {}", bundle::value()); }')
        (self.root / "library.toml").write_text(
            "[unstable]\nembed-metadata=true\nbuild-dir-new-layout=false\n")
        for item, args in (("0", ["--config", "library.toml"]),
                           ("1", ["--config=unstable.embed-metadata=true",
                                  "--config=unstable.build-dir-new-layout=false"])):
            with self.subTest(python=item):
                with tempfile.TemporaryDirectory() as out:
                    self.invoke("build", "--lib", "--manifest-path", "producer/Cargo.toml",
                                "--target-dir", out, *args, RUSTLE_PYTHON=item)
                    archive, = Path(out).rglob("debug/deps/libsimple_lib-*.rlib")
                    bundle = self.root / ("libbundle" + item + ".rlib")
                    shutil.copyfile(archive, bundle)
                # The producer's .rmeta is gone. Only the copied .rlib can
                # supply both the types and the compiled implementation.
                self.invoke("rustc", "--bin", "clif_app", "--target-dir", "consumer-" + item,
                            "--", "--extern=bundle=" + str(bundle), RUSTLE_PYTHON=item)

    def test_rustdoc_registry_map(self):
        self.require_clif()
        dep = self.root / "vendor/vendor_probe"
        (dep / "src").mkdir(parents=True)
        (dep / "src/lib.rs").write_text("pub struct Report;")
        (dep / "Cargo.toml").write_text(
            '[package]\nname="vendor_probe"\nversion="1.0.0"\nedition="2021"\n')
        (dep / ".cargo-checksum.json").write_text('{"files":{},"package":null}')
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\nvendor_probe="1"\n')
        (self.root / "src/lib.rs").write_text("pub fn report() -> Option<vendor_probe::Report> { Some(vendor_probe::Report) }")
        (self.root / ".cargo").mkdir()
        (self.root / ".cargo/config.toml").write_text(
            '[source.crates-io]\nreplace-with="vendored"\n[source.vendored]\ndirectory="vendor"\n')
        (self.root / "docs.toml").write_text(
            '[unstable]\nrustdoc-map=true\n[doc.extern-map]\nstd="https://std.invalid/"\n[doc.extern-map.registries]\n'
            'crates-io="https://docs.invalid/releases/{version}/{pkg_name}/"\n')
        for item, args, expected in (("0", ["--config", "docs.toml"], "releases/1.0.0/vendor_probe"),
                                     ("1", ["-Zrustdoc-map",
                                            '--config=doc.extern-map.std="https://std.invalid/"',
                                            '--config=doc.extern-map.registries.crates-io="https://docs.invalid/"'],
                                      "vendor_probe/1.0.0")):
            with self.subTest(python=item):
                out = self.root / ("docs-" + item)
                self.invoke("doc", "--lib", "--no-deps", "--target-dir", str(out), *args,
                            '--config=build.rustdocflags=["-Zunstable-options","--extern-html-root-takes-precedence"]',
                            RUSTLE_PYTHON=item)
                page, = out.rglob("fn.report.html")
                self.assertIn('href="https://std.invalid/core/option/enum.Option.html"', page.read_text())
                self.assertIn(f'href="https://docs.invalid/{expected}/vendor_probe/struct.Report.html"',
                              page.read_text())

    def test_rustdoc_example_scraping_and_merge(self):
        self.require_clif()
        (self.root / "src/lib.rs").write_text("pub fn summarize(input: &str) -> usize { input.len() }")
        (self.root / "examples").mkdir()
        (self.root / "examples/consumer.rs").write_text(
            'fn main() { println!("{}", clif_app::summarize("example-call")); }')
        (self.root / "docs.toml").write_text(
            "[unstable]\nrustdoc-scrape-examples=true\nrustdoc-mergeable-info=true\n")
        for item, args in (("0", ["--config", "docs.toml"]),
                           ("1", ["--config=unstable.rustdoc-scrape-examples=true",
                                  "--config=unstable.rustdoc-mergeable-info=true"])):
            with self.subTest(python=item):
                out = self.root / ("docs-" + item)
                self.invoke("doc", "--lib", "--no-deps", "--target-dir", str(out), *args, RUSTLE_PYTHON=item)
                page, = out.rglob("fn.summarize.html")
                html = page.read_text()
                self.assertIn("consumer.rs", html)
                self.assertIn("example-call", html)
                self.assertIn("clif_app", (page.parent.parent / "crates.js").read_text())
                self.assertTrue(any(out.rglob("clif_app.json")))

    def test_binary_and_rustdoc_dependency_tracking(self):
        self.require_clif()
        (self.root / "target").mkdir()
        generated = self.root / "target/notes.md"
        (self.root / "src/lib.rs").write_text(
            '#[doc = include_str!("../target/notes.md")] pub fn widget() -> i32 { 42 }')
        (self.root / "src/main.rs").write_text('fn main() { assert_eq!(clif_app::widget(), 42); }')
        (self.root / "ci.toml").write_text("[unstable]\nbinary-dep-depinfo=true\nrustdoc-depinfo=true\n")
        for item in ("0", "1"):
            with self.subTest(python=item):
                out = self.root / ("out-" + item)
                args = ["--config=ci.toml", "--target-dir", str(out)]
                generated.write_text("InitialRelease")
                self.invoke("build", *args, RUSTLE_PYTHON=item)
                dep, = out.glob("rustle/*/**/debug/clif_app.d")
                self.assertRegex(dep.read_text(), r"libclif_app-[a-z0-9]+\.rlib")
                for stamp in ("InitialRelease", "FinalRelease"):
                    if stamp == "FinalRelease":
                        generated.write_text(stamp)
                    self.invoke("doc", "--no-deps", "--lib", *args, RUSTLE_PYTHON=item)
                    page, = out.rglob("fn.widget.html")
                    self.assertIn(stamp, page.read_text())

    def test_export_artifacts_and_deny_warnings(self):
        self.require_clif()
        config = self.root / "ci/nested/build.toml"
        config.parent.mkdir(parents=True)
        config.write_text('[build]\nartifact-dir="export dir"\nwarnings="allow"\n')
        (self.root / "src/main.rs").write_text("fn main() { let unused = 42; }")
        for item, args, destination in (
                ("0", ["--config", str(config)], "ci/export dir"),
                ("1", ["--config=build.artifact-dir='dist'", "--config=build.warnings='allow'"], "dist")):
            with self.subTest(python=item):
                out = self.root / ("cache-" + item)
                built = self.invoke("build", "-Zunstable-options", "--target-dir", str(out),
                                    *args, RUSTLE_PYTHON=item)
                self.assertNotIn("unused variable", built.stderr)
                binary, = (out / "rustle").glob("*/**/debug/clif_app")
                self.assertEqual((self.root / destination / "clif_app").read_bytes(), binary.read_bytes())
                denied = self.invoke("check", "--config=build.warnings='deny'", ok=False, RUSTLE_PYTHON=item)
                self.assertIn("warnings are denied by", denied.stderr)
                self.assertIn("build.warnings", denied.stderr)

    def test_dep_info_relative_to_config_base(self):
        self.require_clif()
        config = self.root / "ci/nested/options.toml"
        config.parent.mkdir(parents=True)
        config.write_text('[build]\ndep-info-basedir=".."\n')
        for item in ("0", "1"):
            for index, setting in enumerate(('build.dep-info-basedir="."', "ci/nested/options.toml")):
                with self.subTest(python=item, setting=setting):
                    output = f"out-{item}-{index}"
                    self.invoke("build", "--target-dir", output, "--config", setting, RUSTLE_PYTHON=item)
                    dep, = (self.root / output / "rustle").glob("*/**/debug/clif_app.d")
                    target, sources = dep.read_text().strip().split(": ", 1)
                    self.assertTrue(target.startswith(output + "/rustle/"), target)
                    self.assertEqual(sources, "src/main.rs")

    def test_config_file_target_and_profile(self):
        self.require_clif()
        config = self.root / "ci/os=linux.toml"
        config.parent.mkdir()
        config.write_text("""
# Paths are relative to the parent of ci/, like Cargo's own --config.
[build]
target = "host-tuple"
jobs = 1
"target-dir" = "ci target"
build-dir = "ci build"
[term]
color = "never"
[net]
offline = true
[profile.dev.package."clif_app@0.1.0"]
debug-assertions = false
""")
        (self.root / "src/main.rs").write_text(
            'fn main(){println!("{} {}",cfg!(debug_assertions),std::env::args().nth(1).unwrap());}')
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, CARGO_BUILD_TARGET="unavailable-unknown-linux-gnu")
                result = self.invoke("run", "--config", "ci/os=linux.toml", "--", "--config=app", **env)
                self.assertEqual(result.stdout.strip(), "false --config=app")
                self.assertTrue((self.root / "ci target/rustle").is_dir())
                self.assertTrue((self.root / "ci build/rustle").is_dir())
                result = self.invoke("run", "--config=ci/os=linux.toml",
                                     '--config=profile.dev.package."clif_app@0.1.0".debug-assertions=true',
                                     "--", "--config=app", **env)
                self.assertEqual(result.stdout.strip(), "true --config=app")
        self.assertFalse((self.root / "ci/ci target").exists())

    def test_local_registry_config(self):
        import tarfile

        self.require_clif()
        registry = self.root / "local registry"
        index = registry / "index/lo/ca/local_probe"
        index.parent.mkdir(parents=True)
        package = self.root / "local_probe-1.0.0"
        (package / "src").mkdir(parents=True)
        (package / "Cargo.toml").write_text('[package]\nname="local_probe"\nversion="1.0.0"\nedition="2021"\n')
        (package / "src/lib.rs").write_text("pub const VALUE: u32 = 42;")
        archive = registry / "local_probe-1.0.0.crate"
        with tarfile.open(archive, "w:gz") as output:
            output.add(package, arcname=package.name)
        checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
        index.write_text(json.dumps({"name": "local_probe", "vers": "1.0.0", "deps": [], "features": {},
                                     "cksum": checksum, "yanked": False}) + "\n")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\nlocal_probe="1"\n')
        (self.root / "src/main.rs").write_text('fn main(){println!("{}",local_probe::VALUE);}')
        config = self.root / "ci/registry.toml"
        config.parent.mkdir()
        config.write_text('[source.crates-io]\nreplace-with="cache"\n'
                          '[source.cache]\nlocal-registry="local registry"\n')
        for item in ("0", "1"):
            for flags in (["--config", "ci/registry.toml"],
                          ['--config=source.crates-io.replace-with="cache"',
                           '--config=source.cache.local-registry="local registry"']):
                with self.subTest(python=item, flags=flags), tempfile.TemporaryDirectory() as home:
                    result = self.invoke("run", *flags, RUSTLE_PYTHON=item, CARGO_HOME=home)
                    self.assertEqual(result.stdout.strip(), "42")
                    self.assertIn(checksum, (self.root / "Cargo.lock").read_text())

    def test_patch_two_local_versions(self):
        self.require_clif()
        for version in (1, 2):
            dep = self.root / f"v{version}"
            (dep / "src").mkdir(parents=True)
            (dep / "Cargo.toml").write_text(
                f'[package]\nname="number"\nversion="{version}.0.0"\nedition="2021"\n')
            (dep / "src/lib.rs").write_text(f"pub const N: u32 = {version};")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\nfirst={package="number",version="1"}\n'
                           'second={package="number",version="2"}\n')
        (self.root / "src/main.rs").write_text('fn main(){println!("{}",40*first::N + second::N);}')
        config = self.root / "ci/patch.toml"
        config.parent.mkdir()
        config.write_text('[patch.crates-io]\none={package="number",path="v1"}\n'
                          'two={package="number",path="v2"}\n')
        for item in ("0", "1"):
            for flags in (["--config", "ci/patch.toml"],
                          ['--config=patch.crates-io.one.package="number"', '--config=patch.crates-io.one.path="v1"',
                           '--config=patch.crates-io.two.package="number"', '--config=patch.crates-io.two.path="v2"']):
                with self.subTest(python=item, flags=flags), tempfile.TemporaryDirectory() as home:
                    result = self.invoke("run", *flags, RUSTLE_PYTHON=item, CARGO_HOME=home)
                    self.assertEqual(result.stdout.strip(), "42")

    def test_local_dependency_config(self):
        self.require_clif()
        vendor = self.root / "vendor root/probe"
        (vendor / "src").mkdir(parents=True)
        (vendor / "Cargo.toml").write_text(
            '[package]\nname="vendor_probe"\nversion="1.0.0"\nedition="2021"\n')
        (vendor / "src/lib.rs").write_text("pub fn value() -> usize {42}")
        (vendor / ".cargo-checksum.json").write_text('{"files":{},"package":null}')
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\nvendor_probe="1"\n')
        (self.root / "src/main.rs").write_text('fn main(){println!("{}",vendor_probe::value());}')
        config = self.root / "ci/vendor.toml"
        config.parent.mkdir()
        config.write_text('[source.crates-io]\nreplace-with="vendored-sources"\n'
                          '[source.vendored-sources]\ndirectory="vendor root"\n')
        (config.parent / "dev.toml").write_text(
            '[patch.crates-io]\nvendor_probe={path="vendor root/probe"}\n')
        for item in ("0", "1"):
            for flags in (["--config", "ci/vendor.toml"],
                          ["--config=ci/dev.toml"],
                          ['--config=patch.crates-io.vendor_probe.path="vendor root/probe"'],
                          ['--config=source.crates-io.replace-with="vendored-sources"',
                           '--config=source.vendored-sources.directory="vendor root"']):
                with self.subTest(python=item, flags=flags):
                    result = self.invoke("run", *flags, RUSTLE_PYTHON=item,
                                         CARGO_HOME=str(self.root / "empty-home"))
                    self.assertEqual(result.stdout.strip(), "42")

    def test_offline_build_without_dev_dependencies(self):
        self.require_clif()
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dev-dependencies]\nmissing_dev_dep="1"\n')
        (self.root / "vendor").mkdir()
        (self.root / ".cargo").mkdir()
        (self.root / ".cargo/config.toml").write_text(
            '[source.crates-io]\nreplace-with="local"\n[source.local]\ndirectory="vendor"\n')
        for item in ("0", "1"):
            with self.subTest(python=item):
                flags = ["--config=unstable.avoid-dev-deps=true", "-Zunstable-options", "--unit-graph"]
                env = dict(RUSTLE_PYTHON=item, CARGO_HOME=str(self.root / "empty-home"))
                built = self.invoke("build", *flags, **env)
                self.assertEqual([u["target"]["name"] for u in json.loads(built.stdout)["units"]], ["clif_app"])
                self.assertFalse((self.root / "Cargo.lock").exists())
                missing = self.invoke("test", *flags, ok=False, **env)
                self.assertIn("missing_dev_dep", missing.stderr)

    def test_minimum_rust_dependency_resolution(self):
        self.require_clif()
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('rust-version="1.70"\n[dependencies]\nvendor_probe="1"\n')
        for version, minimum in (("1.0.0", "1.65"), ("1.1.0", "1.89")):
            for name in ("vendor_probe", "nested_probe"):
                dep = self.root / "vendor" / f"{name}-{version}"
                (dep / "src").mkdir(parents=True)
                settings = (f'rust-version="{minimum}"\n[dependencies]\nnested_probe="1"\n'
                            if name == "vendor_probe" else "")
                (dep / "Cargo.toml").write_text(
                    f'[package]\nname="{name}"\nversion="{version}"\nedition="2021"\n{settings}')
                (dep / "src/lib.rs").touch()
                (dep / ".cargo-checksum.json").write_text('{"files":{},"package":null}')
        config = self.root / "ci/deps.toml"
        config.parent.mkdir()
        config.write_text('[source.crates-io]\nreplace-with="local"\n[source.local]\ndirectory="vendor"\n'
                          '[resolver]\nincompatible-rust-versions="fallback"\n')
        lock = self.root / "Cargo.lock"
        allow = '--config=resolver.incompatible-rust-versions="allow"'
        for item in ("0", "1"):
            for extra, version, nested in (
                ([], "1.0.0", "1.1.0"),
                ([allow], "1.1.0", "1.1.0"),
                ([allow, "--config=unstable.minimal-versions=true"], "1.0.0", "1.0.0"),
                ([allow, "--config=unstable.direct-minimal-versions=true"], "1.0.0", "1.1.0"),
            ):
                with self.subTest(python=item, options=extra):
                    lock.unlink(missing_ok=True)
                    self.invoke("build", "-Zunstable-options", "--unit-graph", "--config=ci/deps.toml", *extra,
                                RUSTLE_PYTHON=item, CARGO_HOME=str(self.root / "empty-home"))
                    self.assertIn(f'name = "vendor_probe"\nversion = "{version}"', lock.read_text())
                    self.assertIn(f'name = "nested_probe"\nversion = "{nested}"', lock.read_text())

    def test_sbom_precursor(self):
        self.require_clif()
        dep = self.root / "dep"
        (dep / "src").mkdir(parents=True)
        (dep / "Cargo.toml").write_text('[package]\nname="board_dep"\nversion="1.0.0"\nedition="2021"\n')
        (dep / "src/lib.rs").write_text("pub const VALUE: i32 = 42;")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\nboard_dep={path="dep"}\n')
        (self.root / "src/main.rs").write_text(
            'fn main() { assert_eq!(board_dep::VALUE, 42); println!("{}", env!("CARGO_SBOM_PATH")); }')
        (self.root / "sbom.toml").write_text('[unstable]\nsbom=true\n[build]\nsbom=true\n')
        for item, args in (("0", ["-Zsbom", "--config=build.sbom=true"]), ("1", ["--config", "sbom.toml"])):
            with self.subTest(python=item):
                result = self.invoke("run", *args, RUSTLE_PYTHON=item)
                path = Path(result.stdout.strip())
                self.assertTrue(path.name.endswith(".cargo-sbom.json"))
                report = json.loads(path.read_text())
                root = report["crates"][report["root"]]
                self.assertEqual(root["kind"], ["bin"])
                self.assertIn("clif_app", root["id"])
                self.assertTrue(any("board_dep" in package["id"] for package in report["crates"]))

    def test_dependency_path_overrides(self):
        self.require_clif()
        with (self.root / "Cargo.toml").open("a") as f:
            f.write('\n[dependencies]\nprobe_dep={path="original"}\n')
        (self.root / "src/main.rs").write_text('fn main() { println!("{}", probe_dep::VALUE); }')
        for subdir, value in (("original", 1), ("ci/path fork", 2)):
            dep = self.root / subdir
            (dep / "src").mkdir(parents=True)
            (dep / "Cargo.toml").write_text('[package]\nname="probe_dep"\nversion="0.1.0"\nedition="2021"\n')
            (dep / "src/lib.rs").write_text(f"pub const VALUE:u32={value};")
        config = self.root / "ci/inner/override.toml"
        config.parent.mkdir()
        config.write_text('paths=["path fork"]\n')
        for item in ("0", "1"):
            for setting in ('paths=["ci/path fork"]', "ci/inner/override.toml"):
                with self.subTest(python=item, setting=setting):
                    result = self.invoke("run", "--config", setting, RUSTLE_PYTHON=item)
                    self.assertEqual(result.stdout.strip(), "2")

    def test_conditional_target_cfg(self):
        self.require_clif()
        config = self.root / "ci/flags.toml"
        config.parent.mkdir()
        (self.root / "src/main.rs").write_text(
            '#[cfg(all(doc,not(doc_ci)))] compile_error!("missing doc cfg");\n'
            'fn main(){println!("{}",std::env::var("RUNNER_MARKER").unwrap());}')
        config.write_text("""[target.'cfg(unix)']
runner = ["env", "RUNNER_MARKER=selected"]
linker = "gcc"
rustdocflags = ["--cfg=doc_ci","--check-cfg=cfg(doc_ci)"]
rustflags = ["--cfg", "unix_ci", "--check-cfg=cfg(doc_ci)"]
[target.'cfg(all(unix, target_arch = "aarch64"))']
rustflags = ["--cfg=arm_ci"]
""")
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke("rustc", "-Zunstable-options", "--print", "cfg", "--config",
                                     "ci/flags.toml", "--config",
                                     """target.'cfg(target_arch = "x86_64")'.rustflags=["--cfg=x64_ci"]""",
                                     RUSTLE_PYTHON=item)
                expected = "arm_ci" if os.uname().machine == "aarch64" else "x64_ci"
                self.assertEqual(set(result.stdout.splitlines()) & {"unix_ci", "arm_ci", "x64_ci"},
                                 {"unix_ci", expected})
                result = self.invoke("run", "--config", "ci/flags.toml", RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "selected")
                self.invoke("doc", "--config", "ci/flags.toml", RUSTLE_PYTHON=item)
                mismatch = "target.'cfg(unix)'.linker='riscv64-linux-gnu-gcc'"
                wrong = self.invoke("check", "--config", mismatch, RUSTLE_PYTHON=item, ok=False)
                self.assertIn("conflicting backend or linker", wrong.stderr)
                denied = self.invoke("check", "--config", """target.'cfg(unix)'.rustflags=["-Clto"]""",
                                     RUSTLE_PYTHON=item, ok=False)
                self.assertIn("inline --config", denied.stderr)

    def test_profile_cfg_flag_overrides(self):
        self.require_clif()
        (self.root / "build.rs").write_text(
            'fn main(){println!("cargo::rustc-env=BUILD_CFG={}",cfg!(build_cfg));}')
        (self.root / "src/main.rs").write_text(
            'fn main(){println!("{} {}",cfg!(project_ci),env!("BUILD_CFG"));}')
        config = self.root / "ci/profiles.toml"
        config.parent.mkdir()
        config.write_text('[profile.dev]\nrustflags=["--cfg=project_ci"]\n'
                          '[profile.dev.build-override]\nrustflags=["--cfg", "build_cfg"]\n')
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke("run", "-Zprofile-rustflags", "--config", "ci/profiles.toml",
                                     RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "true true")
                # A package override also selects that package's own build script.
                result = self.invoke("run", "-Zprofile-rustflags", "--config", "ci/profiles.toml",
                                     '--config=profile.dev.package."clif_app@0.1.0".rustflags=["--cfg=project_ci"]',
                                     RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "true false")

    def test_cfg_flag_overrides(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text(
            '#![deny(unexpected_cfgs)]\n#[cfg(all(doc,not(project_ci)))] compile_error!("missing cfg");\n'
            'fn main(){println!("{}",cfg!(project_ci));}')
        config = self.root / "ci/cfg.toml"
        config.parent.mkdir()
        config.write_text(f'[target.{os.uname().machine}-unknown-linux-gnu]\n'
                          'rustflags=["--cfg", "project_ci","--check-cfg=cfg(project_ci)"]\n'
                          'rustdocflags=["--cfg=project_ci","--check-cfg=cfg(project_ci)"]\n')
        for item in ("0", "1"):
            with self.subTest(python=item):
                for override in ('build.rustflags="--cfg project_ci --check-cfg=cfg(project_ci)"',
                                 "ci/cfg.toml"):
                    result = self.invoke("run", "--config", override, RUSTLE_PYTHON=item)
                    self.assertEqual(result.stdout.strip(), "true")
                self.invoke("doc", "--config", "ci/cfg.toml", RUSTLE_PYTHON=item)

    def test_explicit_runner_config(self):
        self.require_clif()
        key = f"target.{os.uname().machine}-unknown-linux-gnu.runner"
        runner = self.root / "helpers/runner"
        runner.parent.mkdir()
        runner.write_text('#!/bin/sh\necho "marker $1"\nshift\nexec "$@"\n')
        runner.chmod(0o755)
        config = runner.parent / "ci/run.toml"
        config.parent.mkdir()
        config.write_text(f'{key}=["./runner","argument with spaces"]\n')
        for item in ("0", "1"):
            for override, marker in ((f'{key}="./helpers/runner inline"', "inline"),
                                     ("helpers/ci/run.toml", "argument with spaces")):
                with self.subTest(python=item, override=override):
                    result = self.invoke("run", "--config", override, RUSTLE_PYTHON=item)
                    self.assertEqual(result.stdout.splitlines(), ["marker " + marker, "ok"])

    def test_config_file_includes(self):
        self.require_clif()
        ci = self.root / "ci"
        ci.mkdir()
        config = ci / "build.toml"
        config.write_text('include=["base.toml",{path="local.toml",optional=true}]\n'
                          'profile.dev.debug-assertions=false\n')
        common = self.root / "shared/config"
        common.mkdir(parents=True)
        (ci / "base.toml").write_text('include=["../shared/config/root.toml"]\n'
                                      'profile.dev.debug-assertions=true\n')
        (common / "root.toml").write_text('build.target-dir="output"\n')
        (self.root / "src/main.rs").write_text('fn main(){println!("{}",cfg!(debug_assertions));}')
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke("run", "--config", "ci/build.toml", RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "false")
                self.assertTrue((self.root / "shared/output/rustle").is_dir())
        local = ci / "local.toml"
        for bad in ('include=["build.toml"]', 'include=["base.toml"]', 'build.rustc="other"'):
            local.write_text(bad)
            for item in ("0", "1"):
                result = self.invoke("check", "--config=ci/build.toml", RUSTLE_PYTHON=item, ok=False)
                self.assertIn("inline --config", result.stderr)

    def test_config_file_rejects_unchecked_settings(self):
        config = self.root / "ci/options.toml"
        config.parent.mkdir()
        for setting in ('build.rustc="other"', 'build.rustc-wrapper="other"', 'include=["other.toml"]',
                        'patch.crates-io.vendor_probe.git="other"', 'patch.crates-io.vendor_probe.path=""',
                        'patch.crates-io.first.package=""', 'patch.crates-io.first.package="other/name"',
                        'source.local.directory=""', 'source.local.replace-with="local.other"',
                        'source.local.registry="other"', 'source.local.directory=["path"]',
                        'source.local.local-registry=""', 'source.local.local-registry=["path"]',
                        '"build.jobs"=1', 'target.other.linker="gcc"', 'build.target=["invalid"]'):
            config.write_text('build.target-dir="wrong"\n' + setting)
            for item in ("0", "1"):
                with self.subTest(python=item, setting=setting):
                    bad = self.invoke("check", "--config=ci/options.toml", RUSTLE_PYTHON=item, ok=False)
                    self.assertIn("inline --config", bad.stderr)
        self.assertFalse((self.root / "wrong").exists())

    def test_cfg_flags_and_environment_precedence(self):
        self.require_clif()
        self.env.pop("RUSTFLAGS", None)
        self.env.pop("CARGO_ENCODED_RUSTFLAGS", None)
        (self.root / "cfg.toml").write_text('[build]\nrustflags=["--cfg", "from_file"]\n')
        for python in ("0", "1"):
            for source in ("", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS"):
                with self.subTest(python=python, source=source):
                    env = {"RUSTLE_PYTHON": python}
                    if source:
                        env[source] = "--cfg=from_environment"
                    result = self.invoke("rustc", "-Zunstable-options", "--print", "cfg", "--config", "cfg.toml",
                                         '--config=build.rustflags=["--cfg=from_inline"]', **env)
                    flags = set(result.stdout.splitlines())
                    self.assertEqual(flags & {"from_file", "from_inline", "from_environment"},
                                     {"from_environment"} if source else {"from_file", "from_inline"})

    def test_diagnostic_root_and_unicode(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text('fn main(){ let _x: u16 = "text"; }')
        config = self.root / "nested/.cargo/diagnostics.toml"
        config.parent.mkdir(parents=True)
        config.write_text("[unstable]\nroot-dir='..'\nrustc-unicode=true\n")
        for item, settings in (("0", ["--config", str(config)]),
                               ("1", ["--config=unstable.root-dir='..'", "--config=unstable.rustc-unicode=true"])):
            with self.subTest(python=item):
                result = self.invoke("check", "--color=never", *settings, RUSTLE_PYTHON=item, ok=False)
                self.assertIn("error[E0308]", result.stderr)
                self.assertIn(f"╭▸ {self.root.name}/src/main.rs:", result.stderr)

    def test_remap_diagnostic_source(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/main.rs").write_text('compile_error!("probe"); fn main() {}')
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke("check", "--config",
                                     'build.rustflags=["--remap-path-prefix", "src=project", '
                                     '"--remap-path-scope=diagnostics"]',
                                     RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1", ok=False)
                self.assertIn("project/main.rs", result.stderr)

    def test_configured_abort_tests(self):
        self.require_clif()
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[profile.dev]\npanic="abort"\n')
        (self.root / "src/lib.rs").write_text('#[test] fn abort_probe() { assert!(cfg!(panic="abort")); }')
        (self.root / "tests.toml").write_text("[unstable]\npanic-abort-tests=true\n")
        for item, setting in (("0", "tests.toml"), ("1", "unstable.panic-abort-tests=true")):
            with self.subTest(python=item):
                result = self.invoke("test", "--lib", "--config", setting, "--target-dir", "abort-" + item,
                                     "--", "-Zunstable-options", "--force-run-in-process", RUSTLE_PYTHON=item)
                self.assertIn("1 passed; 0 failed", result.stdout)

    def test_configured_panic_strategy(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        target = self.env.get("CARGO_BUILD_TARGET", f"{os.uname().machine}-unknown-linux-gnu")
        (self.root / "src/main.rs").write_text(
            'fn main() { println!("{} {}", cfg!(panic="abort"), '
            'std::thread::spawn(|| (1..=10).sum::<u32>()).join().unwrap()); }')
        for item, key in (("0", f"target.{target}.rustflags"), ("1", "build.rustflags")):
            with self.subTest(python=item):
                result = self.invoke("run", "--target", target, "--config",
                                     f"{key}=['-Cpanic=abort','-Ccodegen-units=1']",
                                     RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                self.assertEqual(result.stdout.strip(), "true 55")

    def test_configured_path_trimming(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        included = self.root / "included.rs"
        included.write_text("const LOCATION: &str = file!();")
        (self.root / "src/main.rs").write_text(
            'include!(concat!(env!("CARGO_MANIFEST_DIR"), "/included.rs"));\n'
            'fn main() { println!("{}", LOCATION); }')
        (self.root / "paths.toml").write_text('[profile.dev]\ntrim-paths="object"\n')
        for item, setting in (("0", "paths.toml"), ("1", "profile.dev.package.clif_app.trim-paths='all'")):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                raw = self.invoke("run", "--config", "profile.dev.trim-paths='none'", **env)
                self.assertEqual(Path(raw.stdout.strip()).resolve(), included.resolve())
                trimmed = self.invoke("run", "--config", setting, **env)
                self.assertEqual(trimmed.stdout.strip(), "./included.rs")

    @unittest.skipUnless(shutil.which("readelf"), "requires GNU readelf")
    def test_configured_symbol_retention(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text("""
#[inline(never)] pub fn rustle_live_marker(x: u32) -> u32 { x + 1 }
#[inline(never)] pub fn rustle_dead_marker(x: u32) -> u32 { x + 2 }
fn main() { println!("{}", rustle_live_marker(41)); }
""")
        flags = ["-Csymbol-mangling-version=v0", "-Clink-dead-code=yes", "-Cstrip=none"]
        (self.root / "symbols.toml").write_text("[build]\nrustflags=" + json.dumps(flags))
        for item, setting in (("0", "symbols.toml"), ("1", "build.rustflags=" + json.dumps(flags))):
            with self.subTest(python=item):
                out = self.root / ("symbols-" + item)
                result = self.invoke("run", "--config", setting, "--target-dir", str(out), RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "42")
                binary, = (out / "rustle").glob("*/**/debug/clif_app")
                symbols = subprocess.check_output(["readelf", "-Ws", binary], text=True)
                for name in ("rustle_live_marker", "rustle_dead_marker"):
                    self.assertRegex(symbols, rf"\b_R\w+{name}\b")

    def test_configured_dynamic_linking(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        target = self.env.get("CARGO_BUILD_TARGET", f"{os.uname().machine}-unknown-linux-gnu")
        libdir = subprocess.check_output(
            ["rustc", NIGHTLY, "--target", target, "--print", "target-libdir"], text=True).strip()
        if not shutil.which("readelf") or not any(Path(libdir).glob("libstd-*.so")):
            self.skipTest("requires shared target std and GNU readelf")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[lib]\ncrate-type=["rlib","dylib"]\n')
        (self.root / "src/lib.rs").write_text('pub fn entry(v:u32) -> String { format!("{}", v + 1) }')
        (self.root / "src/main.rs").write_text('fn main() { println!("{}", clif_app::entry(41)); }')
        for item, flags in (("0", ["-Cprefer-dynamic", "-Crpath"]), ("1", ["-Cprefer-dynamic=yes"])):
            with self.subTest(python=item):
                out = self.root / ("dynamic-" + item)
                extra = ("--config", "profile.dev.rpath=true") if item == "1" else ()
                result = self.invoke("run", "--target", target, "--target-dir", str(out),
                                     "--config", f"target.{target}.rustflags=" + json.dumps(flags), *extra,
                                     RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                self.assertEqual(result.stdout.strip(), "42")
                binary, = out.rglob("debug/clif_app")
                dynamic = subprocess.check_output(["readelf", "-d", binary], text=True)
                self.assertIn("libclif_app.so", dynamic)
                self.assertIn("libstd-", dynamic)
                self.assertRegex(dynamic, r"\(R(?:UN)?PATH\)")

    def test_configured_split_debug(self):
        plugin = self.env.get("RUSTLE_CLIF_BACKEND")
        if not plugin or not shutil.which("readelf"):
            self.skipTest("requires the split DWARF backend and GNU readelf")
        report = subprocess.check_output(
            ["rustc", NIGHTLY, f"-Zcodegen-backend={plugin}", "-vV"], env=self.env, text=True)
        target = self.env.get("CARGO_BUILD_TARGET", f"{os.uname().machine}-unknown-linux-gnu")
        if ("(rustle-dwo-v1)" not in report or
                (target.startswith("aarch64-") and "(rustle-aarch64-dwo-v1)" not in report) or
                (target.startswith("riscv64") and "(rustle-rv64-dwo-v1)" not in report)):
            self.skipTest("backend lacks split DWARF for this target")
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        for item, level in (("0", "-g"), ("1", "-Cdebuginfo=limited")):
            with self.subTest(python=item):
                out = self.root / ("symbols-" + item)
                flags = [level, "-Csplit-debuginfo=unpacked", "-Cstrip=none"]
                if target.startswith("riscv64"):
                    flags.append("-Zunstable-options")
                self.invoke("build", "--target", target, "--target-dir", str(out),
                            "--config", f"target.{target}.rustflags=" + json.dumps(flags),
                            RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                self.assertTrue(any(out.rglob("*.dwo")))
                binary, = out.rglob("debug/clif_app")
                lines = subprocess.check_output(["readelf", "-wN", "-wL", binary], text=True)
                self.assertIn("main.rs", lines)

    def test_inline_arithmetic_flags(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/main.rs").write_text(
            'fn main() { println!("debug {} sum {}", cfg!(debug_assertions), '
            'std::hint::black_box(u8::MAX) + 1); }')
        flags = '["-Copt-level=s","-Cdebug-assertions=yes","-C","overflow-checks=off"]'
        (self.root / "arithmetic.toml").write_text("[build]\nrustflags=" + flags + "\n")
        for item, setting in (("0", "arithmetic.toml"), ("1", "build.rustflags=" + flags)):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                result = self.invoke("run", "--config", setting, **env)
                self.assertEqual(result.stdout.strip(), "debug true sum 0")
                invalid = self.invoke("check", "--config", 'build.rustflags=["-Copt-level=4"]',
                                      ok=False, **env)
                self.assertIn("unsupported inline --config", invalid.stderr)

    def test_lint_override_controls_diagnostics(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/main.rs").write_text("fn main() { let unused = 1; }")
        (self.root / "ci.toml").write_text(
            '[build]\nrustflags=["-Dwarnings", "-Cforce-frame-pointers=yes", "-C", "force-unwind-tables=yes"]\n')
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                result = self.invoke("check", "--config", "ci.toml", ok=False, **env)
                self.assertIn("unused variable", result.stderr)
                capped = self.invoke("check", "--config", "ci.toml",
                                     '--config=build.rustflags=["--cap-lints=warn"]', **env)
                self.assertIn("unused variable", capped.stderr)
                self.invoke("check", "--config", "ci.toml",
                            '--config=build.rustflags=["-A", "unused_variables"]', **env)

    def test_target_cfg_flags_override_build_settings(self):
        self.env.update(RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1")
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        triple = f"{os.uname().machine}-unknown-linux-gnu"
        key = f"target.{triple}.rustflags"
        variable = key.replace(".", "_").replace("-", "_").upper()
        (self.root / "target-flags.toml").write_text(
            'build.rustflags=["--cfg=from_build"]\n' + key + '=["--cfg=from_file", "-Ctarget-cpu=native"]\n')
        for python in ("0", "1"):
            for rustflags in ("", "--cfg=from_environment"):
                with self.subTest(python=python, rustflags=rustflags):
                    env = {"RUSTLE_PYTHON": python, "CARGO_" + variable: "--cfg=from_target_env"}
                    if rustflags:
                        env["RUSTFLAGS"] = rustflags
                    result = self.invoke("rustc", "-Zunstable-options", "--print", "cfg",
                                         "--config", "target-flags.toml",
                                         "--config", key + '=["--cfg=from_cli"]', **env)
                    expected = {"from_environment"} if rustflags else {"from_file", "from_cli", "from_target_env"}
                    self.assertEqual({s for s in result.stdout.splitlines() if s.startswith("from_")}, expected)

    def test_inline_config_scalars(self):
        self.require_clif()
        (self.root / "build.rs").write_text(
            'fn main(){println!("cargo:rustc-env=LEVEL={}", std::env::var("OPT_LEVEL").unwrap());}')
        (self.root / "src/main.rs").write_text(
            'fn main(){println!("{} {}", env!("LEVEL"), std::env::args().nth(1).unwrap());}')
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke(
                    "r", "--config", "build.jobs=1", "--config=net.retry=0",
                    "--config", "net.offline=true", "--config=build.incremental=false",
                    "--config=profile.dev.debug='none'", "--config=profile.dev.codegen-units=2",
                    "--config=profile.dev.incremental=false", '--config=profile.dev.lto="off"',
                    "--config", "profile.dev.opt-level=0", "--config=profile.dev.opt-level = 1",
                    "--", "--config=app-argument", RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "1 --config=app-argument")
                self.assertTrue((self.root / "target/rustle").is_dir())

    def test_inline_build_and_proc_macro_overrides(self):
        self.require_clif()
        macro = self.root / "demo-macro"
        (macro / "src").mkdir(parents=True)
        (macro / "Cargo.toml").write_text(
            '[package]\nname="demo-macro"\nversion="0.1.0"\nedition="2021"\n'
            '[lib]\nproc-macro=true\n')
        (macro / "src/lib.rs").write_text(
            'use proc_macro::TokenStream;\n'
            '#[proc_macro] pub fn assertions(_: TokenStream) -> TokenStream {'
            'cfg!(debug_assertions).to_string().parse().unwrap()}\n')
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\ndemo-macro={path="demo-macro"}\n')
        (self.root / "build.rs").write_text(
            'fn main(){println!("cargo:rustc-env=BUILD_DEBUG={}",cfg!(debug_assertions));}')
        (self.root / "src/main.rs").write_text(
            'fn main(){println!("{} {}", env!("BUILD_DEBUG"), demo_macro::assertions!());}')
        for item in ("0", "1"):
            for build, package, selector in (
                ("false", "true", "demo-macro"),
                ("true", "false", '"demo-macro@0.1.0"'),
                ("false", "true", "'demo-macro:0.1.0'"),
            ):
                with self.subTest(python=item, build=build, selector=selector):
                    result = self.invoke(
                        "run", "--config", f"profile.dev.build-override.debug-assertions={build}",
                        f"--config=profile.dev.package.{selector}.debug-assertions={package}",
                        "--config=build.target='x86_64-unknown-linux-gnu'",
                        RUSTLE_PYTHON=item)
                    self.assertEqual(result.stdout.strip(), f"{build} {package}")

    def test_fix_workspace_build_script_and_optional_macro(self):
        self.require_clif()
        (self.root / "Cargo.toml").write_text(
            '[workspace]\nresolver="2"\nmembers=["app","derive","excluded"]\n')
        files = {
            "app/Cargo.toml": (
                '[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n'
                '[dependencies]\nmarker={path="../derive", optional=true}\n'
                '[features]\nwire=["dep:marker"]\n'),
            "app/build.rs": (
                'fn main() { let mut wire=std::env::var_os("CARGO_FEATURE_WIRE").is_some();'
                ' assert!(std::process::Command::new(std::env::var_os("RUSTC").unwrap())'
                '.arg("-V").output().unwrap().status.success());'
                ' println!("cargo:rustc-env=WIRE={wire}"); }'),
            "app/src/lib.rs": (
                '#[cfg_attr(feature="wire",derive(marker::Wire))]\npub struct Message;\n'
                '#[cfg(feature="wire")]\npub fn gen() -> bool { let mut wire=env!("WIRE"); wire=="true" }'),
            "app/tests/roundtrip.rs": (
                '#[cfg(feature="wire")]\n#[test] fn it_works(){ let mut wire=app::gen(); assert!(wire); }'),
            "derive/Cargo.toml": (
                '[package]\nname="marker"\nversion="0.1.0"\nedition="2021"\n[lib]\nproc-macro=true\n'),
            "derive/src/lib.rs": (
                '#[proc_macro_derive(Wire)] pub fn marker(_:proc_macro::TokenStream)'
                ' -> proc_macro::TokenStream { Default::default() }'),
            "excluded/Cargo.toml": '[package]\nname="excluded"\nversion="0.1.0"\nedition="2021"\n',
            "excluded/src/lib.rs": 'pub fn other()->u8 { let mut x=7; x }',
        }
        for item in ("0", "1"):
            with self.subTest(python=item):
                for name, text in files.items():
                    path = self.root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text)
                env = dict(RUSTLE_ENGINE="auto", RUSTLE_PYTHON=item,
                           CARGO_TARGET_DIR=str(self.root / ("target" + item)))
                flags = ["--allow-no-vcs", "--allow-dirty", "--all-targets", "--jobs=1"]
                self.invoke("fix", *flags, "--workspace", "--exclude", "excluded",
                            "--features", "app/wire", **env)
                for name in ("app/build.rs", "app/src/lib.rs", "app/tests/roundtrip.rs"):
                    self.assertNotIn("let mut", (self.root / name).read_text())
                self.assertEqual((self.root / "excluded/src/lib.rs").read_text(), files["excluded/src/lib.rs"])
                self.invoke("fix", *flags, "--manifest-path", "app/Cargo.toml",
                            "--features=wire", "--edition", **env)
                for name in ("app/src/lib.rs", "app/tests/roundtrip.rs"):
                    self.assertIn("r#gen", (self.root / name).read_text())

    def checked_targets(self, *args, **env):
        result = self.invoke("check", "--message-format=json", *args, **env)
        artifacts = (json.loads(line) for line in result.stdout.splitlines())
        return {part for row in artifacts if row["reason"] == "compiler-artifact"
                and row["target"]["name"] == "clif_app" for name in row["filenames"]
                for part in Path(name).parts if part.endswith("-unknown-linux-gnu")}

    def test_cross_standard_library_selection(self):
        self.require_clif()
        sysroot = Path(subprocess.check_output(["rustc", NIGHTLY, "--print", "sysroot"], text=True).strip())
        library = sysroot / "lib/rustlib/src/rust/library"
        if not (library / ".cargo/config.toml").is_file() or not (library / "vendor").is_dir():
            self.skipTest("install the pinned rust-src with vendored dependencies")
        (self.root / ".cargo").mkdir()
        shutil.copyfile(library / ".cargo/config.toml", self.root / ".cargo/config.toml")
        (self.root / "vendor").symlink_to(library / "vendor", target_is_directory=True)
        (self.root / "stdlib.toml").write_text('[unstable]\nbuild-std=["core","alloc"]\nbuild-std-features=[]\n')
        target = "aarch64-unknown-linux-gnu"
        for item in ("0", "1"):
            for setting, expected in (("stdlib.toml", {"core", "alloc"}), ('unstable.build-std=["core"]', {"core"})):
                with self.subTest(python=item, setting=setting):
                    built = self.invoke("build", "--unit-graph", "-Zunstable-options", "--target", target,
                                        "--config", setting, RUSTLE_PYTHON=item)
                    crates = {u["target"]["name"] for u in json.loads(built.stdout)["units"]
                              if u["platform"] == target}
                    self.assertEqual(crates & {"core", "alloc", "std"}, expected)

    def test_inline_cross_targets(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        # Checking an empty no_core library needs no cross sysroots or linkers.
        (self.root / "src/main.rs").unlink()
        (self.root / "src/lib.rs").write_text("#![feature(no_core)]\n#![no_core]\n")
        for item in ("0", "1"):
            with self.subTest(python=item):
                targets = self.checked_targets(
                    "--config", 'build.target=["host-tuple","aarch64-unknown-linux-gnu","riscv64gc-unknown-linux-gnu"]',
                    RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                self.assertEqual(targets, {"x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu",
                                           "riscv64gc-unknown-linux-gnu"})

    def test_target_overrides_and_mixed_lists(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/main.rs").unlink()
        (self.root / "src/lib.rs").write_text("#![feature(no_core)]\n#![no_core]\n")
        config = self.root / ".cargo/config.toml"
        config.parent.mkdir()
        foreign = "build.target='thumbv7em-none-eabihf'"
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                for override in (["--target=host-tuple"], ["--config", "build.target='host-tuple'"]):
                    selected = self.checked_targets("--config", foreign, *override, **env)
                    self.assertEqual(selected, {"x86_64-unknown-linux-gnu"})
                for args in (["--target=host-tuple", "--target", "thumbv7em-none-eabihf"],
                             ["--config", "build.target=['host-tuple','thumbv7em-none-eabihf']"]):
                    failed = self.invoke("check", *args, ok=False, **env)
                    self.assertEqual(failed.returncode, 101)
                    self.assertIn("unsupported target for Rustle", failed.stderr)
                config.write_text('[build]\ntarget=["aarch64-unknown-linux-gnu"]\n')
                selected = self.checked_targets(
                    "--config", """'build' . "target" = ['riscv64gc-unknown-linux-gnu']""",
                    "--config=build.target=['host-tuple']", **env)
                self.assertEqual(selected, {"x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu",
                                            "riscv64gc-unknown-linux-gnu"})
                config.unlink()

    def test_auto_doctor_uses_temporary_outputs(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        result = self.invoke("doctor", RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1",
                             CARGO_TARGET_DIR="output", CARGO_BUILD_BUILD_DIR="output/intermediate")
        self.assertIn("ELF execution: ok (42)", result.stdout)
        self.assertFalse((self.root / "output").exists())

    def test_missing_target_with_another_explicit_target(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/lib.rs").write_text("#[test] fn selected() {}")
        for python in ("0", "1"):
            with self.subTest(python=python):
                env = dict(RUSTLE_PYTHON=python, RUSTLE_CLIF_ONLY="1")
                result = self.invoke("test", "--target", "--target=host-tuple", "--lib",
                                     "--", "--list", **env)
                self.assertIn("selected: test", result.stdout)
                self.assertIn("without a value", result.stderr)
                missing = self.invoke("test", "--target", "--lib", ok=False, **env)
                self.assertEqual(missing.returncode, 101)
                invalid = self.invoke("test", "--target", "--target=other", ok=False, **env)
                self.assertEqual(invalid.returncode, 101)
                self.assertIn("unsupported target for Rustle", invalid.stderr)

    def test_configured_target_precedence(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        config = self.root / ".cargo/config.toml"
        config.parent.mkdir()
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                config.write_text('[build]\ntarget=["host-tuple","unsupported"]\n')
                failed = self.invoke("check", ok=False, **env)
                self.assertEqual(failed.returncode, 101)
                self.assertIn("unsupported target for Rustle", failed.stderr)
                self.invoke("check", "--target=host-tuple", **env)
                config.write_text('[build]\ntarget="aarch64-unknown-linux-gnu"\n')
                selected = self.checked_targets("--config", 'build.target="host-tuple"', **env)
                self.assertEqual(selected, {"x86_64-unknown-linux-gnu"})
                config.unlink()
                failed = self.invoke("check", CARGO_BUILD_TARGET="unsupported", ok=False, **env)
                self.assertEqual(failed.returncode, 101)
                self.assertIn("unsupported target for Rustle", failed.stderr)

    def test_cargo_host_tuple(self):
        self.require_clif()
        (self.root / "build.rs").write_text(
            'fn main(){println!("cargo:rustc-env=REAL_TARGET={}", std::env::var("TARGET").unwrap());}')
        (self.root / "src/main.rs").write_text(
            'fn main(){println!("{} {}", env!("REAL_TARGET"), std::env::args().last().unwrap());}')
        for item in ("0", "1"):
            with self.subTest(python=item):
                for args in (["--target=host-tuple"], ["--target", "host-tuple"],
                             ["--config", "build.target=['host-tuple']"]):
                    result = self.invoke("run", *args, "--", "--target=app", RUSTLE_PYTHON=item)
                    self.assertEqual(result.stdout.strip(), "x86_64-unknown-linux-gnu --target=app")
                error = self.invoke("build", "--target=host-tuple", "--target", "other",
                                    RUSTLE_PYTHON=item, ok=False)
                self.assertTrue("unsupported target" in error.stderr)

    def test_inline_custom_profile_and_gnu_linker(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text(
            'fn main() {println!("{}", cfg!(panic = "abort"));}')
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke(
                    "run", "--profile", "local", "--config", 'profile.local.inherits="dev"',
                    "--config", 'build.target=["x86_64-unknown-linux-gnu", ]',
                    "--config=profile.local.panic='abort'", "--config=profile.local.strip='debuginfo'",
                    "--config=profile.local.split-debuginfo='off'",
                    '--config=profile.local.package."*".strip=false',
                    "--config=target.x86_64-unknown-linux-gnu.linker='gcc'", RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "true")

    def test_inline_config_unsafe_or_ambiguous(self):
        # Cargo reads an existing config filename in preference to a dotted key.
        (self.root / "build.jobs=2").write_text('[build]\ntarget-dir="wrong"\n')
        (self.root / 'build.target-dir="wrong"').write_text('[build]\nrustc="other"\n')
        for item in ("0", "1"):
            for value in (
                "build.jobs=2", "extra.toml", "../settings", 'build.target-dir="wrong"',
                'build.target="other"', 'build.rustc-wrapper="other"',
                'build.target="foo-bar.json"', '"build.target"="host-tuple"',
                'build . "target" = "host-tuple" # comment',
                'build.target=["x86_64-unknown-linux-gnu","other"]',
                'build.target=["x86_64-unknown-linux-gnu"]\nbuild.rustc="other"',
                'target.x86_64-unknown-linux-gnu.linker="other"', 'build.rustflags=["-Clto"]',
                'target.other.linker="gcc"', 'target.x86_64-unknown-linux-gnu.linker="gcc -v"',
                'profile.local.inherits="dev" # comment', 'profile.dev.package.dep.panic="abort"',
                'profile.local.strip="everything"', 'profile.local.split-debuginfo=false',
                'profile.dev.package.dep.lto=true', 'profile.dev.build-override.lto=false',
                'profile.dev.package.dep.debug=1 # comment', 'profile.dev.build-override.rustflags=[]',
                'profile.dev.package.*.debug=0', 'profile.dev.package..debug=1',
                'profile.dev.package."dep@0.1.0".extra.debug=0',
                'profile.dev.package."dep:0.1.0".rustflags=[]',
                'profile.dev.package."dep@0.1.0\nbuild.rustc".debug=0',
                'profile.dev.package.dep.debug=1\nbuild.rustc="other"',
                'profile.dev.lto="thin" # comment', 'profile.dev.incremental=1',
                'net.offline=true\nbuild.rustc="other"', 'net.offline=true\r\nnet.retry=0',
                'build.jobs=1 net.offline=true', 'build={ jobs=1, incremental=true }',
                'profile.dev.debug=3', 'profile.dev.opt-level=4', 'net.retry=-1', 'build.jobs=0',
            ):
                with self.subTest(python=item, value=value):
                    bad = self.invoke("check", "--config=net.retry=0", "--config", value,
                                      RUSTLE_PYTHON=item, ok=False)
                    self.assertIn("inline --config", bad.stderr)
        self.assertFalse((self.root / "wrong").exists())

    def test_workspace_config_guards(self):
        self.require_clif()
        self.env["PATH"] = str(CLI.parent) + os.pathsep + self.env["PATH"]
        config = self.root / ".cargo/config.toml"
        config.parent.mkdir()
        config.write_text('[build]\ntarget-dir="configured"\n')
        self.invoke("check", "--target-dir", "override", CARGO_TARGET_DIR="from_env")
        self.assertTrue((self.root / "override/rustle").is_dir())
        self.assertFalse((self.root / "configured").exists())
        self.assertFalse((self.root / "from_env").exists())
        self.invoke("check", CARGO_BUILD_TARGET_DIR="from_build_env")
        self.assertTrue((self.root / "from_build_env/rustle").is_dir())
        self.invoke("check", "--config=build.jobs=1", "--config", "net.offline=true")
        self.assertTrue((self.root / "configured/rustle").is_dir())
        rejected = self.invoke("check", "--config=build.target-dir='other' # comment", ok=False)
        self.assertTrue("inline --config" in rejected.stderr)
        rejected = self.invoke("check", RUSTC_WORKSPACE_WRAPPER="other", ok=False)
        self.assertTrue("conflicting rustc wrapper" in rejected.stderr)
        config.write_text('[build]\nrustc-workspace-wrapper="other"\n')
        self.assertTrue("conflicting rustc wrapper" in self.invoke("check", ok=False).stderr)
        for flag, message in (("@flags.rsp", "response file"),
                              ("-Clinker=other", "conflicting backend or linker"),
                              ("-Zcodegen-backend=llvm", "conflicting backend or linker")):
            with self.subTest(flag=flag):
                config.write_text(f'[build]\nrustflags=["{flag}"]\n')
                self.assertTrue(message in self.invoke("check", ok=False).stderr)

    def test_watch_run_recovers_after_failed_edit(self):
        self.require_clif()
        # Keep the lockfile and log out of the stream of source edits.
        subprocess.run(["cargo", NIGHTLY, "generate-lockfile", "--offline"], env=self.env,
                       cwd=self.root, check=True, capture_output=True, timeout=30)
        source = self.root / "src/main.rs"
        program = 'fn main() { println!("watch {} {}", 41 + 1, std::env::args().nth(1).unwrap()); }'
        cases = [("0", "0"), ("1", "0")]
        if CLI.with_name("rustle-rustc").is_file():
            cases.append(("0", "1"))
        for item, resident in cases:
            with self.subTest(python=item, resident=resident), tempfile.NamedTemporaryFile() as log:
                source.write_text(program)
                env = dict(self.env, RUSTLE_PYTHON=item, RUSTLE_RESIDENT=resident, CARGO_TERM_COLOR="never")
                watch = subprocess.Popen(
                    ["cargo", NIGHTLY, "rustle", "watch", "--run", "--release", "--locked",
                     "--offline", "--", "forwarded"], cwd=self.root, env=env, stdout=log,
                    stderr=subprocess.STDOUT, start_new_session=True)
                deadline = time.monotonic() + 100

                def wait_for(marker):
                    while time.monotonic() < deadline and watch.poll() is None:
                        text = Path(log.name).read_text(errors="replace")
                        if marker in text:
                            return text
                        time.sleep(0.05)
                    self.fail(f"missing watch event: {marker}")

                try:
                    wait_for("watch 42 forwarded")
                    wait_for("cargo run exit status: 0")
                    source.write_text('compile_error!("bad watch edit"); fn main() {}')
                    wait_for("bad watch edit")
                    wait_for("cargo run exit status: 101")
                    source.write_text(program.replace("41", "42"))
                    events = wait_for("watch 43 forwarded")
                finally:
                    if watch.poll() is None:
                        os.killpg(watch.pid, signal.SIGTERM)
                    watch.wait(timeout=15)
                self.assertEqual(events.count("watch 42 forwarded"), 1)
                if resident == "1":
                    self.assertEqual(events.count("resident compiler status 0"), 2)
                    self.assertEqual(events.count("resident compiler status 1"), 1)
                else:
                    self.assertFalse("resident compiler status" in events)
                rows = [json.loads(line[8:]) for line in events.splitlines()
                        if line.startswith("rustle: {")]
                self.assertTrue(len(rows) >= 2 and all(r["backend"] == "cranelift" and
                                not r["llvm"] and not r["llvm_items"] for r in rows))

    def test_mismatched_toolchain_metadata(self):
        self.require_clif()
        version = subprocess.check_output(["rustc", NIGHTLY, "-vV"], text=True).strip()
        stamp = self.root / "rustle-sysroot.json"
        sysroot = Path(subprocess.check_output(["rustc", NIGHTLY, "--print", "sysroot"],
                                              text=True).strip())
        backend = self.env.get("RUSTLE_CLIF_BACKEND")
        if not backend:
            backend = next(sysroot.glob("lib/rustlib/*/codegen-backends/librustc_codegen_cranelift*.so"))
        panic = "unwind" if Path(str(backend) + ".rustc-version").exists() else "abort"
        external = self.root / "librustc_codegen_cranelift.so"
        external.touch()
        external.with_suffix(".so.rustc-version").write_text("different compiler\n")
        for item in ("0", "1"):
            with self.subTest(python=item, option="external"):
                failed = self.invoke("build", ok=False, RUSTLE_PYTHON=item,
                                     RUSTLE_CLIF_BACKEND=str(external))
                self.assertTrue(".rustc-version" in failed.stderr, "missing version diagnostic")
            for key, bad, reason in (
                ("version", "different", "compiler or backend mismatch"),
                ("backend", "llvm", "compiler or backend mismatch"),
                ("target", "other", "compiler or backend mismatch"),
                ("backend_sha256", "0" * 64, "backend digest mismatch"),
                ("backend_sha256", None, "backend digest mismatch"),
                ("panic", None, "panic strategy"),
                ("panic", "unwind" if panic == "abort" else "abort", "panic strategy"),
            ):
                with self.subTest(python=item, option=key):
                    manifest = dict(version=version, backend="cranelift",
                                    target="x86_64-unknown-linux-gnu", panic=panic)
                    if bad is None:
                        manifest.pop(key, None)
                    else:
                        manifest[key] = bad
                    stamp.write_text(json.dumps(manifest))
                    failed = self.invoke("build", ok=False, RUSTLE_PYTHON=item,
                                         RUSTLE_SYSROOT=str(self.root))
                    self.assertTrue(reason in failed.stderr, "missing metadata diagnostic")
        self.assertFalse((self.root / "target/rustle").exists())

    def test_native_probe_cache_invalidation(self):
        # Never load the synthetic dylib. Both versions intentionally fail
        # the manifest check, after the digest probe but before Cargo starts.
        version = subprocess.check_output(["rustc", NIGHTLY, "-vV"], text=True)
        backend = self.root / "librustc_codegen_cranelift.so"
        backend.write_bytes(b"one")
        stamp = backend.with_suffix(".so.rustc-version")
        stamp.write_text(version)
        manifest = dict(version=version.strip(), backend="cranelift",
                        target="x86_64-unknown-linux-gnu", panic="unwind",
                        backend_sha256="0" * 64, crates=["core"])
        producer = self.root / "rustle-sysroot.json"
        producer.write_text(json.dumps(manifest))
        consumer = dict(manifest, producer_version=manifest["version"],
                        producer_backend_sha256=manifest["backend_sha256"],
                        producer_manifest_sha256=hashlib.sha256(producer.read_bytes()).hexdigest())
        (self.root / "rustle-consumer.json").write_text(json.dumps(consumer))
        home = self.root / "cache"
        home.mkdir(mode=0o700)
        counter = self.root / "hashes"
        tool = self.root / "sha256sum"
        tool.write_text('#!/bin/sh\necho x >> "$COUNT"\nexec "$HASHER" "$@"\n')
        tool.chmod(0o755)
        env = dict(RUSTLE_PYTHON="0", RUSTLE_SYSROOT=str(self.root),
                   RUSTLE_CLIF_BACKEND=str(backend), CARGO_HOME=str(home),
                   COUNT=str(counter), HASHER=shutil.which("sha256sum"),
                   PATH=str(self.root) + os.pathsep + self.env["PATH"])

        def reject(reason, count):
            result = self.invoke("build", ok=False, **env)
            self.assertTrue(reason in result.stderr, "missing rejection diagnostic")
            self.assertEqual(len(counter.read_text().splitlines()), count)

        reject("backend digest mismatch", 1)
        reject("backend digest mismatch", 1)
        times = backend.stat()
        backend.write_bytes(b"two")
        os.utime(backend, ns=(times.st_atime_ns, times.st_mtime_ns))
        reject("backend digest mismatch", 2)
        replacement = self.root / "replacement"
        replacement.write_bytes(b"one")
        os.utime(replacement, ns=(times.st_atime_ns, times.st_mtime_ns))
        replacement.replace(backend)
        reject("backend digest mismatch", 3)
        stamp.write_text("different compiler\n")
        reject(".rustc-version", 3)
        stamp.write_text(version)
        reject("backend digest mismatch", 4)

        # A shared directory or symlink must not inject the expected digest.
        versions = home / "rustle/versions"
        decoy = self.root / "decoy"
        decoy.write_text("0" * 64)
        for digest in versions.glob("*.sha256"):
            digest.unlink()
            digest.symlink_to(decoy)
        reject("backend digest mismatch", 5)
        self.assertEqual(decoy.read_text(), "0" * 64)
        versions.chmod(0o777)
        reject("backend digest mismatch", 6)
        reject("backend digest mismatch", 7)
        versions.chmod(0o700)

        # A compiler probe for a valid marker must not survive a plugin swap.
        plugin = self.root / "plugin.so"
        marker = b"RUSTLE_CLIF_V1\0\0RUSTLE_RUSTC_V1\0" + version.encode() + b"\0"
        plugin.write_bytes(marker)
        env["RUSTLE_BACKEND"] = str(plugin)
        reject("backend digest mismatch", 8)
        times = plugin.stat()
        plugin.write_bytes(marker.replace(b"CLIF", b"XXXX"))
        os.utime(plugin, ns=(times.st_atime_ns, times.st_mtime_ns))
        reject("Cranelift support", 8)
        plugin.write_bytes(marker.replace(b"RUSTC", b"XXXXX"))
        os.utime(plugin, ns=(times.st_atime_ns, times.st_mtime_ns))
        reject("backend/compiler mismatch", 8)

        # Producer bytes are checked in-process on every invocation. JSON
        # whitespace changes invalidate a pairing even when all fields match.
        env.pop("RUSTLE_BACKEND")
        producer.write_text(json.dumps(manifest) + "\n")
        reject("pairing mismatch", 8)

    def test_paired_manifest(self):
        self.require_clif()
        if "RUSTLE_SYSROOT" not in self.env:
            self.skipTest("requires a rebuilt standard library")
        source = Path(self.env["RUSTLE_SYSROOT"])
        stamp = self.root / "rustle-sysroot.json"
        stamp.write_bytes((source / stamp.name).read_bytes())
        consumer = self.root / "rustle-consumer.json"
        if (source / consumer.name).is_file():
            pairing = json.loads((source / consumer.name).read_text())
        else:
            info = json.loads(stamp.read_text())
            pairing = dict(info, producer_version=info["version"],
                           producer_backend_sha256=info["backend_sha256"],
                           producer_manifest_sha256=hashlib.sha256(stamp.read_bytes()).hexdigest())
        (self.root / "lib").symlink_to(source / "lib")
        for item in ("0", "1"):
            consumer.write_text(json.dumps(pairing))
            self.invoke("build", RUSTLE_PYTHON=item, RUSTLE_SYSROOT=str(self.root))
            for key, bad in (
                ("producer_manifest_sha256", "0" * 64),
                ("producer_backend_sha256", "0" * 64),
                ("producer_version", "different"),
                ("version", pairing["version"].replace("commit-hash: ", "commit-hash: 0")),
                ("target", "different"), ("backend", "llvm"), ("panic", "other"), ("crates", []),
            ):
                with self.subTest(python=item, option=key):
                    consumer.write_text(json.dumps({**pairing, key: bad}))
                    failed = self.invoke("build", ok=False, RUSTLE_PYTHON=item,
                                         RUSTLE_SYSROOT=str(self.root))
                    self.assertTrue("pairing mismatch" in failed.stderr,
                                    "expected rejection before reusing cached artifacts")

    def test_proc_macro_requires_selected_sysroot(self):
        self.require_clif()
        if "RUSTLE_SYSROOT" not in self.env:
            self.skipTest("requires a rebuilt standard library")
        source = Path(self.env["RUSTLE_SYSROOT"])
        partial = self.root / "partial"
        partial.mkdir()
        for stamp in ("rustle-sysroot.json", "rustle-consumer.json"):
            if (source / stamp).is_file():
                (partial / stamp).symlink_to(source / stamp)
        libs = Path("lib/rustlib/x86_64-unknown-linux-gnu/lib")
        (partial / libs).mkdir(parents=True)
        for lib in (source / libs).iterdir():
            if not lib.name.startswith("libproc_macro-"):
                (partial / libs / lib.name).symlink_to(lib)
        (self.root / "Cargo.toml").write_text(
            '[package]\nname="maker"\nversion="0.1.0"\nedition="2021"\n[lib]\nproc-macro=true\n')
        (self.root / "src/main.rs").unlink()
        (self.root / "src/lib.rs").write_text(
            'extern crate proc_macro; use proc_macro::TokenStream;\n'
            '#[proc_macro] pub fn input(x:TokenStream)->TokenStream { x }\n')
        for item in ("0", "1"):
            with self.subTest(python=item):
                failed = self.invoke("build", ok=False, RUSTLE_PYTHON=item,
                                     RUSTLE_SYSROOT=str(partial))
                self.assertTrue("proc_macro" in failed.stderr and "E0463" in failed.stderr,
                                "expected missing proc_macro from incomplete sysroot")
                self.invoke("build", RUSTLE_PYTHON=item)

    def test_script_manifest_selection_and_cache(self):
        self.require_clif()
        script = ('---\n[package]\nedition="2021"\n---\n'
                  'fn main() { println!("standalone"); }\n#[test] fn script_passes() {}\n')
        (self.root / "direct.rs").write_text(script)
        (self.root / "src/nested.rs").write_text(script)
        (self.root / "src/main.rs").write_text('compile_error!("wrong package");')
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, CARGO_HOME=str(self.root / "cache"))
                result = self.invoke("run", "-m", "direct.rs", CARGO_UNSTABLE_SCRIPT="true", **env)
                self.assertEqual(result.stdout.strip(), "standalone")
                self.assertFalse((self.root / "target").exists())
                inline = self.invoke("run", "--config", "unstable.script=true", "-m", "direct.rs", **env)
                self.assertEqual(inline.stdout.strip(), "standalone")
                tests = self.invoke("test", "-Z", "script", "--manifest-path", "src/nested.rs", **env)
                self.assertTrue("script_passes ... ok" in tests.stdout)
                missing = self.invoke("test", "-m", "src/nested.rs", "--", "-Zscript", ok=False, **env)
                self.assertEqual(missing.returncode, 101)
                self.assertEqual(missing.stderr.count("requires `-Zscript`"), 1)
                self.assertNotIn("returned non-zero exit status", missing.stderr)

    def test_bare_script_manifest(self):
        rattle = os.getenv("RUSTLE_RATTLE") or shutil.which("rattle") or ROOT / "target/tools/rattle"
        if not Path(rattle).is_file():
            self.skipTest("install Rattle")
        script = ('#!/usr/bin/env -S cargo -Zscript\n----\n[package]\nedition="2021"\n----\n'
                  '#![no_std]\n#![no_main]\npub fn entry() -> u8 { 42 }\n'
                  '#[panic_handler] fn panic(_: &core::panic::PanicInfo) -> ! { loop {} }\n')
        for name in ("bare", "bare.rs"):
            (self.root / name).write_text(script)
            for item in ("0", "1"):
                with self.subTest(name=name, python=item):
                    result = self.invoke("run", "-Zscript", "-m", name, ok=False,
                                         CARGO_HOME=str(self.root / "cache"), RUSTLE_PYTHON=item,
                                         RUSTLE_ENGINE="auto", RUSTLE_RATTLE=str(Path(rattle).resolve()))
                    self.assertEqual(result.returncode, 42, result.stderr)

    def test_script_ignores_neighboring_bare_package(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/main.rs").write_text('#![no_main]\ncompile_error!("wrong package");')
        for name in ("tool", "tool.rs"):
            (self.root / name).write_text('fn main() { println!("standalone"); }')
            for item in ("0", "1"):
                with self.subTest(name=name, python=item):
                    result = self.invoke("run", "-Zscript", "-m", name, RUSTLE_PYTHON=item,
                                         CARGO_HOME=str(self.root / "cache"),
                                         RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1")
                    self.assertEqual(result.stdout.strip(), "standalone")
                    configured = self.invoke("--config", "unstable.script=true", "./" + name, "--help",
                                             RUSTLE_PYTHON=item, CARGO_HOME=str(self.root / "cache"),
                                             RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1")
                    self.assertEqual(configured.stdout.strip(), "standalone")
                    self.assertFalse((self.root / "target").exists())

    def test_unstable_feature_policy(self):
        self.require_clif()
        (self.root / "src/lib.rs").write_text("#![feature(trait_alias)]\npub trait Alias = Send + Sync;\n")
        (self.root / "ci.toml").write_text("[unstable]\nallow-features=['trait_alias']\n")
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item)
                self.invoke("check", "--lib", "--config", "ci.toml", **env)
                denied = self.invoke("check", "--lib", "--config", "unstable.allow-features=[]",
                                     ok=False, **env)
                self.assertIn("E0725", denied.stderr)
                self.assertIn("trait_alias", denied.stderr)
                rejected = self.invoke("check", "--lib", "-Zbindeps", "--config",
                                       "unstable.allow-features=['trait_alias']", ok=False, **env)
                self.assertIn("the feature `bindeps` is not in the list of allowed features", rejected.stderr)

    def test_package_msrv_hints(self):
        self.require_clif()
        dep = self.root / "dep"
        (dep / "src").mkdir(parents=True)
        (dep / "Cargo.toml").write_text(
            '[package]\nname="dep"\nversion="0.1.0"\nedition="2021"\nrust-version="1.65.0"\n')
        (dep / "src/lib.rs").write_text("pub fn answer() -> u32 { 42 }")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('rust-version="1.70.0"\n[dependencies]\ndep={path="dep"}\n')
        (self.root / "ci.toml").write_text("[unstable]\nhint-msrv=true\n")
        for item, setting in (("0", "ci.toml"), ("1", "unstable.hint-msrv=true")):
            with self.subTest(python=item):
                result = self.invoke("check", "-vv", "--config", setting, "--target-dir", "msrv-" + item,
                                     RUSTLE_PYTHON=item)
                for crate, version in (("dep", "1.65.0"), ("clif_app", "1.70.0")):
                    self.assertTrue(any(f"--crate-name {crate} " in line and f"hint-msrv={version}" in line
                                        for line in result.stderr.splitlines()))
                bad = self.invoke("check", "--config=unstable.hint-msrv=1", ok=False, RUSTLE_PYTHON=item)
                self.assertIn("unsupported inline --config", bad.stderr)

    def test_dependency_visibility_and_hints(self):
        self.require_clif()
        dep = self.root / "dep"
        (dep / "src").mkdir(parents=True)
        (dep / "Cargo.toml").write_text(
            '[package]\nname="dep"\nversion="0.1.0"\nedition="2021"\n[hints]\nmin-opt-level=1\n')
        (dep / "src/lib.rs").write_text("pub struct Handle;")
        (self.root / "src/lib.rs").write_text(
            "#![deny(exported_private_dependencies)]\npub fn get() -> dep::Handle { dep::Handle }")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\ndep={path="dep",public=false}\n')
        (self.root / "ci.toml").write_text(
            "[unstable]\npublic-dependency=true\nhint-min-opt-level=true\nprofile-hint-mostly-unused=true\n"
            "[profile.dev.package.dep]\nhint-mostly-unused=true\n")
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item)
                graph = self.invoke("build", "--lib", "--unit-graph", "-Zunstable-options",
                                    "--config", "ci.toml", **env)
                profile = next(unit["profile"] for unit in json.loads(graph.stdout)["units"]
                               if unit["target"]["name"] == "dep")
                self.assertEqual(profile["opt_level"], "1")
                self.assertTrue(profile["hint_mostly_unused"])
                blocked = self.invoke("check", "--lib", "--config=unstable.public-dependency=true",
                                      ok=False, **env)
                self.assertIn("from private dependency", blocked.stderr)

    def test_workspace_profile_opt_ins(self):
        self.require_clif()
        manifest = self.root / "Cargo.toml"
        manifest.write_text("""
[workspace]
members=["app"]
resolver="2"
[profile.dev]
rustflags=["--cfg","profile_cfg","--check-cfg=cfg(profile_cfg)"]
[profile.release]
codegen-backend="llvm"
panic="immediate-abort"
""")
        member = self.root / "app"
        (member / "src").mkdir(parents=True)
        (member / "Cargo.toml").write_text(
            '[package]\nname="profile_app"\nversion="0.1.0"\nedition="2021"\n')
        (member / "src/main.rs").write_text(
            '#![deny(unexpected_cfgs)]\nfn main(){println!("{}",cfg!(profile_cfg));}')
        flags = ["-Zprofile-rustflags", "-Z", "codegen-backend", "-Zpanic-immediate-abort"]
        (self.root / "ci.toml").write_text(
            '[unstable]\nprofile-rustflags=true\ncodegen-backend=true\npanic-immediate-abort=true\n')
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke("run", *flags, RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "true")
                configured = self.invoke("run", "--config", "ci.toml", RUSTLE_PYTHON=item)
                self.assertEqual(configured.stdout.strip(), "true")
                denied = self.invoke("run", "--", *flags, RUSTLE_PYTHON=item, ok=False)
                self.assertIn("feature `", denied.stderr)
                # Opting in to Cargo syntax cannot replace the chosen backend.
                blocked = self.invoke("build", *flags, "--release", RUSTLE_PYTHON=item, ok=False)
                self.assertIn("conflicting backend or linker", blocked.stderr)

    def test_workspace_artifact_dependency(self):
        self.require_clif()
        (self.root / "Cargo.toml").write_text('[workspace]\nmembers=["app","tool"]\nresolver="2"\n')
        for name in ("tool", "app"):
            member = self.root / name
            (member / "src").mkdir(parents=True)
            (member / "Cargo.toml").write_text(
                f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2021"\n')
        (self.root / "tool/src/main.rs").write_text('fn main() { print!("artifact"); }')
        with (self.root / "app/Cargo.toml").open("a") as manifest:
            manifest.write('[dev-dependencies]\ntool={path="../tool",artifact="bin"}\n')
        (self.root / "app/src/lib.rs").write_text(
            '#[test] fn binary_dependency() {'
            'let result=std::process::Command::new(env!("CARGO_BIN_FILE_TOOL")).output().unwrap();'
            'assert!(result.status.success()); assert_eq!(result.stdout,b"artifact"); }')
        for item in ("0", "1"):
            with self.subTest(python=item):
                opts = ["--manifest-path", "app/Cargo.toml", "--lib"]
                self.invoke("check", "-Zbindeps", *opts, RUSTLE_PYTHON=item)
                self.invoke("check", "--config=unstable.bindeps=true", *opts, RUSTLE_PYTHON=item)
                result = self.invoke("test", "-Z", "bindeps", *opts, RUSTLE_PYTHON=item)
                self.assertTrue("binary_dependency ... ok" in result.stdout)
                failed = self.invoke("test", *opts, "--", "-Zbindeps", RUSTLE_PYTHON=item, ok=False)
                self.assertTrue("requires `-Z bindeps`" in failed.stderr)

    def test_short_manifest_from_outside_workspace(self):
        self.require_clif()
        member = self.root / "project"
        member.mkdir()
        (self.root / "Cargo.toml").rename(member / "Cargo.toml")
        (self.root / "src").rename(member / "src")
        (member / "src/main.rs").write_text("fn main() {}\n#[test] fn selected() {}")
        for item in ("0", "1"):
            with self.subTest(python=item):
                self.invoke("check", "-vm=project/Cargo.toml", "--tests", RUSTLE_PYTHON=item)
                test = self.invoke("test", "-m", "project/Cargo.toml", "--bin", "clif_app",
                                   "--", "--exact", "selected", RUSTLE_PYTHON=item)
                self.assertTrue("selected ... ok" in test.stdout)
                self.assertTrue((member / "target/rustle").is_dir())
                self.assertFalse((self.root / "target").exists())

    def test_workspace_default_run_ignores_unselected_entry(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "Cargo.toml").write_text('[workspace]\nmembers=["app","other"]\nresolver="2"\n')
        other = self.root / "other"
        (other / "src").mkdir(parents=True)
        (other / "Cargo.toml").write_text('[package]\nname="other"\nversion="0.1.0"\nedition="2021"\n')
        (other / "src/main.rs").write_text('#![no_main]\ncompile_error!("unselected package");')
        member = self.root / "app"
        (member / "src/bin").mkdir(parents=True)
        (member / "Cargo.toml").write_text(
            '[package]\nname="selected"\nversion="0.1.0"\nedition="2021"\ndefault-run="show"\n')
        (member / "src/bin/show.rs").write_text('fn main() { println!("selected"); }')
        (member / "src/bin/firmware.rs").write_text('#![no_main]\ncompile_error!("unselected entry");')
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                for args in ([], ["-p", "selected"]):
                    result = self.invoke("run", *args, **env)
                    self.assertEqual(result.stdout.strip(), "selected")
        with (other / "Cargo.toml").open("a") as manifest:
            manifest.write('default-run="other"\n')
        for item in ("0", "1"):
            ambiguous = self.invoke("run", RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1",
                                    RUSTLE_PYTHON=item, ok=False)
            self.assertTrue("could not determine which binary" in ambiguous.stderr)

    def test_inactive_workspace_entry(self):
        self.require_clif()
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[workspace]\nmembers=["board"]\n')
        board = self.root / "board"
        board.mkdir()
        (board / "main.rs").write_text("#![no_main]")
        (board / "Cargo.toml").write_text(
            '[package]\nname="board"\nversion="0.1.0"\nedition="2021"\n'
            '[features]\nflash=[]\nfull=["flash"]\n'
            '[[bin]]\nname="fw"\npath="main.rs"\nrequired-features=["flash"]\n')
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                for flags in ([], ["--bins"], ["--all-targets"]):
                    self.invoke("build", "--workspace", *flags, "--config",
                                'unstable.allow-features=["panic-abort-tests"]', **env)
                disabled = self.invoke("build", "--workspace", "--bin=*", "--config",
                                       "unstable.allow-features=[]", ok=False, **env)
                self.assertIn("requires the features", disabled.stderr)
                rejected = self.invoke("build", "--workspace", "-Fboard/full", ok=False, **env)
                self.assertIn("cannot produce a Rustle entry binary", rejected.stderr)

    def test_duplicate_workspace_run_targets(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "Cargo.toml").write_text('[workspace]\nmembers=["host","firmware"]\nresolver="2"\n')
        for name in ("host", "firmware"):
            member = self.root / name
            member.mkdir()
            host = name == "host"
            (member / "Cargo.toml").write_text(
                f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2021"\n'
                + ('default-run="shared"\n' if host else '[features]\nboot=[]\n')
                + '[[bin]]\nname="shared"\npath="main.rs"\n'
                + ('' if host else 'required-features=["boot"]\n')
                + '[[example]]\nname="shared"\npath="sample.rs"\n')
            for target in ("main.rs", "sample.rs"):
                (member / target).write_text("fn main() {}" if host else "#![no_main]")
        for item in ("0", "1"):
            for args in ([], ["--bin", "shared"], ["--example=shared"],
                         ["--bin=shared", "--features=firmware/boot"]):
                with self.subTest(python=item, args=args):
                    result = self.invoke("run", *args, RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1",
                                         RUSTLE_PYTHON=item, ok=False)
                    self.assertTrue("can run at most one executable" in result.stderr)

    def test_run_implicit_argument_boundary(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text(
            'fn main() { for arg in std::env::args().skip(1) { println!("{arg}"); } }')
        app = ["hello", "--help", "--target", "not-a-triple", "--config", "input", "--", "-m", "app"]
        for item in ("0", "1"):
            for action, flags, expected in (
                ("run", ["-qp", "clif_app", "--bin", "clif_app"], app),
                ("r", ["-q", "--manifest-path=Cargo.toml"], ["-", "--target-dir", "app-dir"]),
                ("run", ["--"], ["--target", "not-a-triple"]),
            ):
                with self.subTest(python=item, action=action, flags=flags):
                    result = self.invoke(action, *flags, *expected, RUSTLE_PYTHON=item)
                    self.assertEqual(result.stdout.splitlines(), expected)
        self.assertFalse((self.root / "app-dir").exists())

    def test_unix_argument_bytes(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text(
            'fn main() { for arg in std::env::args_os().skip(1) { println!("{:?}", arg.as_encoded_bytes()); } }')
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item)
                for args in ((b"\xff",), ("--", b"\xff")):
                    result = self.invoke("run", *args, **env)
                    self.assertEqual(result.stdout.strip(), "[255]")
                for action in ("test", "bench"):
                    invalid = self.invoke(action, "--", b"\xff", ok=False, **env)
                    self.assertGreater(invalid.returncode, 0)
                    self.assertIn("invalid UTF-8", invalid.stderr)
                    self.assertNotIn("panicked", invalid.stderr)

    def test_separate_cargo_unstable_groups(self):
        self.require_clif()
        for item in ("0", "1"):
            with self.subTest(python=item):
                outer = ["-C.", "-Zunstable-options"]
                inner = "-Zfine-grain-locking"
                result = self.invoke(*outer, "run", inner, ok=False, RUSTLE_PYTHON=item)
                self.assertEqual(result.returncode, 101)
                self.assertIn("requires -Zunstable-options", result.stderr)
                result = self.invoke(*outer, "r", inner, RUSTLE_PYTHON=item)
                self.assertEqual(result.stdout.strip(), "ok")

    def test_separate_cargo_config_groups(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text(
            '#![allow(unexpected_cfgs)] fn main() { println!("{}", cfg!(outer)); }')
        outer = "--config=build.rustflags=['--cfg=outer']"
        inner = "--config=build.jobs=1"
        for item in ("0", "1"):
            with self.subTest(python=item):
                for args, expected in (([outer, "run", inner], "false"),
                                       ([outer, "r", inner], "true"),
                                       ([outer, "run", "--", inner], "true")):
                    result = self.invoke(*args, RUSTLE_PYTHON=item)
                    self.assertEqual(result.stdout.strip(), expected)

    def test_globals_before_build_command(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text(
            'fn main() { for arg in std::env::args().skip(1) { println!("{arg}"); } }'
            '#[test] fn filtered() {}')
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item)
                tested = self.invoke("--color", "never", "--config", "build.jobs=1", "-q", "t", "filtered", **env)
                self.assertIn("1 passed", tested.stdout)
                run = self.invoke("--locked", "--color=never", "r", "--", "--offline", "test", **env)
                self.assertEqual(run.stdout.splitlines(), ["--offline", "test"])
                denied = self.invoke("--config", 'build.rustc-wrapper="other"', "build", ok=False, **env)
                self.assertIn("inline --config", denied.stderr)
                bad = self.invoke("--config", "--", "build", ok=False, **env)
                self.assertIn("unsupported command", bad.stderr)

    def test_configured_short_build_aliases(self):
        config = self.root / ".cargo/config.toml"
        config.parent.mkdir()
        config.write_text('[alias]\nb="check --help"\nr="doc --help"\nt="fix"\nci="b"\nrm="check --help"\n')
        for item in ("0", "1"):
            with self.subTest(python=item):
                for name, action in (("b", "check"), ("ci", "check"), ("r", "doc"), ("rm", "check")):
                    result = self.invoke(name, RUSTLE_PYTHON=item)
                    self.assertIn(f"Usage: cargo {action}", result.stdout)
                result = self.invoke("r", CARGO_ALIAS_R="test --help", RUSTLE_PYTHON=item)
                self.assertIn("Usage: cargo test", result.stdout)
                denied = self.invoke("rm", CARGO_ALIAS_RM="remove", ok=False, RUSTLE_PYTHON=item)
                self.assertIn("unsupported Rustle command or alias", denied.stderr)
                denied = self.invoke("t", ok=False, RUSTLE_PYTHON=item)
                self.assertIn("unsupported Rustle command or alias", denied.stderr)

    def test_overridden_abbreviations(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        config = self.root / ".cargo/config.toml"
        config.parent.mkdir()
        config.write_text('[alias]\nt="-qZunstable-options test --lib"\nci="--config build.jobs=1 t"\n')
        (self.root / "src/lib.rs").write_text("#[test] fn library_only() {}")
        (self.root / "src/main.rs").write_text("compile_error!(\"wrong target\");")
        for python in ("0", "1"):
            with self.subTest(python=python):
                env = dict(RUSTLE_PYTHON=python, RUSTLE_CLIF_ONLY="1")
                for name in ("t", "ci"):
                    result = self.invoke(name, "--", "--list", **env)
                    self.assertIn("library_only: test", result.stdout)

    def test_alias_directory_error_before_script_or_build(self):
        for item in ("0", "1"):
            for name in ("demo.rs", "ci.quick"):
                with self.subTest(python=item, name=name):
                    result = self.invoke("-Cmissing", "-Zunstable-options", "-Zscript", name,
                                         RUSTLE_PYTHON=item, ok=False)
                    self.assertEqual(result.returncode, 101)
                    self.assertIn("could not change to requested directory", result.stderr)

    def test_nested_alias_options_and_application_arguments(self):
        self.require_clif()
        config = self.root / ".cargo/config.toml"
        config.parent.mkdir()
        config.write_text(
            '[alias]\n"demo.rs"="suite.quick"\n"suite.quick"="outer"\nouter=["--offline","start","last arg"]\n'
            'start=["--config","profile.dev.debug-assertions=false","--color=never","run","--","fixed"]\n')
        (self.root / "src/main.rs").write_text(
            'fn main(){println!("{}",cfg!(debug_assertions));for a in std::env::args().skip(1){println!("{a}");}}')
        (self.root / "demo.rs").write_text('compile_error!("the alias takes precedence");')
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = subprocess.run(
                    ["cargo", NIGHTLY, "rustle", "--offline", "-Zscript", "demo.rs", "extra"], cwd=self.root,
                    env=dict(self.env, RUSTLE_PYTHON=item), text=True, capture_output=True, timeout=100)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ["false", "fixed", "last arg", "extra"])

    def test_compiler_aliases_keep_backend_guards(self):
        self.require_clif()
        config = self.root / ".cargo/config.toml"
        config.parent.mkdir()
        config.write_text('[alias]\ncompile="rustc"\napi="rustdoc"\n')
        for item in ("0", "1"):
            for action in ("compile", "api"):
                with self.subTest(python=item, action=action):
                    self.invoke(action, RUSTLE_PYTHON=item)
                    blocked = self.invoke(action, "--", "-Zcodegen-backend=llvm",
                                          RUSTLE_PYTHON=item, ok=False)
                    self.assertIn("conflicting backend", blocked.stderr)

    def test_workspace_selection_and_command_aliases(self):
        self.require_clif()
        (self.root / "src/main.rs").unlink()
        (self.root / "Cargo.toml").write_text(
            '[workspace]\nmembers=["runner","broken"]\nresolver="2"\n')
        for name, source in (
            ("runner", 'fn main(){println!("selected");}\n#[test] fn selected_member() {}'),
            ("broken", 'compile_error!("excluded workspace member");'),
        ):
            member = self.root / name
            (member / "src").mkdir(parents=True)
            (member / "Cargo.toml").write_text(
                f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2021"\n')
            (member / "src/main.rs").write_text(source)
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, CARGO_PROFILE_DEV_DEBUG="0")
                build = self.invoke("b", "--workspace", "--exclude", "broken",
                                    "--message-format=json", **env)
                targets = {m["target"]["name"] for line in build.stdout.splitlines()
                           if (m := json.loads(line))["reason"] == "compiler-artifact"}
                self.assertEqual(targets, {"runner"})
                run = self.invoke("r", "--package=runner", **env)
                self.assertEqual(run.stdout.strip(), "selected")
                test = self.invoke("t", "-p", "runner", **env)
                self.assertTrue("selected_member ... ok" in test.stdout)
                test = self.invoke("test", "--workspace", "--exclude=broken", **env)
                self.assertTrue("selected_member ... ok" in test.stdout)
                filtered = self.invoke("test", "--workspace", "--exclude=broken", "selected_member",
                                       "--", "--exact", "--skip", "--target-dir", **env)
                self.assertIn("selected_member ... ok", filtered.stdout)
                for flags in (("--target-dir", "--no-run"), ("--target-dir=a", "--target-dir", "b")):
                    bad = self.invoke("test", "-p", "runner", *flags, ok=False, **env)
                    self.assertIn("--target-dir", bad.stderr)
                bad = self.invoke("build", "-pbroken", ok=False, **env)
                self.assertTrue("excluded workspace member" in bad.stderr)
                bad = self.invoke("b", "-prunner", ok=False,
                                  RUSTFLAGS="-Zcodegen-backend=llvm", **env)
                self.assertTrue("conflicting" in bad.stderr)
                for alias in ("b", "r", "t"):
                    bad = self.invoke(alias, "--config", "build.rustc='other'", ok=False, **env)
                    self.assertTrue("inline --config" in bad.stderr)

    def test_rustc_codegen_and_validation(self):
        self.require_clif()
        (self.root / "src/lib.rs").write_text(
            '#[no_mangle] pub fn rustle_value(x:u32) -> u32 { x ^ 3 }')
        markers = self.backend_markers()
        supported = {
            ("-Clto=y",): {"(rustle-lto-v1)", "(rustle-rlib-lto-v1)"} <= markers,
            ("-Zinstrument-mcount",): "(rustle-mcount-v1)" in markers,
            ("-Z", "stack_protector=all"): "(rustle-ssp-v1)" in markers,
        }
        (self.root / "inner.rsp").write_text("-Zcodegen-backend=llvm\n")
        (self.root / "outer.rsp").write_text("@inner.rsp\n")
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTLE_CLIF_VERSION="Cranelift version: X (rustle-mcount-v1)")
                unsupported = self.invoke("rustc", ok=False, RUSTLE_ENGINE="direct", **env)
                self.assertTrue("RUSTLE_ENGINE=cranelift" in unsupported.stderr)
                env["RUSTLE_ENGINE"] = ""
                for args, expected in (
                    (("--sysroot", "other"), "sysroot"),
                    (("--sysroot=other",), "sysroot"),
                    (("-Z", "codegen_backend=llvm"), "conflicting backend"),
                    (("-Zcodegen-backend=llvm",), "conflicting backend"),
                    (("--Z=codegen_backend=llvm",), "conflicting backend"),
                    (("-vZ", "codegen-backend=llvm"), "conflicting backend"),
                    (("-OgClinker=cc",), "conflicting backend"),
                    (("--codegen=linker=other",), "conflicting backend"),
                    (("@outer.rsp",), "response file"),
                    (("-Clink-arg=@outer.rsp",), "response file"),
                    (("-C", "link-args=-Wl,@outer.rsp"), "response file"),
                    (("-Clto=y",), "Cranelift does not support"),
                    (("-Zinstrument-mcount",), "does not support `instrument-mcount`"),
                    (("-Z", "stack_protector=all"), "does not support `stack-protector`"),
                    (("--codegen=passes=sancov-module",), "does not support `passes`"),
                ):
                    with self.subTest(args=args):
                        if supported.get(args):
                            self.invoke("rustc", "--lib", "--", *args, CARGO_INCREMENTAL="0", **env)
                            continue
                        bad = self.invoke("rustc", "--lib", "--", *args, ok=False, **env)
                        self.assertTrue(expected in bad.stderr)
                obj = self.root / f"sample-{item}.o"
                meta = self.root / f"sample-{item}.rmeta"
                build = self.invoke("rustc", "--lib", "--", "-Ctarget-cpu=native",
                                    "-Clinker-plugin-lto=off", "-Zstack-protector=none",
                                    "-Ccodegen-units=1", f"--emit=obj={obj},metadata={meta}", **env)
                self.assertEqual(obj.read_bytes()[:4], b"\x7fELF")
                self.assertTrue(meta.stat().st_size > 0)
                self.assertTrue(b"rustle_value" in obj.read_bytes())
                self.assertTrue('"llvm":false' in build.stderr)
                cfg = self.invoke("rustc", "--lib", "--", "-Ctarget-cpu=native",
                                  "--cfg", "rustle_probe", "--print", "cfg", **env)
                self.assertIn("rustle_probe", cfg.stdout.splitlines())

    def test_doctest_filters_preserve_argument_boundaries(self):
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/lib.rs").write_text(
            "/// ```\n/// assert_eq!(clif_app::answer(), 42);\n/// ```\n"
            "pub fn answer() -> u32 { 42 }\n"
            "/// ```\n/// panic!(\"filtered out\");\n/// ```\npub fn other() {}\n")
        for item in ("0", "1"):
            with self.subTest(python=item):
                result = self.invoke("test", "--doc", "answer", "--", "--skip", "--",
                                     RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=item)
                self.assertIn("1 passed", result.stdout)
                self.assertIn("1 filtered out", result.stdout)
                self.assertIn("rustle-clif: rustdoc", result.stderr)

    def test_linked_manifest_keeps_cargo_workspace(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        member = self.root / "physical/member"
        (member / "src").mkdir(parents=True)
        (member / "Cargo.toml").write_text(
            '[package]\nname="linked"\nversion="0.1.0"\nedition="2021"\n[features]\nextra=[]\n')
        (member / "src/lib.rs").write_text(
            '#[cfg(feature="extra")]\n/// ```\n/// assert!(true);\n/// ```\npub fn selected() {}\n')
        # The physical parent is unrelated and intentionally cannot load.
        (member.parent / "Cargo.toml").write_text('[workspace]\nmembers=["missing"]\n')
        (self.root / "Cargo.toml").write_text('[workspace]\nmembers=["linked"]\nresolver="2"\n')
        (self.root / "linked").symlink_to(member, target_is_directory=True)
        (self.root / "docs.toml").write_text('[build]\nbuild-dir="{workspace-root}/intermediate"\n')
        for python in ("0", "1"):
            with self.subTest(python=python):
                result = self.invoke("test", "--doc", "--manifest-path", "linked/Cargo.toml",
                                     "--config", "docs.toml", "--features", "extra", "--", "--list",
                                     RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=python)
                self.assertIn("selected", result.stdout)
                self.assertTrue((self.root / "target/rustle").is_dir())
                self.assertTrue((self.root / "intermediate/rustle").is_dir())
                self.assertFalse((member.parent / "target").exists())

    def test_doctest_config_and_harness_args(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        # Rust 2024 doctests can merge by default, even with --no-run.
        manifest = self.root / "Cargo.toml"
        manifest.write_text(manifest.read_text().replace('edition="2021"', 'edition="2024"'))
        (self.root / "src/lib.rs").write_text(
            "/// ```\n/// assert!(true);\n/// ```\npub fn present() {}\n"
            "/// ```\n/// assert!(false);\n/// ```\npub fn omitted() {}\n")
        (self.root / "docs.toml").write_text('[build]\nrustdocflags=["--test-args","--skip","--test-args=omitted"]\n')
        for python in ("0", "1"):
            with self.subTest(python=python):
                result = self.invoke("test", "--doc", "--config", "docs.toml", "--", "--list",
                                     RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=python)
                self.assertIn("present", result.stdout)
                self.assertNotIn("omitted", result.stdout)
                self.assertIn("rustle-clif: rustdoc", result.stderr)
                # The second snippet panics if run. Both should still compile.
                result = self.invoke("test", "--doc", "--config",
                                     'build.rustdocflags=["-Zunstable-options","--no-run","--merge-doctests=no"]',
                                     RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=python)
                self.assertIn("2 passed", result.stdout)
                self.assertIn("omitted", result.stdout)

    def test_runtime_environment_precedence(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/lib.rs").write_text(
            '#[test] fn runtime_env() {\n'
            '    assert_eq!(std::env::var("RUST_TEST_THREADS").unwrap(), "1");\n'
            '    assert_eq!(std::env::var("RAYON_NUM_THREADS").unwrap(), "2");\n'
            '    assert_eq!(std::env::var("TERM").unwrap(), "xterm-256color");\n'
            '    assert_eq!(option_env!("COLORTERM"), Some("24bit"));\n'
            '    assert_eq!(env!("QUICKCHECK_TESTS"), std::env::var("QUICKCHECK_TESTS").unwrap());\n'
            '    println!("count={}", env!("QUICKCHECK_TESTS"));\n'
            '    assert_eq!(std::env::var("RUST_BACKTRACE").unwrap(), "full");\n'
            '    assert_eq!(std::env::var("NO_COLOR").unwrap(), "1");\n'
            '}\n')
        (self.root / "runtime.toml").write_text(
            '[env]\nRUST_TEST_THREADS={value="1",force=true}\nRUST_BACKTRACE="0"\n'
            'RAYON_NUM_THREADS={value="2",force=true}\nNO_COLOR={value="1",force=true}\n'
            'TERM="dumb"\nCOLORTERM={value="24bit",force=true}\nQUICKCHECK_TESTS={value="5",force=true}\n')
        for python in ("0", "1"):
            with self.subTest(python=python):
                env = dict(RUSTLE_CLIF_ONLY="1", RUSTLE_PYTHON=python, RUST_TEST_THREADS="2",
                           RAYON_NUM_THREADS="1", RUST_BACKTRACE="full", NO_COLOR="", TERM="xterm-256color",
                           COLORTERM="truecolor", QUICKCHECK_TESTS="9")
                # Cargo must invalidate env! when the effective value changes.
                for count, extra in (("5", []), ("7", ['--config=env.QUICKCHECK_TESTS.value="7"'])):
                    result = self.invoke("test", "--lib", "--config", "runtime.toml", *extra,
                                         "--", "--no-capture", **env)
                    self.assertIn("1 passed", result.stdout)
                    self.assertIn("count=" + count, result.stdout)

    def test_docsrs_cfg_and_environment(self):
        self.env.update(RUSTLE_ENGINE="auto", RUSTLE_CLIF_ONLY="1")
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/lib.rs").write_text(
            'fn private_docs() {}\n'
            '#[doc(hidden)] pub fn hidden_docs() {}\n'
            '#[cfg(docsrs)] pub fn hosted_docs() {}\n'
            '#[cfg(from_env)] pub fn environment_docs() {}\n')
        (self.root / "docs.toml").write_text(
            '[build]\nrustdocflags=["--cfg", "docsrs", "--document-private-items", "--default-theme=ayu", '
            '"-Zunstable-options", "--document-hidden-items", "-C", "target-cpu=native"]\n')
        for python in ("0", "1"):
            for source in ("", "RUSTDOCFLAGS"):
                with self.subTest(python=python, source=source):
                    env = {"RUSTLE_PYTHON": python}
                    out = self.root / ("docs-" + python + source)
                    if source:
                        env[source] = "--cfg=from_env"
                    result = self.invoke("doc", "--no-deps", "--lib", "--target-dir", str(out),
                                         "--config", "docs.toml", **env)
                    self.assertIn("rustle-clif: rustdoc", result.stderr)
                    self.assertEqual(any(out.rglob("clif_app/fn.hosted_docs.html")), not source)
                    self.assertEqual(any(out.rglob("clif_app/fn.private_docs.html")), not source)
                    self.assertEqual(any(out.rglob("clif_app/fn.hidden_docs.html")), not source)
                    if not source:
                        page, = out.rglob("clif_app/index.html")
                        self.assertIn('data-theme="ayu"', page.read_text())
                    self.assertEqual(any(out.rglob("clif_app/fn.environment_docs.html")), bool(source))

    def test_configured_api_docs(self):
        if not self.env.get("RUSTLE_CLIF_BACKEND"):
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/lib.rs").write_text(
            '#[repr(C)]\npub struct ApiLayout { pub tag: u8, pub value: u64 }\n'
            'pub fn read(item: ApiLayout) -> u64 { item.value }\n')
        target = self.env.get("CARGO_BUILD_TARGET", f"{os.uname().machine}-unknown-linux-gnu")
        (self.root / "api.toml").write_text(
            f'[target.{target}]\nrustdocflags=["-Zunstable-options","--output-format=json"]\n')
        flags = ('build.rustdocflags=["-Zunstable-options","--show-type-layout",'
                 '"--generate-link-to-definition","--enable-index-page"]')
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                out = self.root / ("api-" + item)
                args = ("doc", "--lib", "--no-deps", "--target", target, "--target-dir", str(out))
                result = self.invoke(*args, "--config", "api.toml", **env)
                self.assertIn("rustle-clif: rustdoc", result.stderr)
                path, = out.rglob("doc/clif_app.json")
                data = json.loads(path.read_text())
                self.assertIn("ApiLayout", {v["name"] for v in data["index"].values()})
                self.assertEqual(data["target"]["triple"], target)
                self.invoke(*args, "--config", flags, **env)
                page, = out.rglob("clif_app/struct.ApiLayout.html")
                self.assertIn("16 bytes", page.read_text())
                self.assertTrue((page.parent.parent / "index.html").is_file())
                source = page.parent.parent / "src/clif_app/lib.rs.html"
                self.assertIn('href="#2">ApiLayout</a>', source.read_text())

    def test_doc_and_rustdoc(self):
        self.require_clif()
        macro = self.root / "maker"
        (macro / "src").mkdir(parents=True)
        (macro / "Cargo.toml").write_text(
            '[package]\nname="maker"\nversion="0.1.0"\nedition="2021"\n[lib]\nproc-macro=true\n')
        (macro / "src/lib.rs").write_text("""
extern crate proc_macro;
use proc_macro::TokenStream;
#[proc_macro] pub fn generate(_: TokenStream) -> TokenStream {
    "pub fn generated() -> u8 { 42 }".parse().unwrap()
}
""")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\nmaker={path="maker"}\n')
        (self.root / "build.rs").write_text("""
fn main() {
    // Both bare rustdoc and Cargo's configured wrapper must bypass a
    // shadowing compiler, even with no explicit Rustle toolchain.
    for tool in ["rustc".into(), "rustdoc".into(), std::env::var_os("RUSTDOC").unwrap(),
                 std::env::var_os("RUSTC").unwrap()] {
        let output = std::process::Command::new(tool).arg("-vV").output().unwrap();
        assert!(output.status.success());
        assert!(String::from_utf8(output.stdout).unwrap().contains("Cranelift version:"));
    }
    println!("cargo:rustc-env=TAG=BuildMarker-{}", std::env::var("OPT_LEVEL").unwrap());
}
""")
        (self.root / "src/lib.rs").write_text(
            'maker::generate!(); #[doc=env!("TAG")] pub fn marker(){} fn hidden(){}')
        # A different rustdoc earlier on PATH must not select a second
        # compiler driver when the Python CLI handles documentation.
        shadow = self.root / "shadow"
        shadow.mkdir()
        (shadow / "rustdoc").write_text("#!/bin/sh\nexit 41\n")
        (shadow / "rustdoc").chmod(0o755)
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTDOC=str(shadow / "rustdoc"),
                           PATH=str(shadow) + os.pathsep + self.env["PATH"])
                out = self.root / ("docs-" + item)
                flags = ("--lib", "--target-dir", str(out))
                for command in ("d", "rustdoc"):
                    unsupported = self.invoke(command, ok=False, RUSTLE_ENGINE="direct", **env)
                    self.assertTrue("RUSTLE_ENGINE=cranelift" in unsupported.stderr)
                env["RUSTLE_ENGINE"] = ""
                public = self.invoke("d", "--no-deps", *flags, "--config=profile.dev.opt-level='s'", **env)
                self.assertTrue("rustle-clif: rustdoc" in public.stderr)
                self.assertGreaterEqual(public.stderr.count("rustle-clif: host"), 2)
                self.assertTrue(any(out.rglob("clif_app/fn.generated.html")))
                self.assertTrue(any("BuildMarker-s" in p.read_text()
                                    for p in out.rglob("clif_app/fn.marker.html")))
                self.assertFalse(any(out.rglob("clif_app/fn.hidden.html")))
                private = self.invoke("rustdoc", *flags, "--", "--document-private-items", **env)
                self.assertTrue("rustle-clif: rustdoc" in private.stderr)
                self.assertTrue(any(out.rglob("clif_app/fn.hidden.html")))
                self.invoke("rustdoc", *flags, "--", "-Zunstable-options",
                            "--output-format=json", **env)
                docs, = out.rglob("doc/clif_app.json")
                index = json.loads(docs.read_text())["index"]
                self.assertTrue(any(item["name"] == "generated" for item in index.values()))
                bad = self.invoke("doc", *flags, ok=False, RUSTDOCFLAGS="-Zcodegen-backend=llvm", **env)
                self.assertTrue("conflicting backend" in bad.stderr)
                bad = self.invoke("rustdoc", *flags, "--", "--codegen", "linker=cc", ok=False, **env)
                self.assertTrue("conflicting backend" in bad.stderr)
                bad = self.invoke("rustdoc", *flags, "--", "-Zllvm_time_trace", ok=False, **env)
                self.assertIn("does not support `llvm-time-trace`", bad.stderr)
                bad = self.invoke("test", "--doc", "--target-dir", str(out), ok=False,
                                  RUSTDOCFLAGS="--doctest-build-arg=-Zverify-llvm-ir", **env)
                self.assertIn("does not support `verify-llvm-ir`", bad.stderr)
                bad = self.invoke("test", "--doc", "--target-dir", str(out), ok=False,
                                  RUSTDOCFLAGS="--doctest-build-arg=--emit=link,thin-link-bitcode", **env)
                self.assertIn("Cranelift cannot emit LLVM IR or bitcode", bad.stderr)

    def test_bare_rustc_preserves_hyphenated_binary(self):
        self.require_clif()
        (self.root / "Cargo.toml").write_text(
            '[package]\nname="my-program"\nversion="0.1.0"\nedition="2021"\n')
        (self.root / "tests").mkdir()
        (self.root / "tests/binary.rs").write_text("""
#[test]
fn runs_binary() {
    let output = std::process::Command::new(env!("CARGO_BIN_EXE_my-program")).output().unwrap();
    assert!(output.status.success());
    assert_eq!(output.stdout, b"ok\\n");
}
""")
        (self.root / "build.rs").write_text("""
fn main() {
    for tool in ["rustdoc".into(), std::env::var_os("RUSTC").unwrap()] {
        let output = std::process::Command::new(tool).arg("-vV").output().unwrap();
        assert!(output.status.success());
        assert!(String::from_utf8(output.stdout).unwrap().contains("Cranelift version:"));
    }
}
""")
        shadow = self.root / "shadow"
        shadow.mkdir()
        # Observe the test compilation, not only rustc's initial -vV probe.
        (shadow / "rustc").write_text("""#!/usr/bin/env bash
if printenv CARGO_BIN_EXE_my-program >/dev/null; then : > "$OBSERVED"; fi
if [[ ${RUSTLE_WRAPPING-} == 1 ]]; then exec rustc "$@"; fi
exec "$ORIGINAL_RUSTC" "$@"
""")
        (shadow / "rustdoc").write_text("#!/bin/sh\nexit 41\n")
        for tool in shadow.iterdir():
            tool.chmod(0o755)
        marker = self.root / "observed"
        result = self.invoke("test", "--test", "binary", RUSTLE_PYTHON="1", RUSTC="rustc",
                             ORIGINAL_RUSTC=shutil.which("rustc", path=self.env["PATH"]),
                             PATH=str(shadow) + os.pathsep + self.env["PATH"],
                             OBSERVED=str(marker), RUSTDOC=str(shadow / "rustdoc"))
        self.assertTrue(marker.is_file(), "the requested rustc missed the binary environment")
        self.assertIn("1 passed; 0 failed", result.stdout)

    def test_build_analysis_timing_sections(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "timing.toml").write_text(
            "[build.analysis]\nenabled=true\n[unstable]\nbuild-analysis=true\n"
            "mem-stats=true\nsection-timings=true\n")
        for item, args in (("0", ["--config", "timing.toml"]),
                           ("1", ["--config=build.analysis.enabled=true",
                                  "--config=unstable.build-analysis=true",
                                  "--config=unstable.mem-stats=true",
                                  "--config=unstable.section-timings=true"])):
            with self.subTest(python=item):
                target = self.root / ("timed-" + item)
                env = dict(RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1", CARGO_TARGET_DIR=str(target),
                           CARGO_HOME=str(self.root / ("cargo-home-" + item)))
                self.invoke("build", "--timings", *args, **env)
                page, = target.rglob("cargo-timing-*.html")
                session = page.stem.removeprefix("cargo-timing-")
                result = self.invoke("report", "sessions", *args, **env)
                self.assertIn(session, result.stdout + result.stderr)
                page.unlink()
                self.invoke("report", "timings", "--id", session, *args, **env)
                html = page.read_text()
                self.assertRegex(html, r'"peak_memory":\s*[1-9][0-9]*')
                self.assertRegex(html, r'"sections":\s*\[\s*\[\s*"frontend"')
                self.assertIn('"codegen"', html)

    def test_report_reads_the_isolated_workspace(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        (self.root / "src/main.rs").write_text("""
#![warn(semicolon_in_expressions_from_macros)]
macro_rules! value { () => { 42; } }
fn answer() -> u8 { value!() }
fn main() { assert_eq!(answer(), 42); }
""")
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1",
                           CARGO_TARGET_DIR=str(self.root / ("out" + item)),
                           CARGO_BUILD_BUILD_DIR=str(self.root / ("build" + item)))
                report = ("report", "future-incompatibilities")
                first = self.invoke(*report, ok=False, **env)
                self.assertTrue("no reports" in first.stderr)
                self.invoke("check", "--future-incompat-report", **env)
                result = self.invoke(*report, "--id=1", "-p", "clif_app@0.1.0", **env)
                self.assertTrue("trailing semicolon in macro" in result.stdout)
                missing = self.invoke(*report, "--id", "999", ok=False, **env)
                self.assertTrue("report with ID 999" in missing.stderr)
                cross = "--target=aarch64-unknown-linux-gnu"
                for flags in ([cross], [cross, "--target", "host-tuple"],
                              ["--config", "build.target='riscv64gc-unknown-linux-gnu'"],
                              ["--config=build.target=['host-tuple','aarch64-unknown-linux-gnu']"]):
                    other = self.invoke(*report, *flags, ok=False, **env)
                    self.assertTrue("no reports" in other.stderr)
                config = self.root / ".cargo/config.toml"
                config.parent.mkdir(exist_ok=True)
                config.write_text('[build]\ntarget=["host-tuple","riscv64gc-unknown-linux-gnu"]\n')
                other = self.invoke(*report, ok=False, **env)
                self.assertTrue("no reports" in other.stderr)
                config.unlink()

    def test_check_all_targets(self):
        self.require_clif()
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[profile.quick]\ninherits="dev"\ndebug=0\n')
        (self.root / "build.rs").write_text('fn main(){println!("cargo:rustc-env=CHECK_TAG=ok");}')
        (self.root / "src/main.rs").write_text('fn main(){let _ = env!("CHECK_TAG");}')
        for directory, name, source in (
            ("tests", "integration", '#[test] fn never_run(){panic!()}'),
            ("examples", "sample", 'fn main(){panic!()}'),
            ("benches", "timing", '#[test] fn never_run(){panic!()}'),
        ):
            (self.root / directory).mkdir()
            (self.root / directory / f"{name}.rs").write_text(source)
        example = self.root / "examples/sample.rs"
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item)
                rejected = self.invoke("c", ok=False, RUSTLE_ENGINE="direct", **env)
                self.assertTrue("RUSTLE_ENGINE=cranelift" in rejected.stderr)
                env["RUSTLE_ENGINE"] = "auto"
                self.invoke("c", "--profile=quick", "--config=profile.quick.debug=0", **env)
                rejected = self.invoke("c", "--config=build.build-dir='other'\nbuild.rustc='other'", ok=False, **env)
                self.assertTrue("inline --config" in rejected.stderr)
                rejected = self.invoke("check", "--all-targets", ok=False,
                                       RUSTFLAGS="-Zcodegen-backend=llvm", **env)
                self.assertTrue("conflicting" in rejected.stderr)
                example.write_text('fn main(){let _: u8 = "not a byte";}')
                self.invoke("c", "--profile=quick", **env)
                broken = self.invoke("check", "--all-targets", "--profile=quick", ok=False, **env)
                self.assertTrue("E0308" in broken.stderr and "examples/sample.rs" in broken.stderr)
                example.write_text('fn main(){panic!()}')
                checked = self.invoke("c", "--all-targets", "--profile=quick",
                                      "--config=profile.quick.lto='thin'", "--config=profile.quick.incremental=false",
                                      "--message-format=json", **env)
                artifacts = [row for line in checked.stdout.splitlines()
                             if (row := json.loads(line))["reason"] == "compiler-artifact"
                             and "custom-build" not in row["target"]["kind"]]
                self.assertEqual({a["target"]["name"] for a in artifacts},
                                 {"clif_app", "sample", "integration", "timing"})
                self.assertTrue(all(a["executable"] is None for a in artifacts))

    def test_bench_and_custom_harness(self):
        self.require_clif()
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[[bench]]\nname="custom"\nharness=false\n'
                           '[[test]]\nname="runner"\nharness=false\n'
                           '[profile.quick]\ninherits="dev"\ndebug=0\n')
        (self.root / "benches").mkdir()
        (self.root / "tests").mkdir()
        harness = """
fn main() {
    assert!(cfg!(test));
    let args: Vec<_> = std::env::args().skip(1).collect();
    assert!(args.iter().any(|s| s == "--user-arg"));
    assert!(!args.iter().any(|s| s == "--offline" || s == "--target"));
    println!("bench={} debug={}", args.iter().any(|s| s == "--bench"), cfg!(debug_assertions));
}
"""
        (self.root / "benches/custom.rs").write_text(harness)
        (self.root / "tests/runner.rs").write_text(harness)
        (self.root / "benches/standard.rs").write_text("""
#![feature(test)]
extern crate test;
#[bench] fn increment(b: &mut test::Bencher) { b.iter(|| test::black_box(41) + 1); }
""")
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item)
                unsupported = self.invoke("bench", ok=False, RUSTLE_ENGINE="direct", **env)
                self.assertTrue("RUSTLE_ENGINE=cranelift" in unsupported.stderr)
                env["RUSTLE_ENGINE"] = ""
                bench_flags = ("--config", 'profile.bench.opt-level="s"', "--config=profile.bench.opt-level='z'")
                built = self.invoke("bench", "--bench=custom", "--no-run", "--message-format=json",
                                    *bench_flags, **env)
                levels = [a["profile"]["opt_level"] for line in built.stdout.splitlines()
                          if (a := json.loads(line))["reason"] == "compiler-artifact"
                          and a["target"]["name"] == "custom"]
                self.assertEqual(levels, ["z"])
                self.assertFalse("bench=true" in built.stdout)
                traces = [json.loads(line[8:]) for line in built.stderr.splitlines()
                          if line.startswith("rustle: {")]
                self.assertTrue(traces and all(t["backend"] == "cranelift" and
                                                not t["llvm"] and not t["llvm_items"] for t in traces))
                run = self.invoke("bench", "--bench", "custom", *bench_flags, "--", "--user-arg", **env)
                self.assertEqual(run.stdout.strip(), "bench=true debug=false")
                listed = self.invoke("bench", "--bench", "standard", "--profile=quick",
                                     "--", "--list", **env)
                self.assertTrue("increment: benchmark" in listed.stdout)
                test = self.invoke("test", "--test", "runner", "--", "--user-arg", **env)
                self.assertEqual(test.stdout.strip(), "bench=false debug=true")
                failed = self.invoke("bench", "--no-run", RUSTFLAGS="-Clinker-plugin-lto=other.so", ok=False, **env)
                self.assertTrue("Cranelift does not support" in failed.stderr)

    def test_release_lto_proc_macro_and_libtest(self):
        self.require_clif()
        backend = self.env.get("RUSTLE_CLIF_BACKEND", "cranelift")
        version = subprocess.check_output(["rustc", NIGHTLY, f"-Zcodegen-backend={backend}", "-vV"],
                                          env=self.env, text=True)
        if "(rustle-lto-v1)" not in version.split():
            self.skipTest("stage a backend with native CLIF LTO")
        for name in ("expand", "math"):
            folder = self.root / name
            (folder / "src").mkdir(parents=True)
            (folder / "Cargo.toml").write_text(
                f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2024"\n'
                + ('[lib]\nproc-macro=true\n' if name == "expand" else ''))
        (self.root / "expand/src/lib.rs").write_text("""
use proc_macro::TokenStream;
#[proc_macro]
pub fn input(_: TokenStream) -> TokenStream { "5u32".parse().unwrap() }
""")
        (self.root / "math/src/lib.rs").write_text("""
#[unsafe(no_mangle)]
pub extern "C" fn scale(x: u32) -> u64 { (x as u64) * 7 + 3 }
""")
        (self.root / "src/lib.rs").write_text("""
/// ```
/// assert_eq!(clif_app::generated(), 38);
/// ```
pub fn generated() -> u64 { math::scale(expand::input!()) }
""")
        (self.root / "src/main.rs").write_text("""
fn main() { println!("{}", math::scale(expand::input!())); }
#[test]
fn generated() { assert_eq!(math::scale(expand::input!()), 38); }
#[test]
#[should_panic]
fn unwind() { panic!("expected"); }
""")
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[dependencies]\nexpand={path="expand"}\nmath={path="math"}\n'
                           '[profile.release]\ncodegen-units=4\n')
        for mode, python in (("thin", "0"), ("true", "1")):
            with self.subTest(mode=mode, python=python):
                env = dict(CARGO_PROFILE_RELEASE_LTO=mode, RUSTLE_PYTHON=python,
                           RUSTFLAGS="-Cembed-bitcode=no",
                           RUSTDOCFLAGS="-C embed_bitcode=off -Zunstable-options "
                                        "--doctest-build-arg=-Cembed-bitcode=no")
                run = self.invoke("run", "--release", **env)
                self.assertEqual(run.stdout.strip(), "38")
                self.assertTrue("inlined a CLIF LTO leaf" in run.stderr)
                test = self.invoke("test", "--release", **env)
                self.assertIn("2 passed", test.stdout)
                self.assertIn("1 passed", test.stdout)
                self.assertTrue("inlined a CLIF LTO leaf" in test.stderr)

    def test_custom_profile_and_target_selection(self):
        self.require_clif()
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[profile.quick-check]\ninherits="dev"\ndebug-assertions=false\n'
                           '[profile.with-lto]\ninherits="release"\nlto="thin"\n')
        for folder, filename, src in (
            ("examples", "demo", 'fn main() { println!("{}", cfg!(debug_assertions)); }'),
            ("tests", "integration", '#[test] #[should_panic] fn isolated() { panic!("expected"); }'),
            ("benches", "timing", '#[test] fn smoke() {}'),
        ):
            (self.root / folder).mkdir()
            (self.root / folder / f"{filename}.rs").write_text(src)
        for item in ("0", "1"):
            env = dict(RUSTLE_PYTHON=item)
            for selection, expected in (
                ("--examples", {"demo"}),
                ("--tests", {"integration"}),
                ("--all-targets", {"demo", "integration", "timing"}),
            ):
                with self.subTest(python=item, selection=selection):
                    build = self.invoke("build", selection, "--profile=quick-check",
                                        "--message-format=json", **env)
                    artifacts = [a for line in build.stdout.splitlines()
                                 if (a := json.loads(line))["reason"] == "compiler-artifact"
                                 and a.get("executable")]
                    actual = {a["target"]["name"] for a in artifacts}
                    self.assertEqual(actual & {"demo", "integration", "timing"}, expected)
                    self.assertTrue(all("quick-check" in Path(a["executable"]).parts
                                        and not a["profile"]["debug_assertions"] for a in artifacts))
                    if "integration" in expected:
                        test = next(a for a in artifacts if a["target"]["name"] == "integration")
                        self.assertTrue(test["profile"]["test"])
                        proc = subprocess.run([test["executable"]], cwd=self.root, env=self.env,
                                              text=True, capture_output=True, timeout=30)
                        self.assertEqual(proc.returncode, 0)
                        self.assertIn("1 passed", proc.stdout)
            with self.subTest(python=item):
                run = self.invoke("run", "--example", "demo", "--profile", "quick-check", **env)
                self.assertEqual(run.stdout.strip(), "false")
                test = self.invoke("test", "--test", "integration", "--profile", "quick-check", **env)
                self.assertIn("1 passed", test.stdout)
                if "Cranelift panic=abort" in test.stderr:
                    fail = self.invoke("build", "--tests", "--profile=quick-check", ok=False,
                                       CARGO_PROFILE_QUICK_CHECK_PANIC="unwind", **env)
                    self.assertTrue("panic=unwind" in fail.stderr)
                backend = self.env.get("RUSTLE_CLIF_BACKEND", "cranelift")
                version = subprocess.check_output(["rustc", NIGHTLY, f"-Zcodegen-backend={backend}", "-vV"],
                                                  env=self.env, text=True)
                supported = "(rustle-lto-v1)" in version.split()
                lto = self.invoke("build", "--profile=with-lto", ok=supported, **env)
                if not supported:
                    self.assertTrue("Cranelift does not support" in lto.stderr)
                san = self.invoke("build", "--profile=quick-check", "--all-targets", ok=False,
                                  RUSTFLAGS="-Zsanitizer=address", **env)
                self.assertTrue("Cranelift does not support" in san.stderr)

    def test_rustc_implicit_lto_output(self):
        self.require_clif()
        backend = self.env.get("RUSTLE_CLIF_BACKEND", "cranelift")
        version = subprocess.check_output(["rustc", NIGHTLY, f"-Zcodegen-backend={backend}", "-vV"],
                                          env=self.env, text=True)
        if "(rustle-lto-v1)" not in version.split():
            self.skipTest("stage a backend with native CLIF LTO")
        for item in ("0", "1"):
            with self.subTest(python=item):
                self.invoke("rustc", "--release", "--", "-Clto=thin", RUSTLE_PYTHON=item)

    def test_native_lto_negative_bitcode_option(self):
        env = dict(self.env, RUSTLE_WRAPPING="1", RUSTLE_CLIF_BACKEND="clif",
                   RUSTLE_CLIF_VERSION="Cranelift version: X (rustle-lto-v1) (rustle-aarch64-lto-v1)")
        for wrapper in (CLI, ROOT / "bin/rustle-cli.py"):
            command = [wrapper, "echo", "--crate-type=bin", "--emit=link"]
            with self.subTest(wrapper=wrapper.name):
                args = ["-Cembed-bitcode=no", "-C", "embed_bitcode=off", "-OgCembed-bitcode=n",
                        "--codegen=embed-bitcode=false", "-C", "lto=thin", "--cfg", "embed_bitcode"]
                out = subprocess.check_output([*command, *args], env=env, text=True, timeout=15)
                self.assertIn("-Og -C lto=thin --cfg embed_bitcode", out)
                self.assertNotIn("embed-bitcode=", out)
                self.assertNotIn("embed_bitcode=", out)
                plain = subprocess.check_output([*command, "-Cembed-bitcode=no"],
                                                env=env, text=True, timeout=15)
                self.assertIn("-Cembed-bitcode=no", plain)
                for flag in ("-Cembed-bitcode=yes", "--emit=llvm-bc"):
                    failed = subprocess.run([*command, "-Clto=fat", flag], env=env,
                                            capture_output=True, timeout=15)
                    self.assertNotEqual(failed.returncode, 0)

    def test_instrumentation_aliases(self):
        # Exercise both rustc wrappers before compiler validation. Cargo and
        # rustdoc can forward split flags or underscore spellings.
        env = dict(self.env, RUSTLE_WRAPPING="1", RUSTLE_CLIF_BACKEND="clif")
        tsan = ["-Zsanitizer=thread", "-Zexternal-clangrt", "-Cpanic=abort",
                "-Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:libtsan.so,--pop-state"]
        good = ("-Clto=off", "--codegen=lto=false", "-C", "lto=n", "-Zthinlto=no",
                "-Zsplit_lto_unit=false", "-Zdylib-lto=n", "-Cinstrument_coverage=n",
                "-Cinstrument-coverage=0", "-Zinstrument-xray=off", "-Zinstrument-xray=never", "-Zinstrument_mcount=no",
                "-Clinker-plugin-lto=off", "-Cembed-bitcode=no", "-Zstack-protector=none",
                "-Zcf-protection=none", "-Zcf-protection=n", "-Zemit-stack-sizes=false",
                "-Zpatchable-function-entry=0,0", "-Zllvm-time-trace=off", "-Cpasses=",
                "-Ztime-passes", "-Zmir-enable-passes=+SimplifyCfg-initial",
                "-Zfunction-return=keep", "-Zretpoline=no", "-Zretpoline-external-thunk=off",
                "-Zindirect-branch-cs-prefix=false", "-Ctarget-feature=+sse2")
        for wrapper in (CLI, ROOT / "bin/rustle-cli.py"):
            with self.subTest(wrapper=wrapper.name):
                result = subprocess.run([wrapper, "echo", *good], cwd=self.root, env=env,
                                        text=True, capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 0)
                self.assertTrue(result.stdout.startswith("-Zcodegen-backend=clif "))
            for markers, flags, success in (
                ("", ["-C", "linker=gcc", "--codegen=linker_flavor=gnu-cc",
                      "-Clinker-features=-lld", "-Clink_self_contained=-linker",
                      "-Clink-args=-fuse-ld=bfd"], True),
                ("", ["-Clinker=clang", "-Clinker=gcc"], False),
                ("", ["-Clinker=path/gcc"], False),
                ("", ["-Clinker-flavor=gnu-lld-cc"], False),
                ("", ["-Clinker-features=+lld,-lld"], False),
                ("", ["--codegen", "linker_features=-lld,+lld"], False),
                ("", ["-Clink-self-contained=+linker"], False),
                ("", ["-Clink-self-contained=no", "-Clink-self-contained=yes"], False),
                ("", ["-Clink-args=-fuse-ld=bfd -fuse-ld=lld"], False),
                ("", ["-Clink-arg=-fuse-ld=bfd", "-Clink-arg=--ld-path=ld.lld"], False),
                ("(rustle-asan-access-v1)", ["-Zsanitizer=address", "-Zexternal-clangrt",
                                               "-Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:libasan.so,--pop-state"], True),
                ("(rustle-asan-access-v1)", ["-Zsanitizer=address"], False),
                ("(rustle-tsan-access-v1)", [*tsan, "--target=x86_64-unknown-linux-gnu"], True),
                ("(rustle-tsan-access-v1)", [*tsan, "--target=aarch64-unknown-linux-gnu"], False),
                ("(rustle-asan-access-v1)", tsan, False),
                ("(rustle-tsan-access-v1)", tsan[:-1], False),
                ("(rustle-tsan-access-v1)", [*tsan, "-Zexternal-clangrt=no"], False),
                ("(rustle-tsan-access-v1)", [*tsan, tsan[-1]], False),
                ("(rustle-asan-access-v1)", ["-Zsanitizer=address", "-Zexternal-clangrt",
                                               "-Zpre-link-arg=-lasan"], False),
                ("(rustle-lsan-v1)", ["-Zsanitizer=leak", "-Zexternal-clangrt",
                                       "-Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:liblsan.so,--pop-state"], True),
                ("", ["-Zautodiff=Enable"], False),
                ("(rustle-autodiff-forward-v1)", ["-Zautodiff=Enable"], True),
                ("(rustle-autodiff-forward-v1)", ["-Z", "autodiff=Enable"], True),
                ("(rustle-autodiff-forward-v1)", ["-Zautodiff=Enable"] * 2, False),
                ("(rustle-autodiff-forward-v1)", ["-Zautodiff=Enable,NoTT"], False),
                ("(rustle-autodiff-forward-v1) (rustle-autodiff-nott-v1)", ["-Zautodiff=Enable,NoTT"], True),
                ("(rustle-autodiff-forward-v1) (rustle-autodiff-nott-v1)", ["-Z", "autodiff=NoTT,Enable"], True),
                ("(rustle-autodiff-forward-v1) (rustle-autodiff-nott-v1)", ["-Zautodiff=NoTT"], False),
                ("(rustle-autodiff-forward-v1)", ["-Zautodiff=Enable,NoPostopt"], False),
                ("(rustle-autodiff-forward-v1) (rustle-autodiff-nopostopt-v1)",
                 ["-Zautodiff=Enable,NoPostopt"], True),
                ("(rustle-autodiff-forward-v1) (rustle-autodiff-nopostopt-v1)",
                 ["-Zautodiff=Enable", "-Zautodiff=NoPostopt"], True),
                ("(rustle-autodiff-forward-v1) (rustle-autodiff-nopostopt-v1)",
                 ["-Zautodiff=NoPostopt", "-Zautodiff=NoPostopt,Enable"], False),
                ("(rustle-autodiff-forward-v1)", ["-Zautodiff=Enable,PrintSteps"], False),
                ("(rustle-autodiff-forward-v1)", ["-Zautodiff-post-passes=sroa"], False),
                ("(rustle-autodiff-forward-v1)", ["-Cautodiff=Enable"], False),
                ("(rustle-autodiff-forward-v1)", ["-Zautodiff=Enable", "-Cllvm-args=mode=jit"], False),
                ("", ["-Zoffload=Test"], False),
                ("(rustle-offload-test-v1)-suffix", ["-Zoffload=Test"], False),
                ("(rustle-offload-test-v1)", ["-Zoffload=Test"], True),
                ("(rustle-offload-test-v1)", ["--emit=metadata", "-Z", "offload=Test"], True),
                ("(rustle-offload-test-v1)", ["-Zoffload=Test", "-Z", "offload=Test"], False),
                ("(rustle-offload-test-v1)", ["-Zoffload=Test,Device"], False),
                ("(rustle-offload-test-v1)", ["-Zoffload=Host=image"], False),
                ("(rustle-offload-test-v1)", ["-Zoffload=Host=/device.elf"], False),
                ("(rustle-offload-elf-v1)", ["-Zoffload=Host=/device.elf"], True),
                ("(rustle-offload-elf-v1)", ["-Z", "offload=Host=relative.elf"], False),
                ("(rustle-offload-elf-v1)", ["-Zoffload=Host=/device.ptx"], False),
                ("(rustle-offload-elf-v1)", ["-Zoffload=Host=/a,Host=/b.elf"], False),
                ("(rustle-offload-elf-v1) (rustle-offload-test-v1)",
                 ["-Zoffload=Host=/device.elf", "-Zoffload=Test"], False),
                ("(rustle-offload-test-v1)", ["--emit=metadata", "-Zoffload=HostMetadata=m"], False),
                ("(rustle-offload-test-v1)", ["-Zoffload=Test", "-Zoffload=Device"], False),
                ("(rustle-offload-test-v1)", ["-Coffload=Test"], False),
                ("(rustle-offload-test-v1)", ["-Zoffload=Test", "-Cllvm-args=mode=jit"], False),
                ("(rustle-lsan-v1)", ["-Zsanitizer=leak", "-Zcodegen-emit-retag"], False),
                ("(rustle-retag-v1)", ["-Zcodegen-emit-retag", "-Zsanitizer=leak"], False),
                ("(rustle-retag-v1) (rustle-lsan-v1)",
                 ["-Zcodegen-emit-retag", "-Zsanitizer=leak", "-Zexternal-clangrt",
                  "-Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:liblsan.so,--pop-state"], True),
                ("(rustle-lsan-v1)-suffix", ["-Zsanitizer=leak"], False),
                ("(rustle-lsan-v1)", ["-Zsanitizer=address"], False),
                ("(rustle-lsan-v1)", ["-Zsanitizer=leak,address"], False),
                ("(rustle-kernel-v1)", ["-Ccode-model=kernel"], True),
                ("(rustle-kernel-v1)-suffix", ["-Ccode-model=kernel"], False),
                ("(rustle-medium-v1)", ["-Ccode-model=kernel"], False),
                ("(rustle-medium-v1)", ["-Ccode-model=medium"], True),
                ("(rustle-medium-v1)-suffix", ["-Ccode-model=medium"], False),
                ("(rustle-medium-v1)", ["-Ccode-model=medium", "-Ccode-model=large"], False),
                ("(rustle-medium-v1) (rustle-static-reloc-v1)",
                 ["-Ccode-model=medium", "-Crelocation-model=static"], True),
                ("(rustle-large-static-v1) (rustle-static-reloc-v1)",
                 ["-Ccode-model=large", "-Crelocation-model=static"], True),
                ("(rustle-large-static-v1) (rustle-static-reloc-v1)",
                 ["-Ccode-model=large", "-Crelocation-model=static", "-Crelocation-model=pie"], False),
                ("(rustle-large-static-v1)", ["-Ccode-model=large"], False),
                ("", ["-Ccode-model=large"], False),
                ("", ["-Ccode-model=small", "--codegen", "code_model=medium"], False),
                ("", ["-Ccode-model=kernel", "-C", "code_model=small"], True),
                ("", ["-Crelocation-model=pic", "--codegen=relocation_model=pie"], True),
                ("", ["-Crelocation-model=pie", "-C", "relocation_model=ropi"], False),
                ("", ["-Crelocation-model=dynamic-no-pic", "-Crelocation-model=pic"], True),
                ("", ["-Ztls-model=local-exec"], False),
                ("(rustle-tls-exec-v1)", ["-Ztls-model=local-exec"], True),
                ("(rustle-tls-exec-v1)", ["-Ztls-model=global-dynamic", "-Z", "tls_model=initial-exec"], True),
                ("(rustle-tls-exec-v1)", ["-Ztls-model=local-dynamic"], False),
                ("(rustle-tls-ld-v1)", ["-Ztls-model=local-dynamic"], True),
                ("(rustle-tls-ld-v1)", ["-Ztls-model=local-exec"], False),
                ("(rustle-tls-ld-v1)-suffix", ["-Ztls-model=local-dynamic"], False),
                ("(rustle-tls-ld-v1)", ["-Ztls-model=local-dynamic", "-Ztls-model=emulated"], False),
                ("", ["--emit=dep-info", "-Ztls-model=emulated"], False),
                ("(rustle-emutls-v1)-suffix", ["--emit=metadata", "-Ztls-model=emulated"], False),
                ("(rustle-emutls-v1)", ["-Z", "tls_model=emulated"], True),
                ("(rustle-emutls-v1)", ["--emit=dep-info,metadata", "-Ztls-model=emulated"], True),
                ("(rustle-emutls-v1)", ["-Ztls-model=emulated", "-Ztls-model=local-exec"], False),
                ("(rustle-tls-exec-v10)", ["-Ztls-model=initial-exec"], False),
                ("", ["-Ztls-model=global-dynamic", "-Z", "tls_model=initial-exec"], False),
                ("", ["-Ztls-model=local-dynamic", "--Z=tls_model=global-dynamic"], True),
                ("", ["-Ccode-model=large", "-Crelocation-model=pic", "-Ztls-model=global-dynamic"], False),
                ("(rustle-static-reloc-v1)", ["-Crelocation-model=dynamic-no-pic"], False),
                ("", ["-Crelocation-model=static", "-Crelocation-model=pie"], True),
                ("(rustle-static-reloc-v1)-suffix", ["-Crelocation-model=static"], False),
                ("", ["-Crelocation-model=static"], False),
                ("", ["-Crelocation-model=static", "-Crelocation-model=default"], True),
                ("(rustle-static-reloc-v1)", ["-C", "relocation_model=static"], True),
                ("(rustle-static-reloc-v1)", ["-Crelocation-model=static", "-Ccode-model=large"], False),
                ("(rustle-static-reloc-v1)", ["-Ccode-model=large", "-Crelocation-model=static",
                                             "--codegen=code_model=small"], True),
                ("(rustle-thin-local-v1)", ["-Zthinlto"], True),
                ("(rustle-thin-local-v1)", ["-Zthinlto", "--emit=asm"], False),
                ("(rustle-thin-local-v1) (rustle-z-output-v1)", ["-Zthinlto", "--emit=obj,asm"], True),
                ("(rustle-lto-v1) (rustle-dylib-lto-v1) (rustle-obj-lto-v1)",
                 ["--crate-type=dylib", "--emit=obj", "-Clto", "-Zdylib-lto"], False),
                ("(rustle-lto-v1) (rustle-dylib-lto-v1) (rustle-obj-lto-v1) (rustle-z-output-v1)",
                 ["--crate-type=dylib", "--emit=obj", "-Clto", "-Zdylib-lto"], True),
                ("(rustle-thin-local-v1)", ["-Z", "thinlto=yes"], True),
                ("(rustle-thin-local-v1)-suffix", ["-Zthinlto"], False),
                ("(rustle-lto-v1)", ["-Zthinlto"], False),
                ("(rustle-lto-v1)", ["--crate-type=bin", "--emit=link", "-Clto=thin"], True),
                ("(rustle-lto-v1)", ["--test", "--emit=link", "-Clto=fat"], True),
                ("(rustle-lto-v1)", ["-Clto=thin"], True),
                ("(rustle-lto-v1)", ["--emit=link", "-Clto=fat"], True),
                ("(rustle-lto-v1)", ["--emit=obj", "-Clto=thin"], False),
                ("(rustle-lto-v1) (rustle-obj-lto-v1)", ["--emit=obj", "-Clto=thin"], True),
                ("(rustle-lto-v1) (rustle-obj-lto-v1)",
                 ["--emit=dep-info,link", "--emit=obj=app.o", "-Clto=fat"], True),
                ("(rustle-lto-v1) (rustle-obj-lto-v1)",
                 ["--emit=obj,asm", "-Clto=thin"], False),
                ("(rustle-lto-v1) (rustle-asm-lto-v1)",
                 ["--emit=asm", "-Clto=fat"], True),
                ("(rustle-lto-v1) (rustle-obj-lto-v1) (rustle-asm-lto-v1)",
                 ["--emit=dep-info,link", "--emit=asm=app.s,obj=app.o", "-Clto=thin"], True),
                ("(rustle-lto-v1) (rustle-asm-lto-v1)",
                 ["--emit=asm", "-Clto=fat", "-Csplit-debuginfo=unpacked"], False),
                ("(rustle-lto-v1) (rustle-asm-lto-v1) (rustle-split-output-v1) (rustle-dwo-v1)",
                 ["--emit=asm", "-Clto=fat", "-Csplit-debuginfo=unpacked", "-g"], True),
                ("(rustle-lto-v1) (rustle-obj-lto-v1) (rustle-split-output-v1) (rustle-dwo-v1)",
                 ["--emit=obj,link", "-Clto=thin", "-Csplit-debuginfo=packed", "-g"], True),
                ("(rustle-lto-v1) (rustle-obj-lto-v1)",
                 ["--emit=obj", "-Csplit-debuginfo=packed", "-Clto=thin"], False),
                ("(rustle-lto-v1) (rustle-obj-lto-v1)",
                 ["--crate-type=lib", "--emit=link,obj", "-Clinker-plugin-lto"], True),
                ("(rustle-lto-v1)", ["--crate-type", "bin", "--crate-type", "rlib",
                                    "--print=file-names", "-Clto=thin"], True),
                ("(rustle-lto-v1)", ["--crate-type=lib", "--emit=link", "-Clto=thin"], False),
                ("(rustle-lto-v1) (rustle-rlib-lto-v1)",
                 ["--crate-type=lib", "--emit=link", "-Clto=thin"], True),
                ("(rustle-lto-v1) (rustle-rlib-lto-v1)",
                 ["--crate-type=lib", "--crate-type=dylib", "--emit=link", "-Clto=thin"], False),
                ("(rustle-lto-v1) (rustle-lto-ffi-v1)",
                 ["--crate-type=staticlib,cdylib", "--emit=link", "-Clto=thin"], True),
                ("(rustle-lto-v1) (rustle-lto-ffi-v1)",
                 ["--crate-type=cdylib", "--crate-type=rlib", "--emit=link", "-Clto=thin"], False),
                ("(rustle-lto-v1)", ["--crate-type=rlib", "--crate-type=dylib",
                                    "--emit=link", "-Clinker-plugin-lto"], False),
                ("(rustle-lto-v1)", ["--crate-type=cdylib", "--emit=link", "-Clto=fat"], False),
                ("(rustle-lto-v1) (rustle-lto-ffi-v1)", ["--crate-type=cdylib", "--emit=link", "-Clto"], True),
                ("(rustle-lto-v1) (rustle-lto-ffi-v1)", ["--crate-type=staticlib", "--emit=link", "-Clto"], True),
                ("(rustle-lto-v1) (rustle-lto-ffi-v1)", ["--crate-type=dylib", "--emit=link", "-Clto"], False),
                ("(rustle-lto-v1) (rustle-dylib-lto-v1)",
                 ["--crate-type=dylib", "--emit=link", "-Clto", "-Zdylib-lto"], True),
                ("(rustle-lto-v1) (rustle-dylib-lto-v1)",
                 ["--crate-type=lib", "--emit=link", "-Z", "dylib_lto=yes", "-Clto=thin"], True),
                ("(rustle-lto-v1) (rustle-dylib-lto-v1)",
                 ["--crate-type=dylib", "--emit=link", "-Zdylib-lto", "-Clto", "-Zdylib-lto=no"], False),
                ("(rustle-lto-v1) (rustle-dylib-lto-v1)",
                 ["--crate-type=proc-macro", "--emit=link", "-Clto", "-Zdylib-lto"], False),
                ("(rustle-lto-v1) (rustle-dylib-lto-v1) (rustle-proc-lto-v1)",
                 ["--crate-type=proc-macro", "--emit=link", "-Clto=thin", "-Zdylib-lto"], True),
                ("(rustle-lto-v1) (rustle-dylib-lto-v1) (rustle-proc-lto-v1)",
                 ["--crate-type=proc-macro", "--emit=link", "-Clto=thin"], False),
                ("(rustle-lto-v1)", ["--crate-type=lib", "--emit=metadata,link", "-Clinker-plugin-lto"], True),
                ("(rustle-lto-v1)", ["--crate-type=lib", "--emit=obj", "-Clinker-plugin-lto"], False),
                ("(rustle-lto-v1)", ["--crate-type=lib", "--emit=link", "-Clinker-plugin-lto=plugin.so"], False),
                ("(rustle-lto-v1)-suffix", ["--crate-type=bin", "--emit=link", "-Clto=thin"], False),
                ("(rustle-retpoline-v1)", ["-Zretpoline", "-Zindirect-branch-cs-prefix"], True),
                ("(rustle-retpoline-v1)", ["-Z", "retpoline_external_thunk=on"], True),
                ("(rustle-retpoline-v1)-suffix", ["-Zretpoline"], False),
                ("(rustle-return-thunk-v1)", ["-Zfunction-return=thunk-extern"], True),
                ("(rustle-return-thunk-v1)", ["-Z", "function_return=thunk-extern"], True),
                ("(rustle-return-thunk-v1)", ["-Zfunction-return=unknown"], False),
                ("(rustle-return-thunk-v1)-suffix", ["-Zfunction-return=thunk-extern"], False),
                ("(rustle-cov-v1)", ["-Cinstrument-coverage", "-Zno-profiler-runtime"], True),
                ("(rustle-retag-v1)", ["-Cinstrument-coverage", "-Zno-profiler-runtime"], False),
                ("(rustle-retag-v1)", ["-Zcodegen-emit-retag"], True),
                ("(rustle-retag-v1)", ["-Z", "codegen_emit_retag=no-precise-im,no-precise-pin"], True),
                ("(rustle-switch-v1)", ["-Zcodegen-emit-retag"], False),
                ("(rustle-switch-v1)", ["-Cjump-tables=no"], True),
                ("(rustle-ssp-v1)", ["-C", "jump_tables=no"], False),
                ("(rustle-ibt-v1)", ["-Zcf-protection=branch"], True),
                ("(rustle-ibt-v1)", ["-Zcf-protection=return"], False),
                ("(rustle-ibt-v1)", ["-Zcf-protection=full"], False),
                ("(rustle-ibt-v1) (rustle-shstk-v1)", ["-Z", "cf_protection=full"], True),
                ("(rustle-shstk-v1)", ["-Zcf-protection=return"], True),
                ("(rustle-shstk-v1)", ["-Zcf-protection=branch"], False),
                ("(rustle-shstk-v1)", ["-Zcf_protection=full"], False),
                ("(rustle-ssp-v1)", ["-Z", "cf-protection=return"], False),
                ("(rustle-xray-entry-v1)", ["-Zinstrument-xray=always,skip-exit"], True),
                ("(rustle-xray-entry-v1)", ["-Z", "instrument_xray=skip-exit,always"], True),
                ("(rustle-xray-entry-v1) (rustle-xray-filter-v1)",
                 ["-Zinstrument-xray=instruction-threshold=42,ignore-loops,skip-exit,always"], True),
                ("(rustle-xray-entry-v1)", ["-Zinstrument-xray=always,skip-exit,ignore-loops"], False),
                ("(rustle-xray-entry-v1) (rustle-xray-filter-v1)",
                 ["-Zinstrument-xray=always,skip-exit,instruction-threshold=18446744073709551616"], False),
                ("(rustle-xray-entry-v1) (rustle-xray-filter-v1)",
                 ["-Zinstrument-xray=always,skip-exit,always"], False),
                ("(rustle-xray-entry-v1)-suffix", ["-Zinstrument-xray=always,skip-exit"], False),
                ("(rustle-xray-entry-v1)", ["-Zinstrument-xray=always"], False),
                ("(rustle-xray-entry-v1) (rustle-xray-exit-v1)", ["-Zinstrument-xray=always"], True),
                ("(rustle-xray-entry-v1) (rustle-xray-exit-v1) (rustle-xray-filter-v1)",
                 ["-Zinstrument-xray=always,ignore-loops,instruction-threshold=7"], True),
                ("(rustle-xray-entry-v1) (rustle-xray-exit-v1)",
                 ["-Zinstrument-xray=always,skip-entry"], False),
                ("(rustle-xray-entry-v1) (rustle-xray-exit-v1) (rustle-xray-skip-entry-v1)",
                 ["-Zinstrument-xray=skip-entry,always"], True),
                ("(rustle-xray-entry-v1) (rustle-xray-exit-v1) (rustle-xray-skip-entry-v1)",
                 ["-Zinstrument-xray=always,skip-entry,skip-exit"], False),
                ("(rustle-xray-entry-v1) (rustle-xray-exit-v1) (rustle-xray-select-v1)",
                 ["-Zinstrument-xray"], True),
                ("(rustle-xray-entry-v1) (rustle-xray-exit-v1) (rustle-xray-select-v1)",
                 ["-Zinstrument-xray=yes"], True),
                ("(rustle-xray-entry-v1) (rustle-xray-filter-v1) (rustle-xray-select-v1)",
                 ["-Zinstrument-xray=skip-exit,instruction-threshold=3,ignore-loops"], True),
                ("(rustle-xray-entry-v1) (rustle-xray-exit-v1)",
                 ["-Zinstrument-xray=yes"], False),
                ("(rustle-xray-entry-v1)", ["-Zinstrument-xray=skip-exit"], False),
                ("(rustle-xray-entry-v1)", ["-Zinstrument-xray=always,skip-entry"], False),
                ("(rustle-sizes-v1) (rustle-ssp-v1) (rustle-mcount-v1)",
                 ["-Zemit-stack-sizes", "-Zstack-protector=all", "-Zinstrument-mcount"], True),
                ("(rustle-ssp-v1) (rustle-sizes-v1)", ["-Zstack-protector=strong", "-Zemit-stack-sizes=yes"], True),
                ("(rustle-pfe-v1) (rustle-mcount-v1)", ["-Zpatchable_function_entry=13,4"], True),
                ("(rustle-dwarf-v1)", ["-Zdebuginfo-compression=zlib"], True),
                ("(rustle-dwarf-v1)", ["-Z", "debuginfo_compression=zstd"], True),
                ("(rustle-dwarf-v1)-suffix", ["-Zdebuginfo-compression=zstd"], False),
                ("(rustle-pfe-v1)", ["-Zdebuginfo-compression=none"], True),
                ("(rustle-pfe-v1)", ["-Zdebuginfo-compression=zlib"], False),
                ("(rustle-dwo-v1)", ["-g", "-Csplit-debuginfo=packed"], True),
                ("(rustle-dwo-v1)", ["-g", "-C", "split_debuginfo=unpacked"], True),
                ("(rustle-dwo-v1)-suffix", ["-g", "-Csplit-debuginfo=packed"], False),
                ("", ["-g", "-Csplit-debuginfo=packed"], False),
                ("", ["-Og", "--codegen", "split_debuginfo=unpacked"], False),
                ("", ["-C", "debuginfo=limited", "-Csplit-debuginfo=packed", "--emit=obj"], False),
                ("", ["-Csplit-debuginfo=packed", "-g", "-Cdebuginfo=0"], True),
                ("", ["-g", "-Csplit-debuginfo=packed", "-Csplit-debuginfo=off"], True),
                ("", ["--emit=dep-info,metadata", "-C", "linker-plugin-lto"], True),
                ("", ["--emit=dep-info,metadata", "-C", "lto"], True),
                ("", ["--emit=dep-info,metadata", "-C", "linker-plugin-lto=other.so"], False),
                ("", ["--emit=dep-info,metadata", "--emit", "link", "-C", "lto=thin"], False),
                ("", ["-g", "-Csplit-debuginfo=unpacked", "--emit=metadata,dep-info"], True),
                ("", ["-g", "-Csplit-debuginfo=packed", "--emit=metadata", "--emit", "link"], False),
                ("(rustle-pfe-v1)", ["-Zemit-stack-sizes"], False),
                ("(rustle-sizes-v1)", ["-Zpatchable-function-entry=1"], False),
                ("(rustle-mcount-v1)", ["-Zemit-stack-sizes"], False),
                ("(rustle-ssp-v1)", ["-Zinstrument-mcount"], False),
                ("(rustle-sizes-v1)", ["-Zstack-protector=all"], False),
                ("(rustle-sizes-v1)-suffix", ["-Zemit-stack-sizes"], False),
                ("(rustle-mcount-v1)-suffix", ["-Zinstrument-mcount"], False),
                ("(rustle-mcount-v1) (rustle-lsan-v1)", ["-Zinstrument-mcount"], True),
                ("(rustle-fentry-v1) (rustle-mcount-v1) (rustle-lsan-v1)", ["-Zinstrument-mcount=fentry"], True),
                ("(rustle-fentry-v1) (rustle-mcount-v1)", ["-Zinstrument-mcount=fentry"], True),
                ("(rustle-fentry-v1) (rustle-mcount-v1)", ["-Z", "instrument_mcount=fentry"], True),
                ("(rustle-fentry-v1)", ["-Zinstrument-mcount=fentry"], False),
                ("(rustle-fentry-v1)-suffix (rustle-mcount-v1)", ["-Zinstrument-mcount=fentry"], False),
                ("(rustle-fentry-v1) (rustle-mcount-v1)", ["-Zinstrument-mcount=fentry-record"], False),
                ("(rustle-fentry-v1) (rustle-mcount-v1)", ["-Zinstrument-mcount=fentry-nop-record"], False),
                ("(rustle-fentry-v1) (rustle-mcount-v1)", ["-Zinstrument-mcount=fentry", "-Clto"], False),
            ):
                version = "Cranelift version: X " + markers
                with self.subTest(wrapper=wrapper.name, markers=markers):
                    result = subprocess.run([wrapper, "echo", *flags], cwd=self.root,
                                            env=dict(env, RUSTLE_CLIF_VERSION=version),
                                            text=True, capture_output=True, timeout=15)
                    self.assertEqual(result.returncode == 0, success)
            for mode, success in (("", True), ("=yes", True), ("=fentry", False),
                                  ("=fentry-record", False), ("=fentry-nop-record", False)):
                with self.subTest(wrapper=wrapper.name, mcount=mode):
                    result = subprocess.run([wrapper, "echo", "-Zinstrument-mcount" + mode], cwd=self.root,
                                            env=dict(env, RUSTLE_CLIF_VERSION="Cranelift version: X (rustle-mcount-v1)"),
                                            text=True, capture_output=True, timeout=15)
                    self.assertEqual(result.returncode == 0, success)
                    if not success:
                        self.assertIn("fentry", result.stderr)
                        self.assertIn("-Zinstrument-mcount=yes", result.stderr)
            for flags in (("-Clto=y",), ("--codegen", "lto=yes"), ("-Z", "thinlto=on"),
                          ("-Zdylib_lto",), ("-Zsplit-lto-unit=true",),
                          ("-Zinstrument_mcount=fentry",), ("-Zinstrument-xray=y",),
                          ("-Clinker-plugin-lto",), ("-Clinker-plugin-lto=plugin.so",),
                          ("-Zautodiff=Enable",), ("-Zoffload=Host=target",),
                          ("-Zfunction_return=thunk-extern",), ("-Zindirect-branch-cs-prefix",),
                          ("-Zretpoline=yes",), ("-Zretpoline-external-thunk",),
                          ("-Zllvm-target-feature=+avx2",), ("-Zllvm-writable",),
                          ("-Z", "inline_llvm=off"),
                          ("-Zcf-protection=full",), ("-Zstack_protector=strong",),
                          ("-Zpatchable-function-entry=8,2",), ("-Zemit-stack-sizes",),
                          ("-Cembed_bitcode=yes",), ("-C", "passes=off"), ("-Cremark=all",),
                          ("-Zllvm-time-trace",), ("-Ztime-llvm-passes",), ("-Zprint-llvm-passes",),
                          ("-Zverify-llvm-ir",), ("-Zlint-llvm-ir",), ("-Zllvm-module-flag=a:1:b",),
                          ("--codegen=profile_sample_use=off",), ("-Cinstrument_coverage=all",)):
                with self.subTest(wrapper=wrapper.name, flags=flags):
                    result = subprocess.run([wrapper, "true", *flags], cwd=self.root, env=env,
                                            text=True, capture_output=True, timeout=15)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue("Cranelift does not support" in result.stderr)

    def test_selected_gnu_linker_path(self):
        self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        host = f"{os.uname().machine}-unknown-linux-gnu"
        triple = self.env.get("CARGO_BUILD_TARGET", host)
        drivers = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))["CROSS_LINKERS"]
        driver = drivers.get(triple, "gcc")
        selected = shutil.which(driver, path=self.env["PATH"])
        self.assertTrue(selected and os.path.isabs(selected))
        other = self.root / driver
        other.symlink_to(selected)
        flags = "-Clinker-flavor=gcc -Clink-self-contained=no -Clink-arg=-fuse-ld=bfd -Clto=off -Cembed-bitcode=no"
        if triple == "x86_64-unknown-linux-gnu":
            flags += " -Clinker-features=-lld"
        (self.root / "src/lib.rs").write_text("/// ```\n/// assert_eq!(2 + 2, 4);\n/// ```\npub fn example() {}")
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTLE_CLIF_ONLY="1")
                key = f"target.{triple}.linker"
                args = ["--config", key + "=" + json.dumps(selected),
                        "--config", "build.rustflags=" + json.dumps(flags),
                        "--config", "build.rustdocflags=" + json.dumps(flags)]
                result = self.invoke("run", *args, **env)
                self.assertEqual(result.stdout.strip(), "ok")
                doc = self.invoke("test", "--doc", *args, **env)
                self.assertIn("1 passed; 0 failed", doc.stdout)
                bad = self.invoke("check", "--config", key + "=" + json.dumps(str(other)), ok=False, **env)
                self.assertIn("unsupported inline --config", bad.stderr)
                bad = self.invoke("check", RUSTFLAGS=f"-Clinker={other} -Clinker={driver}", ok=False, **env)
                self.assertIn("conflicting backend or linker", bad.stderr)

    def test_explicit_gnu_linker_and_doctest(self):
        self.require_clif()
        triple = "x86_64-unknown-linux-gnu"
        config = self.root / ".cargo/config.toml"
        config.parent.mkdir()
        config.write_text(f'[target.{triple}]\nlinker = "gcc"\n')
        source = self.root / "src/lib.rs"
        source.write_text("""/// ```
/// assert_eq!(clif_app::answer(), 42);
/// ```
pub fn answer() -> u8 { 42 }
""")
        original = (config.read_bytes(), source.read_bytes())
        flags = "-Clinker-flavor=gcc -Clinker-features=-lld -Clink-self-contained=no -Clink-arg=-fuse-ld=bfd"
        for item in ("0", "1"):
            with self.subTest(python=item):
                env = dict(RUSTLE_PYTHON=item, RUSTFLAGS=flags,
                           RUSTDOCFLAGS=flags + " -Zunstable-options --doctest-build-arg=-Clinker-features=-lld")
                result = self.invoke("run", "--target", triple, **env)
                self.assertEqual(result.stdout.strip(), "ok")
                result = self.invoke("test", "--target", triple, "--doc", **env)
                self.assertIn("1 passed; 0 failed", result.stdout)
                self.assertTrue("rustle-clif: rustdoc" in result.stderr, "missing rustdoc trace")
                self.assertEqual(original, (config.read_bytes(), source.read_bytes()))

    def backend_markers(self):
        backend = self.env.get("RUSTLE_CLIF_BACKEND", "cranelift")
        return set(subprocess.check_output(
            ["rustc", NIGHTLY, f"-Zcodegen-backend={backend}", "-vV"],
            env=self.env, text=True).split())

    def test_no_conflicting_codegen(self):
        self.require_clif()
        for item in ("0", "1"):
            for flags in ("-Clinker=cc", "-Clink-arg=-fuse-ld=lld", "-Zcodegen-backend=llvm",
                          "--codegen=linker=other", "-Zcodegen_backend=other"):
                with self.subTest(python=item, flags=flags):
                    failed = self.invoke("build", ok=False, RUSTLE_PYTHON=item, RUSTFLAGS=flags)
                    self.assertTrue("conflicting" in failed.stderr, "missing conflict diagnostic")
            self.invoke("build", ok=False, RUSTLE_PYTHON=item, RUSTLE_SYSROOT="bogus")
            for flags in ("-Clinker-plugin-lto=other.so", "-Cprofile-generate", "-Cinstrument-coverage", "-Zsanitizer=address"):
                with self.subTest(python=item, instrumentation=flags):
                    failed = self.invoke("build", ok=False, RUSTLE_PYTHON=item, RUSTFLAGS=flags)
                    expected = "Cranelift does not support"
                    if flags == "-Cprofile-generate" and "(rustle-pgo-v1)" in self.backend_markers():
                        expected = "-Cprofile-generate is not supported by Rustle Cranelift"
                    if flags == "-Cinstrument-coverage" and "(rustle-cov-v1)" in self.backend_markers():
                        expected = "Rustle native coverage needs -Zno-profiler-runtime"
                    self.assertIn(expected, failed.stderr, "missing unsupported feature diagnostic")

    def test_sample_profile_replaced_at_same_path(self):
        self.require_clif()
        if "(rustle-samples-v1)" not in self.backend_markers():
            self.skipTest("compiler without flat sample profiles")
        (self.root / "src/main.rs").write_text(
            '#[no_mangle]\n#[inline(never)]\npub fn choose(n: u32) -> u32 {\n'
            '    if n == 0 {\n        7\n    } else {\n        5\n    }\n}\n'
            'fn main() { println!("{}", choose(0)); }\n')
        valid = "choose:2001:10\n 2: 2000\n 4.0: 1\n"
        for python in ("0", "1"):
            with self.subTest(python=python):
                profile = self.root / f"samples-{python}.prof"
                env = dict(RUSTLE_PYTHON=python, CARGO_INCREMENTAL="0",
                           CARGO_ENCODED_RUSTFLAGS=f"-Cprofile-sample-use={profile}")
                profile.write_text(valid)
                build = ("build", "--message-format=json")
                self.invoke(*build, **env)
                cached = self.invoke(*build, **env)
                fresh = [a["fresh"] for line in cached.stdout.splitlines()
                         if (a := json.loads(line))["reason"] == "compiler-artifact"
                         and a["target"]["name"] == "clif_app"]
                self.assertEqual(fresh, [True])

                # Keep the path, byte length, flags and Rust source unchanged.
                # Ensure the replacement is newer even on coarse filesystems.
                profile.write_text(valid.replace("4.0:", "4.1:"))
                stamp = time.time() + 2
                os.utime(profile, (stamp, stamp))
                failed = self.invoke(*build, ok=False, **env)
                self.assertTrue("Invalid sample text profile" in failed.stderr + failed.stdout,
                                "Cargo did not revalidate the changed profile")
                profile.write_text(valid)
                recovered = self.invoke("run", **env)
                self.assertEqual(recovered.stdout.strip(), "7")

                # A warm watch will not invoke rustc to rediscover this input.
                target = self.root / f"target-{python}"
                self.invoke("build", "--config", "build.rustflags=" + json.dumps([f"-Cprofile-sample-use={profile}"]),
                            RUSTLE_PYTHON=python, CARGO_INCREMENTAL="0", CARGO_TARGET_DIR=str(target))
                records = target.glob("rustle/*/.rustle-profiles/*/*.json")
                self.assertTrue(any(str(profile) in json.loads(path.read_bytes()) for path in records))

    def test_leak_and_retag_rlib(self):
        if "RUSTLE_CLIF_BACKEND" not in self.env:
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        if not {"(rustle-lsan-v1)", "(rustle-retag-v1)"} <= self.backend_markers():
            self.skipTest("compiler without both leak and retag support")
        # Exercise both options on a real Cargo unit without loading a
        # sanitizer runtime in the LLVM-free test environment.
        (self.root / "src/lib.rs").write_text("""
#![feature(cfg_sanitize)]
#[cfg(not(sanitize = "leak"))]
compile_error!("missing sanitizer cfg");
#[unsafe(no_mangle)]
pub fn read_word(word: &u64) -> u64 { *word }
""")
        flags = ("-Zsanitizer=leak -Zexternal-clangrt "
                 "-Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:liblsan.so,--pop-state "
                 "-Zcodegen-emit-retag")
        for python in ("0", "1"):
            with self.subTest(python=python):
                result = self.invoke("build", "--lib", "--target=x86_64-unknown-linux-gnu",
                                     "--message-format=json", RUSTLE_PYTHON=python,
                                     RUSTLE_CLIF_ONLY="1", RUSTFLAGS=flags,
                                     CARGO_TARGET_DIR=str(self.root / f"target-{python}"))
                libraries = [name for line in result.stdout.splitlines()
                             if (row := json.loads(line))["reason"] == "compiler-artifact"
                             and row["target"]["name"] == "clif_app" and not row["fresh"]
                             for name in row["filenames"] if name.endswith(".rlib")]
                self.assertEqual(len(libraries), 1)
                symbols = subprocess.run(["gcc-nm", "-u", libraries[0]], capture_output=True,
                                         text=True, timeout=15)
                self.assertEqual(symbols.returncode, 0)
                self.assertTrue(any(name in symbols.stdout.split()
                                    for name in ("__rust_retag_reg", "__rust_retag_mem")))

    def test_openmp_host_image_change(self):
        if "RUSTLE_CLIF_BACKEND" not in self.env:
            self.require_clif()
        self.env.pop("RUSTLE_MIR_ADAPTER", None)
        if "(rustle-offload-elf-v1)" not in self.backend_markers():
            self.skipTest("compiler without OpenMP Host image registration")
        fixture = runpy.run_path(str(ROOT / "tools/test-offload-query.py"))
        (self.root / "src/main.rs").write_text(fixture["LAUNCH"])
        for name, source in (("libomptarget.so", fixture["HOST_RUNTIME"]),
                             ("libomp.so", "int stub;"), ("runtime.o", fixture["RUNTIME"])):
            mode = "-c" if name.endswith(".o") else "-shared"
            built = subprocess.run(["gcc", "-fPIC", mode, "-x", "c", "-", "-o", name],
                                   input=source, cwd=self.root, text=True, capture_output=True)
            self.assertEqual(built.returncode, 0)
        image = self.root / "device.elf"
        for python in ("0", "1"):
            for revision in (b"first", b"replacement"):
                with self.subTest(python=python, revision=revision):
                    image.write_bytes((self.root / "libomp.so").read_bytes() + revision)
                    (self.root / "reference.elf").write_bytes(image.read_bytes())
                    result = self.invoke(
                        "rustc", "--bin", "clif_app", "--message-format=json", "--",
                        "-Zunstable-options", "-Csymbol-mangling-version=v0",
                        f"-Zoffload=Host={image}", f"-Lnative={self.root}",
                        f"-Clink-arg={self.root / 'runtime.o'}", f"-Clink-arg=-Wl,-rpath,{self.root}",
                        RUSTLE_PYTHON=python, RUSTLE_CLIF_ONLY="1", CARGO_INCREMENTAL="0",
                        CARGO_TARGET_DIR=str(self.root / f"target-{python}"))
                    programs = [row["executable"] for line in result.stdout.splitlines()
                                if (row := json.loads(line))["reason"] == "compiler-artifact"
                                and row["executable"] and not row["fresh"]]
                    self.assertEqual(len(programs), 1)
                    ran = subprocess.run(programs, cwd=self.root, text=True, capture_output=True,
                                         timeout=15)
                    self.assertEqual(ran.returncode, 0)
                    self.assertEqual(ran.stdout.splitlines(), ["register", "unregister"])

    def test_native_branch_remarks(self):
        self.require_clif()
        if "(rustle-remark-v1)" not in self.backend_markers():
            self.skipTest("compiler without native branch remarks")
        (self.root / "src/main.rs").write_text(
            '#[inline(never)] fn branch(n:u32)->u32 { if n == 0 { 7 } else { 5 } }\n'
            'fn main(){ println!("{}", branch(0)); }\n')
        for python, selection in (("0", "clif-branch"), ("1", "all")):
            with self.subTest(python=python):
                result = self.invoke("run", RUSTLE_PYTHON=python,
                                     RUSTFLAGS=f"-Cremark={selection} -Zmir-opt-level=0")
                self.assertIn("clif-branch: folded comparison", result.stderr)
                self.assertEqual(result.stdout.strip(), "7")

    def test_quick_supports_unwind_tables_but_delegates_frame_pointers(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text(
            '#[inline(never)] fn flip(x:u8)->u8 { x ^ 3 }\n'
            'fn main(){ println!("{}", flip(41)); }\n')
        # Quick emits CFI for the leaf. Cranelift handles forced frame pointers.
        for flags, quick in (("", 1), ("-Cforce-unwind-tables=yes", 1),
                             ("-Cforce-frame-pointers=yes", 0)):
            with self.subTest(flags=flags):
                result = self.invoke("run", RUSTFLAGS=flags)
                self.assertEqual(result.stdout.strip(), "42")
                traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
                          if line.startswith("rustle: {")]
                self.assertTrue(traces and all(t["backend"] == "cranelift" and
                                                t["cranelift_items"] > 0 and not t["llvm"]
                                                for t in traces))
                self.assertEqual(sum(t["rattle_functions"] for t in traces), quick)

    @unittest.skipUnless(os.getenv("RUSTLE_SYSROOT"), "build the matching Cranelift libraries")
    def test_scalar_quick_abi_against_llvm(self):
        from test_mixed_abi import fixture

        self.require_clif()
        (self.root / "src/main.rs").write_text(fixture())
        for level in (0, 3):
            with self.subTest(level=level):
                flags = [f"-Copt-level={level}", "-Coverflow-checks=no", "-Clto=off",
                         "-Ccodegen-units=1", "-Cpanic=abort"]
                env = {k: v for k, v in self.env.items() if not k.startswith("RUSTLE_")}
                subprocess.run(["rustc", NIGHTLY, "--edition=2021", "src/main.rs", *flags,
                                "-o", "control"], env=env, cwd=self.root, check=True,
                               capture_output=True, timeout=90)
                control = subprocess.check_output([self.root / "control"], text=True,
                                                  cwd=self.root, env=env, timeout=20)
                result = self.invoke("run", RUSTFLAGS=" ".join(flags))
                self.assertEqual(len(control.splitlines()), 80 * 52)
                self.assertEqual(result.stdout, control)
                traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
                          if line.startswith("rustle: {")]
                self.assertTrue(traces and all(t["backend"] == "cranelift" and not t["llvm"]
                                               and not t["llvm_items"] for t in traces))
                self.assertGreaterEqual(sum(t["rattle_functions"] for t in traces), 52)

    def test_vector_and_assembly(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text("""
#![feature(portable_simd)]
use std::arch::x86_64::*;
use std::simd::Simd;
fn main() {
    let input = std::hint::black_box(40i32);
    let mut delta: i32;
    unsafe { core::arch::asm!("mov {d:e}, 2", d = out(reg) delta); }
    let sums = Simd::<i32,8>::splat(input) + Simd::splat(delta);
    assert_eq!(sums.to_array(), [42;8]);
    unsafe {
        let v = _mm_add_epi32(_mm_set1_epi32(input), _mm_set1_epi32(delta));
        let mut out = [0i32;4];
        _mm_storeu_si128(out.as_mut_ptr().cast(), v);
        assert_eq!(out, [42;4]);
        if is_x86_feature_detected!("avx2") {
            let v = _mm256_add_epi32(_mm256_set1_epi32(input), _mm256_set1_epi32(delta));
            let mut wide = [0i32;8];
            _mm256_storeu_si256(wide.as_mut_ptr().cast(), v);
            assert_eq!(wide, [42;8]);
        }
    }
    println!("vectors ok");
}
""")
        self.assertEqual(self.invoke("run").stdout.strip(), "vectors ok")

    def test_host_build_script_proc_macro_and_doctest(self):
        self.require_clif()
        macro = self.root / "maker"
        (macro / "src").mkdir(parents=True)
        (macro / "Cargo.toml").write_text(
            '[package]\nname="maker"\nversion="0.1.0"\nedition="2021"\n[lib]\nproc-macro=true\n')
        (macro / "src/lib.rs").write_text('''
extern crate proc_macro;
use proc_macro::TokenStream;
#[proc_macro] pub fn input(_: TokenStream) -> TokenStream { "41u8".parse().unwrap() }
''')
        with (self.root / "Cargo.toml").open("a") as manifest:
            manifest.write('[workspace]\nmembers=["maker"]\n[dependencies]\nmaker={path="maker"}\n'
                           '[profile.no-lto]\ninherits="dev"\nlto="off"\n'
                           '[profile.default-lto]\ninherits="dev"\nlto=false\n')
        (self.root / "build.rs").write_text(
            'fn main(){println!("cargo:rustc-env=TAG={}", std::env::var("CARGO_CFG_PANIC").unwrap());}')
        (self.root / "src/lib.rs").write_text('''
/// ```
/// assert_eq!(clif_app::answer(), 42);
/// ```
pub fn answer() -> u8 { flip(maker::input!()) }
#[inline(never)] pub fn flip(x:u8)->u8 { x ^ 3 }
#[test] #[should_panic] fn panic_test() { panic!("intentional"); }
''')
        (self.root / "src/main.rs").write_text(
            'fn main(){assert_eq!(env!("TAG")=="abort", cfg!(panic="abort"));'
            'println!("ok {}",clif_app::answer());}')
        for item in ("0", "1"):
            with self.subTest(python=item):
                profile = "no-lto" if item == "0" else "default-lto"
                run = self.invoke("run", "-p", "clif_app", "--profile", profile,
                                  RUSTLE_PYTHON=item, RUSTFLAGS="-Cinstrument-coverage=n")
                self.assertEqual(run.stdout.strip(), "ok 42")
                self.assertGreaterEqual(run.stderr.count("rustle-clif: host"), 2)
                tests = self.invoke("test", RUSTLE_PYTHON=item)
                self.assertIn("panic_test", tests.stdout)
                self.assertIn("src/lib.rs - answer", tests.stdout)
                self.assertTrue("rustle-clif: rustdoc" in tests.stderr)
                for result in (run, tests):
                    traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
                              if line.startswith("rustle: {")]
                    self.assertTrue(traces and all(t["backend"] == "cranelift" and
                                    not t["llvm"] and t["llvm_items"] == 0 for t in traces))
                    self.assertTrue(any(t["rattle_functions"] for t in traces))
