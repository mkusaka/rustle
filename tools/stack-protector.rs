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
    let arm = fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64;
    let rv64 = fx.tcx.sess.target.arch == rustc_target::spec::Arch::RiscV64;
    let mut helper = |suffix: &str, body: &str| {
        let name = format!("{prefix}_{suffix}");
        let new = fx.module.get_name(&name).is_none();
        if new && arm {
            // Linux AAPCS64 exposes the guard through a global, including
            // in static executables. Use the GOT for position independence.
            let code = format!(
                "\n.pushsection .text.{name},\"ax\",@progbits\n\
                 .globl {name}\n.hidden {name}\n.type {name},@function\n\
                 .p2align 2\n{name}:\n{start}\n\
                 adrp x1, :got:__stack_chk_guard\n\
                 ldr x1, [x1, :got_lo12:__stack_chk_guard]\n\
                 ldr x1, [x1]\n{body}\n{end}\n\
                 .size {name}, .-{name}\n.popsection\n"
            );
            fx.inline_asm.push_str(&code);
        } else if new && rv64 {
            // LP64D glibc and musl supply a global guard. Force a GOT load even
            // when the assembler defaults to non-PIC.
            let code = format!(
                "\n.pushsection .text.{name},\"ax\",@progbits\n\
                 .globl {name}\n.hidden {name}\n.type {name},@function\n\
                 .p2align 2\n{name}:\n{start}\n\
                 .option push\n.option pic\n\
                 la t0, __stack_chk_guard\n.option pop\n\
                 ld t0, 0(t0)\n{body}\n{end}\n\
                 .size {name}, .-{name}\n.popsection\n"
            );
            fx.inline_asm.push_str(&code);
        } else if new {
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
    let (save, check) = if arm {
        let save = helper("save", "str x1, [x0]\nmov x1, xzr\nret");
        let check = helper(
            "check",
            "ldr x2, [x0]\n\
             cmp x1, x2\n\
             mov x1, xzr\n\
             mov x2, xzr\n\
             b.ne 1f\nret\n1: b __stack_chk_fail",
        );
        (save, check)
    } else if rv64 {
        let save = helper("save", "sd t0, 0(a0)\nli t0, 0\nret");
        let check = helper(
            "check",
            "ld t1, 0(a0)\n\
             xor t1, t1, t0\n\
             li t0, 0\n\
             bnez t1, 1f\nret\n1: tail __stack_chk_fail@plt",
        );
        (save, check)
    } else {
        let save = helper("save", "movq %rax, (%rdi)\nret");
        let check = helper(
            "check",
            "cmpq (%rdi), %rax\njne 1f\nret\n1: jmp __stack_chk_fail@PLT",
        );
        (save, check)
    };

    let mut cursor = FuncCursor::new(fx.bcx.func).at_first_insertion_point(entry);
    let address = cursor.ins().stack_addr(types::I64, slot, 0);
    cursor.ins().call(save, &[address]);
    for exit in exits {
        let mut cursor = FuncCursor::new(fx.bcx.func).at_inst(exit);
        let address = cursor.ins().stack_addr(types::I64, slot, 0);
        cursor.ins().call(check, &[address]);
    }
}
