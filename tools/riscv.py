"""Use rustc's RISC-V feature closure and guard LP64 integer-only codegen."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def inject(path, anchor, replacement):
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected RISC-V staging anchor in " + path.name)
    path.write_text(text.replace(anchor, replacement))


lib = src / "lib.rs"
(src / "riscv64-presets.txt").write_bytes(Path(__file__).with_name("riscv64-presets.txt").read_bytes())
anchor = "                rustle_target_features(sess, &target_features)"
inject(lib, anchor, anchor + """
            } else if sess.target.arch == Arch::RiscV64 {
                // LP64 uses only the integer register bank. The shared soft-float
                // checks reject FP/vector signatures, calls and intermediate IR.
                let soft = rustle_softfloat(sess);
                if !soft && sess.target.llvm_abiname != rustc_target::spec::LlvmAbi::Lp64d {
                    sess.dcx().fatal("Rustle RISC-V supports LP64 integers or LP64D");
                }
                let selected = sess.opts.cg.target_cpu.as_deref().unwrap_or("generic-rv64");
                let cpu = if selected == "native" { "" } else {
                    include_str!("riscv64-presets.txt").lines().find_map(|line| {
                        let (names, flags) = line.split_once(": ")?;
                        names.split_ascii_whitespace().any(|name| name == selected).then_some(flags)
                    }).unwrap_or_else(|| sess.dcx().fatal(format!("unsupported RV64 target CPU {selected}")))
                };
                let features = rustc_codegen_ssa::target_features::internal_target_features::<0>(
                    sess,
                    |_| Default::default(),
                    |name| {
                        for flag in sess.target.features.split(',').rev() {
                            if flag.strip_prefix('+') == Some(name) { return true; }
                            if flag.strip_prefix('-') == Some(name) { return false; }
                        }
                        cpu.split_ascii_whitespace().any(|f| f == name)
                    },
                );
                let required: &[&str] = if soft { &["m"] } else { &["m", "a", "f", "d"] };
                for &name in required {
                    if !features.contains(&Symbol::intern(name)) {
                        sess.dcx().fatal(format!("Rustle RV64G requires target feature {name}"));
                    }
                }
                features""")
anchor = "    match isa_builder.finish(flags) {"
inject(lib, anchor, """
    if sess.target.arch == Arch::RiscV64 {
        // C implies Zca and, with D, compressed floating-point loads/stores.
        // Disabling C alone can leave the Zca integer subset enabled.
        for &rust in RUSTLE_RV64_FLAGS {
            let flag = &format!("has_{}", if rust == "c" { "zcd" } else { rust });
            let enabled = sess.internal_target_features.contains(&Symbol::intern(rust))
                && !(rust == "c" && rustle_softfloat(sess));
            isa_builder.set(flag, if enabled { "true" } else { "false" }).unwrap();
        }
    }
""" + anchor)

# Keep the ABI separate from ISA extensions. A CPU with D may still use LP64.
inject(src / "driver/aot.rs", "    module.rustle_large = large;", """
    module.rustle_large = large;
    module.rv64_lp64 = tcx.sess.target.arch == rustc_target::spec::Arch::RiscV64
        && crate::rustle_softfloat(tcx.sess);""")
inject(src / "unwind_module.rs", "    gnu_retain: bool,", """    gnu_retain: bool,
    pub(crate) rv64_lp64: bool,""")
inject(src / "unwind_module.rs", "gnu_retain: false,", "gnu_retain: false, rv64_lp64: false,")
anchor = "        let mut product = self.module.finish();"
inject(src / "unwind_module.rs", anchor, """
        // cranelift-object requires both Zca and Zcd to mark RVC, but Zca
        // alone already emits 16-bit instructions. Preserve all ABI flags.
        let rvc = matches!(self.module.isa().triple().architecture,
            target_lexicon::Architecture::Riscv64(_))
            && self.module.isa().isa_flags().iter()
                .any(|f| f.name == "has_zca" && f.as_bool() == Some(true));
""" + anchor + """
        if self.rv64_lp64 && let cranelift_object::object::FileFlags::Elf { e_flags, .. } = &mut product.object.flags {
            e_flags.0 &= !cranelift_object::object::elf::EF_RISCV_FLOAT_ABI;
        }
        if rvc && let cranelift_object::object::FileFlags::Elf { e_flags, .. } = &mut product.object.flags {
            *e_flags |= cranelift_object::object::elf::EF_RISCV_RVC;
        }""")

anchor = "    let preserve_frame_pointer = sess.target.arch == rustc_target::spec::Arch::X86_64"
inject(lib, anchor, anchor + "\n        || sess.target.arch == Arch::RiscV64")
anchor = "    let func_id = module.declare_function(name, Linkage::Local, &sig).unwrap();"
inject(src / "base.rs", anchor, anchor + """
    let func_id = if tcx.sess.target.arch == rustc_target::spec::Arch::RiscV64
        && FullyMonomorphizedLayoutCx(tcx).fn_abi_of_instance(instance, ty::List::empty()).c_variadic
    {
        if cgu_name == rustc_span::sym::dummy_cgu_name {
            tcx.dcx().span_fatal(mir.span, "RV64 variadic functions require AOT");
        }
        crate::abi::rustle_rv64_entry(tcx, module, func_id, &sig)
    } else { func_id };""")
with (src / "abi/mod.rs").open("a") as out:
    out.write("\n" + Path(__file__).with_name("riscv64-va-list.rs").read_text())

anchor = "fn prepare_va_list(fx: &mut FunctionCx<'_, '_, '_>) -> (usize, usize, bool) {"
inject(src / "abi/mod.rs", anchor, anchor + """
    if fx.tcx.sess.target.arch == Arch::RiscV64 && fx.fn_abi.conv == CanonAbi::C {
        let words = rustle_rv64_words(fx.tcx, &fx.bcx.func.signature);
        return (words.min(8), words.saturating_sub(8) * 8, false);
    }""")
anchor = "    // SysV's save area contains six 8-byte GPR slots and eight 16-byte"
inject(src / "abi/mod.rs", anchor, """
    if fx.tcx.sess.target.arch == Arch::RiscV64 {
        assert_eq!(place.layout().size.bytes(), 8);
        let base = place.to_ptr().get_addr(fx);
        let frame = fx.bcx.ins().get_frame_pointer(types::I64);
        // The frame record is 16 bytes below entry sp. If all GP slots
        // are used, there is no adapter and fp counts named stack bytes.
        let offset = if gp < 8 { 16 + gp * 8 } else { fp };
        let cursor = fx.bcx.ins().iadd_imm_u(frame, 16 + offset as i64);
        fx.bcx.ins().store(MemFlagsData::trusted(), cursor, base, 0);
        return;
    }
""" + anchor)

# RV64IM exposes target_has_atomic_load_store through XLEN. Cranelift
# emits ordinary aligned scalar accesses plus FENCE. Only compare-exchange
# and read-modify-write need A, including direct intrinsic requests.
anchor = "    fx.bcx.seal_all_blocks();"
inject(src / "base.rs", anchor, anchor + """
    if tcx.sess.target.arch == rustc_target::spec::Arch::RiscV64
        && !tcx.sess.internal_target_features.contains(&rustc_span::Symbol::intern("a")) {
        use cranelift_codegen::ir::Opcode;
        let func = &fx.bcx.func;
        for block in func.layout.blocks() {
            for inst in func.layout.block_insts(block) {
                if matches!(func.dfg.insts[inst].opcode(), Opcode::AtomicRmw | Opcode::AtomicCas) {
                    tcx.dcx().fatal("Rustle RV64 atomic instructions require target feature a");
                }
            }
        }
    }""")

# These target-specific LLVM names are how the pinned core::arch exposes
# RV64 scalar operations. Emit their native leaf instructions on Linux with glibc or musl.
llvm = src / "intrinsics/llvm.rs"
anchor = "    match intrinsic {"
inject(llvm, anchor, anchor + """
        "llvm.riscv.orc.b.i64" | "llvm.riscv.clmul.i64" | "llvm.riscv.clmulh.i64"
        | "llvm.riscv.clmulr.i64" | "llvm.riscv.xperm4.i64" | "llvm.riscv.xperm8.i64"
        | "llvm.riscv.aes64es" | "llvm.riscv.aes64esm" | "llvm.riscv.aes64ds"
        | "llvm.riscv.aes64dsm" | "llvm.riscv.aes64im" | "llvm.riscv.sha256sig0"
        | "llvm.riscv.sha256sig1" | "llvm.riscv.sha256sum0" | "llvm.riscv.sha256sum1"
        | "llvm.riscv.sha512sig0" | "llvm.riscv.sha512sig1" | "llvm.riscv.sha512sum0"
        | "llvm.riscv.sha512sum1" | "llvm.riscv.sm3p0" | "llvm.riscv.sm3p1"
        | "llvm.riscv.sm4ed" | "llvm.riscv.sm4ks"
            if crate::rustle_linux_rv64(&fx.tcx.sess.opts.target_triple.to_string()) =>
        {
            rustle_rv64_scalar(fx, intrinsic, args, ret, span);
        }""")
with llvm.open("a") as out:
    out.write("\n" + Path(__file__).with_name("riscv64-zb.rs").read_text())

# The stdarch SM4 selector is a u8 const generic cast to an i32. At O0
# MIR still carries this widening cast in a temporary. Preserve the
# source signedness when recovering integer immediates.
anchor = "                                            Ordering::Greater => return None,"
inject(src / "constant.rs", anchor, """                                            Ordering::Greater => {
                                                let source = fx.monomorphize(operand.ty(fx.mir, fx.tcx));
                                                let value = match source.kind() {
                                                    ty::Uint(_) => scalar_int.to_uint(scalar_int.size()),
                                                    ty::Int(_) => scalar_int.to_int(scalar_int.size()) as u128,
                                                    _ => return None,
                                                };
                                                let size = fx.layout_of(*ty).size;
                                                ScalarInt::try_from_uint(size.truncate(value), size)?
                                            },""")
