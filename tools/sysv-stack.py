"""Restore SysV AMD64 stack argument alignment and register availability."""
from pathlib import Path
import sys

source = Path(sys.argv[1]) / "src/abi/mod.rs"
text = source.read_text()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected Cranelift SysV ABI lowering near {old[:64]!r}")
    text = text.replace(old, new)


replace("""    let fn_abi = if let Some(instance) = instance {
        FullyMonomorphizedLayoutCx(fx.tcx).fn_abi_of_instance(instance, extra_args)
    } else {
        FullyMonomorphizedLayoutCx(fx.tcx).fn_abi_of_fn_ptr(fn_sig, extra_args)
    };""", """    let classify = |extras| {
        let cx = FullyMonomorphizedLayoutCx(fx.tcx);
        if let Some(instance) = instance {
            cx.fn_abi_of_instance(instance, extras)
        } else {
            cx.fn_abi_of_fn_ptr(fn_sig, extras)
        }
    };
    let fn_abi = classify(extra_args);
    let fixed = fn_abi.fixed_count as usize;
    let mut adjusted;
    let fn_abi = if fn_abi.c_variadic
        && fx.tcx.sess.target.arch == Arch::X86_64
        && (fx.tcx.sess.target.os == rustc_target::spec::Os::Linux
            || (rustle_local_sysv(fx.tcx) && !fx.tcx.sess.target.is_like_darwin))
        && fx.pointer_type == types::I64
        && matches!(fn_abi.conv, CanonAbi::C | CanonAbi::X86(X86Call::SysV64))
        && fn_abi.args[fixed..].iter().any(|arg| arg.layout.size.bytes() > 16 && adapted_register(arg))
    {
        // rustc budgets a vector register for each unnamed wide vector.
        // SysV puts those on the stack. Leaving the budget reduced can
        // incorrectly force a later mixed SSE/integer aggregate to memory.
        // Reclassify only the arguments that can consume registers. Keep
        // the original wide arguments in place for rustle_stack_fixes.
        let stack_only = |arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>| {
            arg.layout.size.bytes() > 16 && (adapted_register(arg) || matches!(
                arg.mode,
                PassMode::Indirect { mode: rustc_target::callconv::IndirectMode::OnStack, .. }
            ))
        };
        let remaining = fx.tcx.mk_type_list_from_iter(
            fn_abi.args[fixed..].iter().filter(|arg| !stack_only(arg)).map(|arg| arg.layout.ty),
        );
        let corrected = classify(remaining);
        let mut args = corrected.args[fixed..].iter();
        adjusted = (*fn_abi).clone();
        for arg in &mut adjusted.args[fixed..] {
            if !stack_only(arg) {
                arg.clone_from(args.next().unwrap());
            }
        }
        &adjusted
    } else {
        fn_abi
    };""")

replace("let params: Vec<_> = return_ptr.into_iter().chain(inputs).collect();",
        """let mut params: Vec<_> = return_ptr.into_iter().chain(inputs).collect();
    rustle_stack_signature(tcx, fn_abi, &mut params);""")
replace("let mut block_params_iter = fx.bcx.func.dfg.block_params(start_block).to_vec().into_iter();",
        """let mut incoming = fx.bcx.func.dfg.block_params(start_block).to_vec();
    for (index, fix) in rustle_stack_fixes(fx.tcx, fx.fn_abi).0 {
        match fix {
            RustleStackFix::Pad(_) => { incoming.remove(index); }
            RustleStackFix::MemoryI128 => {
                incoming[index] = fx.bcx.ins().load(types::I128, MemFlagsData::trusted(), incoming[index], 0);
            }
        }
    }
    let mut block_params_iter = incoming.into_iter();""")
anchor = "        let func_ref = if fn_abi.c_variadic {"
replace(anchor, """        let stack_align = rustle_stack_args(fx, fn_abi, &mut call_args);
        let func_ref = if fn_abi.c_variadic || stack_align > 16 {""")
replace("adjust_call_for_c_variadic(fx, fn_abi, source_info, func_ref, &mut call_args)",
        "adjust_call_for_c_variadic(fx, fn_abi, source_info, func_ref, &mut call_args, stack_align)")
replace("""        call_args: &mut Vec<Value>,
    ) -> CallTarget {
        if fn_abi.conv != CanonAbi::C {""", """        call_args: &mut Vec<Value>,
        stack_align: u64,
    ) -> CallTarget {
        if stack_align > 16 && fx.cgu_name == rustc_span::sym::dummy_cgu_name {
            fx.tcx.dcx().span_fatal(source_info.span, "over-aligned stack arguments require AOT");
        }
        let win64 = fn_abi.conv == CanonAbi::X86(X86Call::Win64)
            || (fx.tcx.sess.target.is_like_windows && fn_abi.conv == CanonAbi::C);
        let explicit_x64 = win64 || fn_abi.conv == CanonAbi::X86(X86Call::SysV64);
        let x64_aot = fx.tcx.sess.target.arch == Arch::X86_64
            && (fx.tcx.sess.target.os == rustc_target::spec::Os::Linux
                || (rustle_local_sysv(fx.tcx)
                    && matches!(fn_abi.conv, CanonAbi::C | CanonAbi::X86(X86Call::SysV64)))
                || (fx.tcx.sess.target.is_like_windows && win64))
            && fx.pointer_type == types::I64
            && fx.cgu_name != rustc_span::sym::dummy_cgu_name;
        if fn_abi.c_variadic && fn_abi.conv != CanonAbi::C && !(explicit_x64 && x64_aot) {""")
anchor = "        // Cranelift 0.137 has no variadic call instruction."
replace(anchor, "        rustle_stack_signature(fx.tcx, fn_abi, &mut abi_params);\n" + anchor)
replace("""            let name = format!("__rustle_varargs_{:016x}", hash.finish());""",
        """            let name = format!("__rustle_varargs_{:016x}", hash.finish());
            // Cover the full symbol, including Win64 mirrors and leaf jumps.
            // A returning adapter also needs a frame across unwinding calls.
            let cfi = fx.tcx.sess.must_emit_unwind_tables()
                || (fn_abi.can_unwind && (stack_align > 16 || wide.result != 0));
            let (start, end) = rustle_cfi_bounds(cfi);
            let transfer = rustle_stack_transfer(&name, &operand, xmm, stack, stack_align);""")
replace(r"""                 movl ${xmm}, %eax\n\
                 jmp *{operand}""", "                 {transfer}\\n{end}")
replace(r"                 {name}:\n.att_syntax prefix\n",
        r"                 {name}:\n.att_syntax prefix\n{start}\n")
replace("""                } else if ty == types::F32 || ty == types::F64 {
                    if xmm < 8 {
                        xmm += 1;
                    } else {
                        stack += 8;
                    }""", """                } else if ty.is_float() || ty.is_vector() {
                    if xmm < 8 {
                        xmm += 1;
                    } else {
                        let size = u64::from(ty.bytes().max(8));
                        stack = stack.next_multiple_of(size) + size;
                    }""")
text += "\n" + Path(__file__).with_suffix(".rs").read_text()

# Wide SysV register adapters.
replace("Signature { params, returns, call_conv }",
        """if returns.iter().any(|param| param.value_type.is_vector() && param.value_type.bytes() > 16) && !adapted_register(&fn_abi.ret) {
        tcx.dcx().fatal("unsupported wide SIMD aggregate return");
    }
    let returns = if adapted_register(&fn_abi.ret) { vec![] } else { returns };
    Signature { params, returns, call_conv }""")
replace("for (index, fix) in rustle_stack_fixes(fx.tcx, fx.fn_abi).0 {",
        """if adapted_register(&fx.fn_abi.ret) {
        let slot = incoming.remove(fixed_count - 1);
        let ptr = fx.bcx.ins().load(types::I64, MemFlagsData::trusted(), slot, 0);
        incoming.insert(0, ptr);
    }
    let first = usize::from(adapted_register(&fx.fn_abi.ret));
    for (index, fix) in rustle_stack_fixes(fx.tcx, fx.fn_abi).0 {
        let index = index + first;""")
replace("RustleStackFix::Pad(_) => { incoming.remove(index); }",
        """RustleStackFix::Pad(_) | RustleStackFix::SkipWord | RustleStackFix::SkipV => {
                incoming.remove(index);
            }
            RustleStackFix::FloatBits(ty) => {
                incoming[index] = codegen_bitcast(fx, ty, incoming[index]);
            }
            RustleStackFix::ZMoveFp(from) => {
                let value = incoming.remove(index);
                incoming.insert(from, value);
            }
            RustleStackFix::ZShort => {
                let slot = fx.create_stack_slot(16, 16);
                slot.store(fx, incoming[index], MemFlagsData::trusted());
                let zero = fx.bcx.ins().iconst(types::I64, 0);
                slot.offset_i64(fx, 8).store(fx, zero, MemFlagsData::trusted());
                incoming[index] = slot.load(fx, types::I8X16, MemFlagsData::trusted());
            }
            RustleStackFix::StackWord(ty @ (types::F16 | types::F32)) => {
                let word = codegen_bitcast(fx, types::I64, incoming[index]);
                let narrow = if ty == types::F16 { types::I16 } else { types::I32 };
                let bits = fx.bcx.ins().ireduce(narrow, word);
                incoming[index] = codegen_bitcast(fx, ty, bits);
            }
            RustleStackFix::StackWord(ty) => {
                incoming[index] = fx.bcx.ins().ireduce(ty, incoming[index]);
            }
            RustleStackFix::PackFields(count, ty) => {
                let slot = fx.create_stack_slot(8, 8);
                slot.store(fx, incoming.remove(index), MemFlagsData::trusted());
                for i in 0..count {
                    let field = slot.offset_i64(fx, i as i64 * i64::from(ty.bytes()));
                    incoming.insert(index + i, field.load(fx, ty, MemFlagsData::trusted()));
                }
            }
            RustleStackFix::DarwinWideMember | RustleStackFix::DarwinHalf { .. } => unreachable!("only unnamed Darwin arguments"),
            RustleStackFix::PackF32 => {
                let bits = codegen_bitcast(fx, types::I64, incoming[index]);
                let shift = fx.bcx.ins().iconst(types::I32, 32);
                let high = fx.bcx.ins().ushr(bits, shift);
                let lo = fx.bcx.ins().ireduce(types::I32, bits);
                let hi = fx.bcx.ins().ireduce(types::I32, high);
                incoming[index] = codegen_bitcast(fx, types::F32, lo);
                incoming.insert(index + 1, codegen_bitcast(fx, types::F32, hi));
            }
            RustleStackFix::WideStack(_) => {}
            RustleStackFix::Wide => incoming[index] = codegen_bitcast(fx, types::I64, incoming[index]),""")
replace("let stack_align = rustle_stack_args(fx, fn_abi, &mut call_args);",
        """if adapted_register(&fn_abi.ret) {
            let ptr = call_args.remove(0);
            let slot = fx.create_stack_slot(8, 8);
            slot.store(fx, ptr, MemFlagsData::trusted());
            call_args.push(slot.get_addr(fx));
        }
        let (stack_align, wide) = rustle_stack_args(fx, fn_abi, &mut call_args);""")
replace("fn_abi.c_variadic || stack_align > 16", "fn_abi.c_variadic || stack_align > 16 || wide.needed()")
replace("&mut call_args, stack_align)", "&mut call_args, stack_align, &wide)")
replace("stack_align: u64,\n    ) -> CallTarget {\n        if stack_align > 16",
        "stack_align: u64,\n        wide: &WideAbi,\n    ) -> CallTarget {\n        if (stack_align > 16 || wide.needed())")
replace("xmm, stack, stack_align);", "xmm, stack, stack_align, wide, cfi);")
source.write_text(text + "\n" + Path(__file__).with_name("sysv-vector.rs").read_text())

src = source.parent.parent
source = src / "abi/pass_mode.rs"
text = source.read_text()
anchor = "        match self.mode {\n            PassMode::Ignore => smallvec![],"
replace(anchor, """        if super::x87_register(self) {
            return smallvec![AbiParam::special(types::I64, ArgumentPurpose::StructArgument(16))];
        }
""" + anchor)
anchor = "        match self.mode {\n            PassMode::Ignore => (None, vec![]),"
replace(anchor, """        if super::x87_register(self) {
            return (None, vec![]);
        }
""" + anchor)
anchor = "pub(super) fn to_casted_value<'tcx>("
replace(anchor, """// A SysV register or stack word can extend past an odd-sized value.
// Copy only the live source bytes and initialize the additional bytes
// in the destination. The original backing storage need not be padded.
fn rustle_padded_arg<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>, arg: CValue<'tcx>, size: u64,
) -> Pointer {
    let layout = arg.layout();
    let align = layout.align.bytes();
    let slot = fx.create_stack_slot(
        u32::try_from(size.next_multiple_of(align)).unwrap(), align as u32,
    );
    CPlace::for_ptr(slot, layout).write_cvalue(fx, arg);
    let zero = fx.bcx.ins().iconst(types::I8, 0);
    for offset in layout.size.bytes()..size {
        slot.offset_i64(fx, offset as i64).store(fx, zero, MemFlagsData::trusted());
    }
    slot
}

""" + anchor)
replace("""    let (ptr, meta) = arg.force_stack(fx);
    assert!(meta.is_none());
    cast_target_to_abi_params(cast)
        .into_iter()""", """    let params = cast_target_to_abi_params(cast);
    let size = params.iter().map(|(offset, param)| {
        offset.bytes() + u64::from(param.value_type.bytes())
    }).max().unwrap_or(0);
    let ptr = if size > arg.layout().size.bytes() {
        rustle_padded_arg(fx, arg, size)
    } else {
        let (ptr, meta) = arg.force_stack(fx);
        assert!(meta.is_none());
        ptr
    };
    params.into_iter()""")
anchor = "    assert_assignable(fx, arg.layout().ty, arg_abi.layout.ty, 16);"
replace(anchor, anchor + """
    // CLIF's by-value stack copy reads a whole number of machine words.
    // Packed aggregates can end partway through the final word. Allocate
    // that word here instead of reading past the argument's storage.
    if matches!(arg_abi.mode, PassMode::Indirect { mode: IndirectMode::OnStack, .. })
        && fx.tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
        && fx.pointer_type == types::I64
        && arg_abi.layout.size.bytes() % 8 != 0
    {
        let size = arg_abi.layout.size.bytes().next_multiple_of(8);
        let slot = rustle_padded_arg(fx, arg, size);
        return smallvec![slot.get_addr(fx)];
    }""")
replace("PassMode::Direct(_) => smallvec![arg.load_scalar(fx)],",
        """PassMode::Direct(_) | PassMode::Cast { .. } if super::adapted_register(arg_abi) => smallvec![arg.force_stack(fx).0.get_addr(fx)],
        PassMode::Direct(_) => smallvec![arg.load_scalar(fx)],""")
replace("    let block_params = arg_abi", """    if super::adapted_register(arg_abi) {
        let ptr = Pointer::new(block_params_iter.next().unwrap());
        return Some(ArgValue { value: CValue::by_ref(ptr, arg_abi.layout), is_underaligned_pointee: false });
    }
    let block_params = arg_abi""")
source.write_text(text)

source = src / "abi/returning.rs"
text = source.read_text()
replace("    let (ret_place, ret_param):", """    if super::adapted_register(&fx.fn_abi.ret) {
        let ptr = Pointer::new(block_params_iter.next().unwrap());
        return CPlace::for_ptr(ptr, fx.fn_abi.ret.layout);
    }
    let (ret_place, ret_param):""")
replace("    let (ret_temp_place, return_ptr)", """    if super::adapted_register(ret_arg_abi) {
        let temp = CPlace::new_stack_slot(fx, ret_arg_abi.layout);
        let ptr = temp.to_ptr().get_addr(fx);
        f(fx, Some(ptr));
        let value = temp.to_cvalue(fx);
        ret_place.write_cvalue(fx, value);
        return;
    }
    let (ret_temp_place, return_ptr)""")
replace("    match fx.fn_abi.ret.mode {", """    if super::adapted_register(&fx.fn_abi.ret) {
        fx.bcx.ins().return_(&[]);
        return;
    }
    match fx.fn_abi.ret.mode {""")
source.write_text(text)

source = src / "driver/mod.rs"
text = source.read_text()
replace("if is_naked {", "if is_naked || crate::abi::wide_body(tcx, instance).is_some() {")
source.write_text(text)

source = src / "base.rs"
text = source.read_text()
replace("let func_id = module.declare_function(&symbol_name, Linkage::Local, &sig).unwrap();",
        """let body = crate::abi::wide_body(tcx, instance);
    if body.is_some() && cgu_name == rustc_span::sym::dummy_cgu_name {
        tcx.dcx().span_fatal(mir.span, "wide vector ABI requires AOT");
    }
    let name = body.as_deref().unwrap_or(&symbol_name);
    let func_id = module.declare_function(name, Linkage::Local, &sig).unwrap();""")
source.write_text(text)

source = src / "driver/aot.rs"
text = source.read_text()
anchor = "                let codegened_function = crate::base::codegen_fn("
replace(anchor, """                if let Some(body) = crate::abi::wide_body(tcx, instance) {
                    let linkage = crate::linkage::get_clif_linkage(
                        mono_item, item_data.linkage, item_data.visibility, tcx.is_compiler_builtins(LOCAL_CRATE)
                    );
                    module.global_asm.push_str(&crate::abi::wide_entry(tcx, instance, &body, linkage));
                }
""" + anchor)
source.write_text(text)

source = src / "common.rs"
text = source.read_text()
replace('Float::F16B => bug!("f16b is not supported by the Cranelift codegen backend"),',
        """// f16b exposes raw bits and widens via its core implementation.
            // AAPCS64 soft-float and RV64 LP64 use the integer payload
            // directly. No FP operations or conversions are required.
            Float::F16B if crate::rustle_scalar_softfloat(tcx.sess) || crate::rustle_be8_soft(tcx.sess) => types::I16,
            // Keep the exact bits in a 16-bit floating-point register
            // carrier for SSE, AAPCS64 and RV64 LP64D. Do not convert to IEEE half.
            Float::F16B if tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
                || (tcx.sess.target.arch == rustc_target::spec::Arch::RiscV64
                    && tcx.sess.target.llvm_abiname == rustc_target::spec::LlvmAbi::Lp64d)
                || crate::rustle_aarch64_fp_abi(tcx.sess)
                || crate::rustle_be8(tcx.sess) => types::F16,
            Float::F16B => tcx.dcx().fatal("Cranelift does not support f16b on this target"),""")
source.write_text(text)
