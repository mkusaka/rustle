// libgcc and compiler-rt use four target-endian 64-bit words on these
// targets. The third belongs to the runtime and must stay writable.
pub(crate) fn rustle_emutls_target(triple: &str) -> bool {
    crate::rustle_elf_tls_models(triple) || matches!(
        triple,
        "x86_64-pc-cygwin" | "x86_64-pc-windows-msvc" | "x86_64-pc-windows-gnu"
        | "x86_64-pc-windows-gnullvm" | "aarch64-pc-windows-msvc" | "aarch64-pc-windows-gnullvm"
        | "x86_64-win7-windows-gnu" | "x86_64-win7-windows-msvc"
        | "x86_64-uwp-windows-gnu" | "x86_64-uwp-windows-msvc" | "aarch64-uwp-windows-msvc"
        | "aarch64-unknown-uefi" | "x86_64-unknown-uefi"
        | "x86_64-apple-ios" | "x86_64-apple-ios-macabi" | "x86_64-apple-tvos" | "x86_64-apple-watchos-sim"
        | "aarch64-apple-ios" | "aarch64-apple-ios-macabi" | "aarch64-apple-ios-sim"
        | "aarch64-apple-tvos" | "aarch64-apple-tvos-sim" | "aarch64-apple-watchos" | "aarch64-apple-watchos-sim"
        | "aarch64-apple-visionos" | "aarch64-apple-visionos-sim"
        | "x86_64-apple-darwin" | "x86_64h-apple-darwin" | "aarch64-apple-darwin"
    )
}

pub(crate) fn rustle_emutls(tcx: TyCtxt<'_>) -> bool {
    tcx.sess.tls_model() == rustc_target::spec::TlsModel::Emulated
        && rustle_emutls_target(&tcx.sess.opts.target_triple.to_string())
}

fn rustle_tls_address(
    fx: &mut FunctionCx<'_, '_, '_>,
    data: DataId,
    id: cranelift_codegen::ir::GlobalValue,
) -> cranelift_codegen::ir::Value {
    // Explicit emulation passes an ordinary data descriptor even on
    // Windows ARM64, where native TLS needs the TEB helper below.
    if rustle_emutls(fx.tcx) {
        let descriptor = fx.bcx.ins().symbol_value(fx.pointer_type, id);
        let ptr = cranelift_codegen::ir::AbiParam::new(fx.pointer_type);
        return fx.lib_call("__emutls_get_address", vec![ptr], vec![ptr], &[descriptor])[0];
    }
    if fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
        && fx.tcx.sess.target.is_like_windows
    {
        #[cfg(feature = "jit")]
        if fx.cgu_name == rustc_span::sym::dummy_cgu_name {
            fx.tcx.dcx().fatal("Windows ARM64 thread-local storage requires AOT code generation");
        }
        // Windows reserves X18 for the TEB. Fetch the current thread's
        // array for every access and use the loader's module index.
        // This leaf never touches SP or the nonvolatile register bank.
        use cranelift_codegen::{binemit::Reloc, ir};
        let mut sig = fx.module.make_signature();
        sig.returns.push(ir::AbiParam::new(ir::types::I64));
        let helper = fx.module.declare_anonymous_function(&sig).unwrap();
        let words = [
            0xf9402e48_u32, // ldr x8, [x18, #0x58]
            0x580000e9,     // ldr x9, literal at +32
            0xb9400129,     // ldr w9, [x9]
            0xf8697908,     // ldr x8, [x8, x9, lsl #3]
            0x18000069,     // ldr w9, literal at +28
            0x8b090100,     // add x0, x8, x9
            0xd65f03c0,     // ret
            0, 0, 0,
        ];
        let code = words.into_iter().flat_map(u32::to_le_bytes).collect::<Vec<_>>();
        let relocs = [
            // Cranelift names its generic COFF SectionOffset relocation
            // X86SecRel. The object writer selects IMAGE_REL_ARM64_SECREL.
            ModuleReloc { offset: 28, kind: Reloc::X86SecRel, name: data.into(), addend: 0 },
            ModuleReloc {
                offset: 32, kind: Reloc::Abs8, addend: 0,
                name: ModuleRelocTarget::KnownSymbol(ir::KnownSymbol::CoffTlsIndex),
            },
        ];
        fx.module.define_function_bytes(helper, 8, &code, &relocs).unwrap();
        let callee = fx.module.declare_func_in_func(helper, fx.bcx.func);
        let call = fx.bcx.ins().call(callee, &[]);
        return fx.bcx.func.dfg.first_result(call);
    }
    fx.bcx.ins().tls_value(fx.pointer_type, id)
}

fn rustle_define_emutls(
    module: &mut dyn Module,
    id: DataId,
    initial: &DataDescription,
    size: u64,
    align: u64,
) {
    let mut descriptor = DataDescription::new();
    descriptor.set_align(8);
    descriptor.set_used(initial.used);
    let mut bytes = vec![0_u8; 32];
    let encode = |value: u64| match module.isa().triple().architecture {
        target_lexicon::Architecture::S390x => value.to_be_bytes(),
        _ => value.to_le_bytes(),
    };
    bytes[..8].copy_from_slice(&encode(size));
    bytes[8..16].copy_from_slice(&encode(align));
    descriptor.define(bytes.into_boxed_slice());
    if initial.custom_section.is_some()
        || (size != 0 && !matches!(&initial.init, cranelift_module::Init::Zeros { .. }))
    {
        // Use the original data description so relocations in the template
        // (such as pointers into read-only data) survive unchanged.
        let template = module.declare_anonymous_data(false, false).unwrap();
        module.define_data(template, initial).unwrap();
        let addr = module.declare_data_in_data(template, &mut descriptor);
        descriptor.write_data_addr(24, addr, 0);
    }
    module.define_data(id, &descriptor).unwrap();
}
