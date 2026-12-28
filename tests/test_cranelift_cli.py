"""Cranelift isolation and Cargo coverage, including host tools and doctests."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

from test_hosted import ROOT, PLUGIN, CLI, NIGHTLY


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
        result = subprocess.run(["cargo", NIGHTLY, "rustle", *args, "--offline"],
                                env={**self.env, **extra}, cwd=self.root, timeout=100,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode == 0, ok, "unexpected CLI status"
                         if os.getenv("CI") else result.stderr)
        return result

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
                lto = self.invoke("build", "--profile=with-lto", ok=False, **env)
                self.assertTrue("Cranelift does not support" in lto.stderr)
                san = self.invoke("build", "--profile=quick-check", "--all-targets", ok=False,
                                  RUSTFLAGS="-Zsanitizer=address", **env)
                self.assertTrue("Cranelift does not support" in san.stderr)

    def test_no_conflicting_codegen(self):
        self.require_clif()
        for item in ("0", "1"):
            for flags in ("-Clinker=cc", "-Clink-arg=-fuse-ld=lld", "-Zcodegen-backend=llvm"):
                with self.subTest(python=item, flags=flags):
                    failed = self.invoke("build", ok=False, RUSTLE_PYTHON=item, RUSTFLAGS=flags)
                    self.assertTrue("conflicting" in failed.stderr, "missing conflict diagnostic")
            self.invoke("build", ok=False, RUSTLE_PYTHON=item, RUSTLE_SYSROOT="bogus")
            for flags in ("-Clto=thin", "-Cprofile-generate", "-Cinstrument-coverage", "-Zsanitizer=address"):
                with self.subTest(python=item, instrumentation=flags):
                    failed = self.invoke("build", ok=False, RUSTLE_PYTHON=item, RUSTFLAGS=flags)
                    self.assertTrue("Cranelift does not support" in failed.stderr,
                                    "missing unsupported feature diagnostic")

    def test_forced_unwind_tables_and_frame_pointers_disable_quick(self):
        self.require_clif()
        (self.root / "src/main.rs").write_text(
            '#[inline(never)] fn flip(x:u8)->u8 { x ^ 3 }\n'
            'fn main(){ println!("{}", flip(41)); }\n')
        # The same function must qualify with the default settings. Quick
        # emits raw instructions without the requested frame metadata.
        for flags, quick in (("", 1), ("-Cforce-unwind-tables=yes", 0),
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
            manifest.write('[dependencies]\nmaker={path="maker"}\n')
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
                run = self.invoke("run", RUSTLE_PYTHON=item)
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
