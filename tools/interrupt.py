"""Lower x86-64 Linux interrupt entries to a separate CLIF body."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/abi/mod.rs"
source = path.read_text()


def replace(anchor, replacement):
    global source
    if source.count(anchor) != 1:
        raise SystemExit("Unexpected interrupt ABI lowering anchor")
    source = source.replace(anchor, replacement)


# Naked definitions are emitted separately by rustc_codegen_ssa. Cranelift
# predeclares their symbols before checking the naked attribute, and its
# import path also needs a function ID to emit address relocations.
replace("""    clif_sig_from_fn_abi(
        tcx,
        default_call_conv,
        FullyMonomorphizedLayoutCx(tcx).fn_abi_of_instance(inst, ty::List::empty()),
    )""", """    let abi = FullyMonomorphizedLayoutCx(tcx).fn_abi_of_instance(inst, ty::List::empty());
    if abi.conv == CanonAbi::Interrupt(rustc_abi::InterruptKind::X86)
        && tcx.sess.target.arch == Arch::X86_64
        && tcx.sess.target.os == rustc_target::spec::Os::Linux
    {
        if let InstanceKind::Item(id) = inst.def
            && (tcx.is_foreign_item(id)
                || tcx.codegen_instance_attrs(inst.def).flags.contains(CodegenFnAttrFlags::NAKED))
        {
            // Only a symbol identity. No CLIF body or call uses this signature.
            return Signature::new(default_call_conv);
        }
        // The public symbol has no callable Rust ABI. The private body
        // receives a pointer to the hardware frame and optional error word.
        // pass_mode::cvalue_for_param already consumes OnStack as a pointer.
        let mut sig = Signature::new(CallConv::SystemV);
        sig.params.extend(abi.args.iter().map(|_| AbiParam::new(types::I64)));
        return sig;
    }
    clif_sig_from_fn_abi(tcx, default_call_conv, abi)""")

# Rust already rejects calls to entry-point ABIs. Keep the backend
# fail-closed for calls from compiler-generated or custom MIR as well.
anchor = "    let is_cold = if fn_sig.abi() == ExternAbi::RustCold {"
replace(anchor, """    if fn_sig.abi() == ExternAbi::X86Interrupt {
        fx.tcx.dcx().span_fatal(source_info.span, "x86-interrupt handlers cannot be called");
    }

""" + anchor)

# Use the normal split-entry machinery for linkage, address constants, ELF
# visibility and sections. Naked handlers stay entirely user-defined.
anchor = "    if !adapted_register(&abi.ret) && !abi.args.iter().any(adapted_register) {"
replace(anchor, """    if abi.conv == CanonAbi::Interrupt(rustc_abi::InterruptKind::X86) {
        if tcx.codegen_instance_attrs(instance.def).flags.contains(CodegenFnAttrFlags::NAKED) {
            return None;
        }
        let mut hash = DefaultHasher::new();
        tcx.symbol_name(instance).name.hash(&mut hash);
        return Some(format!("__rustle_interrupt_{:016x}", hash.finish()));
    }
""" + anchor)
anchor = "    let mut setup = String::new();"
replace(anchor, """    if abi.conv == CanonAbi::Interrupt(rustc_abi::InterruptKind::X86) {
        rustle_check_interrupt(tcx, instance, abi);
        let (prefix, entry) = entry_pad.map(|pad| pad.assembly(body)).unwrap_or_default();
        let section = tcx.codegen_instance_attrs(instance.def).link_section
            .map(|name| format!("{:?}", name.as_str()))
            .unwrap_or_else(|| format!(".text.{body}.entry"));
        let handler = rustle_interrupt_entry(body, abi.args.len() == 2, &entry, tcx.sess.must_emit_unwind_tables());
        return format!(
            "\\n.pushsection {section},\\\"ax\\\",@progbits\\n{visibility}\\n.type {name},@function\\n\\
             {prefix}{name}:\\n.att_syntax prefix\\n{handler}\\n\\
             .size {name}, .-{name}\\n.popsection\\n"
        );
    }
""" + anchor)

source += r'''
fn rustle_check_interrupt<'tcx>(
    tcx: TyCtxt<'tcx>,
    instance: Instance<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
) {
    use rustc_session::config::InstrumentMcount;
    use rustc_target::callconv::IndirectMode;
    use rustc_target::spec::PanicStrategy;

    let sess = tcx.sess;
    let span = tcx.def_span(instance.def_id());
    if sess.opts.target_triple.to_string() != "x86_64-unknown-linux-gnu"
        || sess.opts.cg.no_redzone != Some(true)
        || sess.panic_strategy() != PanicStrategy::Abort
    {
        tcx.dcx().span_fatal(
            span,
            "ordinary x86-interrupt handlers require x86_64-unknown-linux-gnu, -Cno-redzone=yes and -Cpanic=abort",
        );
    }
    // FXSAVE64 covers legacy x87, MMX, MXCSR and XMM0..15 only. Do not
    // claim preservation of upper vector lanes or other extended state.
    if !matches!(sess.opts.cg.target_cpu.as_deref(), None | Some("generic" | "x86-64"))
        || !sess.opts.cg.target_feature.is_empty()
        || !tcx.codegen_instance_attrs(instance.def).target_features.is_empty()
    {
        tcx.dcx().span_fatal(span, "x86-interrupt requires the baseline ISA without target features");
    }
    // The interrupt wrapper cannot run userspace callbacks or XRay
    // sleds. Match the function-level opt-out used by all three paths.
    let instrument = !matches!(
        tcx.codegen_instance_attrs(instance.def).instrument_fn,
        Some(rustc_attr_ir::InstrumentFnAttr::Off)
    );
    if instrument
        && (sess.opts.unstable_opts.instrument_mcount != InstrumentMcount::Disabled
            || sess.opts.unstable_opts.instrument_xray.as_ref().is_some_and(|x| !x.never)
            || sess.config.contains(&(rustc_span::Symbol::intern("rustle_native_trace"), None)))
    {
        tcx.dcx().span_fatal(
            span,
            "x86-interrupt does not support entry instrumentation, disable it on this handler with instrument_fn",
        );
    }
    let frame_ok = abi.args.first().is_some_and(|arg| {
        matches!(arg.mode, PassMode::Indirect { mode: IndirectMode::OnStack, .. })
            && (1..=40).contains(&arg.layout.size.bytes())
            && arg.layout.align.bytes() <= 8
    });
    let error_ok = abi.args.get(1).is_none_or(|arg| {
        // The error word goes straight from the hardware slot to RSI.
        // Accept signed words and transparent integer wrappers only when
        // every bit pattern is valid, including the zero error code.
        let integer = match arg.layout.ty.kind() {
            ty::Int(_) | ty::Uint(_) => true,
            ty::Adt(def, _) => def.is_struct() && def.repr().transparent(),
            _ => false,
        };
        integer && matches!(arg.mode, PassMode::Direct(_))
            && matches!(
                arg.layout.backend_repr,
                rustc_abi::BackendRepr::Scalar(rustc_abi::Scalar::Initialized {
                    value: rustc_abi::Primitive::Int(rustc_abi::Integer::I64, _),
                    valid_range,
                }) if valid_range.is_full_for(arg.layout.size)
            )
    });
    if !frame_ok || !error_ok || abi.args.len() > 2 || !matches!(abi.ret.mode, PassMode::Ignore) {
        tcx.dcx().span_fatal(
            span,
            "x86-interrupt requires a 1..=40 byte frame aligned to at most 8 and an optional u64, i64, usize, isize or transparent full-range 64-bit integer error code",
        );
    }
}

fn rustle_interrupt_entry(body: &str, error: bool, entry: &str, cfi: bool) -> String {
    // RBP anchors the original frame while RSP is aligned for FXSAVE64
    // and the SysV call. The interrupted machine has no caller-saved GPRs.
    let registers = [
        "rax", "rbx", "rcx", "rdx", "rsi", "rdi", "r8", "r9",
        "r10", "r11", "r12", "r13", "r14", "r15", "rbp",
    ];
    let mut asm = String::new();
    let mut cfa = if error { 48 } else { 40 };
    if cfi {
        // Use the end of the hardware frame as the stable CFA. The actual
        // interrupted RSP is stored in that frame even on a stack switch.
        asm += &format!(".cfi_startproc\n.cfi_signal_frame\n.cfi_def_cfa %rsp, {cfa}\n");
        asm += ".cfi_offset %rip, -40\n.cfi_offset %rsp, -16\n";
    }
    asm += entry;
    for reg in registers {
        asm += &format!("pushq %{reg}\n");
        if cfi {
            cfa += 8;
            asm += &format!(".cfi_adjust_cfa_offset 8\n.cfi_offset %{reg}, -{cfa}\n");
        }
    }
    asm += "movq %rsp, %rbp\n";
    if cfi {
        asm += ".cfi_def_cfa_register %rbp\n";
    }
    asm += "andq $-16, %rsp\nsubq $528, %rsp\n\
            fxsave64 (%rsp)\nfninit\nmovl $0x1f80, 512(%rsp)\nldmxcsr 512(%rsp)\ncld\n";
    let saved = 8 * registers.len();
    if error {
        asm += &format!("movq {saved}(%rbp), %rsi\n");
    }
    let frame = saved + if error { 8 } else { 0 };
    asm += &format!("leaq {frame}(%rbp), %rdi\ncall {body}\n");
    asm += "fxrstor64 (%rsp)\nmovq %rbp, %rsp\n";
    if cfi {
        asm += ".cfi_def_cfa_register %rsp\n";
    }
    for reg in registers.into_iter().rev() {
        asm += &format!("popq %{reg}\n");
        if cfi {
            asm += &format!(".cfi_adjust_cfa_offset -8\n.cfi_same_value %{reg}\n");
        }
    }
    if error {
        asm += "addq $8, %rsp\n";
        if cfi {
            asm += ".cfi_adjust_cfa_offset -8\n";
        }
    }
    asm += "iretq\n";
    if cfi {
        asm += ".cfi_endproc\n";
    }
    asm
}
'''
path.write_text(source)
