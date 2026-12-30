"""Check opt-in staging on a disposable copy of the pinned Ohm compiler."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

STAGE = Path(__file__).resolve().parents[1] / "tools/stage-clif.py"


def stage(crate):
    return subprocess.run([sys.executable, STAGE, "--ohm-1.100.0-18", crate],
                          timeout=90, capture_output=True)


class OhmStaging(unittest.TestCase):
    def test_wrong_source_fails_before_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "src/debuginfo/unwind.rs"
            source.parent.mkdir(parents=True)
            source.write_text("wrong source")
            (root / "Cargo.toml").write_text('[dependencies.cranelift-codegen]\nversion="0.135.0"\n')
            result = stage(root)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"Expected the pinned Ohm Cranelift", result.stderr)
            self.assertEqual(source.read_text(), "wrong source")

    @unittest.skipUnless(os.environ.get("OHM_SOURCE"), "set OHM_SOURCE to the pinned source tree")
    def test_pinned_fork(self):
        compiler = Path(os.environ["OHM_SOURCE"]) / "compiler"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            crate = root / "rustc_codegen_cranelift"
            source = compiler / crate.name
            shutil.copytree(source / "src", crate / "src")
            shutil.copyfile(source / "Cargo.toml", crate / "Cargo.toml")
            planner = Path("rustc_codegen_ssa/src/mir/retag.rs")
            (root / planner).parent.mkdir(parents=True)
            shutil.copyfile(compiler / planner, root / planner)
            self.assertEqual(stage(crate).returncode, 0, "Ohm Cranelift staging failed")
            unwind = (crate / "src/debuginfo/unwind.rs").read_text()
            self.assertIn('let eh_personality = "rust_eh_personality";', unwind)
            self.assertIn('.declare_data(&format!("DW.ref.{eh_personality}")', unwind)
            self.assertIn("landings.get(&landingpad)", unwind)
            self.assertEqual(unwind.count("landing_pad: u64::from(landingpad)"), 2)
            entry = (crate / "src/unwind_module.rs").read_text()
            self.assertIn("FinalizedMachExceptionHandler::Tag(_, dest)", entry)
            self.assertIn("let target = *dest;", entry)
            self.assertIn("array.map_or(kind, SectionKind::Elf)", entry)
            self.assertIn("u64::from(elf::SHF_WRITE | elf::SHF_ALLOC)", entry)
            self.assertIn("u64::from(elf::SHF_GNU_RETAIN)", entry)
            self.assertIn("&vec![0; *size]", entry)
            self.assertNotIn("*sh_type =", entry)
            self.assertIn("total.next_multiple_of(code.alignment)", entry)
            self.assertIn("module.define_function_bytes(id, u64::from(code.alignment.max(self.alignment)),", entry)
            self.assertNotIn("code.min_alignment", entry)
            lto = (crate / "src/driver/aot/lto.rs").read_text()
            self.assertIn("rmeta_link::read_from_data(&data, path)", lto)
            aot = (crate / "src/driver/aot.rs").read_text()
            self.assertIn("(*st_other & !3) | vis", aot)
            self.assertNotIn("hdr.sh_flags(endian).0", aot)
            self.assertIn("section.elf_section_header().sh_flags(endian) & u64::from(elf::SHF_TLS) != 0", aot)
            self.assertNotIn("elf::SHF_TLS.0", aot)
            self.assertNotIn("Reg::x87_f80()", (crate / "src/abi/mod.rs").read_text())
            abi = (crate / "src/abi/mod.rs").read_text()
            self.assertNotIn("PassMode::IndirectUnsized", abi)
            self.assertIn("HasTypingEnv::typing_env(fx)", abi)
            self.assertIn("span: rustc_span::DUMMY_SP.data(),", aot)
            self.assertEqual(abi.count("mode: IndirectMode::Pointer, meta_attrs: None,"), 2)
            base = (crate / "src/base.rs").read_text()
            self.assertIn("use rustc_middle::ty::consts::ConstExt;",
                          (crate / "src/intrinsics/autodiff.rs").read_text())
            self.assertIn("use rustc_middle::ty::consts::{AtomicOrdering::*, ConstExt};",
                          (crate / "src/intrinsics/mod.rs").read_text())
            self.assertIn("to_real_filename(map.working_dir(), source.as_path())", base)
            hooks = (crate / "src/retag.rs").read_text()
            self.assertIn("for (&ix, field) in field_plans", hooks)
            self.assertNotIn("RetagFields", hooks)
            # Generated helpers can also reference attributes outside the ABI and AOT modules.
            src = crate / "src"
            self.assertEqual(sorted(str(path.relative_to(src)) for path in src.rglob("*.rs")
                                    if "rustc_attr_ir::" in path.read_text()), [])
            for text in (aot, abi):
                self.assertIn("rustc_hir::attrs::", text)


if __name__ == "__main__":
    unittest.main()
