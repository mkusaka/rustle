"""Reuse the pinned SSA planner with Cranelift values and Rustle's constant pool."""
import hashlib
from pathlib import Path
import sys

crate = Path(sys.argv[1])
src = crate / "src"
source = crate / "retag-source.rs"
if not source.exists():
    source = crate.parent / "rustc_codegen_ssa/src/mir/retag.rs"
ohm = sys.argv[2:] == ["--ohm-1.100.0-18"]
digest = ("266c5a2e4fb475effdda7dadca4ffb47db29cafb6e410237edf11f833dacf103" if ohm else
          "52d82e532e4b6aed7b9da28a200fc04e4cab559c0fa66566ccd06aa49f23f303")
if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
    raise SystemExit("Unexpected rustc retag planner, verify the hook ABI and lowering")

# Keep the compiler's recursion, ordering, flag policy and range encoding.
# Its BuilderMethods abstraction is LLVM-oriented. Specialize just the
# planning portion for FunctionCx and substitute the constant materializer.
text = source.read_text()
plan = text[text.index("pub(crate) fn rvalue_needs_retag"):text.index("impl<'a, 'tcx, Bx: BuilderMethods<'a, 'tcx>> FunctionCx")]
plan = plan.replace("impl<'a, 'tcx, V> RetagPlan<V>", "impl RetagPlan<Value>")
plan = plan.replace("<'a, 'tcx, Bx: BuilderMethods<'a, 'tcx>>", "<'tcx>")
plan = plan.replace("PerByteTracking<'a, 'tcx, Bx>", "PerByteTracking<'tcx>")
plan = plan.replace("<Bx: BuilderMethods<'a, 'tcx>>", "<'tcx>")
plan = plan.replace("bx: &mut Bx", "bx: &mut FunctionCx<'_, '_, 'tcx>").replace("Bx::Value", "Value")
plan = plan.replace("bx.tcx()", "bx.tcx").replace("bx.cx().typing_env()", "bx.typing_env()")
plan = plan.replace("bx.const_null(bx.type_ptr())", "bx.bcx.ins().iconst(bx.pointer_type, 0)")
start = plan.index("        let global_alloc = tcx.global_alloc(alloc_id);")
end = plan.index("\n    }", start)
plan = plan[:start] + "        crate::constant::pointer_for_allocation(bx, alloc_id)" + plan[end:]
hooks = Path(__file__).with_suffix(".rs").read_text()
if ohm:
    # This planner enumerates array elements and fields in offset order.
    # Keep its exact field order and variant selection.
    start = hooks.index("    match field_plans {")
    end = hooks.index("    if !variant_plans.is_empty()", start)
    hooks = hooks[:start] + """    for (&ix, field) in field_plans {
        let inner = place.place_field(fx, ix);
        apply(fx, inner, field);
    }
""" + hooks[end:]
(src / "retag.rs").write_text(hooks + "\n" + plan)


def replace(name, old, new):
    path = src / name
    text = path.read_text()
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected retag anchor in {name}: {old}")
    path.write_text(text.replace(old, new))


replace("lib.rs", "mod base;", "mod base;\nmod retag;")
replace("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-retag-v1) (rustle-aarch64-retag-v1) (rustle-rv64-retag-v1)")
anchor = "    let target_tuple = crate::target_tuple(sess);"
replace("lib.rs", anchor, anchor + """
    if sess.opts.unstable_opts.codegen_emit_retag.is_some()
        && (jit || !(crate::rustle_named_elf(sess) || crate::rustle_rv64_pad(sess))
            || !matches!(sess.opts.target_triple.to_string().as_str(),
                "x86_64-unknown-linux-gnu"
                    | "aarch64-unknown-linux-gnu" | "aarch64-unknown-linux-musl"
                    | "riscv64gc-unknown-linux-gnu" | "riscv64gc-unknown-linux-musl"))
    {
        sess.dcx().fatal("retag hooks require AOT code generation for x86-64 GNU/Linux or AArch64 or RV64 Linux with GNU or musl");
    }
""")
replace("constant.rs", "fn pointer_for_allocation<'tcx>", "pub(crate) fn pointer_for_allocation<'tcx>")
anchor = "    fx.bcx.ins().jump(*fx.block_map.get(START_BLOCK).unwrap(), &[]);"
replace("abi/mod.rs", anchor, "    crate::retag::arguments(fx, fixed);\n" + anchor)
anchor = "                let entry = fx.get_block(START_BLOCK);"
replace("base.rs", anchor, "                crate::retag::arguments(fx, fx.mir.arg_count);\n" + anchor)
anchor = "                    let ref_ = place.place_ref(fx, lval.layout());"
replace("base.rs", anchor, anchor + """
                    let ref_ = if matches!(to_place_and_rval.1, Rvalue::Ref(..)) {
                        crate::retag::reference(fx, ref_)
                    } else {
                        ref_
                    };""")
anchor = '                Rvalue::CopyForDeref(_) => bug!("CopyForDeref in codegen"),'
if anchor not in (src / "base.rs").read_text():
    anchor = '                Rvalue::CopyForDeref(_) => bug!("\x60CopyForDeref\x60 in codegen"),'
anchor += "\n            }"
replace("base.rs", anchor, anchor + """
            if fx.tcx.sess.opts.unstable_opts.codegen_emit_retag.is_some()
                && crate::retag::rvalue_needs_retag(&to_place_and_rval.1)
            {
                crate::retag::place(fx, lval, false);
            }""")
# SSA retags stored call results. An indirect result written directly
# into the caller's place uses ReturnDest::Nothing and has no extra hook.
anchor = "    if let Some(dest) = target {\n        let ret_block = fx.get_block(dest);"
replace("abi/mod.rs", anchor, """    if let Some(dest) = target {
        if fx.tcx.sess.opts.unstable_opts.codegen_emit_retag.is_some()
            && !matches!(fn_abi.ret.mode, PassMode::Ignore)
            && !(matches!(fn_abi.ret.mode, PassMode::Indirect { .. })
                && ret_place.try_to_ptr().is_some())
        {
            crate::retag::place(fx, ret_place, false);
        }
        let ret_block = fx.get_block(dest);""")
# Intrinsics emit their own terminator. Interpose on this call's normal
# edge only, so other predecessors of the target bypass the hook.
anchor = "            InstanceKind::LlvmIntrinsic(_) => {"
replace("abi/mod.rs", anchor, anchor + """
                let edge = target.and_then(|dest| crate::retag::result_edge(fx, dest, ret_place));""")
anchor = """                    source_info.span,
                );
                return;
            }
            // We don't need AsyncDropGlueCtorShim"""
replace("abi/mod.rs", anchor, """                    source_info.span,
                );
                if let Some(edge) = edge {
                    edge.finish(fx, ret_place);
                }
                return;
            }
            // We don't need AsyncDropGlueCtorShim""")

# CLIF has no invariant.group metadata. Preserve the pointer bits.
anchor = '        "llvm.prefetch.p0" => {'
replace("intrinsics/llvm.rs", anchor, """        "llvm.launder.invariant.group.p0" | "llvm.strip.invariant.group.p0" => {
            // These extern declarations are user-defined. An integer may
            // share the machine pointer width without having a pointer ABI.
            let thin = |repr| matches!(repr, BackendRepr::Scalar(scalar)
                if matches!(scalar.primitive(), rustc_abi::Primitive::Pointer(_)));
            let valid = matches!(args, [arg] if {
                let ty = fx.monomorphize(arg.node.ty(&fx.mir.local_decls, fx.tcx));
                thin(fx.layout_of(ty).backend_repr)
            });
            if !valid || !thin(ret.layout().backend_repr) || target.is_none() {
                fx.tcx.dcx().span_fatal(
                    span, format!("{intrinsic} requires one thin pointer argument and a thin pointer result"),
                );
            }
            let pointer = codegen_operand(fx, &args[0].node);
            let addr = pointer.load_scalar(fx);
            ret.write_cvalue(fx, CValue::by_val(addr, ret.layout()));
        }
""" + anchor)
# Borrowing a pointee leaves the pointer itself in a register. Forcing it
# into a slot would replace the register hook with a memory hook.
anchor = "                flag_map[place.local] = SsaKind::NotSsa;"
replace("analyze.rs", anchor, """                if fx.tcx.sess.opts.unstable_opts.codegen_emit_retag.is_some()
                    && matches!(place.projection.first(), Some(ProjectionElem::Deref))
                {
                    continue;
                }
""" + anchor)
