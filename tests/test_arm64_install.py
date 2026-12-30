"""Run native bootstrap and installer preflight checks without a full seed."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ARM = "aarch64-unknown-linux-gnu"


def executable(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + source)
    path.chmod(0o755)


class ArmInstallation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {"PATH": f"{self.root}/bin:{os.environ['PATH']}"}
        executable(self.root / "bin/uname", 'echo "Linux aarch64"\n')

    def test_bootstrap_checks_seed_before_archive(self):
        seed = self.root / "seed"
        (seed / "lib/rustlib/src/rust/library").mkdir(parents=True)
        plugins = seed / "lib/rustlib" / ARM / "codegen-backends"
        plugins.mkdir(parents=True)
        (plugins / "librustc_codegen_cranelift.so").touch()
        executable(self.root / "bin/ldd", "exit 0\n")
        executable(seed / "bin/cargo", "exit 99\n")
        archive = self.root / "invalid.tar.xz"
        archive.touch()
        dest = self.root / "out"
        env = dict(self.env, RUSTLE_HOST_SEED=seed, RUSTLE_HOST_ARCHIVE=archive)
        for triple, message in (("x86_64-unknown-linux-gnu", "Expected the pinned Cranelift host"),
                                (ARM, "Host source archive checksum mismatch")):
            for name in ("rustc", "rustdoc"):
                executable(seed / "bin" / name, f"""cat <<EOF
binary: {name}
commit-hash: 8eb778d04094d3af4b26580cab327e0413eb1e02
host: {triple}
Cranelift version: fixture
EOF
""")
            run = subprocess.run(["bash", ROOT / "tools/bootstrap-host.sh", dest], env=env,
                                 capture_output=True, text=True, timeout=15)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn(message, run.stderr)
            self.assertFalse(dest.exists())

    def test_install_does_not_require_adapter(self):
        repo = self.root / "repo"
        for tree in ("tools", "bin", "rustle"):
            shutil.copytree(ROOT / tree, repo / tree, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "LICENSE", repo)
        for name in ("host", "portable"):
            (repo / "target" / name).mkdir(parents=True)
        # Stop at the first architecture-aware check. No fixture binaries
        # can satisfy the real native artifact audit.
        (repo / "tools/audit-native.py").write_text(
            'import sys\nassert sys.argv[1:3] == ["--host-target", "' + ARM + '"]\n'
            'raise SystemExit("ARM64 audit reached")\n')
        out = self.root / "out"
        run = subprocess.run(["bash", repo / "tools/install-portable.sh", out], env=self.env,
                             capture_output=True, text=True, timeout=15)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("ARM64 audit reached", run.stderr)
        self.assertFalse(out.exists())
