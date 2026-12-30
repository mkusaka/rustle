"""Move oversized x86-64 array locals into a probed caller frame."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"
abi = src / "abi/mod.rs"
base = src / "base.rs"


def replace(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected large stack anchor in {path.name}")
    path.write_text(text.replace(old, new))


# Predeclaration, assembly wrappers and CLIF lowering must agree on one
# plan. Keep only the exceptional entries, local to the current CGU. No
# rustc query results or Instance keys survive into another compilation.
driver = src / "driver/mod.rs"
aot = src / "driver/aot.rs"
jit = src / "driver/jit.rs"
replace(driver, """    mono_items: &[(MonoItem<'tcx>, MonoItemData)],
) {""", """    mono_items: &[(MonoItem<'tcx>, MonoItemData)],
) -> rustc_data_structures::fx::FxHashMap<Instance<'tcx>, crate::abi::RustleEntry> {
    let mut entries = rustc_data_structures::fx::FxHashMap::default();""")
replace(driver, "if is_naked || crate::abi::wide_body(tcx, instance).is_some() {",
        "if is_naked {")
anchor = "                    module.declare_function(name, linkage, &sig).unwrap();"
replace(driver, anchor, """                    if let Some(entry) = crate::abi::rustle_entry(tcx, instance) {
                        entries.insert(instance, entry);
                        continue;
                    }
""" + anchor)
replace(driver, """    });
}

struct MeasuremeProfiler""", """    });
    entries
}

struct MeasuremeProfiler""")
replace(aot, "    super::predefine_mono_items(tcx, &mut module.module, &mono_items);",
        "    let rustle_entries = super::predefine_mono_items(tcx, &mut module.module, &mono_items);")
replace(aot, "let wide = crate::abi::wide_body(tcx, instance);",
        "let wide = rustle_entries.get(&instance);")
replace(aot, "let symbol = wide.as_deref().unwrap_or_else(",
        "let symbol = wide.map(|entry| entry.body.as_str()).unwrap_or_else(")
replace(aot, "if let Some(body) = wide {", """if let Some(entry) = wide
                    && entry.body.starts_with("__rustle_winvec_")
                {
                    let linkage = crate::linkage::get_clif_linkage(
                        mono_item, item_data.linkage, item_data.visibility, tcx.is_compiler_builtins(LOCAL_CRATE)
                    );
                    crate::abi::win64_vector_entry(tcx, instance, entry, linkage, &mut module.module);
                } else if let Some(entry) = wide {""")
for pad in ("entry_pad.take()", "untraced"):
    replace(aot, f"crate::abi::wide_entry(tcx, instance, &body, linkage, {pad})",
            f"crate::abi::wide_entry(tcx, instance, entry, linkage, {pad})")
replace(aot, "                    Function::new(),\n                    &mut module.module,",
        "                    wide,\n                    Function::new(),\n                    &mut module.module,")
# JIT codegen is deferred. Keep the existing rejection for split entries.
replace(jit, "            cached_func,\n            module,",
        "            crate::abi::rustle_entry(tcx, instance).as_ref(),\n            cached_func,\n            module,")
replace(base, "    cached_func: Function,",
        "    rustle_entry: Option<&crate::abi::RustleEntry>,\n    cached_func: Function,")
replace(abi, "pub(crate) fn wide_body<'tcx>(tcx: TyCtxt<'tcx>, instance: Instance<'tcx>) -> Option<String> {",
        """pub(crate) type RustleSlot = (Local, u64, u64, u64);

pub(crate) struct RustleEntry {
    pub(crate) body: String,
    pub(crate) slots: Vec<RustleSlot>,
}

pub(crate) fn rustle_entry<'tcx>(tcx: TyCtxt<'tcx>, instance: Instance<'tcx>) -> Option<RustleEntry> {
    let mut slots = Vec::new();
    let body = wide_body(tcx, instance, &mut slots)?;
    Some(RustleEntry { body, slots })
}

fn wide_body<'tcx>(tcx: TyCtxt<'tcx>, instance: Instance<'tcx>, slots: &mut Vec<RustleSlot>) -> Option<String> {""")
# XRay's wide tail-transfer helper needs only the wrapper symbol. Its
# adapted vector ABI excludes large-local planning.
replace(abi, "wide_body(fx.tcx, fx.instance).unwrap_or_else(",
        "wide_body(fx.tcx, fx.instance, &mut Vec::new()).unwrap_or_else(")
replace(abi, "    body: &str,\n    linkage: Linkage,",
        "    entry: &RustleEntry,\n    linkage: Linkage,")
replace(abi, "    let (_, align, plan) = rustle_stack_fixes(tcx, abi);",
        "    let body = entry.body.as_str();\n    let (_, align, plan) = rustle_stack_fixes(tcx, abi);")
replace(base, "codegen_fn_body(&mut fx, start_block, profile)",
        "codegen_fn_body(&mut fx, start_block, profile, stack_slots)")
replace(base, "start_block: Block, profile: &NativeProfile) {",
        "start_block: Block, profile: &NativeProfile, stack_slots: &[crate::abi::RustleSlot]) {")
replace(base, "crate::abi::codegen_fn_prelude(fx, start_block)",
        "crate::abi::codegen_fn_prelude(fx, start_block, stack_slots)")
replace(abi, "fn codegen_fn_prelude<'tcx>(fx: &mut FunctionCx<'_, '_, 'tcx>, start_block: Block) {",
        "fn codegen_fn_prelude<'tcx>(fx: &mut FunctionCx<'_, '_, 'tcx>, start_block: Block, stack_slots: &[RustleSlot]) {")


anchor = "    if !adapted_register(&abi.ret) && !abi.args.iter().any(adapted_register) {"
replace(abi, anchor, """    if rustle_big_byval(tcx, abi).is_some() && !tcx.codegen_instance_attrs(instance.def).flags.contains(CodegenFnAttrFlags::NAKED) {
        let mut hash = DefaultHasher::new();
        tcx.symbol_name(instance).name.hash(&mut hash);
        return Some(format!("__rustle_byval_{:016x}", hash.finish()));
    }
    if !abi.args.iter().any(adapted_register)
        && !adapted_register(&abi.ret) && abi.ret.layout.is_sized()
        && !abi.c_variadic && !instance.def.requires_caller_location(tcx)
        && matches!(abi.conv, CanonAbi::Rust | CanonAbi::C | CanonAbi::X86(X86Call::SysV64))
        && tcx.sess.opts.target_triple.to_string() == "x86_64-unknown-linux-gnu"
        && matches!(instance.def, ty::InstanceKind::Item(_))
        && !tcx.codegen_instance_attrs(instance.def).flags.contains(CodegenFnAttrFlags::NAKED)
        && {
            *slots = rustle_big_arrays(tcx, instance);
            !slots.is_empty() && rustle_big_frame_args(tcx, abi).is_some()
        }
    {
        let mut hash = DefaultHasher::new();
        tcx.symbol_name(instance).name.hash(&mut hash);
        return Some(format!("__rustle_stack_{:016x}", hash.finish()));
    }
""" + anchor)
anchor = "    let frame = rustle_frame(body, plan.stack, align.max(64), offset, cfi);"
replace(abi, anchor, """    let frame = if body.starts_with("__rustle_byval_") {
        let (_, slot, count) = rustle_big_byval(tcx, abi).unwrap();
        let regs = RUSTLE_BYVAL_REGS;
        for i in (slot..count).rev() {
            setup += &format!("movq {}, {}\\n", regs[i], regs[i + 1]);
        }
        setup += &format!("leaq 16(%rbp), {}", regs[slot]);
        rustle_frame(body, 0, 16, 0, cfi)
    } else if body.starts_with("__rustle_stack_") {
        let (_, _, bytes, alignment) = *entry.slots.last().unwrap();
        let (count, spill) = rustle_big_frame_args(tcx, abi).unwrap();
        let alignment = alignment.max(align).max(16);
        // Stack arguments occupy their original offsets. The new pointer
        // either fits in a register or follows the last SysV eightbyte.
        let reg = ["%rdi", "%rsi", "%rdx", "%rcx", "%r8", "%r9"].get(count);
        let start = (spill + if reg.is_some() { 0 } else { 8 }).next_multiple_of(alignment);
        let total = bytes.checked_add(start).filter(|n| *n <= i64::MAX as u64)
            .unwrap_or_else(|| tcx.dcx().fatal("oversized stack frame"));
        if let Some(reg) = reg {
            if start == 0 { setup += &format!("movq %rsp, {reg}"); }
            else { setup += &format!("leaq {start}(%rsp), {reg}"); }
        } else {
            setup += &format!("leaq {start}(%rsp), %rax\\nmovq %rax, {spill}(%rsp)");
        }
        rustle_frame(body, spill, alignment, total, cfi)
    } else {
        rustle_frame(body, plan.stack, align.max(64), offset, cfi)
    };""")
# Displacements in LEA are signed 32-bit. Trap if subtracting the frame
# would wrap the stack address before probing its pages.
replace(abi, "         leaq -{size}(%rsp), %r10", """         .if {size} > 2147483647
         movabsq ${size}, %rax
         movq %rsp, %r10
         subq %rax, %r10
         jnc .L{name}_fits
         ud2
         .L{name}_fits:
         .else
         leaq -{size}(%rsp), %r10
         .endif""")
anchor = "    let body = crate::abi::wide_body(tcx, instance);"
replace(base, anchor, """    let body = rustle_entry.map(|entry| entry.body.as_str());
    let stack_slots = rustle_entry.map_or(&[][..], |entry| entry.slots.as_slice());
    let mut sig = sig;
    if body.as_deref().is_some_and(|name| name.starts_with("__rustle_stack_")) {
        // The entry shim locates the CGU that declares the public Rust main.
        module.declare_function(&symbol_name, Linkage::Import, &sig).unwrap();
        sig.params.push(AbiParam::new(types::I64));
    }""")
anchor = "    let mut incoming = fx.bcx.func.dfg.block_params(start_block).to_vec();"
replace(abi, anchor, anchor + """
    let large = (!stack_slots.is_empty()).then(|| incoming.pop().unwrap());
    // vars_and_temps_iter visits the same locals in plan order.
    let mut slots = stack_slots.iter().peekable();""")
anchor = "    for local in fx.mir.vars_and_temps_iter() {"
replace(abi, anchor, anchor + """
        if let Some(ptr) = large
            && let Some(&(_, offset, _, _)) = slots.next_if(|slot| slot.0 == local)
        {
            let delta = fx.bcx.ins().iconst(types::I64, offset as i64);
            let address = fx.bcx.ins().iadd(ptr, delta);
            let layout = fx.layout_of(fx.monomorphize(fx.mir.local_decls[local].ty));
            let place = CPlace::for_ptr(Pointer::new(address), layout);
            assert_eq!(fx.local_map.push(place), local);
            continue;
        }""")
anchor = "    fx.bcx.ins().jump(*fx.block_map.get(START_BLOCK).unwrap(), &[]);"
replace(abi, anchor, '    assert!(slots.next().is_none(), "unused large stack slot");\n' + anchor)
with abi.open("a") as stream:
    stream.write("""
// The page probe only uses rax and r10. Preserve the incoming SysV
// arguments and append a private frame pointer after the last argument.
fn rustle_big_frame_args<'tcx>(tcx: TyCtxt<'tcx>, abi: &FnAbi<'tcx, Ty<'tcx>>) -> Option<(usize, u64)> {
    // Use the already classified signature so pair splitting, hidden
    // return buffers and padding before memory arguments stay in sync.
    let sig = clif_sig_from_fn_abi(tcx, CallConv::SystemV, abi);
    let (mut gp, mut fp, mut spill) = (0usize, 0usize, 0u64);
    for p in sig.params {
        let ty = p.value_type;
        if let ArgumentPurpose::StructArgument(bytes) = p.purpose {
            spill += u64::from(bytes);
        } else if ty == types::I128 {
            if gp > 4 { return None; }
            gp += 2;
        } else if ty.is_int() {
            if gp < 6 { gp += 1; } else { spill += 8; }
        } else if ty.bytes() <= 16 && (ty.is_float() || ty.is_vector()) {
            if fp < 8 {
                fp += 1;
            } else {
                let width = u64::from(ty.bytes().max(8));
                spill = spill.next_multiple_of(width) + width;
            }
        } else {
            return None;
        }
    }
    (spill % 8 == 0 && spill < i32::MAX as u64 - (1 << 29)).then_some((gp, spill))
}

const RUSTLE_BYVAL_REGS: [&str; 6] = ["%rdi", "%rsi", "%rdx", "%rcx", "%r8", "%r9"];

// Return the CLIF parameter index, its private GPR and the public GPR
// count. Reserve space for the source pointer and indirect call target.
fn rustle_big_byval<'tcx>(tcx: TyCtxt<'tcx>, abi: &FnAbi<'tcx, Ty<'tcx>>) -> Option<(usize, usize, usize)> {
    if abi.c_variadic || !matches!(abi.conv, CanonAbi::C | CanonAbi::X86(X86Call::SysV64))
        || !abi.args.iter().any(|a| a.layout.align.bytes() >= 4096)
        || adapted_register(&abi.ret) || !abi.ret.layout.is_sized()
        || tcx.sess.opts.target_triple.to_string() != "x86_64-unknown-linux-gnu"
    { return None; }
    let mut gp = usize::from(abi.ret.get_abi_return(tcx).0.is_some());
    let mut fp = 0;
    let mut byval = None;
    for arg in abi.args.iter() {
        match arg.mode {
            PassMode::Ignore => continue,
            PassMode::Indirect { mode: rustc_target::callconv::IndirectMode::OnStack, .. }
                if arg.layout.align.bytes() >= 4096 && byval.is_none() => {
                    byval = Some((gp + fp, gp));
                }
            PassMode::Direct(_) if x64_lanes(tcx, arg).is_some() => {
                let count = arg.get_abi_param(tcx).len();
                if binary128_lanes(arg.layout).is_some() { fp += count; } else { gp += count; }
            }
            PassMode::Direct(_) if matches!(arg.layout.ty.kind(), ty::Float(ty::FloatTy::F32 | ty::FloatTy::F64)) => fp += 1,
            PassMode::Direct(_) if arg.layout.size.bytes() <= 8 && matches!(
                arg.layout.ty.kind(), ty::Bool | ty::Char | ty::Int(_) | ty::Uint(_)
                    | ty::Ref(..) | ty::RawPtr(..) | ty::FnPtr(..)
            ) => gp += 1,
            _ => return None,
        }
    }
    let (param, slot) = byval?;
    (gp <= 4 && fp <= 8).then_some((param, slot, gp))
}

fn rustle_big_arrays<'tcx>(tcx: TyCtxt<'tcx>, instance: Instance<'tcx>) -> Vec<RustleSlot> {
    let mir = tcx.instance_mir(instance.def);
    let env = ty::TypingEnv::fully_monomorphized();
    let mut slots = Vec::new();
    let mut size = 0u64;
    let mut align = 1;
    for local in mir.vars_and_temps_iter() {
        let ty = mir.local_decls[local].ty;
        if !matches!(ty.kind(), ty::Array(..) | ty::Adt(..) | ty::Tuple(..) | ty::Param(..) | ty::Alias(..)) { continue; }
        let ty = instance.instantiate_mir_and_normalize_erasing_regions(
            tcx, env, ty::EarlyBinder::bind(tcx, ty),
        );
        let Ok(layout) = tcx.layout_of(env.as_query_input(ty)) else { continue };
        if layout.size.bytes() < (1 << 29) && (layout.align.bytes() < 4096 || layout.is_zst()) { continue; }
        align = align.max(layout.align.bytes());
        let Some((offset, end)) = size.checked_next_multiple_of(layout.align.bytes())
            .and_then(|start| start.checked_add(layout.size.bytes()).map(|end| (start, end)))
            .filter(|(_, end)| *end <= i64::MAX as u64)
        else { tcx.dcx().span_fatal(mir.span, "oversized stack frame"); };
        size = end;
        slots.push((local, offset, size, align));
    }
    slots
}
""")

# Keep the public C stack ABI. Pass the source address and callee to
# an out-of-line adapter, avoiding a CLIF StructArgument implementation limit.
anchor = "            thunk_sig.params = abi_params;"
replace(abi, anchor, anchor + """
            let big_byval = rustle_big_byval(fx.tcx, fn_abi);
            if let Some((param, _, _)) = big_byval {
                thunk_sig.params[param] = AbiParam::new(types::I64);
            }""")
anchor = "            let transfer = rustle_stack_transfer("
replace(abi, anchor, """            let transfer = if let Some((_, slot, count)) = big_byval {
                let frame = rustle_frame(&name, 0, stack_align, stack, cfi);
                let call = crate::rustle_branch(crate::rustle_indirect(fx.tcx.sess), "call", "%r11");
                let ret = crate::rustle_return(fx.tcx.sess);
                let restore = rustle_restore_cfa(cfi);
                let regs = RUSTLE_BYVAL_REGS;
                let mut shift = String::new();
                for i in slot..count {
                    shift += &format!("movq {}, {}\\n", regs[i + 1], regs[i]);
                }
                let target = regs[count + 1];
                let source = regs[slot];
                format!("movq {target}, %r11
                    {frame}
                    movq ${stack}, %r10
                    .L{name}_byval:
                    subq $8, %r10
                    movq ({source},%r10), %rax
                    movq %rax, (%rsp,%r10)
                    jnz .L{name}_byval
                    {shift}
                    {call}
                    leave
                    {restore}
                    {ret}")
            } else { rustle_stack_transfer(""")
replace(abi, "stack_align, wide, cfi);", "stack_align, wide, cfi) };")

anchor = "    rustle_stack_signature(tcx, fn_abi, &mut params);"
replace(abi, anchor, anchor + """
    // CLIF computes ABI locations even for imports only used by func_addr.
    // These callees always go through the explicit SysV stack adapter.
    if let Some((param, _, _)) = rustle_big_byval(tcx, fn_abi) {
        params[param] = AbiParam::new(types::I64);
    }""")

# COFF register arguments need stable private storage across the body call.
with abi.open("a") as out:
    out.write("\n" + Path(__file__).with_name("win64-entry.rs").read_text())
with (src / "unwind_module.rs").open("a") as out:
    out.write("""
impl UnwindModule<ObjectModule> {
    pub(crate) fn define_win64_entry(
        &mut self, public: FuncId, code: &[u8], relocs: &[ModuleReloc], frame: u32, align: u64,
    ) {
        self.module.define_function_bytes(public, align, code, relocs).unwrap();
        self.unwind_context.add_win64_entry(public, code.len() as u32, frame);
    }
}
""")
