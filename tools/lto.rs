//! CLIF link-time optimization of closed integer leaf functions.
use object::{Object as _, ObjectSymbol as _};
use super::*;
use cranelift_codegen::inline::{Inline, InlineCommand};
use cranelift_codegen::ir::{self, InstructionData, Opcode};
use cranelift_codegen::isa::CallConv;
use rustc_codegen_ssa::back::lto::{SerializedModule, ThinShared};
use rustc_codegen_ssa::traits::ModuleBufferMethods;
use std::borrow::Cow;
use std::ffi::CString;
use std::fs;
use std::process::Command;
use std::sync::Mutex;
pub(super) const SECTION: &[u8] = b".rustle.clif.v1";
pub(crate) type Index = FxHashMap<String, Option<Function>>;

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
        || sig
            .params
            .iter()
            .chain(&sig.returns)
            .any(|p| *p != AbiParam::new(ty))
    {
        return None;
    }
    let mut bytes = vec![ty.bytes() as u8, sig.params.len() as u8];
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
                    bytes.push(0);
                    bytes.extend(imm.bits().to_le_bytes());
                }
                InstructionData::Binary { args, .. } => {
                    let code = match op {
                        Opcode::Iadd => 1,
                        Opcode::Isub => 2,
                        Opcode::Imul => 3,
                        Opcode::Band => 4,
                        Opcode::Bor => 5,
                        Opcode::Bxor => 6,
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
            if f.dfg.value_type(result) != ty {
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
    let ty = match bytes.first()? {
        8 => types::I64,
        4 => types::I32,
        _ => return None,
    };
    let count = usize::from(*bytes.get(1)?);
    if count > 4 {
        return None;
    }
    bytes = &bytes[2..];
    let mut f = Function::new();
    f.signature.call_conv = CallConv::SystemV;
    f.signature.params = vec![AbiParam::new(ty); count];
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
                let imm = i64::from_le_bytes(bytes.get(..8)?.try_into().ok()?);
                bytes = &bytes[8..];
                b.ins().iconst(ty, imm)
            }
            1..=6 => {
                let x = *values.get(usize::from(*bytes.first()?))?;
                let y = *values.get(usize::from(*bytes.get(1)?))?;
                bytes = &bytes[2..];
                match tag {
                    1 => b.ins().iadd(x, y),
                    2 => b.ins().isub(x, y),
                    3 => b.ins().imul(x, y),
                    4 => b.ins().band(x, y),
                    5 => b.ins().bor(x, y),
                    _ => b.ins().bxor(x, y),
                }
            }
            7 if bytes.len() == 1 => {
                b.ins().return_(&[*values.get(usize::from(bytes[0]))?]);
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
        let Some(Some(body)) = self.index.get(name) else {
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
    Ok(CompiledModule {
        name,
        kind: ModuleKind::Regular,
        object: Some(path),
        global_asm_object: None,
        dwarf_object: None,
        bytecode: None,
        assembly: None,
        llvm_ir: None,
    })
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
        let FatLtoInput::InMemory(m) = input else {
            return Err("incremental CLIF LTO is unsupported".into());
        };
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
    let mut inputs = Vec::new();
    for mut m in local {
        optimize(&mut m.module_llvm, &index)?;
        let compiled = AotDriver::codegen(c, &sess.prof, emitter, m, &c.module_config);
        inputs.push(compiled.object.ok_or("missing Cranelift object")?);
        inputs.extend(compiled.global_asm_object);
    }
    for (i, bytes) in objects.into_iter().enumerate() {
        inputs.push(
            native(c, format!("{stem}.upstream.{i}"), &bytes)?
                .object
                .unwrap(),
        );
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
        let cfg = buffer
            .module
            .lock()
            .unwrap()
            .as_ref()
            .unwrap()
            .module
            .target_config();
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
