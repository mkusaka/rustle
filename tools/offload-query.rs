//! OpenMP target ABI for Test launches and Host ELF images.
use crate::prelude::*;
use rustc_middle::ty::layout::{FnAbiOf, HasTypingEnv as _};
use rustc_middle::ty::offload_meta::{MappingFlags as Flags, OffloadMetadata, OffloadSize};
use rustc_symbol_mangling::mangle_offload_export;

fn data(bytes: Vec<u8>, align: u64) -> DataDescription {
    let mut d = DataDescription::new();
    d.define(bytes.into_boxed_slice());
    d.set_align(align);
    d
}

fn address(fx: &mut FunctionCx<'_, '_, '_>, id: cranelift_module::DataId) -> Value {
    let global = fx.module.declare_data_in_func(id, fx.bcx.func);
    fx.bcx.ins().symbol_value(types::I64, global)
}

// Host mode embeds one image. Retain exactly one constructor after GNU ld
// merges the registration COMDATs from independently lowered CGUs. The
// linker supplies the entry limits over all kernels, including other CGUs.
fn register_image(fx: &mut FunctionCx<'_, '_, '_>) {
    let [rustc_session::config::Offload::Host(path)] =
        fx.tcx.sess.opts.unstable_opts.offload.as_slice()
    else {
        return;
    };
    const IMAGE: &str = "__rustle_omp_image_v1";
    if fx.module.get_name(IMAGE).is_some() {
        return;
    }
    let bytes = std::fs::read(path).unwrap_or_else(|_| {
        fx.tcx.dcx().fatal("could not read OpenMP device image")
    });
    if !crate::rustle_device_header(&bytes) {
        fx.tcx.dcx().fatal("expected a little-endian ELF64 OpenMP device image");
    }
    let len = bytes.len();
    let id = fx.module.declare_data(IMAGE, Linkage::Preemptible, false, false).unwrap();
    let mut image = data(bytes, 8);
    image.set_custom_section(".llvm.offloading");
    fx.module.define_data(id, &image).unwrap();

    // Match wrapOpenMPBinaries: a single image and binary descriptor,
    // constructor priority 101 and unregister via atexit, after registration.
    // GAS sees only a numeric length, never a user-controlled path.
    use std::fmt::Write as _;
    let constructor = if fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64 {
        let flags = fx.module.isa().isa_flags();
        let signed = flags.iter().any(|f| f.name == "sign_return_address"
            && f.as_bool() == Some(true));
        let leaf = signed && flags.iter().any(|f| f.name == "sign_return_address_all"
            && f.as_bool() == Some(true));
        // PACIASP is a valid call landing. Restore the original SP before
        // authenticating LR and tail-transferring it to atexit.
        let landing = if signed { ".inst 0xd503233f" } else { ".inst 0xd503245f" };
        let auth = if signed { ".inst 0xd50323bf" } else { "" };
        let tail = if leaf { ".inst 0xd503233f\n.inst 0xd50323bf" } else { ".inst 0xd503245f" };
        format!(r#".balign 4
.Lrustle_omp_register:
{landing}
stp x29, x30, [sp, #-16]!
mov x29, sp
adrp x0, .Lrustle_omp_bin
add x0, x0, :lo12:.Lrustle_omp_bin
bl __tgt_register_lib
adrp x0, .Lrustle_omp_unregister
add x0, x0, :lo12:.Lrustle_omp_unregister
ldp x29, x30, [sp], #16
{auth}
b atexit
.Lrustle_omp_unregister:
{tail}
adrp x0, .Lrustle_omp_bin
add x0, x0, :lo12:.Lrustle_omp_bin
b __tgt_unregister_lib"#)
    } else if fx.tcx.sess.target.arch == rustc_target::spec::Arch::RiscV64 {
        // Keep the LP64D stack aligned across registration. Both tails
        // forward the return address supplied by the runtime.
        r#".balign 4
.Lrustle_omp_register:
addi sp, sp, -16
sd ra, 8(sp)
lla a0, .Lrustle_omp_bin
call __tgt_register_lib
lla a0, .Lrustle_omp_unregister
ld ra, 8(sp)
addi sp, sp, 16
tail atexit
.Lrustle_omp_unregister:
lla a0, .Lrustle_omp_bin
tail __tgt_unregister_lib"#.to_owned()
    } else {
        r#".att_syntax prefix
.Lrustle_omp_register:
endbr64
subq $8, %rsp
leaq .Lrustle_omp_bin(%rip), %rdi
call __tgt_register_lib@PLT
leaq .Lrustle_omp_unregister(%rip), %rdi
addq $8, %rsp
jmp atexit@PLT
.Lrustle_omp_unregister:
endbr64
leaq .Lrustle_omp_bin(%rip), %rdi
jmp __tgt_unregister_lib@PLT"#.to_owned()
    };
    writeln!(fx.inline_asm, r#"
.hidden __rustle_omp_image_v1
.hidden __start_llvm_offload_entries
.hidden __stop_llvm_offload_entries
.pushsection .data.rel.ro.rustle_omp,"awG",@progbits,__rustle_omp_registration_v1,comdat
.balign 8
.Lrustle_omp_image:
.quad __rustle_omp_image_v1, __rustle_omp_image_v1+{len}
.quad __start_llvm_offload_entries, __stop_llvm_offload_entries
.Lrustle_omp_bin:
.long 1, 0
.quad .Lrustle_omp_image, __start_llvm_offload_entries, __stop_llvm_offload_entries
.popsection
.pushsection .text.rustle_omp,"axG",@progbits,__rustle_omp_registration_v1,comdat
{constructor}
.popsection
.pushsection .init_array.00101,"awG",@init_array,__rustle_omp_registration_v1,comdat
.balign 8
.quad .Lrustle_omp_register
.popsection
"#).unwrap();
}

// The runtime identifies the kernel by the address of its weak region
// marker. Multiple calls in one codegen unit share a single record.
fn region(fx: &mut FunctionCx<'_, '_, '_>, symbol: String) -> Value {
    let module = &mut *fx.module;
    let name = format!(".{symbol}.region_id");
    let first = module.get_name(&name).is_none();
    let id = module.declare_data(&name, Linkage::Preemptible, false, false).unwrap();
    if first {
        module.define_data(id, &data(vec![0], 1)).unwrap();
        let string = module.declare_anonymous_data(false, false).unwrap();
        let mut label = data(format!("{symbol}\0").into_bytes(), 1);
        label.set_custom_section(".llvm.rodata.offloading");
        module.define_data(string, &label).unwrap();

        let entry = module.declare_data(
            &format!(".offloading.entry.{symbol}"), Linkage::Preemptible, false, false,
        ).unwrap();
        let mut bytes = vec![0; 56];
        bytes[8] = 1; // version (u16)
        bytes[10] = 1; // OpenMP (u16)
        let mut record = data(bytes, 8);
        record.set_used(true);
        record.set_custom_section("llvm_offload_entries");
        for (offset, target) in [(16, id), (24, string)] {
            let gv = module.declare_data_in_data(target, &mut record);
            record.write_data_addr(offset, gv, 0);
        }
        module.define_data(entry, &record).unwrap();
    }
    address(fx, id)
}

fn ident(fx: &mut FunctionCx<'_, '_, '_>) -> Value {
    let module = &mut *fx.module;
    let source = module.declare_anonymous_data(false, false).unwrap();
    module.define_data(source, &data(b";unknown;unknown;0;0;;\0".to_vec(), 1)).unwrap();
    let id = module.declare_anonymous_data(false, false).unwrap();
    let mut bytes = vec![0; 24];
    bytes[4] = 2;
    bytes[12] = 22;
    let mut desc = data(bytes, 8);
    let gv = module.declare_data_in_data(source, &mut desc);
    desc.write_data_addr(16, gv, 0);
    module.define_data(id, &desc).unwrap();
    address(fx, id)
}

fn stack(fx: &mut FunctionCx<'_, '_, '_>, size: u32) -> Value {
    fx.create_stack_slot(size, 8).get_addr(fx)
}

fn put(fx: &mut FunctionCx<'_, '_, '_>, ptr: Value, offset: i32, value: Value) {
    fx.bcx.ins().store(MemFlagsData::trusted(), value, ptr, offset);
}

fn call(fx: &mut FunctionCx<'_, '_, '_>, name: &str, args: &[Value], returns: Vec<AbiParam>) {
    let params = args.iter().map(|&arg| AbiParam::new(fx.bcx.func.dfg.value_type(arg))).collect();
    let _ = fx.lib_call(name, params, returns, args);
}

pub(super) fn launch<'tcx>(
    fx: &mut FunctionCx<'_, '_, 'tcx>,
    kernel: CValue<'tcx>,
    teams: CValue<'tcx>,
    threads: CValue<'tcx>,
    cache: CValue<'tcx>,
    device: CValue<'tcx>,
    tuple: CValue<'tcx>,
    span: Span,
) {
    let tcx = fx.tcx;
    let ty::FnDef(def, params) = *kernel.layout().ty.kind() else {
        tcx.dcx().span_fatal(span, "expected a kernel function item");
    };
    let Some(params) = params.no_bound_vars() else {
        tcx.dcx().span_fatal(span, "offload kernel requires concrete parameters");
    };
    let Ok(Some(instance)) = Instance::try_resolve(tcx, fx.typing_env(), def, params) else {
        tcx.dcx().span_fatal(span, "cannot resolve offload kernel");
    };
    let abi = FullyMonomorphizedLayoutCx(tcx).fn_abi_of_instance(instance, ty::List::empty());
    if !abi.ret.layout.ty.is_unit() || abi.args.len() != tuple.layout().fields.count() {
        tcx.dcx().span_fatal(span, "expected a unit-return kernel and matching argument tuple");
    }
    let (ptr, _) = tuple.force_stack(fx);
    let tuple = CValue::by_ref(ptr, tuple.layout());
    let mut values = Vec::new();
    for (i, arg) in abi.args.iter().enumerate() {
        let value = tuple.value_field(fx, FieldIdx::from_usize(i));
        if value.layout().ty != arg.layout.ty {
            tcx.dcx().span_fatal(span, "offload argument type mismatch");
        }
        // The OpenMP mapper distinguishes pointer values from literals.
        // A transparent integer wrapper can be I64 but still has TO
        // metadata. It must never be passed to the runtime as an address.
        let region = match arg.layout.ty.kind() {
            ty::Bool | ty::Char | ty::Int(_) | ty::Uint(_) | ty::Float(_) => false,
            ty::RawPtr(inner, _) | ty::Ref(_, inner, _)
                if fx.layout_of(*inner).is_sized() || matches!(inner.kind(), ty::Slice(_)) => false,
            // Only rustc's own Region has the dynamic mapping contract.
            // The older Ohm pin has neither this item nor its ABI handler.
            ty::Adt(def, _) if Some(def.did()) == tcx.get_diagnostic_item(
                rustc_span::Symbol::intern("offload_region"),
            ) => true,
            _ => tcx.dcx().span_fatal(span, "unsupported offload kernel argument ABI"),
        };
        let fields = OffloadMetadata::handle_abi(&*fx, tcx, arg.layout.ty, arg);
        // handle_abi reports nonzero fields in increasing memory order.
        // The mapper reads the length immediately after the data pointer.
        // Reject a reordered layout before inspecting another argument.
        if region && !matches!(fields.as_slice(), [(a, _), (b, len)]
            if matches!(a.payload_size, OffloadSize::Slice { .. })
                && *len == tcx.types.usize && b.mode.contains(Flags::LITERAL))
        {
            tcx.dcx().span_fatal(span, "unsupported offload Region field order");
        }
        match (&arg.layout.backend_repr, fields.as_slice()) {
            (BackendRepr::Scalar(_), [(meta, _)]) if arg.layout.size.bytes() <= 8 => {
                values.push((value.load_scalar(fx), *meta));
            }
            (BackendRepr::ScalarPair { .. }, [(a, _), (b, _)])
                if arg.layout.field(&*fx, 0).size.bytes() <= 8
                    && arg.layout.field(&*fx, 1).size.bytes() <= 8 =>
            {
                let (x, y) = value.load_scalar_pair(fx);
                values.extend([(x, *a), (y, *b)]);
            }
            _ => tcx.dcx().span_fatal(span, "unsupported offload kernel argument ABI"),
        }
    }

    register_image(fx);
    let region = region(fx, mangle_offload_export(tcx, instance));
    let location = ident(fx);
    let null = fx.bcx.ins().iconst(types::I64, 0);
    let count = fx.bcx.ins().iconst(types::I32, values.len() as i64);
    let default_device = fx.bcx.ins().iconst(types::I64, -1);
    let [bases, ptrs, sizes, begin, kinds, end] =
        [(); 6].map(|_| stack(fx, 8 * values.len().max(1) as u32));
    for (i, &(value, meta)) in values.iter().enumerate() {
        let offset = (8 * i) as i32;
        let (base, pointer) = if meta.mode.contains(Flags::LITERAL) {
            // Store raw scalar bits in the low bytes of a zero-extended word.
            let slot = stack(fx, 8);
            put(fx, slot, 0, null);
            put(fx, slot, 0, value);
            let bits = fx.bcx.ins().load(types::I64, MemFlagsData::trusted(), slot, 0);
            (bits, slot)
        } else {
            if fx.bcx.func.dfg.value_type(value) != types::I64 {
                tcx.dcx().span_fatal(span, "expected a pointer for mapped offload data");
            }
            (value, value)
        };
        let size = match meta.payload_size {
            OffloadSize::Static(n) => fx.bcx.ins().iconst(types::I64, n as i64),
            OffloadSize::Slice { element_size } => {
                let Some(&(len, _)) = values.get(i + 1) else {
                    tcx.dcx().span_fatal(span, "offload slice requires a length");
                };
                if fx.bcx.func.dfg.value_type(len) != types::I64 {
                    tcx.dcx().span_fatal(span, "offload slice requires a usize length");
                }
                fx.bcx.ins().imul_imm_u(len, element_size as i64)
            }
        };
        put(fx, bases, offset, base);
        put(fx, ptrs, offset, pointer);
        put(fx, sizes, offset, size);
        let literal = meta.mode & (Flags::IMPLICIT | Flags::LITERAL);
        for (array, flags) in [
            (begin, literal | (meta.mode & Flags::TO)),
            (kinds, literal | Flags::TARGET_PARAM),
            (end, meta.mode & Flags::FROM),
        ] {
            let mask = fx.bcx.ins().iconst(types::I64, flags.bits() as i64);
            put(fx, array, offset, mask);
        }
    }

    // Version 3 of __tgt_kernel_arguments on x86-64 SysV and AAPCS64.
    let packet = stack(fx, 104);
    let version = fx.bcx.ins().iconst(types::I32, 3);
    let flags = fx.bcx.ins().iconst(types::I64, 64); // StrictBlocksAndThreads
    put(fx, packet, 0, version);
    put(fx, packet, 4, count);
    for (i, v) in [bases, ptrs, sizes, kinds, null, null, null, flags].into_iter().enumerate() {
        put(fx, packet, 8 + 8 * i as i32, v);
    }
    let [groups, limit] = [(teams, 72), (threads, 84)].map(|(dims, offset)| {
        let mut product = fx.bcx.ins().iconst(types::I32, 1);
        let (ptr, _) = dims.force_stack(fx);
        let addr = ptr.get_addr(fx);
        for i in [0, 4, 8] {
            let dim = fx.bcx.ins().load(types::I32, MemFlagsData::new(), addr, i);
            put(fx, packet, offset + i, dim);
            product = fx.bcx.ins().imul(product, dim);
        }
        product
    });
    let cache = cache.load_scalar(fx);
    put(fx, packet, 96, cache);
    let device = device.load_scalar(fx);
    let device = fx.bcx.ins().sextend(types::I64, device);
    let mapper = |m| [location, default_device, count, bases, ptrs, sizes, m, null, null];
    call(fx, "__tgt_target_data_begin_mapper", &mapper(begin), vec![]);
    call(fx, "__tgt_target_kernel", &[location, device, groups, limit, region, packet],
         vec![AbiParam::new(types::I32)]);
    call(fx, "__tgt_target_data_end_mapper", &mapper(end), vec![]);
}
