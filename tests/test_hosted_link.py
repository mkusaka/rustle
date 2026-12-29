"""Real Quick edits through an LLVM executable or local rlib and a private daemon."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_hosted import CLI, NIGHTLY, PLUGIN, ROOT, requires_llvm


@unittest.skipUnless(CLI.is_file() and PLUGIN.is_file() and os.getenv("RUSTLE_MIR_ADAPTER"),
                     "build CLI, plugin and direct adapter")
@requires_llvm
class MixedLink(unittest.TestCase):
    def check_edits(self, library):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        trace = root / "links"
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_"))
               and k not in ("CARGO_TARGET_DIR", "CARGO_ENCODED_RUSTFLAGS", "RUSTFLAGS")}
        env.update(PATH=str(ROOT / "bin") + os.pathsep + env["PATH"],
                   RUSTLE_BACKEND=str(PLUGIN.resolve()), RUSTLE_TRACE="1",
                   RUSTLE_MIR_ADAPTER=str(Path(os.environ["RUSTLE_MIR_ADAPTER"]).resolve()),
                   RUSTLE_ENGINE="hosted", RUSTLE_MODE="daemon", RUSTLE_LINK_TRACE=str(trace),
                   RUSTLE_SOCKET=str(root / "ipc" / "worker"), CARGO_INCREMENTAL="1")
        if library:
            env.update(RUSTLE_TIMINGS="1", RUSTLE_PREWRITE="1")
        self.addCleanup(subprocess.run, [ROOT / "bin/rustle-driver", "daemon", "stop"],
                        env={**env, "RUSTLE_ENGINE": "direct"}, capture_output=True, timeout=10)
        (root / "Cargo.toml").write_text('[package]\nname="leaf_demo"\nversion="0.1.0"\nedition="2021"\n')
        (root / "src").mkdir()
        main = root / "src/main.rs"
        source = root / "src/lib.rs" if library else main
        old = root / "prior"
        for step, (mask, arg, hit) in enumerate(((3, 41, False), (2, 41, True),
                                                  (3, 41, True), (3, 39, False))):
            entry = f'fn main() {{ println!("{{}}", answer({arg})) }}\n'
            leaf = f'#[inline(never)] pub fn answer(x:u8)->u8 {{ x ^ {mask} }}\n'
            if library:
                if step in (0, 3):
                    main.write_text('use leaf_demo::answer;\n' + entry)
                if step != 3:
                    source.write_text(leaf)
            else:
                main.write_text(leaf + entry)
            result = subprocess.run(["cargo", NIGHTLY, "rustle", "run", "--offline",
                                     "--quiet", "--message-format=json"], cwd=root, env=env,
                                    text=True, capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 0, "build failed" if env.get("CI") else result.stderr)
            lines = result.stdout.splitlines()
            self.assertEqual(lines[-1], str(mask ^ arg))
            events = [json.loads(s) for s in trace.read_text().splitlines()]
            self.assertEqual(len(events), step+1)
            self.assertEqual(events[-1]["hit"], hit, events[-1])
            if hit:
                self.assertEqual(events[-1]["changed"], 1)
                self.assertGreaterEqual(events[-1]["prepared_bytes"], 0)
                if not library:
                    self.assertEqual(events[-1]["prepared_bytes"], 0)
                for name in ("link_setup_ns", "link_exchange_ns"):
                    if library:
                        self.assertGreater(events[-1][name], 0)
                    else:
                        self.assertNotIn(name, events[-1])
            if step == 0:
                exe, = [event["executable"] for event in map(json.loads, lines[:-1])
                        if event.get("executable")]
                os.link(exe, old)
            if step == 2:
                self.assertIn('rustle-leaves: {"reused":1,"sent":0}', result.stderr)
            self.assertEqual(subprocess.check_output([old], timeout=10), b"42\n")

    def test_single_crate(self):
        self.check_edits(False)

    def test_library(self):
        self.check_edits(True)
