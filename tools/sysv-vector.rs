// SysV passes 256/512-bit SIMD values in one register. CLIF cannot
// represent these values. Use the corresponding XMM register for the
// address of a private copy inside the adapter, leaving all other
// registers in their standard positions.
#[derive(Default, PartialEq)]
struct WideAbi {
    registers: Vec<(usize, u64)>,
    result: u64,
    stack: u64,
}

impl WideAbi {
    fn needed(&self) -> bool {
        self.result != 0 || !self.registers.is_empty()
    }

    fn load_arguments(&self) -> String {
        let mut code = String::new();
        for &(index, bytes) in &self.registers {
            code += &format!(
                "movq %xmm{index}, %rax\nvmovdqu{}\n",
                wide_load(bytes, index, "(%rax)")
            );
        }
        code
    }
}

fn wide_reg(bytes: u64, index: usize) -> String {
    let class = if bytes == 64 { "zmm" } else { "ymm" };
    format!("%{class}{index}")
}

fn wide_load(bytes: u64, index: usize, addr: &str) -> String {
    let suffix = if bytes == 64 { "64" } else { "" };
    format!("{suffix} {addr}, {}", wide_reg(bytes, index))
}

fn wide_store(bytes: u64, index: usize, addr: &str) -> String {
    if bytes == 10 {
        return format!("fstpt {addr}\n");
    }
    let suffix = if bytes == 64 { "64" } else { "" };
    format!("vmovdqu{suffix} {}, {addr}\n", wide_reg(bytes, index))
}

// Rust's x87_f80 lang item is passed in a 16-byte memory slot and
// returned in ST(0). Only 10 bytes contain data. Keep padding opaque.
fn x87_register<'tcx>(arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>) -> bool {
    matches!(&arg.mode, PassMode::Cast { cast, pad_i32_count: 0 }
        if cast.prefix.is_empty() && cast.rest_offset.is_none()
            && cast.rest.unit == rustc_abi::Reg::x87_f80()
            && cast.rest.total == cast.rest.unit.size)
}

fn adapted_register<'tcx>(arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>) -> bool {
    if arg.layout.size.bytes() <= 16 {
        return arg.layout.size.bytes() == 16 && x87_register(arg);
    }
    if split_wide_vector(arg) {
        return false;
    }
    match &arg.mode {
        PassMode::Direct(_) => matches!(arg.layout.backend_repr, BackendRepr::SimdVector { .. }),
        // SysV classifies a repr(C) aggregate containing exactly one wide
        // vector as a single SSE + SSEUP register, just like the vector.
        PassMode::Cast {
            cast,
            pad_i32_count: 0,
        } => {
            cast.prefix.is_empty()
                && cast.rest_offset.is_none()
                && matches!(cast.rest.unit.kind, rustc_abi::RegKind::Vector { .. })
                && cast.rest.unit.size == arg.layout.size
                && cast.rest.total == arg.layout.size
        }
        _ => false,
    }
}

pub(crate) fn wide_body<'tcx>(tcx: TyCtxt<'tcx>, instance: Instance<'tcx>) -> Option<String> {
    let abi = FullyMonomorphizedLayoutCx(tcx).fn_abi_of_instance(instance, ty::List::empty());
    if !adapted_register(&abi.ret) && !abi.args.iter().any(adapted_register) {
        return None;
    }
    if !rustle_stack_fixes(tcx, abi).2.needed() {
        return None;
    }
    if tcx.sess.target.is_like_windows {
        // The outgoing Windows leaf cannot serve as an entry adapter.
        tcx.dcx().fatal("wide SIMD by-value ABI requires SysV AMD64 for register definitions");
    }
    use std::hash::{DefaultHasher, Hash, Hasher};
    let mut hash = DefaultHasher::new();
    tcx.symbol_name(instance).name.hash(&mut hash);
    Some(format!("__rustle_wide_{:016x}", hash.finish()))
}

pub(crate) fn wide_entry<'tcx>(
    tcx: TyCtxt<'tcx>,
    instance: Instance<'tcx>,
    body: &str,
    linkage: Linkage,
) -> String {
    let abi = FullyMonomorphizedLayoutCx(tcx).fn_abi_of_instance(instance, ty::List::empty());
    let (_, align, plan) = rustle_stack_fixes(tcx, abi);
    let symbol = tcx.symbol_name(instance).name;
    let name = format!("{symbol:?}");
    let visibility = match linkage {
        Linkage::Export => format!(".globl {name}"),
        Linkage::Hidden => format!(".globl {name}\n.hidden {name}"),
        Linkage::Local => format!(".local {name}"),
        Linkage::Preemptible => format!(".weak {name}"),
        Linkage::Import => unreachable!(),
    };
    let mut setup = String::new();
    let mut offset = plan.stack + if plan.result != 0 { 8 } else { 0 };
    if abi.c_variadic {
        // Only the fixed stack slots have a known size. Keep the original
        // overflow area live and pass its cursor to the inner function.
        setup += &format!(
            "leaq {}(%rbp), %rax\nmovq %rax, {offset}(%rsp)\n",
            plan.stack + 16
        );
        offset += 8;
    }
    for &(index, bytes) in &plan.registers {
        offset = offset.next_multiple_of(bytes);
        setup += &wide_store(bytes, index, &format!("{offset}(%rsp)"));
        setup += &format!("leaq {offset}(%rsp), %rax\nmovq %rax, %xmm{index}\n");
        offset += bytes;
    }
    let mut result = String::new();
    if plan.result != 0 {
        let slot = plan.result.max(16);
        offset = offset.next_multiple_of(slot);
        setup += &format!(
            "leaq {offset}(%rsp), %rax\nmovq %rax, {}(%rsp)\n",
            plan.stack
        );
        if plan.result == 10 {
            result += &format!("fldt {offset}(%rsp)\n");
        } else {
            result += &format!(
                "vmovdqu{}\n",
                wide_load(plan.result, 0, &format!("{offset}(%rsp)"))
            );
        }
        offset += slot;
    }
    let cfi = tcx.sess.must_emit_unwind_tables() || abi.can_unwind;
    let (start, end) = rustle_cfi_bounds(cfi);
    let frame = rustle_frame(body, plan.stack, align.max(64), offset, cfi);
    let restore = rustle_restore_cfa(cfi);
    format!(
        "\n.pushsection .text.{body}.entry,\"ax\",@progbits\n{visibility}\n.type {name},@function\n\
        {name}:\n.att_syntax prefix\n{start}\n{frame}\n{setup}\ncall {body}\n{result}\n\
        leave\n{restore}\nret\n{end}\n\
        .size {name}, .-{name}\n.popsection\n"
    )
}
