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

# The nightly driver exposes the effective BranchProtection through Session.
# Keep the older Ohm driver's target handling independent of this API.
if len(sys.argv) == 2:
    change("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-aarch64-branch-v1)")
    anchor = "    match isa_builder.finish(flags) {"
    change("lib.rs", anchor, """    if let Some(bp) = sess.branch_protection() {
        if jit || sess.opts.target_triple.to_string() != "aarch64-unknown-linux-gnu" {
            sess.dcx().fatal("branch protection requires AArch64 GNU/Linux AOT code generation");
        }
        if bp.gcs || bp.pac_ret.is_some_and(|pac| pac.pc
            || pac.key == rustc_session::config::PAuthKey::B)
        {
            sess.dcx().fatal("AArch64 branch protection supports bti, pac-ret and leaf");
        }
        if bp.bti {
            isa_builder.set("use_bti", "true").unwrap();
        }
        if let Some(pac) = bp.pac_ret {
            // The generic CPU must retain the backward-compatible HINT
            // encodings for authentication. Do not implicitly enable pauth.
            isa_builder.set("sign_return_address", "true").unwrap();
            if pac.leaf {
                isa_builder.set("sign_return_address_all", "true").unwrap();
            }
        }
    }
""" + anchor)
    with (src / "lib.rs").open("a") as out:
        out.write("""
fn rustle_arm_property(sess: &Session) -> u32 {
    sess.branch_protection().map_or(0, |bp| {
        u32::from(bp.bti) | (u32::from(bp.pac_ret.is_some()) << 1)
    })
}
""")
    # Reuse the CGU's GNU property validation and sidecar assembly note.
    # The bits have target-specific semantics. Do not enable x86 ENDBR pads.
    driver = "driver/aot.rs"
    change(driver, "cet: crate::rustle_cet(tcx.sess),",
           "cet: crate::rustle_cet(tcx.sess) | crate::rustle_arm_property(tcx.sess),")
    change(driver, """            use object::elf::GNU_PROPERTY_X86_FEATURE_1_AND;
            product.object.add_elf_gnu_property_u32(
                GNU_PROPERTY_X86_FEATURE_1_AND, cet,
            );""", """            let property = if product.object.architecture() == object::Architecture::Aarch64 {
                object::elf::GNU_PROPERTY_AARCH64_FEATURE_1_AND
            } else {
                object::elf::GNU_PROPERTY_X86_FEATURE_1_AND
            };
            product.object.add_elf_gnu_property_u32(property, cet);""")
    anchor = "                aot_module.global_asm.insert_str(0, &format!("
    change(driver, anchor, """                let property = if matches!(aot_module.module.isa().triple().architecture,
                    target_lexicon::Architecture::Aarch64(_))
                { "0xc0000000" } else { "0xc0000002" };
""" + anchor)
    change(driver, "0x00554e47,0xc0000002,4,{},0", "0x00554e47,{property},4,{},0")
    anchor = "                let arm64 = crate::rustle_arm64_pad(tcx.sess);"
    change(driver, anchor, anchor + """
                if arm64 && module.cet != 0 && xray {
                    tcx.dcx().fatal("AArch64 branch protection cannot be combined with XRay entries");
                }""")
    change("base.rs", "    if crate::rustle_cet(tcx.sess) != 0 {",
           "    if crate::rustle_cet(tcx.sess) != 0 || crate::rustle_arm_property(tcx.sess) != 0 {")

    # asm! wrappers are real callees, emitted outside the ISA backend.
    # Protect their saved LR before the wrapper changes SP. The PACIASP
    # HINT is also a valid BTI call landing pad.
    asm = "inline_asm.rs"
    anchor = "        Self::prologue(&mut generated_asm, self.arch, may_unwind, rsp_cfi, frame);"
    change(asm, anchor, r'''        let arm = crate::rustle_arm_property(self.tcx.sess);
        if arm & 2 != 0 {
            generated_asm.push_str("    .inst 0xd503233f\n");
            if may_unwind {
                generated_asm.push_str("    .cfi_negate_ra_state\n");
            }
        } else if arm & 1 != 0 {
            generated_asm.push_str("    .inst 0xd503245f\n");
        }
''' + anchor)
    anchor = "            Self::epilogue(&mut generated_asm, self.arch, may_unwind, rsp_cfi, crate::rustle_return(self.tcx.sess));"
    change(asm, anchor, r'''            let ret = if arm & 2 != 0 {
                if may_unwind {
                    ".inst 0xd50323bf\n    .cfi_negate_ra_state\n    ret"
                } else {
                    ".inst 0xd50323bf\n    ret"
                }
            } else {
                crate::rustle_return(self.tcx.sess)
            };
            Self::epilogue(&mut generated_asm, self.arch, may_unwind, rsp_cfi, ret);''')
    change(asm, r'''                         .cfi_restore 29\n    .cfi_restore 30\n    ret\n",
                    );''', r'''                         .cfi_restore 29\n    .cfi_restore 30\n",
                    );
                    writeln!(generated_asm, "    {ret}").unwrap();''')
    change(asm, r'''                generated_asm.push_str("    ldp fp, lr, [sp], #32\n");
                generated_asm.push_str("    ret\n");''', r'''                generated_asm.push_str("    ldp fp, lr, [sp], #32\n");
                writeln!(generated_asm, "    {ret}").unwrap();''')
    anchor = '                        writeln!(generated_asm, ".L{asm_name}_exit_{index}:").unwrap();\n                        exit(&mut generated_asm,'
    change(asm, anchor, anchor.splitlines()[0] + r'''
                        if crate::rustle_arm_property(self.tcx.sess) & 1 != 0 {
                            generated_asm.push_str("    .inst 0xd50324df\n");
                        }
                        exit(&mut generated_asm,''')
