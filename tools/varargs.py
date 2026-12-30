"""Lower x86-64 variadic calls through Cranelift's AOT assembler."""

import sys
from pathlib import Path

source = Path(sys.argv[1]) / "src/abi/mod.rs"
text = source.read_text()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected Cranelift variadic call source near {old[:64]!r}")
    text = text.replace(old, new)


replace("use std::mem;\n", "")
replace(
    """        // FIXME: Find a cleaner way to support varargs.
        if fn_abi.c_variadic {
            adjust_call_for_c_variadic(fx, fn_abi, source_info, func_ref, &mut call_args);
        }""",
    """        let func_ref = if fn_abi.c_variadic {
            adjust_call_for_c_variadic(fx, fn_abi, source_info, func_ref, &mut call_args)
        } else {
            func_ref
        };""",
)
replace(
    """    ) {
        if fn_abi.conv != CanonAbi::C {""",
    """    ) -> CallTarget {
        if fn_abi.conv != CanonAbi::C {""",
)
replace(
    """        // `mem::take()` the `params` so that `fx.bcx` can be used below.
        let mut abi_params = mem::take(&mut fx.bcx.func.dfg.signatures[sig_ref].params);""",
    """        fn rustle_variadic_target(
            fx: &mut FunctionCx<'_, '_, '_>,
            target: CallTarget,
            sig_ref: SigRef,
            abi_params: Vec<AbiParam>,
        ) -> CallTarget {
            // Never mutate the declaration of a symbol called with more
            // than one set of trailing types in the same function.
            let mut sig = fx.bcx.func.dfg.signatures[sig_ref].clone();
            sig.params = abi_params;
            let signature = fx.bcx.import_signature(sig);
            match target {
                CallTarget::Direct(id) => {
                    let mut function = fx.bcx.func.dfg.ext_funcs[id].clone();
                    function.signature = signature;
                    CallTarget::Direct(fx.bcx.import_function(function))
                }
                CallTarget::Indirect(_, address) => CallTarget::Indirect(signature, address),
            }
        }
        let mut abi_params = fx.bcx.func.dfg.signatures[sig_ref].params.clone();""",
)
replace(
    """        // Check all parameters are integers.""",
    r'''        // Cranelift 0.137 has no variadic call instruction. On SysV AMD64
        // the last instruction before entering the callee must leave %al
        // holding an upper bound (0..=8) on XMM argument registers used.
        // Append a private argument for the callee address, so both direct
        // and indirect calls can use a tail jump without changing the stack.
        if x64_aot && (win64 || fx.bcx.func.dfg.signatures[sig_ref].call_conv == CallConv::SystemV)
        {
            use std::hash::{DefaultHasher, Hash, Hasher};

            // Match cranelift-codegen's x64 ABI assignment for scalar args.
            // Count both fixed and variadic parameters, including sret.
            let gp = ["%rdi", "%rsi", "%rdx", "%rcx", "%r8", "%r9"];
            let mut gpr = 0usize;
            let mut xmm = 0usize;
            let mut stack = 0u64;
            let mut mirrors = String::new();
            let sysv_args = if win64 {
                mirrors = win64_mirrors(fx, &mut abi_params, call_args);
                stack = 8 * abi_params.len() as u64;
                gpr = gp.len();
                &[][..]
            } else {
                &abi_params[..]
            };
            for param in sysv_args {
                let ty = param.value_type;
                if let ArgumentPurpose::StructArgument(size) = param.purpose {
                    stack += u64::from(size);
                } else if ty == types::F32 || ty == types::F64 {
                    if xmm < 8 {
                        xmm += 1;
                    } else {
                        stack += 8;
                    }
                } else if ty == types::I128 {
                    gpr += 2;
                    if gpr > gp.len() {
                        stack = stack.next_multiple_of(16) + 16;
                    }
                } else if ty.is_int() {
                    gpr += 1;
                    if gpr > gp.len() {
                        stack += 8;
                    }
                } else {
                    fx.tcx.dcx().span_fatal(
                        source_info.span,
                        format!("Unsupported SysV variadic argument {ty:?}"),
                    );
                }
            }
            let address = match target {
                CallTarget::Direct(func) => fx.bcx.ins().func_addr(types::I64, func),
                CallTarget::Indirect(_, addr) => addr,
            };
            call_args.push(address);
            abi_params.push(AbiParam::new(types::I64));
            assert_eq!(abi_params.len(), call_args.len());
            let mut thunk_sig = fx.bcx.func.dfg.signatures[sig_ref].clone();
            thunk_sig.params = abi_params;

            // The local adapter handles only the native integer/XMM banks.
            // A wide vector or x87 result needs the ELF register wrapper.
            if fx.tcx.sess.target.is_like_windows && win64 {
                // Win64 varargs mirror every FP argument in the corresponding
                // GPR. Jump to the private target beyond the home space, leaving
                // the frame and return address intact (leaf, no unwind info).
                let mut bytes = Vec::new();
                for (i, param) in thunk_sig.params.iter().take(4).enumerate() {
                    if param.value_type.is_float() {
                        // movq xmm0..3 -> rcx,rdx,r8,r9
                        let rex = if i < 2 { 0x48 } else { 0x49 };
                        bytes.extend([0x66, rex, 0x0f, 0x7e, [0xc1, 0xca, 0xd0, 0xd9][i]]);
                    }
                }
                bytes.extend([0xff, 0xa4, 0x24]); // jmp *disp32(%rsp)
                bytes.extend(i32::try_from(stack + 8).unwrap().to_le_bytes());
                let id = fx.module.declare_anonymous_function(&thunk_sig).unwrap();
                fx.module.define_function_bytes(id, 16, &bytes, &[]).unwrap();
                return CallTarget::Direct(fx.module.declare_func_in_func(id, fx.bcx.func));
            }
            if rustle_local_sysv(fx.tcx) && !wide.needed() {
                if stack_align > 16 && fn_abi.can_unwind && fx.tcx.sess.target.is_like_darwin {
                    fx.tcx.dcx().span_fatal(source_info.span, "unwinding through a realigned Darwin x64 call is unsupported");
                }
                let bytes = rustle_local_x64_call(gpr, xmm, stack_align, stack);
                let id = fx.module.declare_anonymous_function(&thunk_sig).unwrap();
                fx.module.define_function_bytes(id, 16, &bytes, &[]).unwrap();
                return CallTarget::Direct(fx.module.declare_func_in_func(id, fx.bcx.func));
            }
            // Only the return address precedes incoming stack arguments.
            let operand = match gp.get(gpr) {
                Some(reg) => reg.to_string(),
                None => format!("{}(%rsp)", stack + 8),
            };
            let mut hash = DefaultHasher::new();
            (&fx.symbol_name, fx.cgu_name.as_str(), fx.inline_asm_index).hash(&mut hash);
            fx.inline_asm_index += 1;
            let name = format!("__rustle_varargs_{:016x}", hash.finish());
            fx.inline_asm.push_str(&format!(
                "\n.pushsection .text.{name},\"ax\",@progbits\n\
                 .globl {name}\n.hidden {name}\n.type {name},@function\n\
                 {name}:\n.att_syntax prefix\n\
                 {mirrors}\
                 movl ${xmm}, %eax\n\
                 jmp *{operand}\n\
                 .size {name}, .-{name}\n.popsection\n"
            ));
            let id = fx.module.declare_function(&name, Linkage::Import, &thunk_sig).unwrap();
            return CallTarget::Direct(fx.module.declare_func_in_func(id, fx.bcx.func));
        }

        // LP64D fixed arguments still use fa0..fa7. The shared stack
        // plan has already converted unnamed floats to integer bit patterns.
        if fx.tcx.sess.target.arch == Arch::RiscV64 && fn_abi.c_variadic {
            assert_eq!(abi_params.len(), call_args.len());
            return rustle_variadic_target(fx, target, sig_ref, abi_params);
        }

        // Check all parameters are integers.''',
)
replace(
    """        fx.bcx.func.dfg.signatures[sig_ref].params = abi_params;
    }""",
    """        fx.bcx.func.dfg.signatures[sig_ref].params = abi_params;
        target
    }""",
)
source.write_text(text)
