// Outlined checks for the system sanitizer ABIs. Collect the original CLIF
// accesses first, preserving the location of each instruction in the IR.
fn rustle_memory_checks(
    tcx: TyCtxt<'_>,
    module: &mut dyn Module,
    func: &mut cranelift_codegen::ir::Function,
    recover: bool,
    thread: bool,
) {
    use cranelift_codegen::cursor::{Cursor, FuncCursor};
    use cranelift_codegen::ir::{InstructionData as Data, Opcode};
    use cranelift_module::Linkage;

    let mut accesses = Vec::new();
    let mut exits = Vec::new();
    for block in func.layout.blocks() {
        for inst in func.layout.block_insts(block) {
            let data = &func.dfg.insts[inst];
            if thread {
                match data.opcode() {
                    Opcode::Return | Opcode::ReturnCall | Opcode::ReturnCallIndirect => {
                        exits.push(inst)
                    }
                    Opcode::AtomicLoad
                    | Opcode::AtomicStore
                    | Opcode::AtomicCas
                    | Opcode::AtomicRmw
                    | Opcode::Fence => tcx
                        .dcx()
                        .fatal("Rustle ThreadSanitizer does not support atomics"),
                    _ => {}
                }
            }
            // Bitcast shares the LoadNoOffset format, but its input is data.
            if !data.opcode().can_load() && !data.opcode().can_store() {
                continue;
            }
            let result = || func.dfg.value_type(func.dfg.first_result(inst)).bytes();
            let width = |arg| func.dfg.value_type(arg).bytes();
            let (address, offset, size, write) = match *data {
                Data::Load {
                    opcode,
                    arg,
                    offset,
                    ..
                } => {
                    let size = match opcode {
                        Opcode::Uload8 | Opcode::Sload8 => 1,
                        Opcode::Uload16 | Opcode::Sload16 => 2,
                        Opcode::Uload32 | Opcode::Sload32 => 4,
                        Opcode::Uload8x8
                        | Opcode::Sload8x8
                        | Opcode::Uload16x4
                        | Opcode::Sload16x4
                        | Opcode::Uload32x2
                        | Opcode::Sload32x2 => 8,
                        _ => result(),
                    };
                    (arg, i32::from(offset), size, false)
                }
                Data::Store {
                    opcode,
                    args,
                    offset,
                    ..
                } => {
                    let size = match opcode {
                        Opcode::Istore8 => 1,
                        Opcode::Istore16 => 2,
                        Opcode::Istore32 => 4,
                        _ => width(args[0]),
                    };
                    (args[1], i32::from(offset), size, true)
                }
                Data::LoadNoOffset { arg, .. } => (arg, 0, result(), false),
                Data::StoreNoOffset { args, .. } => (args[1], 0, width(args[0]), true),
                Data::AtomicCas { args, .. } => (args[0], 0, result(), true),
                Data::AtomicRmw { args, .. } => (args[0], 0, result(), true),
                _ => continue,
            };
            accesses.push((inst, address, offset, size, write));
        }
    }
    if thread {
        let mut sig = module.make_signature();
        let exit = module
            .declare_function("__tsan_func_exit", Linkage::Import, &sig)
            .unwrap_or_else(|_| tcx.dcx().fatal("incompatible TSan exit callback"));
        let exit = module.declare_func_in_func(exit, func);
        sig.params.push(AbiParam::new(types::I64));
        let entry = module
            .declare_function("__tsan_func_entry", Linkage::Import, &sig)
            .unwrap_or_else(|_| tcx.dcx().fatal("incompatible TSan entry callback"));
        let entry = module.declare_func_in_func(entry, func);
        let first = func
            .layout
            .first_inst(func.layout.entry_block().unwrap())
            .unwrap();
        let mut cursor = FuncCursor::new(func).at_inst(first);
        let pc = cursor.ins().get_return_address(types::I64);
        cursor.ins().call(entry, &[pc]);
        for inst in exits {
            let mut cursor = FuncCursor::new(func).at_inst(inst);
            cursor.use_srcloc(inst);
            cursor.ins().call(exit, &[]);
        }
    }
    if accesses.is_empty() {
        return;
    }
    // N-byte callbacks cover unaligned and cross-granule accesses too.
    let mut sig = module.make_signature();
    sig.params.push(AbiParam::new(types::I64));
    sig.params.push(AbiParam::new(types::I64));
    let mut hooks = [None, None];
    for (inst, base, offset, bytes, write) in accesses {
        let hook = *hooks[usize::from(write)].get_or_insert_with(|| {
            let name = match (write, recover) {
                (false, _) if thread => "__tsan_read_range",
                (true, _) if thread => "__tsan_write_range",
                (false, false) => "__asan_loadN",
                (true, false) => "__asan_storeN",
                (false, true) => "__asan_loadN_noabort",
                (true, true) => "__asan_storeN_noabort",
            };
            let id = module
                .declare_function(name, Linkage::Import, &sig)
                .unwrap_or_else(|_| tcx.dcx().fatal("incompatible sanitizer access callback"));
            module.declare_func_in_func(id, func)
        });
        let mut cursor = FuncCursor::new(func).at_inst(inst);
        cursor.use_srcloc(inst);
        let address = if offset == 0 {
            base
        } else {
            let delta = cursor.ins().iconst(types::I64, i64::from(offset));
            cursor.ins().iadd(base, delta)
        };
        let count = cursor.ins().iconst(types::I64, i64::from(bytes));
        cursor.ins().call(hook, &[address, count]);
    }
}
