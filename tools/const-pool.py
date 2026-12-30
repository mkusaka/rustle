"""Intern immutable anonymous storage within one Cranelift object module."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def change(name, old, new, count=1):
    path = src / name
    text = path.read_text()
    if text.count(old) != count:
        raise SystemExit(f"Unexpected constant lowering in {name} at {old[:45]}")
    path.write_text(text.replace(old, new))


# DataId belongs to exactly one module. Preserve the per-function work
# queue and keep named static symbols on their separate identity path.
change("driver/aot.rs", "    for (mono_item, item_data) in mono_items {",
       """    let mut constant_pool = crate::constant::Pool::default();
    for (mono_item, item_data) in mono_items {""")
change("driver/aot.rs", "                    &mut type_dbg,\n                    Function::new(),",
       "                    &mut type_dbg,\n                    &mut constant_pool,\n                    Function::new(),")
change("driver/jit.rs", "            &mut TypeDebugContext::default(),\n            cached_func,",
       """            &mut TypeDebugContext::default(),
            &mut crate::constant::Pool::default(),
            cached_func,""")
change("base.rs", "    cached_func: Function,", "    pool: &mut crate::constant::Pool,\n    cached_func: Function,")
change("base.rs", "constants_cx: ConstantCx::new(),", "constants_cx: ConstantCx::from_pool(std::mem::take(pool)),")
change("base.rs", "fx.constants_cx.finalize(fx.tcx,", "*pool = fx.constants_cx.finalize(fx.tcx,")
change("constant.rs", "pub(crate) struct ConstantCx {", """pub(crate) type Pool = FxHashMap<AllocId, DataId>;

pub(crate) struct ConstantCx {
    pool: Pool,""")
change("constant.rs", "        ConstantCx { todo: vec![], anon_allocs: FxHashMap::default() }",
       """        Self::from_pool(Pool::default())
    }

    pub(crate) fn from_pool(pool: Pool) -> Self {
        ConstantCx { pool, todo: vec![], anon_allocs: FxHashMap::default() }""")
change("constant.rs", """module: &mut dyn Module) {
        define_all_allocs(tcx, module, &mut self);""",
       """module: &mut dyn Module) -> Pool {
        define_all_allocs(tcx, module, &mut self);
        self.pool""")
# Two distinct statics may refer to the same immutable allocation. Intern
# their anonymous pointees across the entire object, just as for functions.
# Do not share the work queue or merge the named statics themselves.
change("constant.rs", """module: &mut dyn Module, def_id: DefId) -> DataId {
    let mut constants_cx = ConstantCx::new();""",
       """module: &mut dyn Module, def_id: DefId, pool: &mut Pool) -> DataId {
    let mut constants_cx = ConstantCx::new();
    constants_cx.pool = std::mem::take(pool);""")
change("constant.rs", "    constants_cx.finalize(tcx, module);",
       "    *pool = constants_cx.finalize(tcx, module);")
change("driver/aot.rs", "crate::constant::codegen_static(tcx, &mut module.module, def_id)",
       "crate::constant::codegen_static(tcx, &mut module.module, def_id, &mut constant_pool)")
change("driver/jit.rs", "crate::constant::codegen_static(tcx, &mut jit_module, def_id)",
       "crate::constant::codegen_static(tcx, &mut jit_module, def_id, &mut crate::constant::Pool::default())")
change("constant.rs", "fn data_id_for_alloc_id(\n", "fn data_id_for_alloc_id(\n    tcx: TyCtxt<'_>,\n")
change("constant.rs", "    cx.todo.push(TodoItem::Alloc(alloc_id));",
       """    if !mutability.is_mut() {
        // rustc interning compares the full allocation, including alignment,
        // initialization mask and pointer provenance. Never pool by bytes alone.
        let memory = tcx.global_alloc(alloc_id).unwrap_memory();
        let canonical = tcx.reserve_and_set_memory_dedup(memory, CTFE_ALLOC_SALT);
        if let Some(&id) = cx.pool.get(&canonical) {
            return id;
        }
        let id = module.declare_anonymous_data(false, false).unwrap();
        cx.pool.insert(canonical, id);
        cx.anon_allocs.insert(alloc_id, id);
        cx.todo.push(TodoItem::Alloc(alloc_id));
        return id;
    }
    cx.todo.push(TodoItem::Alloc(alloc_id));""")
change("constant.rs", "data_id_for_alloc_id(cx, module,", "data_id_for_alloc_id(tcx, cx, module,", 2)
change("constant.rs", "data_id_for_alloc_id(&mut fx.", "data_id_for_alloc_id(fx.tcx, &mut fx.")
for name, call in (("constant.rs", "let data_id = data_id_for_alloc_id("),
                   ("inline_asm.rs", "let data_id = crate::constant::data_id_for_alloc_id(")):
    change(name, call + "\n", call + "fx.tcx,\n")

# An all-zero pointer field may carry a relocation. Only use NOBITS for
# actual zeros, including statics explicitly placed in .bss or .tbss.
change("constant.rs", "        data.define(bytes.into_boxed_slice());", """
        let bss = section_name.is_some_and(|section| {
            let name = section.as_str();
            match module.isa().triple().binary_format {
                // COFF uses ordinary initialized data for .bss.* names.
                target_lexicon::BinaryFormat::Coff => name == ".bss",
                target_lexicon::BinaryFormat::Elf =>
                    matches!(name, ".bss" | ".tbss") || name.starts_with(".bss.") || name.starts_with(".tbss."),
                target_lexicon::BinaryFormat::Macho => {
                    // Mach-O infers the kind of canonical sections even
                    // when link_section supplies only the two names.
                    let mut parts = name.split(',').map(str::trim);
                    let canonical = match (parts.next(), parts.next()) {
                        (Some("__DATA"), Some("__mod_init_func")) => Some(("mod_init_funcs", false)),
                        (Some("__DATA"), Some("__mod_term_func")) => Some(("mod_term_funcs", false)),
                        (Some("__DATA"), Some("__thread_init")) => Some(("thread_local_init_function_pointers", false)),
                        (Some("__DATA"), Some("__thread_vars")) => Some(("thread_local_variables", false)),
                        (Some("__TEXT"), Some("__cstring")) => Some(("cstring_literals", false)),
                        (Some("__TEXT"), Some("__literal4")) => Some(("4byte_literals", false)),
                        (Some("__TEXT"), Some("__literal8")) => Some(("8byte_literals", false)),
                        (Some("__TEXT"), Some("__literal16")) => Some(("16byte_literals", false)),
                        (Some("__DATA"), Some("__thread_data")) => Some(("thread_local_regular", false)),
                        (Some("__DATA"), Some("__thread_bss")) => Some(("thread_local_zerofill", true)),
                        (Some("__DATA"), Some("__bss" | "__common")) => Some(("zerofill", true)),
                        _ => None,
                    };
                    let kind = parts.next();
                    if let Some((expected, zero_fill)) = canonical {
                        if kind.is_some_and(|actual| actual != expected) {
                            tcx.dcx().fatal(format!("Mach-O section {name} requires {expected}"));
                        }
                        if parts.next().is_none()
                            && matches!(expected, "thread_local_regular" | "thread_local_zerofill")
                            && matches!(todo_item, TodoItem::Static(id) if tcx.is_thread_local_static(id))
                        {
                            // Share the native section with unnamed TLS
                            // instead of emitting another section of that name.
                            data.custom_section = None;
                        } else if kind.is_none() {
                            data.set_custom_section(&format!("{name},{expected}"));
                        }
                        zero_fill
                    } else {
                        matches!(kind, Some("zerofill" | "thread_local_zerofill"))
                    }
                }
                _ => false,
            }
        });
        // COFF has no uninitialized TLS section. The Windows loader
        // copies template bytes, including all-zero initializers.
        let coff_tls = module.isa().triple().binary_format == target_lexicon::BinaryFormat::Coff
            && !rustle_emutls(tcx)
            && matches!(todo_item, TodoItem::Static(id) if tcx.is_thread_local_static(id));
        if coff_tls && section_name.is_some_and(|name| {
            let name = name.as_str();
            name != ".tls" && !name.starts_with(".tls$")
        }) {
            tcx.dcx().fatal("Windows thread-local section must be .tls or a .tls$ subsection");
        }
        let zero = !coff_tls && (bss || (section_name.is_none() && alloc.mutability.is_mut()))
            && alloc.provenance().ptrs().iter().next().is_none() && bytes.iter().all(|b| *b == 0);
        if bss && !zero {
            tcx.dcx().fatal("nonzero initializer or relocation in a zero-fill section");
        }
        if zero {
            data.define_zeroinit(bytes.len());
        } else {
            data.define(bytes.into_boxed_slice());
        }""")

# ObjectModule rejects named TLS and chooses PROGBITS for every custom
# section. Keep its symbol and relocation identities, then place definitions
# needing an ELF-specific section kind before writing the object.
change("unwind_module.rs", "    unwind_context: UnwindContext,",
       """    unwind_context: UnwindContext,
    gnu_retain: bool,
    named_data: Vec<(DataId, DataDescription, bool)>,""")
change("unwind_module.rs", "UnwindModule { module, unwind_context }",
       "UnwindModule { module, unwind_context, gnu_retain: false, named_data: Vec::new() }")
change("unwind_module.rs", "impl<T: Module> Module for UnwindModule<T> {",
       "impl<T: Module + 'static> Module for UnwindModule<T> {")
change("unwind_module.rs", "        self.module.define_data(data_id, data)", """
        let tls = self.module.declarations().get_data_decl(data_id).tls;
        let target = self.module.isa().triple();
        self.gnu_retain |= data.used
            && target.operating_system == target_lexicon::OperatingSystem::Linux
            && target.environment == target_lexicon::Environment::Gnu;
        let zero = matches!(data.init, cranelift_module::Init::Zeros { .. });
        if zero && !tls && target.binary_format == target_lexicon::BinaryFormat::Coff
            && data.custom_section.as_deref() == Some(".bss")
        {
            // The default COFF zero-fill section already has this name.
            // A custom section would be created as initialized data.
            let mut bss = data.clone();
            bss.custom_section = None;
            return self.module.define_data(data_id, &bss);
        }
        // JITModule has no object finalization step.
        if let Some(name) = data.custom_section.as_deref()
            && std::any::TypeId::of::<T>() == std::any::TypeId::of::<ObjectModule>()
            && self.module.target_config().pointer_bytes() == 8
            && ((target.binary_format == target_lexicon::BinaryFormat::Coff && tls)
                || (target.binary_format == target_lexicon::BinaryFormat::Elf
                    && (zero || tls || matches!(
                        name.strip_prefix('.').and_then(|x| x.split('.').next()),
                        Some("init_array" | "fini_array" | "preinit_array")
                    ))))
        {
            // Reserve the symbol without consuming any space in the default section.
            let mut placeholder = DataDescription::new();
            let coff = target.binary_format == target_lexicon::BinaryFormat::Coff;
            if coff {
                placeholder.define(Vec::new().into_boxed_slice());
            } else {
                placeholder.define_zeroinit(0);
            }
            self.module.define_data(data_id, &placeholder)?;
            // A COFF .tls$ subsection carries ordinary DATA flags.
            self.named_data.push((data_id, data.clone(), tls && !coff));
            return Ok(());
        }
        self.module.define_data(data_id, data)""")
change("unwind_module.rs", "        self.unwind_context.emit(&mut product);", """
        use cranelift_module::{Init, ModuleRelocTarget};
        use cranelift_object::object::{SectionKind, SectionFlags, RelocationFlags, elf, write};
        // GNU ld ignores SHF_GNU_RETAIN on ELFOSABI_NONE objects. Only
        // advertise the GNU extension when a section actually needs it.
        if self.gnu_retain && product.object.format() == cranelift_object::object::BinaryFormat::Elf {
            use cranelift_object::object::FileFlags;
            match &mut product.object.flags {
                flags @ FileFlags::None => *flags = FileFlags::Elf {
                    os_abi: elf::ELFOSABI_GNU, abi_version: 0, e_flags: elf::FileFlags(0),
                },
                FileFlags::Elf { os_abi, .. } if *os_abi == elf::ELFOSABI_NONE => {
                    *os_abi = elf::ELFOSABI_GNU;
                }
                _ => {}
            }
        }
        for (id, data, tls) in self.named_data {
            let symbol = product.data_symbol(id);
            let name = data.custom_section.as_deref().unwrap();
            let kind = match (tls, &data.init) {
                (true, Init::Zeros { .. }) => SectionKind::UninitializedTls,
                (false, Init::Zeros { .. }) => SectionKind::UninitializedData,
                (true, _) => SectionKind::Tls,
                (false, _) => SectionKind::Data,
            };
            let section = product.object.add_section(Vec::new(), name.as_bytes().to_vec(), kind);
            if let SectionFlags::Elf { sh_type, sh_flags } = product.object.section_flags_mut(section) {
                if data.used {
                    *sh_flags |= elf::SHF_GNU_RETAIN;
                }
                if !tls {
                    match name.split('.').nth(1) {
                        Some("init_array") => *sh_type = elf::SHT_INIT_ARRAY,
                        Some("fini_array") => *sh_type = elf::SHT_FINI_ARRAY,
                        Some("preinit_array") => *sh_type = elf::SHT_PREINIT_ARRAY,
                        _ => {}
                    }
                }
            }
            let align = data.align.unwrap_or(1);
            match &data.init {
                Init::Zeros { size } => {
                    product.object.add_symbol_bss(symbol, section, *size as u64, align);
                }
                Init::Bytes { contents } => {
                    product.object.add_symbol_data(symbol, section, contents, align);
                }
                Init::Uninitialized => unreachable!(),
            }
            for reloc in data.all_relocs(cranelift_codegen::binemit::Reloc::Abs8) {
                let target = match reloc.name {
                    ModuleRelocTarget::User { namespace: 0, index } =>
                        product.function_symbol(FuncId::from_u32(index)),
                    ModuleRelocTarget::User { namespace: 1, index } =>
                        product.data_symbol(DataId::from_u32(index)),
                    _ => unreachable!("unexpected static initializer target"),
                };
                product.object.add_relocation(section, write::Relocation {
                    offset: u64::from(reloc.offset),
                    symbol: target,
                    addend: reloc.addend,
                    flags: RelocationFlags::Generic {
                        kind: cranelift_object::object::RelocationKind::Absolute,
                        encoding: cranelift_object::object::RelocationEncoding::Generic,
                        size: 64,
                    },
                }).unwrap();
            }
        }
        self.unwind_context.emit(&mut product);""")
