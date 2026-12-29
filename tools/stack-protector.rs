// The pinned CLIF ABI allocates sized slots from low to high addresses in
// creation order. Put the guard above every addressable local. Out-of-line
// accesses keep both the initial store and the final load opaque to CLIF.
pub(crate) fn rustle_protect_stack(fx: &mut FunctionCx<'_, '_, '_>) {
    use cranelift_codegen::cursor::{Cursor, FuncCursor};
    use cranelift_codegen::ir::Opcode;
    use rustc_target::spec::StackProtector;
    use std::hash::{DefaultHasher, Hash, Hasher};

    let policy = fx.tcx.sess.stack_protector();
    if policy == StackProtector::None {
        return;
    }
    let func = &fx.bcx.func;
    if !func.dynamic_stack_slots.is_empty() {
        fx.tcx.dcx().span_fatal(
            fx.mir.span,
            "stack protection requires fixed-size stack slots",
        );
    }
    // Strong conservatively covers every function with explicit stack
    // storage, including slots introduced by ABI lowering.
    if policy == StackProtector::Strong && func.sized_stack_slots.is_empty() {
        return;
    }
    let entry = func.layout.entry_block().unwrap();
    let exits: Vec<_> = func
        .layout
        .blocks()
        .filter_map(|block| func.layout.last_inst(block))
        .filter(|&inst| {
            matches!(
                func.dfg.insts[inst].opcode(),
                Opcode::Return | Opcode::ReturnCall | Opcode::ReturnCallIndirect
            )
        })
        .collect();
    if exits.is_empty() {
        return;
    }

    let slot =
        fx.bcx
            .create_sized_stack_slot(StackSlotData::new(StackSlotKind::ExplicitSlot, 8, 3));
    let mut hash = DefaultHasher::new();
    fx.cgu_name.as_str().hash(&mut hash);
    let prefix = format!("__rustle_ssp_{:016x}", hash.finish());
    let signature = Signature {
        params: vec![AbiParam::new(types::I64)],
        returns: vec![],
        call_conv: CallConv::SystemV,
    };
    // The helpers never unwind. Only emit optional tables for stack walks.
    let (start, end) = if fx.tcx.sess.must_emit_unwind_tables() {
        (".cfi_startproc", ".cfi_endproc")
    } else {
        ("", "")
    };
    let mut helper = |suffix: &str, body: &str| {
        let name = format!("{prefix}_{suffix}");
        if fx.module.get_name(&name).is_none() {
            fx.inline_asm.push_str(&format!(
                "\n.pushsection .text.{name},\"ax\",@progbits\n\
                 .globl {name}\n.hidden {name}\n.type {name},@function\n\
                 {name}:\n.att_syntax prefix\n{start}\n\
                 movq %fs:40, %rax\n{body}\n{end}\n\
                 .size {name}, .-{name}\n.popsection\n"
            ));
        }
        let id = fx
            .module
            .declare_function(&name, Linkage::Import, &signature)
            .unwrap();
        fx.module.declare_func_in_func(id, fx.bcx.func)
    };
    let save = helper("save", "movq %rax, (%rdi)\nret");
    let check = helper(
        "check",
        "cmpq (%rdi), %rax\njne 1f\nret\n1: jmp __stack_chk_fail@PLT",
    );

    let mut cursor = FuncCursor::new(fx.bcx.func).at_first_insertion_point(entry);
    let address = cursor.ins().stack_addr(types::I64, slot, 0);
    cursor.ins().call(save, &[address]);
    for exit in exits {
        let mut cursor = FuncCursor::new(fx.bcx.func).at_inst(exit);
        let address = cursor.ins().stack_addr(types::I64, slot, 0);
        cursor.ins().call(check, &[address]);
    }
}
