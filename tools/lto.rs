//! CLIF link-time optimization of closed integer leaf functions.
use super::*;
use cranelift_codegen::inline::{Inline, InlineCommand};
use cranelift_codegen::ir::{self, InstructionData, Opcode};
use cranelift_codegen::isa::CallConv;
use object::{Object as _, ObjectSymbol as _};
use rustc_codegen_ssa::back::lto::{SerializedModule, ThinShared};
use rustc_codegen_ssa::traits::ModuleBufferMethods;
use std::borrow::Cow;
use std::ffi::CString;
use std::fs;
use std::process::Command;
use std::sync::Mutex;
pub(super) const SECTION: &[u8] = b".rustle.clif.v2";
#[derive(Default)]
pub(crate) struct Index {
    bodies: FxHashMap<String, Option<Function>>,
    definitions: std::collections::HashSet<String>,
}

impl Index {
    // An alternative definition can come from a unit without summaries,
    // including weak symbols. Leave resolution to the native linker.
    fn define(&mut self, name: &str) {
        if !self.definitions.insert(name.to_owned()) {
            self.bodies.insert(name.to_owned(), None);
        }
    }

    fn local(&mut self, module: &AotModule) {
        for (_, decl) in module.module.declarations().get_functions() {
            if !matches!(decl.linkage, Linkage::Import | Linkage::Local) {
                if let Some(name) = &decl.name {
                    self.define(name);
                }
            }
        }
    }
}

// Serialize only one-entry integer expressions. Never infer semantics from
// native bytes. A branch, side effect, pointer access or unknown operation
// excludes the entire body.
pub(super) fn record(module: &mut AotModule, f: &CodegenedFunction) {
    let Some(name) = &module
        .module
        .declarations()
        .get_function_decl(f.func_id)
        .name
    else {
        return;
    };
    let Some(bytes) = encode(&f.func) else { return };
    module.summaries.extend_from_slice(name.as_bytes());
    module.summaries.push(0);
    module.summaries.push(bytes.len() as u8);
    module.summaries.extend(bytes);
}

fn encode(f: &Function) -> Option<Vec<u8>> {
    let sig = &f.signature;
    if sig.call_conv != CallConv::SystemV || sig.returns.len() != 1 || sig.params.len() > 4 {
        return None;
    }
    let ty = sig.returns[0].value_type;
    if !matches!(ty, types::I64 | types::I32)
        || sig.params.iter().chain(&sig.returns).any(|p| {
            !matches!(p.value_type, types::I32 | types::I64) || *p != AbiParam::new(p.value_type)
        })
    {
        return None;
    }
    let mut bytes = vec![ty.bytes() as u8, sig.params.len() as u8];
    bytes.extend(sig.params.iter().map(|p| p.value_type.bytes() as u8));
    let mut current = f.layout.entry_block()?;
    let mut values = f.dfg.block_params(current).to_vec();
    if values.len() != sig.params.len() {
        return None;
    }
    for _ in 0..16 {
        let mut next = None;
        for inst in f.layout.block_insts(current) {
            if bytes.len() > 180 {
                return None;
            }
            let id = |v| {
                values
                    .iter()
                    .position(|&x| x == f.dfg.resolve_aliases(v))
                    .map(|n| n as u8)
            };
            let op = f.dfg.insts[inst].opcode();
            match f.dfg.insts[inst] {
                InstructionData::Jump { destination, .. } if op == Opcode::Jump => {
                    let block = destination.block(&f.dfg.value_lists);
                    if !f.dfg.block_params(block).is_empty() {
                        return None;
                    }
                    next = Some(block);
                    break;
                }
                InstructionData::UnaryImm { imm, .. } if op == Opcode::Iconst => {
                    bytes.extend([0, f.dfg.value_type(f.dfg.first_result(inst)).bytes() as u8]);
                    bytes.extend(imm.bits().to_le_bytes());
                }
                InstructionData::Unary { arg, .. } => {
                    let code = match op {
                        Opcode::Ireduce => 13,
                        Opcode::Sextend => 14,
                        Opcode::Uextend => 15,
                        Opcode::Bnot => 16,
                        Opcode::Ineg => 17,
                        Opcode::Bswap => 18,
                        Opcode::Clz => 19,
                        Opcode::Ctz => 20,
                        Opcode::Popcnt => 21,
                        _ => return None,
                    };
                    bytes.extend([code, id(arg)?]);
                }
                InstructionData::Binary { args, .. } => {
                    let code = match op {
                        Opcode::Iadd => 1,
                        Opcode::Isub => 2,
                        Opcode::Imul => 3,
                        Opcode::Band => 4,
                        Opcode::Bor => 5,
                        Opcode::Bxor => 6,
                        Opcode::Ishl => 8,
                        Opcode::Ushr => 9,
                        Opcode::Sshr => 10,
                        Opcode::Rotl => 11,
                        Opcode::Rotr => 12,
                        _ => return None,
                    };
                    bytes.extend([code, id(args[0])?, id(args[1])?]);
                }
                _ if op == Opcode::Return => {
                    bytes.extend([7, id(*f.dfg.inst_args(inst).first()?)?]);
                    return Some(bytes);
                }
                _ if op == Opcode::Nop => continue,
                _ => return None,
            }
            let result = f.dfg.first_result(inst);
            if !matches!(f.dfg.value_type(result), types::I32 | types::I64) {
                return None;
            }
            values.push(result);
        }
        current = next?;
    }
    None
}

fn decode(
    mut bytes: &[u8],
    config: cranelift_codegen::isa::TargetFrontendConfig,
) -> Option<Function> {
    use cranelift_frontend::{FunctionBuilder, FunctionBuilderContext};
    let width = |n: u8| match n {
        8 => Some(types::I64),
        4 => Some(types::I32),
        _ => None,
    };
    let ty = width(*bytes.first()?)?;
    let count = usize::from(*bytes.get(1)?);
    if count > 4 {
        return None;
    }
    bytes = &bytes[2..];
    let mut f = Function::new();
    f.signature.call_conv = CallConv::SystemV;
    for &n in bytes.get(..count)? {
        f.signature.params.push(AbiParam::new(width(n)?));
    }
    bytes = &bytes[count..];
    f.signature.returns.push(AbiParam::new(ty));
    let mut cx = FunctionBuilderContext::new();
    let mut b = FunctionBuilder::new(&mut f, &mut cx);
    let block = b.create_block();
    b.append_block_params_for_function_params(block);
    b.switch_to_block(block);
    b.seal_block(block);
    let mut values = b.block_params(block).to_vec();
    loop {
        let (&tag, rest) = bytes.split_first()?;
        bytes = rest;
        let result = match tag {
            0 => {
                let ty = width(*bytes.first()?)?;
                bytes = &bytes[1..];
                let imm = i64::from_le_bytes(bytes.get(..8)?.try_into().ok()?);
                bytes = &bytes[8..];
                b.ins().iconst(ty, imm)
            }
            1..=6 | 8..=12 => {
                let x = *values.get(usize::from(*bytes.first()?))?;
                let y = *values.get(usize::from(*bytes.get(1)?))?;
                bytes = &bytes[2..];
                if tag <= 6 && b.func.dfg.value_type(x) != b.func.dfg.value_type(y) {
                    return None;
                }
                match tag {
                    1 => b.ins().iadd(x, y),
                    2 => b.ins().isub(x, y),
                    3 => b.ins().imul(x, y),
                    4 => b.ins().band(x, y),
                    5 => b.ins().bor(x, y),
                    6 => b.ins().bxor(x, y),
                    8 => b.ins().ishl(x, y),
                    9 => b.ins().ushr(x, y),
                    10 => b.ins().sshr(x, y),
                    11 => b.ins().rotl(x, y),
                    _ => b.ins().rotr(x, y),
                }
            }
            13..=21 => {
                let arg = *values.get(usize::from(*bytes.first()?))?;
                bytes = &bytes[1..];
                let src = b.func.dfg.value_type(arg);
                match tag {
                    13 if src == types::I64 => b.ins().ireduce(types::I32, arg),
                    14 if src == types::I32 => b.ins().sextend(types::I64, arg),
                    15 if src == types::I32 => b.ins().uextend(types::I64, arg),
                    16 => b.ins().bnot(arg),
                    17 => b.ins().ineg(arg),
                    18 => b.ins().bswap(arg),
                    19 => b.ins().clz(arg),
                    20 => b.ins().ctz(arg),
                    21 => b.ins().popcnt(arg),
                    _ => return None,
                }
            }
            7 if bytes.len() == 1 => {
                let ret = *values.get(usize::from(bytes[0]))?;
                if b.func.dfg.value_type(ret) != ty {
                    return None;
                }
                b.ins().return_(&[ret]);
                b.finalize(config);
                return Some(f);
            }
            _ => return None,
        };
        values.push(result);
    }
}

type Config = cranelift_codegen::isa::TargetFrontendConfig;
type Result<T> = std::result::Result<T, String>;

fn import(
    index: &mut Index,
    mut data: &[u8],
    config: Config,
    object: Option<&object::File<'_>>,
) -> Result<()> {
    while !data.is_empty() {
        let end = data
            .iter()
            .position(|&x| x == 0)
            .ok_or("invalid CLIF symbol")?;
        let name = std::str::from_utf8(&data[..end]).map_err(|e| e.to_string())?;
        if let Some(obj) = object {
            if !obj.symbols().any(|s| {
                s.is_definition()
                    && s.is_global()
                    && !s.is_weak()
                    && s.kind() == object::SymbolKind::Text
                    && s.name().ok() == Some(name)
            }) {
                return Err("missing strong CLIF definition".into());
            }
        }
        let n = usize::from(*data.get(end + 1).ok_or("missing CLIF length")?);
        let payload = data
            .get(end + 2..end + 2 + n)
            .ok_or("invalid CLIF length")?;
        let body = decode(payload, config).ok_or("invalid CLIF expression")?;
        index
            .bodies
            .entry(name.into())
            .and_modify(|x| *x = None)
            .or_insert(Some(body));
        data = &data[end + 2 + n..];
    }
    Ok(())
}

struct Imports<'a> {
    names: &'a cranelift_module::ModuleDeclarations,
    index: &'a Index,
}
impl Inline for Imports<'_> {
    fn inline(
        &mut self,
        caller: &Function,
        _inst: Inst,
        op: Opcode,
        callee: FuncRef,
        _args: &[Value],
    ) -> InlineCommand<'_> {
        if !matches!(op, Opcode::Call | Opcode::TryCall) {
            return InlineCommand::KeepCall;
        }
        let decl = &caller.dfg.ext_funcs[callee];
        let ir::ExternalName::User(id) = decl.name else {
            return InlineCommand::KeepCall;
        };
        let sym = &caller.params.user_named_funcs()[id];
        if sym.namespace != 0 {
            return InlineCommand::KeepCall;
        }
        let target = self.names.get_function_decl(FuncId::from_u32(sym.index));
        if target.linkage != Linkage::Import {
            return InlineCommand::KeepCall;
        }
        let Some(name) = target.name.as_deref() else {
            return InlineCommand::KeepCall;
        };
        let Some(Some(body)) = self.index.bodies.get(name) else {
            return InlineCommand::KeepCall;
        };
        if caller.dfg.signatures[decl.signature] != body.signature {
            return InlineCommand::KeepCall;
        }
        if std::env::var_os("RUSTLE_TRACE").is_some_and(|x| x == "1") {
            eprintln!("rustle-clif: inlined a CLIF LTO leaf");
        }
        InlineCommand::Inline {
            callee: Cow::Borrowed(body),
            visit_callee: false,
        }
    }
}

fn optimize(module: &mut AotModule, index: &Index) -> Result<()> {
    let names = module.module.declarations();
    for f in &mut module.codegened_functions {
        let mut cx = Context::for_function(std::mem::replace(&mut f.func, Function::new()));
        cx.inline(Imports { names, index })
            .map_err(|e| format!("CLIF inlining failed: {e:?}"))?;
        f.func = cx.func;
    }
    Ok(())
}

// rustc strips these exact members from the original archives at final link.
// Keep all native definitions, even those without an importable CLIF body.
fn dependencies(paths: &[PathBuf], index: &mut Index, config: Config) -> Result<Vec<Vec<u8>>> {
    use object::{ObjectSection as _, read::archive::ArchiveFile};
    let mut objects = Vec::new();
    for path in paths {
        let data = fs::read(path).map_err(|e| e.to_string())?;
        let list = rustc_codegen_ssa::back::rmeta_link::read_from_data(&data, path, false)
            .ok_or("missing Rust archive member list")?;
        let mut wanted = std::collections::HashSet::<String>::from_iter(list.rust_object_files);
        let archive = ArchiveFile::parse(&*data).map_err(|e| e.to_string())?;
        for member in archive.members() {
            let member = member.map_err(|e| e.to_string())?;
            let name = std::str::from_utf8(member.name()).map_err(|e| e.to_string())?;
            if !wanted.remove(name.trim()) {
                continue;
            }
            let bytes = member.data(&*data).map_err(|e| e.to_string())?;
            let obj = object::File::parse(bytes)
                .map_err(|_| "Cranelift LTO needs native x86-64 ELF inputs")?;
            if obj.format() != object::BinaryFormat::Elf
                || obj.architecture() != object::Architecture::X86_64
                || obj.kind() != object::ObjectKind::Relocatable
            {
                return Err("Cranelift LTO needs native x86-64 ELF inputs".into());
            }
            for symbol in obj.symbols() {
                if symbol.is_definition() && symbol.is_global() {
                    if let Ok(name) = symbol.name() {
                        index.define(name);
                    }
                }
            }
            for section in obj.sections() {
                if section.name_bytes().ok() == Some(SECTION) {
                    import(
                        index,
                        section.data().map_err(|e| e.to_string())?,
                        config,
                        Some(&obj),
                    )?;
                }
            }
            objects.push(bytes.to_vec());
        }
        if !wanted.is_empty() {
            return Err("missing Rust object in LTO input".into());
        }
    }
    Ok(objects)
}

fn native(c: &CodegenContext, name: String, bytes: &[u8]) -> Result<CompiledModule> {
    let path = c
        .output_filenames
        .temp_path_for_cgu(OutputType::Object, &name);
    fs::write(&path, bytes).map_err(|e| e.to_string())?;
    let mut dwarf_object = None;
    // For single-file DWARF rustc's packager reads both local objects and
    // the original rlibs. Remove only the duplicate DWO sections from our
    // private upstream copies, preserving the skeletons and original rlibs.
    if c.split_debuginfo == rustc_target::spec::SplitDebuginfo::Packed
        && c.split_dwarf_kind == rustc_session::config::SplitDwarfKind::Single
        && !matches!(&c.crate_types[..], [rustc_structures::CrateType::StaticLib])
    {
        let obj = object::File::parse(bytes).map_err(|e| e.to_string())?;
        if obj.section_by_name(".debug_info.dwo").is_some()
            || obj.section_by_name(".zdebug_info.dwo").is_some()
        {
            // A simultaneous staticlib has no DWP of its own. Give its
            // archive the upstream debug unit as an additional member.
            if c.crate_types
                .contains(&rustc_structures::CrateType::StaticLib)
            {
                let dwo = path.with_extension("dwo");
                let status = Command::new("objcopy")
                    .arg("--extract-dwo")
                    .arg(&path)
                    .arg(&dwo)
                    .status()
                    .map_err(|e| e.to_string())?;
                if !status.success() {
                    return Err(format!("CLIF LTO objcopy --extract-dwo failed: {status}"));
                }
                dwarf_object = Some(dwo);
            }
            let status = Command::new("objcopy")
                .arg("--strip-dwo")
                .arg(&path)
                .status()
                .map_err(|e| e.to_string())?;
            if !status.success() {
                return Err(format!("CLIF LTO objcopy --strip-dwo failed: {status}"));
            }
        }
    }
    Ok(CompiledModule {
        name,
        kind: ModuleKind::Regular,
        object: Some(path),
        global_asm_object: None,
        dwarf_object,
        bytecode: None,
        assembly: None,
        llvm_ir: None,
    })
}

// With incremental compilation rustc serializes each local module before
// calling fat LTO. Keep the live CLIF units until join_codegen returns.
// Session identity stays in process. Neither pointers nor handles go into
// cache files, and an old summary cannot stand in for a missing body.
use std::collections::BTreeMap;
#[derive(Default)]
struct Pending {
    inputs: BTreeMap<String, AotModule>,
    split_objects: Vec<CompiledModule>,
}
static FAT: Mutex<BTreeMap<usize, Pending>> = Mutex::new(BTreeMap::new());
pub(crate) struct FatScope(usize);

impl FatScope {
    fn key(sess: &Session) -> Option<usize> {
        (sess.lto() == rustc_session::config::Lto::Fat
            && (sess.opts.incremental.is_some()
                || sess.split_debuginfo() != rustc_target::spec::SplitDebuginfo::Off))
            .then(|| std::ptr::from_ref(sess).addr())
    }

    pub(crate) fn begin(sess: &Session) -> Option<Self> {
        let key = Self::key(sess)?;
        let previous = FAT.lock().unwrap().insert(key, Pending::default());
        assert!(previous.is_none());
        Some(Self(key))
    }

    pub(super) fn slot(sess: &Session, name: &str) -> Option<(usize, String)> {
        sess.opts.incremental.as_ref()?;
        Some((Self::key(sess)?, name.to_owned()))
    }

    pub(crate) fn finish(&self, modules: &mut Vec<CompiledModule>) {
        let mut map = FAT.lock().unwrap();
        modules.append(&mut map.get_mut(&self.0).unwrap().split_objects);
    }
}

impl Drop for FatScope {
    fn drop(&mut self) {
        let _pending = FAT
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remove(&self.0);
    }
}

pub(super) fn fat(
    sess: &Session,
    c: &CodegenContext,
    emitter: &SharedEmitter,
    paths: &[PathBuf],
    modules: Vec<FatLtoInput<AotDriver>>,
) -> CompiledModule {
    fat_inner(sess, c, emitter, paths, modules).unwrap_or_else(|e| sess.dcx().fatal(e))
}
fn fat_inner(
    sess: &Session,
    c: &CodegenContext,
    emitter: &SharedEmitter,
    paths: &[PathBuf],
    modules: Vec<FatLtoInput<AotDriver>>,
) -> Result<CompiledModule> {
    let mut local = Vec::new();
    let mut index = Index::default();
    for input in modules {
        let m = match input {
            FatLtoInput::InMemory(m) => m,
            FatLtoInput::Serialized { name, .. } => {
                let key = FatScope::key(sess).ok_or("unexpected serialized CLIF input")?;
                let module = FAT
                    .lock()
                    .unwrap()
                    .get_mut(&key)
                    .and_then(|pending| pending.inputs.remove(&name))
                    .ok_or("missing live CLIF input for incremental fat LTO")?;
                ModuleCodegen::new_regular(name, module)
            }
        };
        index.local(&m.module_llvm);
        import(
            &mut index,
            &m.module_llvm.summaries,
            m.module_llvm.module.target_config(),
            None,
        )?;
        local.push(m);
    }
    local.sort_by(|a, b| a.name.cmp(&b.name));
    let first = local.first().ok_or("missing local LTO module")?;
    let stem = first.name.clone();
    let objects = dependencies(paths, &mut index, first.module_llvm.module.target_config())?;
    let mut compiled = Vec::new();
    for mut m in local {
        optimize(&mut m.module_llvm, &index)?;
        compiled.push(AotDriver::codegen(
            c,
            &sess.prof,
            emitter,
            m,
            &c.module_config,
        ));
    }
    for (i, bytes) in objects.into_iter().enumerate() {
        compiled.push(native(c, format!("{stem}.upstream.{i}"), &bytes)?);
    }
    // The fat callback has a single return slot. A relocatable merge would
    // discard the per-unit DWO paths, or the objects themselves in single
    // mode. Preserve the optimized objects for rustc's final link and DWP.
    if c.split_debuginfo != rustc_target::spec::SplitDebuginfo::Off {
        let first = compiled.remove(0);
        let key = FatScope::key(sess).ok_or("missing split DWARF LTO session")?;
        FAT.lock().unwrap().get_mut(&key).unwrap().split_objects = compiled;
        return Ok(first);
    }
    let mut inputs = Vec::new();
    for m in compiled {
        inputs.push(m.object.ok_or("missing Cranelift object")?);
        inputs.extend(m.global_asm_object);
    }
    let output = c
        .output_filenames
        .temp_path_for_cgu(OutputType::Object, &format!("{stem}.lto"));
    let status = Command::new("ld.bfd")
        .arg("-r")
        .arg("--unique=.text*")
        .arg("--unique=.rodata*")
        .arg("--unique=.data*")
        .arg("--unique=.bss*")
        .arg("-o")
        .arg(&output)
        .args(&inputs)
        .status()
        .map_err(|e| e.to_string())?;
    if !status.success() {
        return Err(format!("CLIF LTO merge failed: {status}"));
    }
    if !c.save_temps {
        for path in inputs {
            let _ = fs::remove_file(path);
        }
    }
    Ok(CompiledModule {
        name: format!("{stem}.lto"),
        kind: ModuleKind::Regular,
        object: Some(output),
        global_asm_object: None,
        dwarf_object: None,
        bytecode: None,
        assembly: None,
        llvm_ir: None,
    })
}

pub(crate) struct Buffer {
    module: Mutex<Option<AotModule>>,
    summaries: Vec<u8>,
}
impl Buffer {
    pub(super) fn new(mut module: AotModule) -> Self {
        if let Some((key, name)) = module.fat_slot.take() {
            let summaries = module.summaries.clone();
            let previous = FAT
                .lock()
                .unwrap()
                .get_mut(&key)
                .expect("active incremental CLIF fat LTO session")
                .inputs
                .insert(name, module);
            assert!(previous.is_none());
            return Self {
                module: Mutex::new(None),
                summaries,
            };
        }
        let summaries = std::mem::take(&mut module.summaries);
        Self {
            module: Mutex::new(Some(module)),
            summaries,
        }
    }
}
impl ModuleBufferMethods for Buffer {
    fn data(&self) -> &[u8] {
        &self.summaries
    }
}

pub(super) fn thin(
    dcx: DiagCtxtHandle<'_>,
    paths: &[PathBuf],
    inputs: Vec<ThinLtoInput<AotDriver>>,
) -> (Vec<ThinModule<AotDriver>>, Vec<WorkProduct>) {
    let mut modules = Vec::new();
    let mut module_names = Vec::new();
    let mut index = Index::default();
    let mut config = None;
    for input in inputs {
        let ThinLtoInput::Red {
            name,
            buffer: SerializedModule::Local(buffer),
        } = input
        else {
            dcx.fatal("incremental CLIF ThinLTO is unsupported")
        };
        let cfg = {
            let guard = buffer.module.lock().unwrap();
            let module = guard.as_ref().unwrap();
            index.local(module);
            module.module.target_config()
        };
        config = Some(cfg);
        import(&mut index, buffer.data(), cfg, None).unwrap_or_else(|e| dcx.fatal(e));
        modules.push(SerializedModule::Local(buffer));
        module_names.push(CString::new(name).unwrap());
    }
    let cfg = config.unwrap_or_else(|| dcx.fatal("missing local ThinLTO module"));
    let stem = module_names
        .iter()
        .min()
        .unwrap()
        .to_str()
        .unwrap()
        .to_owned();
    let objects = dependencies(paths, &mut index, cfg).unwrap_or_else(|e| dcx.fatal(e));
    for (i, bytes) in objects.into_iter().enumerate() {
        modules.push(SerializedModule::FromRlib(bytes));
        module_names.push(CString::new(format!("{stem}.upstream.{i}")).unwrap());
    }
    let shared = Arc::new(ThinShared {
        data: index,
        modules,
        module_names,
    });
    (
        (0..shared.modules.len())
            .map(|idx| ThinModule {
                idx,
                shared: Arc::clone(&shared),
            })
            .collect(),
        vec![],
    )
}

pub(super) fn emit_thin(
    c: &CodegenContext,
    prof: &SelfProfilerRef,
    emitter: &SharedEmitter,
    thin: ThinModule<AotDriver>,
) -> CompiledModule {
    let dcx = DiagCtxt::new(Box::new(emitter.clone()));
    let name = thin.name().to_owned();
    let SerializedModule::Local(buffer) = &thin.shared.modules[thin.idx] else {
        return native(c, name, thin.data()).unwrap_or_else(|e| dcx.handle().fatal(e));
    };
    let mut m = buffer.module.lock().unwrap().take().unwrap();
    optimize(&mut m, &thin.shared.data).unwrap_or_else(|e| dcx.handle().fatal(e));
    AotDriver::codegen(
        c,
        prof,
        emitter,
        ModuleCodegen::new_regular(name, m),
        &c.module_config,
    )
}
