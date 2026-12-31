"""Adapt staged Rustle extensions to Ohm's pinned rustc_abi and object 0.39."""
from pathlib import Path
import sys


def replace(source, old, new, *, count=1):
    if source.count(old) != count:
        raise SystemExit("Unexpected Ohm compatibility anchor: " + old.splitlines()[0].strip())
    return source.replace(old, new)


def sections(source):
    # object 0.39 chooses the ELF type from SectionKind. A raw Elf kind
    # loses the Data flags, and even a null initializer needs file bytes.
    start = "            let section = product.object.add_section(Vec::new(), name.as_bytes().to_vec(), kind);"
    end = "            let align = data.align.unwrap_or(1);"
    if source.count(start) != 1 or source.count(end) != 1:
        raise SystemExit("Unexpected Ohm data section layout")
    block = source[source.index(start):source.index(end)]
    if "elf::SHT_PREINIT_ARRAY" not in block or "data.used" not in block:
        raise SystemExit("Unexpected Ohm array section flags")
    source = replace(source, block, """            let array = match (tls, name.split('.').nth(1)) {
                (false, Some("init_array")) => Some(elf::SHT_INIT_ARRAY),
                (false, Some("fini_array")) => Some(elf::SHT_FINI_ARRAY),
                (false, Some("preinit_array")) => Some(elf::SHT_PREINIT_ARRAY),
                _ => None,
            };
            let kind = array.map_or(kind, SectionKind::Elf);
            let section = product.object.add_section(Vec::new(), name.as_bytes().to_vec(), kind);
            if let SectionFlags::Elf { sh_flags } = product.object.section_flags_mut(section) {
                if array.is_some() {
                    *sh_flags |= u64::from(elf::SHF_WRITE | elf::SHF_ALLOC);
                }
                if data.used {
                    *sh_flags |= u64::from(elf::SHF_GNU_RETAIN);
                }
            }
""")
    source = replace(source, "product.object.add_symbol_bss(symbol, section, *size as u64, align);",
                     """if array.is_some() {
                        product.object.add_symbol_data(symbol, section, &vec![0; *size], align);
                    } else {
                        product.object.add_symbol_bss(symbol, section, *size as u64, align);
                    }""")
    source = replace(source, "e_flags: elf::FileFlags(0)", "e_flags: 0")
    source = replace(source, "e_flags.0 &=", "*e_flags &=")
    for flag in ("SHF_GROUP", "SHF_LINK_ORDER"):
        source = replace(source, f"*sh_flags |= elf::{flag};", f"*sh_flags |= u64::from(elf::{flag});")
    return source


def arguments(source):
    # Ohm encodes unsized values in Indirect.meta_attrs. Do not let a
    # fat pointer reuse a thin pointer's stack slot in either direction.
    source = replace(source, "PassMode::Indirect { .. } | PassMode::IndirectUnsized { .. }",
                     "PassMode::Indirect { .. }")
    mode = "mode: IndirectMode::Pointer,"
    if source.count(mode) != 2:
        raise SystemExit("Unexpected Ohm indirect tail argument modes")
    return source.replace(mode, mode + " meta_attrs: None,")


def coverage(source):
    # Old rustdoc passes a local PathBuf. Apply the same scope-aware path
    # mapping as rustc does for normal source files before emitting bytes.
    anchor = "let (source, offset) = match &file.name {"
    source = replace(source, anchor, "let doctest;\n    " + anchor)
    return replace(source, "rustc_span::FileName::DocTest(source, offset) => (source, *offset),",
                   """rustc_span::FileName::DocTest(source, offset) => {
            doctest = map.path_mapping().to_real_filename(map.working_dir(), source.as_path());
            (&doctest, *offset)
        },""")


def patch(root):
    src = root / "src"
    abi = src / "abi/mod.rs"
    aot = src / "driver/aot.rs"
    unwind = src / "unwind_module.rs"
    debug = src / "debuginfo/emit.rs"
    # The newer Reg constructor is exactly a Float with size 80 bits.
    regs = replace(abi.read_text(), "cast.rest.unit == rustc_abi::Reg::x87_f80()",
                   """cast.rest.unit.kind == rustc_abi::RegKind::Float
            && cast.rest.unit.size.bits() == 80""")
    output = replace(aot.read_text(), "sh_flags.contains(elf::SHF_LINK_ORDER)",
                     "sh_flags & u64::from(elf::SHF_LINK_ORDER) != 0")
    output = replace(output, "sh_flags: object::elf::SHF_EXCLUDE, sh_type: object::elf::SHT_PROGBITS,",
                     "sh_flags: u64::from(object::elf::SHF_EXCLUDE),")
    output = replace(output, "*st_other = st_other.with_visibility(vis);",
                     "*st_other = (*st_other & !3) | vis;")
    output = replace(output, "hdr.sh_flags(endian).0", "hdr.sh_flags(endian)")
    output = replace(output, "section.elf_section_header().sh_flags(endian).0 & elf::SHF_TLS.0",
                     "section.elf_section_header().sh_flags(endian) & u64::from(elf::SHF_TLS)")
    dwarf = replace(debug.read_text(), "*sh_flags |= object::elf::SHF_EXCLUDE;",
                    "*sh_flags |= u64::from(object::elf::SHF_EXCLUDE);")
    regs = replace(regs, "fx.tcx, fx.typing_env(), def_id, fn_args.no_bound_vars().unwrap(),",
                   "fx.tcx, rustc_middle::ty::layout::HasTypingEnv::typing_env(fx), "
                   "def_id, fn_args.no_bound_vars().unwrap(),")
    output = replace(output, "lo: rustc_span::BytePos(0),\n        hi: rustc_span::BytePos(0),",
                     "span: rustc_span::DUMMY_SP.data(),")
    lto = src / "driver/aot/lto.rs"
    links = replace(lto.read_text(), "rmeta_link::read_from_data(&data, path, false)",
                    "rmeta_link::read_from_data(&data, path)")
    data = sections(unwind.read_text())
    data = replace(data, "total.next_multiple_of(code.min_alignment)",
                   "total.next_multiple_of(code.alignment)")
    data = replace(data, "module.define_function_bytes(id, u64::from(code.min_alignment.max(self.alignment)),",
                   "module.define_function_bytes(id, u64::from(code.alignment.max(self.alignment)),")
    base = src / "base.rs"
    spans = coverage(base.read_text())
    # Ohm exposes array length conversion through a trait on ty::Const.
    autodiff = src / "intrinsics/autodiff.rs"
    ad = replace(autodiff.read_text(), "use crate::prelude::*;",
                 "use crate::prelude::*;\nuse rustc_middle::ty::consts::ConstExt;")
    intrinsics = src / "intrinsics/mod.rs"
    # The TSan and AArch64 outline helpers both decode ordering constants.
    atomics = replace(intrinsics.read_text(),
                      "use rustc_middle::ty::consts::AtomicOrdering::*;",
                      "use rustc_middle::ty::consts::{AtomicOrdering::*, ConstExt};", count=2)
    atomics = replace(atomics, "args: GenericArgs<'_>", "args: GenericArgsRef<'_>", count=2)
    for dest, source in ((intrinsics, atomics), (abi, arguments(regs)), (aot, output), (debug, dwarf),
                         (unwind, data), (base, spans), (lto, links), (autodiff, ad)):
        dest.write_text(source)


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
