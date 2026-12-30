"""Exercise target classification without installing any cross toolchains."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "tools/target-matrix.py"
matrix = runpy.run_path(str(SCRIPT))
signature = matrix["signature"]
compare = matrix["compare"]
SYMBOL = b"rustle_identity\0"
X86 = 0x01000007
ARM = 0x0100000C
VERSION = 0x000D0201


def macho(cpu, *commands, count=None, size=None):
    body = b"".join(commands)
    header = struct.pack("<8I", 0xFEEDFACF, cpu, 3 if cpu == X86 else 0, 1,
                         len(commands) if count is None else count,
                         len(body) if size is None else size, 0, 0)
    return (header + body).ljust(96, b"\0") + SYMBOL


def modern(platform, version=VERSION):
    return struct.pack("<6I", 0x32, 24, platform, version, 0, 0)


def elf(bits=2, order=1, abi=9, revision=1, machine=62, flags=5):
    header = bytearray(64)
    header[:9] = b"\x7fELF" + bytes((bits, order, 1, abi, revision))
    endian = "<" if order == 1 else ">"
    struct.pack_into(endian + "HH", header, 16, 1, machine)
    struct.pack_into(endian + "I", header, 36 if bits == 1 else 48, flags)
    return bytes(header) + SYMBOL


class ObjectHeaders(unittest.TestCase):
    def test_legacy_macho_deployment(self):
        other = struct.pack("<4I", 0x2A, 16, 0, 0)
        for tag, platform in ((0x24, 1), (0x25, 2), (0x2F, 3), (0x30, 4)):
            old = struct.pack("<4I", tag, 16, VERSION, 0)
            for cpu, raw, expected in ((ARM, "0c00000100000000", platform),
                                       (X86, "0700000103000000", 1 if platform == 1 else platform + 5)):
                with self.subTest(tag=tag, cpu=cpu):
                    data = macho(cpu, other, old)
                    self.assertEqual(signature(data), ("mach64", raw, expected, VERSION))
                    self.assertEqual(compare(data, macho(cpu, modern(expected))), "header-match")

    def test_modern_macho_distinguishes_simulator_and_deployment(self):
        for device, simulator in ((2, 7), (3, 8), (4, 9), (11, 12)):
            with self.subTest(platform=device):
                data = macho(ARM, modern(device))
                for other in (modern(simulator), modern(device, VERSION + 1)):
                    self.assertEqual(compare(data, macho(ARM, other)), "header-difference")

    def test_invalid_macho_load_commands(self):
        valid = modern(1)
        malformed = (
            macho(ARM), macho(ARM, valid, valid), macho(ARM, valid, count=2),
            macho(ARM, valid, size=16), macho(ARM, valid, size=32),
            macho(ARM, valid, size=0xFFFFFFFF), macho(ARM, struct.pack("<II", 1, 0)),
            macho(ARM, struct.pack("<II", 0x24, 8)),
            macho(ARM, struct.pack("<4I", 0x32, 16, 1, VERSION)),
        )
        for idx, data in enumerate(malformed):
            with self.subTest(case=idx):
                self.assertIsNone(signature(data))

    def test_elf_class_endian_machine_and_flags(self):
        for bits in (1, 2):
            for order in (1, 2):
                data = elf(bits, order, machine=243, flags=0x12345678)
                self.assertEqual(signature(data), ("elf", bits, order, 9, 1, 243, 0x12345678))
        for other in (elf(abi=0), elf(revision=0), elf(machine=183), elf(flags=4)):
            self.assertEqual(compare(elf(), other), "header-difference")

    def test_coff_and_unknown_inputs(self):
        for machine in ("6486", "64aa"):
            header = bytes.fromhex(machine).ljust(64, b"\0")
            self.assertEqual(signature(header + SYMBOL), ("coff", machine))
            self.assertIsNone(signature(header[:16] + b"\x01" + header[17:] + SYMBOL))
        data = elf()
        for invalid in (b"", SYMBOL, data[:-len(SYMBOL)], data[:16] + b"\x02" + data[17:],
                        elf(bits=3), elf(order=3), bytes(64) + SYMBOL):
            self.assertIsNone(signature(invalid))
            self.assertEqual(compare(data, invalid), "unclassified")


class CompilerFailures(unittest.TestCase):
    def test_classify_failed_compilers(self):
        failures = {
            "signal": (-11, b"", "crash"),
            "panic": (101, b"", "crash"),
            "ice": (1, b"internal compiler error", "crash"),
            "unsupported": (1, b"unsupported target", "failed"),
            "timeout": (None, b"", "timeout"),
        }
        expected = {"ok": "header-match"}
        for side in ("backend", "control"):
            for name, (_, _, kind) in failures.items():
                expected[f"{side}-{name}"] = f"{side}-{kind}"

        def compile_probe(command, *, cwd, **kwargs):
            target = command[command.index("--target") + 1]
            side = "control" if command[1] == "-Zcodegen-backend=llvm" else "backend"
            # A failed build must not be counted even if it wrote an object.
            Path(cwd, "probe.o").write_bytes(elf())
            if target.startswith(side + "-"):
                code, stderr, _ = failures[target.split("-", 1)[1]]
                if code is None:
                    raise subprocess.TimeoutExpired(command, 30)
                return subprocess.CompletedProcess(command, code, stderr=stderr)
            return subprocess.CompletedProcess(command, 0, stderr=b"")

        output = io.StringIO()
        argv = [str(SCRIPT), str(SCRIPT), __file__, "--require-match", "--jobs", "1"]
        with patch("sys.argv", argv), redirect_stdout(output), \
                patch("subprocess.check_output", return_value="\n".join(expected)), \
                patch("subprocess.run", side_effect=compile_probe), self.assertRaises(SystemExit) as exc:
            matrix["main"]()
        self.assertEqual(exc.exception.code, 1)
        report = json.loads(output.getvalue())
        self.assertEqual(report["targets"], expected)
        self.assertEqual(report["observations"]["control-ice"],
                         {"control": "crash", "backend": "classified"})

    def test_candidate_only_selects_plugin_for_all_commands(self):
        def compile_probe(command, *, cwd, **kwargs):
            Path(cwd, "probe.o").write_bytes(elf())
            return subprocess.CompletedProcess(command, 0, stderr=b"")

        output = io.StringIO()
        argv = [str(SCRIPT), str(SCRIPT), __file__, "--candidate-only"]
        with patch("sys.argv", argv), redirect_stdout(output), \
                patch("subprocess.check_output", return_value="test") as query, \
                patch("subprocess.run", side_effect=compile_probe) as build:
            matrix["main"]()
        for mock in (query, build):
            mock.assert_called_once()
            self.assertEqual(mock.call_args.args[0][1], "-Zcodegen-backend=" + str(Path(__file__).resolve()))
        report = json.loads(output.getvalue())
        self.assertEqual(report["targets"], {"test": "backend-classified"})
        self.assertEqual(report["observations"], {"test": {"backend": "classified"}})

    def test_offline_header_comparison(self):
        def metadata(command, **kwargs):
            return "commit-hash: " + "a" * 40 if command[-1] == "-vV" else "one\ntwo"

        def run(args, engine, obj, *, fail=False):
            def compile_probe(command, *, cwd, **kwargs):
                Path(cwd, "probe.o").write_bytes(obj)
                return subprocess.CompletedProcess(command, 0, stderr=b"")

            output = io.StringIO()
            with patch("sys.argv", [str(SCRIPT), str(SCRIPT), *args]), redirect_stdout(output), \
                    patch("subprocess.check_output", side_effect=metadata) as query, \
                    patch("subprocess.run", side_effect=compile_probe) as build:
                if fail:
                    with self.assertRaises(SystemExit) as exc:
                        matrix["main"]()
                    self.assertEqual(exc.exception.code, 1)
                else:
                    matrix["main"]()
            build.assert_called_once()
            self.assertEqual(query.call_count, 2)
            for call in [*query.call_args_list, build.call_args]:
                self.assertEqual(call.args[0][1], "-Zcodegen-backend=" + engine)
            self.assertIn("one", build.call_args.args[0])
            return json.loads(output.getvalue())

        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder, "control.json")
            record = ["--control-only", "--target", "one"]
            replay = [__file__, "--baseline", str(report)]
            plugin = str(Path(__file__).resolve())
            for obj, changed in ((elf(), elf(flags=2)), (macho(ARM, modern(1)), macho(ARM, modern(2)))):
                control = run(record, "llvm", obj)
                report.write_text(json.dumps(control))
                self.assertEqual(run(replay, plugin, obj)["targets"], {"one": "header-match"})
                diff = run(replay, plugin, changed, fail=True)
                self.assertEqual(diff["targets"], {"one": "header-difference"})
            incomplete = run(record, "llvm", b"unknown", fail=True)
            for invalid, extra in ((incomplete, []), (dict(control, fixture="other"), []),
                                   (dict(control, rustc_commit="b" * 40), []),
                                   (dict(control, rustc_commit=None), []),
                                   (control, ["--target", "two"])):
                report.write_text(json.dumps(invalid))
                with patch("sys.argv", [str(SCRIPT), str(SCRIPT), *replay, *extra]), \
                        patch("sys.stderr"), patch("subprocess.check_output", side_effect=metadata), \
                        patch("subprocess.run") as build, self.assertRaises(SystemExit) as exc:
                    matrix["main"]()
                self.assertEqual(exc.exception.code, 2)
                build.assert_not_called()
