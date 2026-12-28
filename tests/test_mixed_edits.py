"""Check that a symbol can move between Rattle and LLVM in the same Cargo cache."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_hosted import CLI, NIGHTLY, PLUGIN, ROOT


@unittest.skipUnless(CLI.is_file() and PLUGIN.is_file() and os.getenv("RUSTLE_MIR_ADAPTER"),
                     "build the CLI, nightly backend and direct adapter")
class MixedEdits(unittest.TestCase):
    def exercise(self, library, *, force_frame_pointers=False):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_"))
               and k not in ("CARGO_TARGET_DIR", "CARGO_ENCODED_RUSTFLAGS", "RUSTFLAGS")}
        env.update(PATH=str(ROOT / "bin") + os.pathsep + env["PATH"],
                   RUSTLE_BACKEND=str(PLUGIN.resolve()), RUSTLE_TRACE="1",
                   RUSTLE_MIR_ADAPTER=str(Path(os.environ["RUSTLE_MIR_ADAPTER"]).resolve()),
                   CARGO_INCREMENTAL="1")
        if force_frame_pointers:
            env["RUSTFLAGS"] = "-Cforce-frame-pointers=yes"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").mkdir()
            (root / "Cargo.toml").write_text(
                '[package]\nname="mixed_edits"\nversion="0.0.0"\nedition="2021"\n')
            main = 'fn main() { println!("{}", answer(41)); }\n'
            if library:
                (root / "src/main.rs").write_text('use mixed_edits::answer;\n' + main)
            source = root / "src" / ("lib.rs" if library else "main.rs")
            target = None
            # The call through black_box makes the middle body ineligible,
            # without changing the symbol's signature, name or callers.
            edits = (
                ("x ^ 3", 42, 1),
                ("std::hint::black_box(x ^ 2)", 43, 0),
                ("x ^ 1", 40, 1),
            )
            if force_frame_pointers:
                # The same leaf normally selected above must stay with LLVM.
                edits = (("x ^ 3", 42, 0),)
            for expression, expected, quick in edits:
                source.write_text("#[inline(never)]\npub fn answer(x:u8)->u8 { " + expression
                                  + " }\n" + ("" if library else main))
                result = subprocess.run(["cargo", NIGHTLY, "rustle", "run", "--offline",
                                         "--quiet", "--message-format=json"], cwd=root, env=env,
                                        text=True, capture_output=True, timeout=90)
                self.assertEqual(result.returncode, 0, "Cargo failed" if env.get("CI") else result.stderr)
                lines = result.stdout.splitlines()
                self.assertEqual(lines[-1], str(expected))
                artifacts = [json.loads(line) for line in lines[:-1] if line.startswith("{")]
                binary, = [row for row in artifacts if row.get("executable")]
                self.assertFalse(binary["fresh"])
                if target is None:
                    target = binary["executable"]
                self.assertTrue(target == binary["executable"], "unexpected Cargo cache change")
                traces = [json.loads(line[8:]) for line in result.stderr.splitlines()
                          if line.startswith("rustle: {")]
                self.assertTrue(traces and all(t["hosted"] for t in traces))
                self.assertEqual(sum(t["rattle_functions"] for t in traces), quick)

    def test_same_binary(self):
        self.exercise(library=False)

    def test_rlib_and_consumer(self):
        self.exercise(library=True)

    def test_force_frame_pointers_disables_quick(self):
        self.exercise(library=False, force_frame_pointers=True)
