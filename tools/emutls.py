"""Lower emulated TLS descriptors and accesses before CLIF selection."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(name, old, new, count=1):
    path = src / name
    text = path.read_text()
    if text.count(old) != count:
        raise SystemExit(f"Unexpected emutls anchor in {name}: {old}")
    path.write_text(text.replace(old, new))


# The import must have the descriptor name too. Using the original name
# here would pass an unrelated native TLS slot to the emutls runtime.
anchor = "    if let Some(import_linkage) = attrs.import_linkage {"
replace("constant.rs", anchor, """    let tls = attrs.flags.contains(CodegenFnAttrFlags::THREAD_LOCAL);
    let emulated = tls && rustle_emutls(tcx);
    if emulated {
        // The section holds the template bytes, not a native TLS slot or
        // the runtime's writable descriptor. Native TLS and NOBITS names
        // would let the linker reinterpret or discard initialized bytes.
        if definition && let Some(section) = attrs.link_section {
            let name = section.as_str();
            if (module.isa().triple().binary_format == target_lexicon::BinaryFormat::Coff
                && (name == ".tls" || name.starts_with(".tls$")))
                || (tcx.sess.target.is_like_darwin && name.split(',').skip(1).any(|part| {
                    let part = part.trim();
                    part.starts_with("__thread") || part.starts_with("thread_local")
                        || matches!(part, "__bss" | "__common" | "zerofill")
                }))
            {
                tcx.dcx().span_fatal(
                    tcx.def_span(def_id),
                    "native TLS and zero-fill sections are unsupported for emulated TLS",
                );
            }
            for reserved in [".tdata", ".tbss", ".bss", ".gnu.linkonce.td", ".gnu.linkonce.tb"] {
                if name == reserved || name.strip_prefix(reserved).is_some_and(|s| s.starts_with('.')) {
                    tcx.dcx().span_fatal(
                        tcx.def_span(def_id),
                        "native TLS and zero-fill sections are unsupported for emulated TLS",
                    );
                }
            }
        }
    }

""" + anchor)
# available.py models foreign statics with explicit linkage as a private
# pointer cell. Only the cell is per-thread. The possibly missing symbol
# remains an ordinary (non-TLS) import whose address initializes the cell.
replace("constant.rs", """        let tls = attrs.flags.contains(CodegenFnAttrFlags::THREAD_LOCAL);
        let ref_data_id = module.declare_data(&ref_name, Linkage::Local, false, tls).unwrap();""",
        """        let ref_name = if emulated {
            let name = format!("__emutls_v.{ref_name}");
            if let Some(FuncOrDataId::Data(id)) = module.get_name(&name) {
                return id;
            }
            name
        } else {
            ref_name
        };
        let ref_data_id = module.declare_data(&ref_name, Linkage::Local, emulated, tls && !emulated).unwrap();""")
anchor = "        match module.define_data(ref_data_id, &data) {"
replace("constant.rs", anchor, """        if emulated {
            rustle_define_emutls(module, ref_data_id, &data, u64::from(pointer_ty(tcx).bytes()), align);
            return ref_data_id;
        }
""" + anchor)
# Weak definitions retain get_static_linkage's ELF binding. Their users
# still need a descriptor. An undefined weak reference alone does not
# pull a defining member from an rlib and could pass NULL to libgcc.
anchor = "    let linkage = if definition {"
replace("constant.rs", anchor, """    let linkage = if emulated && !definition {
        Linkage::Import
    } else if definition {""")
replace("constant.rs", """    match module.declare_data(
        symbol_name,
        linkage,
        definition_writable,
        attrs.flags.contains(CodegenFnAttrFlags::THREAD_LOCAL),
    ) {""", """    let descriptor;
    let symbol_name = if emulated {
        descriptor = format!("__emutls_v.{symbol_name}");
        descriptor.as_str()
    } else {
        symbol_name
    };
    match module.declare_data(symbol_name, linkage, definition_writable || emulated, tls && !emulated) {""")
replace("constant.rs", "fx.bcx.ins().tls_value(fx.pointer_type, local_data_id)",
        "rustle_tls_address(fx, data_id, local_data_id)", 2)
anchor = "        module.define_data(data_id, &data).unwrap();"
replace("constant.rs", anchor, """        if let TodoItem::Static(def_id) = todo_item
            && rustle_emutls(tcx) && tcx.is_thread_local_static(def_id)
        {
            rustle_define_emutls(module, data_id, &data, alloc.len() as u64, alloc.align.bytes());
            continue;
        }
""" + anchor)
with (src / "constant.rs").open("a") as out:
    out.write("\n" + Path(__file__).with_suffix(".rs").read_text())

# Keep the visibility applied after CLIF codegen on the actual exported
# symbol. The driver already uses this spelling in its export map.
anchor = "                module.elf_visibility.push((name.to_owned(), item_data.visibility));"
replace("driver/aot.rs", anchor, """                let symbol = if crate::constant::rustle_emutls(tcx)
                    && tcx.is_static(instance.def_id()) && tcx.is_thread_local_static(instance.def_id())
                {
                    format!("__emutls_v.{name}")
                } else {
                    name.to_owned()
                };
                module.elf_visibility.push((symbol, item_data.visibility));""")
# A debugger must not interpret the control object as the variable value.
# Wrap both the ordinary expression and split-dwarf.py's address index.
anchor = "\n        let mut expr = Expression::new();"
replace("debuginfo/mod.rs", anchor, """
        if !crate::constant::rustle_emutls(tcx) || !tcx.is_thread_local_static(def_id) {""" + anchor)
anchor = "\n        entry.set(gimli::DW_AT_location, AttributeValue::Exprloc(expr));"
replace("debuginfo/mod.rs", anchor, anchor + "\n        }")
# Assembly symbol operands cannot represent a call to resolve a TLS slot.
anchor = "            InlineAsmOperand::SymStatic { def_id } => {"
replace("inline_asm.rs", anchor, anchor + """
                if crate::constant::rustle_emutls(fx.tcx) && fx.tcx.is_thread_local_static(def_id) {
                    fx.tcx.dcx().fatal("assembly symbol operands are unsupported for emulated TLS");
                }""")
anchor = "                    GlobalAsmOperandRef::SymThreadLocalStatic { def_id } => {"
replace("global_asm.rs", anchor, anchor + """
                        if crate::constant::rustle_emutls(tcx) {
                            tcx.dcx().fatal("assembly symbol operands are unsupported for emulated TLS");
                        }""")

# rustc decorates exported TLS names for emutls, but carries their original
# TLS kind into symbols.o. BFD rejects those undefined STT_TLS symbols when
# the archive supplies ordinary writable descriptor objects. Normalize only
# this linker's copy, including for a separate -Zlink-only invocation.
replace("lib.rs", "extern crate rustc_middle;", "extern crate rustc_metadata;\nextern crate rustc_middle;")
# The model is not serialized in CrateInfo. In particular, the user can
# name a *native* symbol __emutls_v.X. Mark only emulated -Zno-link jobs
# after LTO has finalized their CGUs and work products. CompiledModule.name
# is a serialized String, separate from every on-disk artifact path. A
# NUL cannot occur in a real CGU name. Remove the suffix before linking.
anchor = "extern crate rustc_middle;"
replace("lib.rs", anchor, anchor + r"""
const RUSTLE_EMUTLS_RLINK: &str = "\0rustle-emutls-v1";""")
anchor = "        // Preserve rustc query caching but never publish reusable object"
replace("lib.rs", anchor, """        if sess.opts.unstable_opts.no_link
            && sess.tls_model() == rustc_target::spec::TlsModel::Emulated
            && crate::constant::rustle_emutls_target(&sess.opts.target_triple.to_string())
            && let Some(module) = result.0.modules.first_mut().or(result.0.allocator_module.as_mut())
        {
            module.name.push_str(RUSTLE_EMUTLS_RLINK);
        }
""" + anchor)
anchor = "    fn join_codegen("
replace("lib.rs", anchor, """    fn link(
        &self,
        sess: &Session,
        mut modules: CompiledModules,
        mut info: CrateInfo,
        metadata: rustc_metadata::EncodedMetadata,
        outputs: &OutputFilenames,
    ) {
        use rustc_middle::middle::exported_symbols::SymbolExportKind;
        let emulated = if sess.opts.unstable_opts.link_only {
            let module = modules.modules.first_mut().or(modules.allocator_module.as_mut());
            module.is_some_and(|module| {
                if !module.name.ends_with(RUSTLE_EMUTLS_RLINK) {
                    return false;
                }
                module.name.truncate(module.name.len() - RUSTLE_EMUTLS_RLINK.len());
                true
            })
        } else {
            sess.tls_model() == rustc_target::spec::TlsModel::Emulated
        };
        if emulated && crate::constant::rustle_emutls_target(&sess.opts.target_triple.to_string()) {
            for (name, kind) in info.linked_symbols.values_mut().flatten() {
                if name.starts_with("__emutls_v.") && matches!(*kind, SymbolExportKind::Tls) {
                    *kind = SymbolExportKind::Data;
                }
            }
        }
        rustc_codegen_ssa::back::link::link_binary(
            sess,
            &rustc_codegen_ssa::back::archive::ArArchiveBuilderBuilder,
            modules,
            info,
            metadata,
            outputs,
            self.name(),
        );
    }

""" + anchor)

# JITModule has no platform TLS section or loader-assigned module index.
# Reject local TLS before declaring either the static or its accessor.
anchor = "        super::predefine_mono_items(tcx, &mut jit_module, &mono_items);"
replace("driver/jit.rs", anchor, """        if tcx.sess.target.is_like_windows
            && tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
            && mono_items.iter().any(|(item, _)| matches!(item, MonoItem::Static(id)
                if tcx.is_thread_local_static(*id)))
        {
            tcx.dcx().fatal("Windows ARM64 thread-local storage requires AOT code generation");
        }
""" + anchor)
