"""Stage direct AArch64 PAuth test calls with B-key return addresses."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def change(file, old, new):
    path = src / file
    text = path.read_text()
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected PAuth anchor in {file}: {old[:48]}")
    path.write_text(text.replace(old, new))


target = 'sess.opts.target_triple.to_string() == "aarch64-unknown-linux-pauthtest"'
anchor = "    let normalized = if let Some(version)"
change("lib.rs", anchor, f"""    let normalized = if {target} {{
        String::from("aarch64-unknown-linux-gnu")
    }} else if let Some(version)""")
anchor = "    match isa_builder.finish(flags) {"
change("lib.rs", anchor, "    if " + target + """ {
        // The PAuth test target forbids even an explicit default. The
        // resolved session model cannot distinguish it from no override.
        #[allow(rustc::bad_opt_access)]
        let explicit_relocation = sess.opts.cg.relocation_model.is_some();
        if jit || sess.panic_strategy().unwinds() || !sess.opts.cg.target_feature.is_empty()
            || sess.opts.cg.target_cpu.is_some() || explicit_relocation
        {
            sess.dcx().fatal("PAuth test requires AOT, default CPU, features and relocation model, and panic=abort");
        }
        for flag in ["has_pauth", "sign_return_address", "sign_return_address_with_bkey"] {
            isa_builder.set(flag, "true").unwrap();
        }
    }
""" + anchor)

# A function pointer requires IA signing and authenticated indirect calls.
# Reject those paths until the data relocations and instructions are supported.
anchor = "    fx.bcx.seal_all_blocks();"
change("base.rs", anchor, anchor + "\n    if tcx." + target + """ {
        use cranelift_codegen::ir::Opcode;
        let func = &mut fx.bcx.func.stencil;
        // A direct external call uses BL and the linker PLT. Do not lower
        // it to an unauthenticated BLR through the GOT.
        for (_, ext) in func.dfg.ext_funcs.iter_mut() {
            ext.colocated = true;
        }
        for block in func.layout.blocks() {
            for inst in func.layout.block_insts(block) {
                if matches!(func.dfg.insts[inst].opcode(), Opcode::FuncAddr
                    | Opcode::CallIndirect | Opcode::TryCallIndirect | Opcode::TryCall
                    | Opcode::ReturnCall | Opcode::ReturnCallIndirect) {
                    tcx.dcx().fatal("PAuth test requires direct calls without function pointers or tail transfers");
                }
            }
        }
    }""")
for anchor in ("data.write_function_addr(0, target);", "data.write_function_addr(offset.bytes() as u32, local_func_id);"):
    change("constant.rs", anchor, "if tcx." + target + """ {
                    tcx.dcx().fatal("PAuth test function pointer relocations are not supported");
                }
                """ + anchor)

# CLIF's built-in ELF CIE constructor cannot specify the B key. Use the
# AArch64 SP-based CFA and x30 return register, with DWARF32 encoding.
file = "debuginfo/unwind.rs"
anchor = "        if let Some(mut cie) = module.isa().create_systemv_cie() {"
change(file, anchor, """        let cie = if rustle_bkey(module.isa()) {
            let encoding = Encoding { address_size: 8, format: Format::Dwarf32, version: 1 };
            let mut cie = gimli::write::CommonInformationEntry::new(encoding, 4, -8, gimli::Register(30));
            cie.add_instruction(gimli::write::CallFrameInstruction::Cfa(gimli::Register(31), 0));
            Some(cie)
        } else {
            module.isa().create_systemv_cie()
        };
        if let Some(mut cie) = cie {""")
change(file, "    win64: Vec<", "    rustle_bkey: bool,\n    win64: Vec<")
change(file, "            eh_cie_id: None,", """            eh_cie_id: None,
            rustle_bkey: rustle_bkey(module.isa()),""")
anchor = "            let section_id = product.add_debug_section(id, eh_frame.0.writer.into_vec());"
change(file, anchor, """            let mut data = eh_frame.0.writer.into_vec();
            if self.rustle_bkey {
                // One zR CIE for aborting PIC code. Consume one DW_CFA_nop
                // from its alignment padding so no FDE or relocation moves.
                assert_eq!(data[8..12], [1, b'z', b'R', 0]);
                let end = u32::from_le_bytes(data[..4].try_into().unwrap()) as usize + 4;
                assert!(end > 20 && data[end - 1] == 0);
                data.copy_within(11..end - 1, 12);
                data[11] = b'B';
            }
            let section_id = product.add_debug_section(id, data);""")
anchor = "        if !self.win64.is_empty() {"
change(file, anchor, """        if self.rustle_bkey {
            rustle_pauth_attributes(product);
        }
""" + anchor)
with (src / file).open("a") as out:
    out.write("""
fn rustle_bkey(isa: &dyn cranelift_codegen::isa::TargetIsa) -> bool {
    isa.triple().operating_system == target_lexicon::OperatingSystem::Linux
        && isa.isa_flags().iter().any(|f| f.name == "sign_return_address_with_bkey"
            && f.as_bool() == Some(true))
}

fn rustle_pauth_attributes(product: &mut ObjectProduct) {
    use cranelift_object::object::SectionKind;
    // GNU_PROPERTY_AARCH64_FEATURE_PAUTH, platform 0x10000002, schema 0x6ff.
    let obj = &mut product.object;
    let note = obj.add_section(Vec::new(), b".note.gnu.property".to_vec(), SectionKind::Note);
    if let cranelift_object::object::SectionFlags::Elf { sh_flags, .. } = obj.section_flags_mut(note) {
        *sh_flags |= cranelift_object::object::elf::SHF_ALLOC;
    }
    let words = [4_u32, 24, 5, 0x00554e47, 0xc0000001, 16, 0x10000002, 0, 0x6ff, 0];
    obj.set_section_data(note, words.into_iter().flat_map(u32::to_le_bytes).collect::<Vec<_>>(), 8);
    let attr = obj.add_section(Vec::new(), b".ARM.attributes".to_vec(), SectionKind::Elf(0x70000003));
    let mut data = vec![b'A', 30, 0, 0, 0];
    data.extend_from_slice(b"aeabi_pauthabi");
    data.extend_from_slice(&[0, 0, 0, 1, 0x82, 0x80, 0x80, 0x80, 1, 2, 0xff, 0x0d]);
    obj.set_section_data(attr, data, 1);
}
""")

if len(sys.argv) == 2:
    change(file, "SectionKind::Elf(0x70000003));", """SectionKind::Other);
    if let cranelift_object::object::SectionFlags::Elf { sh_type, .. } = obj.section_flags_mut(attr) {
        *sh_type = cranelift_object::object::elf::SHT_AARCH64_ATTRIBUTES;
    }""")
else:
    change(file, "*sh_flags |= cranelift_object::object::elf::SHF_ALLOC;",
           "*sh_flags |= u64::from(cranelift_object::object::elf::SHF_ALLOC);")
