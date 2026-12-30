"""Check both native Ohm layouts without launching a foreign host binary."""
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[1] / "tools"


class OhmPlatform(unittest.TestCase):
    def test_native_paths_and_compiler_routing(self):
        for machine in ("x86_64", "aarch64"):
            triple = machine + "-unknown-linux-gnu"
            with self.subTest(machine=machine), tempfile.TemporaryDirectory() as tmp:
                uname = Path(tmp) / "uname"
                uname.write_text(f"""#!/bin/sh
case "$1" in
    -m) echo {machine} ;;
    -sm) echo Linux {machine} ;;
    *) exec /usr/bin/uname "$@" ;;
esac
""")
                uname.chmod(0o755)
                subprocess.run(["bash", TOOLS / "test-ohm-sysroot.sh"], check=True,
                               env=dict(os.environ, PATH=tmp + ":" + os.environ["PATH"]))
                system = os.uname_result(("Linux", "", "", "", machine))
                with patch("os.uname", return_value=system):
                    for name in ("check-ohm-source", "stage-ohm-plugin", "smoke-ohm-plugin",
                                 "prepare-ohm-build-std", "test-ohm-build-std", "test-ohm-cargo-edits",
                                 "test-ohm-resident", "bench-ohm-host"):
                        env = runpy.run_path(str(TOOLS / (name + ".py")))
                        self.assertEqual(env.get("TRIPLE", env.get("TARGET")), triple, name)

    def test_unsupported_hosts(self):
        native = runpy.run_path(str(TOOLS / "audit-native.py"))["native_triple"]
        for system, machine in (("Darwin", "aarch64"), ("Linux", "riscv64")):
            with patch("os.uname", return_value=(system, "", "", "", machine)):
                with self.assertRaises(SystemExit):
                    native()
