"""Export the final x64, AArch64 and RV64 machine frame layouts in ELF .stack_sizes sections."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected Cranelift stack metadata anchor in {file}: {anchor}")
    path.write_text(text.replace(anchor, new))


replace("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-sizes-v1) (rustle-aarch64-sizes-v1) (rustle-rv64-sizes-v1)")
anchor = "    let target_tuple = crate::target_tuple(sess);"
replace("lib.rs", anchor, anchor + """
    if sess.opts.unstable_opts.emit_stack_sizes {
        let linux = sess.target.os == rustc_target::spec::Os::Linux
            && (sess.target.arch == rustc_target::spec::Arch::X86_64
                || rustle_arm64_pad(sess) || rustle_rv64_pad(sess));
        if jit || sess.target.pointer_width != 64
            || !(linux || crate::toolchain::rustle_bare_binutils(&sess.opts.target_triple.to_string()))
        {
            sess.dcx().fatal("stack size metadata requires a supported Linux, bare-metal or NuttX ELF64 AOT target");
        }
    }
""")

driver = "driver/aot.rs"
module = "unwind_module.rs"
replace(module, "    gnu_retain: bool,", """    gnu_retain: bool,
    pub(crate) stack_sizes: Option<Vec<(FuncId, u64)>>,""")
replace(module, "gnu_retain: false,", "gnu_retain: false, stack_sizes: None,")
replace(driver, "    let module = UnwindModule::new(", "    let mut module = UnwindModule::new(")
anchor = "    let producer = crate::debuginfo::producer(tcx.sess);"
replace(driver, anchor, """    if tcx.sess.opts.unstable_opts.emit_stack_sizes {
        module.stack_sizes = Some(Vec::new());
    }
""" + anchor)
anchor = "        self.unwind_context.add_function(&mut self.module, func, ctx);"
replace(module, anchor, """        if let Some(sizes) = &mut self.stack_sizes {
            let code = &ctx.compiled_code().unwrap().buffer;
            let frame = code.frame_layout().unwrap();
            // Both prologues reserve a linkage frame and may extend the
            // incoming argument area before saving clobbered registers.
            if matches!(self.module.isa().triple().architecture,
                target_lexicon::Architecture::Aarch64(_) | target_lexicon::Architecture::Riscv64(_))
            {
                sizes.push((func, u64::from(frame.frame_to_fp_offset) + frame.rustle_frame_header));
            } else {
                // x64 pushes rbp. Tail calls may grow the incoming argument area
                // before resetting rbp, outside the SP-to-FP measurement.
                let extra = match code.data() {
                    [0x55, 0x48, 0x89, 0xe5, 0x48, 0x83, 0xec, n, 0x48, 0x89, 0xe5, ..] =>
                        u32::from(*n),
                    [0x55, 0x48, 0x89, 0xe5, 0x48, 0x81, 0xec, a, b, c, d, 0x48, 0x89, 0xe5, ..] =>
                        u32::from_le_bytes([*a, *b, *c, *d]),
                    _ => 0,
                };
                sizes.push((func, u64::from(frame.frame_to_fp_offset) + 8 + u64::from(extra)));
            }
        }
""" + anchor)
anchor = "        self.unwind_context.emit(&mut product);"
replace(module, anchor, """        for (id, mut size) in self.stack_sizes.into_iter().flatten() {
            let symbol = product.function_symbol(id);
            let section = product.object.add_section(
                Vec::new(), b".stack_sizes".to_vec(), SectionKind::Other);
            let mut data = vec![0; 8];
            loop {
                let low = (size & 127) as u8;
                size >>= 7;
                data.push(if size == 0 { low } else { low | 128 });
                if size == 0 { break; }
            }
            product.object.set_section_data(section, data, 1);
            product.object.add_relocation(section, write::Relocation {
                offset: 0, symbol, addend: 0,
                flags: RelocationFlags::Elf {
                    r_type: match product.object.architecture() {
                        cranelift_object::object::Architecture::Aarch64 => elf::R_AARCH64_ABS64,
                        cranelift_object::object::Architecture::Riscv64 => elf::R_RISCV_64,
                        _ => elf::R_X86_64_64,
                    },
                },
            }).unwrap();
        }
""" + anchor)

replace(driver, "    let mut product = module.finish();", """    let stack_sizes = module.stack_sizes.is_some();
    let mut product = module.finish();""")
replace(driver, "    if let Err(err) = product.object.write_stream(&mut file) {", """    if stack_sizes {
        use std::io::Write as _;
        let mut bytes = product.object.write().map_err(|err| err.to_string())?;
        rustle_link_stack_sizes(&mut bytes).map_err(|err| err.to_string())?;
        file.write_all(&bytes).map_err(|err| err.to_string())?;
    } else if let Err(err) = product.object.write_stream(&mut file) {""")
anchor = "fn emit_module("
replace(driver, anchor, Path(__file__).with_suffix(".rs").read_text() + "\n" + anchor)
replace(driver, "            (1024, 'T'),", "            (128, 'o'),\n            (1024, 'T'),")
anchor = "        if flags.contains('M') {"
replace(driver, anchor, """        if flags.contains('o') {
            write!(out, ",{prefix}{}", hdr.sh_link(endian))?;
        }
""" + anchor)
