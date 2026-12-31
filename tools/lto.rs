//! CLIF link-time optimization of closed integer and scalar floating-point leaf functions.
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
pub(super) const SECTION: &[u8] = b".rustle.clif.v3";
pub(super) const FP_SECTION: &[u8] = b".rustle.clif.fp.v1";

// v3 consumers must still be able to import the integer records in new
// archives. Keep the native code and a separate excluded section for FP.
// Both use the local stream's symbol + length + payload framing.
fn fp_type(tag: u8) -> Option<ir::Type> {
    match tag {
        33 => Some(types::F32),
        34 => Some(types::F64),
        _ => None,
    }
}

pub(super) fn sections(mut data: &[u8]) -> [(&'static [u8], Vec<u8>); 2] {
    let mut sections = [(SECTION, Vec::new()), (FP_SECTION, Vec::new())];
    while !data.is_empty() {
        // Only freshly encoded local records reach the object writer.
        let (_, body, rest) = record_parts(data).expect("locally encoded CLIF record");
        let fp = fp_type(body[0]).is_some();
        sections[fp as usize].1.extend_from_slice(&data[..data.len() - rest.len()]);
        data = rest;
    }
    sections
}

#[derive(Default)]
pub(crate) struct Index {
    rv64_lp64: bool,
    rv64_no_rvc: bool,
    split_session: Option<usize>,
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

    // A library's public definitions can be interposed at load time.
    // A static archive can also be linked into a shared object later.
    // Preserve calls to these symbols even if the current Rust inputs
    // contain a single strong definition.
    fn preserve_exports(&mut self, c: &CodegenContext, exports: &[String]) {
        if c.crate_types
            .iter()
            .any(|ty| *ty != rustc_structures::CrateType::Executable)
        {
            for symbol in exports {
                self.bodies.remove(symbol);
            }
        }
    }

    fn local(&mut self, module: &AotModule) {
        self.rv64_lp64 = module.module.rv64_lp64;
        self.rv64_no_rvc = self.rv64_lp64 && !module.module.isa().isa_flags().iter()
            .any(|f| f.name == "has_zca" && f.as_bool() == Some(true));
        for (_, decl) in module.module.declarations().get_functions() {
            if !matches!(decl.linkage, Linkage::Import | Linkage::Local) {
                if let Some(name) = &decl.name {
                    self.define(name);
                }
            }
        }
    }
}

// Serialize only pure expressions. Integer branches can become selects
// when both paths are non-trapping. Never speculate FP operations.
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

const CONDITIONS: [IntCC; 10] = [
    IntCC::Equal,
    IntCC::NotEqual,
    IntCC::SignedLessThan,
    IntCC::SignedLessThanOrEqual,
    IntCC::SignedGreaterThan,
    IntCC::SignedGreaterThanOrEqual,
    IntCC::UnsignedLessThan,
    IntCC::UnsignedLessThanOrEqual,
    IntCC::UnsignedGreaterThan,
    IntCC::UnsignedGreaterThanOrEqual,
];

fn width(n: u8) -> Option<ir::Type> {
    match n {
        1 => Some(types::I8),
        2 => Some(types::I16),
        4 => Some(types::I32),
        8 => Some(types::I64),
        _ => None,
    }
}

fn abi(n: u8) -> Option<AbiParam> {
    let p = AbiParam::new(width(n & 63)?);
    match n >> 6 {
        0 => Some(p),
        1 => Some(p.uext()),
        2 => Some(p.sext()),
        _ => None,
    }
}

fn encode(f: &Function) -> Option<Vec<u8>> {
    let sig = &f.signature;
    if sig.call_conv != CallConv::SystemV || sig.returns.len() != 1 || sig.params.len() > 4 {
        return None;
    }
    let param = |p: &AbiParam| {
        let n = p.value_type.bytes() as u8;
        [n, n | 64, n | 128]
            .into_iter()
            .find(|&tag| abi(tag).as_ref() == Some(p))
    };
    let ret = &sig.returns[0];
    let bytes = if let Some(tag) = [33, 34]
        .into_iter()
        .find(|&tag| ret == &AbiParam::new(fp_type(tag).unwrap()))
    {
        // A homogeneous signature and expression tree need no conversions.
        if sig.params.iter().any(|p| p != ret) {
            return None;
        }
        vec![tag, sig.params.len() as u8]
    } else {
        let mut bytes = vec![param(ret)?, sig.params.len() as u8];
        for p in &sig.params {
            bytes.push(param(p)?);
        }
        bytes
    };
    let entry = f.layout.entry_block()?;
    let params = f.dfg.block_params(entry);
    if params.len() != sig.params.len() {
        return None;
    }
    let values = params.iter().copied().zip(0u8..).collect();
    let mut expr = Expression {
        bytes,
        params: params.len() as u8,
        offsets: Vec::new(),
        budget: 32,
    };
    let ret = expr.path(f, entry, values)?;
    expr.bytes.extend([7, ret]);
    Some(expr.bytes)
}

struct Expression {
    bytes: Vec<u8>,
    params: u8,
    offsets: Vec<usize>,
    budget: u8,
}

impl Expression {
    // Share identical expressions when a join is reached from multiple paths.
    // Operand indices, widths and immediates are part of each encoding.
    fn emit(&mut self, data: &[u8]) -> Option<u8> {
        if let Some(i) = self
            .offsets
            .iter()
            .position(|&n| self.bytes[n..].starts_with(data))
        {
            return Some(self.params + i as u8);
        }
        if self.bytes.len() + data.len() > 180 {
            return None;
        }
        let id = self.params + self.offsets.len() as u8;
        self.offsets.push(self.bytes.len());
        self.bytes.extend(data);
        Some(id)
    }

    fn path(&mut self, f: &Function, block: ir::Block, mut values: Vec<(Value, u8)>) -> Option<u8> {
        // A single budget across the entire expansion also rejects loops.
        self.budget = self.budget.checked_sub(1)?;
        let fp = fp_type(self.bytes[0]);
        for inst in f.layout.block_insts(block) {
            let id = |v| {
                let v = f.dfg.resolve_aliases(v);
                values.iter().rev().find(|(x, _)| *x == v).map(|(_, n)| *n)
            };
            let mut follow = |destination: ir::BlockCall| {
                let pool = &f.dfg.value_lists;
                let block = destination.block(pool);
                let mut env = values.clone();
                for (&p, arg) in f.dfg.block_params(block).iter().zip(destination.args(pool)) {
                    let ir::BlockArg::Value(v) = arg else {
                        return None;
                    };
                    env.push((p, id(v)?));
                }
                self.path(f, block, env)
            };
            let op = f.dfg.insts[inst].opcode();
            match f.dfg.insts[inst] {
                InstructionData::Jump { destination, .. } if op == Opcode::Jump => {
                    return follow(destination);
                }
                InstructionData::Brif {
                    blocks: [yes, no], ..
                } if op == Opcode::Brif && fp.is_none() => {
                    let cond = id(*f.dfg.inst_args(inst).first()?)?;
                    let yes = follow(yes)?;
                    let no = follow(no)?;
                    return self.emit(&[32, cond, yes, no]);
                }
                _ if op == Opcode::Return => return id(*f.dfg.inst_args(inst).first()?),
                _ if op == Opcode::Nop => continue,
                _ => {}
            }
            let [result] = *f.dfg.inst_results(inst) else {
                return None;
            };
            let ty = f.dfg.value_type(result);
            if let Some(expected) = fp {
                if ty != expected {
                    return None;
                }
                let value = match f.dfg.insts[inst] {
                    InstructionData::UnaryIeee32 { imm, .. } if op == Opcode::F32const => {
                        self.emit(&[&[33u8][..], &imm.bits().to_le_bytes()].concat())?
                    }
                    InstructionData::UnaryIeee64 { imm, .. } if op == Opcode::F64const => {
                        self.emit(&[&[33u8][..], &imm.bits().to_le_bytes()].concat())?
                    }
                    InstructionData::Binary { args, .. } => {
                        let tag = match op {
                            Opcode::Fadd => 34,
                            Opcode::Fsub => 35,
                            Opcode::Fmul => 36,
                            Opcode::Fdiv => 37,
                            _ => return None,
                        };
                        self.emit(&[tag, id(args[0])?, id(args[1])?])?
                    }
                    InstructionData::Unary { arg, .. } => {
                        let tag = match op {
                            Opcode::Fneg => 38,
                            Opcode::Fabs => 39,
                            _ => return None,
                        };
                        self.emit(&[tag, id(arg)?])?
                    }
                    _ => return None,
                };
                values.push((result, value));
                continue;
            }
            let n = ty.bytes() as u8;
            if width(n)? != ty {
                return None;
            }
            let value = match f.dfg.insts[inst] {
                InstructionData::UnaryImm { imm, .. } if op == Opcode::Iconst => {
                    let mut data = [0; 10];
                    data[1] = n;
                    data[2..].copy_from_slice(&imm.bits().to_le_bytes());
                    self.emit(&data[..2 + n as usize])?
                }
                InstructionData::IntCompare { cond, args, .. } if op == Opcode::Icmp => {
                    let tag = 22 + CONDITIONS.iter().position(|&c| c == cond)? as u8;
                    self.emit(&[tag, id(args[0])?, id(args[1])?])?
                }
                InstructionData::Ternary { args, .. } if op == Opcode::Select => {
                    self.emit(&[32, id(args[0])?, id(args[1])?, id(args[2])?])?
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
                    self.emit(&[code, id(arg)?, n])?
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
                    self.emit(&[code, id(args[0])?, id(args[1])?])?
                }
                _ => return None,
            };
            values.push((result, value));
        }
        None
    }
}

fn decode(
    mut bytes: &[u8],
    config: cranelift_codegen::isa::TargetFrontendConfig,
) -> Option<Function> {
    use cranelift_frontend::{FunctionBuilder, FunctionBuilderContext};
    let tag = *bytes.first()?;
    let fp = fp_type(tag);
    let ret = if let Some(ty) = fp { AbiParam::new(ty) } else { abi(tag)? };
    let ty = ret.value_type;
    let count = usize::from(*bytes.get(1)?);
    if count > 4 {
        return None;
    }
    bytes = &bytes[2..];
    let mut f = Function::new();
    f.signature.call_conv = CallConv::SystemV;
    if fp.is_some() {
        f.signature.params.resize(count, ret);
    } else {
        for &n in bytes.get(..count)? {
            f.signature.params.push(abi(n)?);
        }
        bytes = &bytes[count..];
    }
    f.signature.returns.push(ret);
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
        if tag != 7 && fp.is_some() != matches!(tag, 33..=39) {
            return None;
        }
        let result = match tag {
            33 if ty == types::F32 => {
                let bits = u32::from_le_bytes(bytes.get(..4)?.try_into().ok()?);
                bytes = &bytes[4..];
                b.ins().f32const(ir::immediates::Ieee32::with_bits(bits))
            }
            33 if ty == types::F64 => {
                let bits = u64::from_le_bytes(bytes.get(..8)?.try_into().ok()?);
                bytes = &bytes[8..];
                b.ins().f64const(ir::immediates::Ieee64::with_bits(bits))
            }
            34..=37 => {
                let x = *values.get(usize::from(*bytes.first()?))?;
                let y = *values.get(usize::from(*bytes.get(1)?))?;
                bytes = &bytes[2..];
                match tag {
                    34 => b.ins().fadd(x, y),
                    35 => b.ins().fsub(x, y),
                    36 => b.ins().fmul(x, y),
                    _ => b.ins().fdiv(x, y),
                }
            }
            38 | 39 => {
                let x = *values.get(usize::from(*bytes.first()?))?;
                bytes = &bytes[1..];
                if tag == 38 { b.ins().fneg(x) } else { b.ins().fabs(x) }
            }
            0 => {
                let ty = width(*bytes.first()?)?;
                bytes = &bytes[1..];
                let n = ty.bytes() as usize;
                let mut data = [0; 8];
                data[..n].copy_from_slice(bytes.get(..n)?);
                bytes = &bytes[n..];
                b.ins().iconst(ty, i64::from_le_bytes(data))
            }
            1..=6 | 8..=12 | 22..=31 => {
                let x = *values.get(usize::from(*bytes.first()?))?;
                let y = *values.get(usize::from(*bytes.get(1)?))?;
                bytes = &bytes[2..];
                if !(8..=12).contains(&tag) && b.func.dfg.value_type(x) != b.func.dfg.value_type(y)
                {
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
                    12 => b.ins().rotr(x, y),
                    _ => b.ins().icmp(CONDITIONS[(tag - 22) as usize], x, y),
                }
            }
            13..=21 => {
                let arg = *values.get(usize::from(*bytes.first()?))?;
                let dst = width(*bytes.get(1)?)?;
                bytes = &bytes[2..];
                let src = b.func.dfg.value_type(arg);
                match tag {
                    13 if src.bits() > dst.bits() => b.ins().ireduce(dst, arg),
                    14 if src.bits() < dst.bits() => b.ins().sextend(dst, arg),
                    15 if src.bits() < dst.bits() => b.ins().uextend(dst, arg),
                    _ if src != dst => return None,
                    16 => b.ins().bnot(arg),
                    17 => b.ins().ineg(arg),
                    18 if src != types::I8 => b.ins().bswap(arg),
                    19 => b.ins().clz(arg),
                    20 => b.ins().ctz(arg),
                    21 => b.ins().popcnt(arg),
                    _ => return None,
                }
            }
            32 => {
                let cond = *values.get(usize::from(*bytes.first()?))?;
                let yes = *values.get(usize::from(*bytes.get(1)?))?;
                let no = *values.get(usize::from(*bytes.get(2)?))?;
                bytes = &bytes[3..];
                if b.func.dfg.value_type(yes) != b.func.dfg.value_type(no) {
                    return None;
                }
                b.ins().select(cond, yes, no)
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

fn record_parts(data: &[u8]) -> Result<(&str, &[u8], &[u8])> {
    let end = data.iter().position(|&x| x == 0).ok_or("invalid CLIF symbol")?;
    let name = std::str::from_utf8(&data[..end]).map_err(|e| e.to_string())?;
    let n = usize::from(*data.get(end + 1).ok_or("missing CLIF length")?);
    let payload = data.get(end + 2..end + 2 + n).ok_or("invalid CLIF length")?;
    Ok((name, payload, &data[end + 2 + n..]))
}

fn import(
    index: &mut Index,
    mut data: &[u8],
    config: Config,
    object: Option<(&object::File<'_>, bool)>,
) -> Result<()> {
    while !data.is_empty() {
        let (name, payload, rest) = record_parts(data)?;
        if let Some((obj, fp)) = object {
            if fp != payload.first().copied().and_then(fp_type).is_some() {
                return Err("invalid CLIF expression section".into());
            }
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
        let body = decode(payload, config).ok_or("invalid CLIF expression")?;
        index
            .bodies
            .entry(name.into())
            .and_modify(|x| *x = None)
            .or_insert(Some(body));
        data = rest;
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
            if body.signature.returns[0].value_type.is_float() {
                eprintln!("rustle-clif: imported scalar FP leaf {name}");
            }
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
fn dependencies(
    c: &CodegenContext,
    paths: &[PathBuf],
    index: &mut Index,
    config: Config,
) -> Result<Vec<Vec<u8>>> {
    use object::{ObjectSection as _, read::archive::ArchiveFile};
    let arch = match c.target_arch.as_str() {
        "aarch64" => object::Architecture::Aarch64,
        "riscv64" => object::Architecture::Riscv64,
        "x86_64" => object::Architecture::X86_64,
        _ => return Err("unsupported Cranelift LTO architecture".into()),
    };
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
                .map_err(|_| "Cranelift LTO needs native ELF64 objects for the selected target")?;
            if obj.format() != object::BinaryFormat::Elf
                || obj.architecture() != arch
                || !obj.is_64()
                || !obj.is_little_endian()
                || obj.kind() != object::ObjectKind::Relocatable
                // Reject the wrong floating-point ABI and RVE before
                // importing any leaf. RV64IM also forbids compressed code.
                || (arch == object::Architecture::Riscv64
                    && (bytes[48] & 0x0e != (if index.rv64_lp64 { 0 } else { 4 })
                        || (index.rv64_no_rvc && bytes[48] & 1 != 0)))
            {
                return Err(
                    "Cranelift LTO needs native ELF64 objects for the selected target".into(),
                );
            }
            for symbol in obj.symbols() {
                if symbol.is_definition() && symbol.is_global() {
                    if let Ok(name) = symbol.name() {
                        index.define(name);
                    }
                }
            }
            for section in obj.sections() {
                let name = section.name_bytes().ok();
                if name == Some(SECTION) || name == Some(FP_SECTION) {
                    import(
                        index,
                        section.data().map_err(|e| e.to_string())?,
                        config,
                        Some((&obj, name == Some(FP_SECTION))),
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
    replace_merged: bool,
}
static FAT: Mutex<BTreeMap<usize, Pending>> = Mutex::new(BTreeMap::new());
pub(crate) struct FatScope(usize);

impl FatScope {
    pub(super) fn split_key(sess: &Session) -> Option<usize> {
        use rustc_session::config::Lto;
        let outputs = &sess.opts.output_types;
        (matches!(sess.lto(), Lto::Thin | Lto::ThinLocal | Lto::Fat)
            && sess.split_debuginfo() != rustc_target::spec::SplitDebuginfo::Off
            && outputs.contains_key(&OutputType::Exe)
            && (outputs.contains_key(&OutputType::Object)
                || outputs.contains_key(&OutputType::Assembly)))
        .then(|| std::ptr::from_ref(sess).addr())
    }

    fn key(sess: &Session) -> Option<usize> {
        Self::split_key(sess).or_else(|| {
            (sess.lto() == rustc_session::config::Lto::Fat
                && (sess.opts.incremental.is_some()
                    || sess.split_debuginfo() != rustc_target::spec::SplitDebuginfo::Off))
                .then(|| std::ptr::from_ref(sess).addr())
        })
    }

    pub(crate) fn begin(sess: &Session) -> Option<Self> {
        let key = Self::key(sess)?;
        let previous = FAT.lock().unwrap().insert(key, Pending::default());
        assert!(previous.is_none());
        Some(Self(key))
    }

    pub(super) fn slot(sess: &Session, name: &str) -> Option<(usize, String)> {
        if sess.lto() != rustc_session::config::Lto::Fat {
            return None;
        }
        sess.opts.incremental.as_ref()?;
        Some((Self::key(sess)?, name.to_owned()))
    }

    pub(crate) fn finish(&self, sess: &Session, modules: &mut Vec<CompiledModule>) {
        let mut map = FAT.lock().unwrap();
        let pending = map.get_mut(&self.0).unwrap();
        if pending.replace_merged {
            // rustc has copied the named outputs. Restore every CGU and
            // DWO before the final link, DWP packaging and archive creation.
            for module in modules.drain(..) {
                if !sess.opts.cg.save_temps
                    && let Some(path) = module.object
                {
                    let _ = fs::remove_file(path);
                }
            }
        }
        modules.append(&mut pending.split_objects);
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
    exports: &[String],
    paths: &[PathBuf],
    modules: Vec<FatLtoInput<AotDriver>>,
) -> CompiledModule {
    fat_inner(sess, c, emitter, exports, paths, modules).unwrap_or_else(|e| sess.dcx().fatal(e))
}
fn fat_inner(
    sess: &Session,
    c: &CodegenContext,
    emitter: &SharedEmitter,
    exports: &[String],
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
    let objects = dependencies(
        c,
        paths,
        &mut index,
        first.module_llvm.module.target_config(),
    )?;
    index.preserve_exports(c, exports);
    let mut compiled = Vec::new();
    for mut m in local {
        optimize(&mut m.module_llvm, &index)?;
        let module = AotDriver::codegen(c, &sess.prof, emitter, m, &c.module_config);
        if module.object.is_none() {
            // The shared emitter already has the error. Do not try to
            // merge a failed CGU or replace its diagnostic with a new one.
            return Ok(module);
        }
        compiled.push(module);
    }
    for (i, bytes) in objects.into_iter().enumerate() {
        compiled.push(native(c, format!("{stem}.upstream.{i}"), &bytes)?);
    }
    // The fat callback has a single return slot. A relocatable merge would
    // discard the per-unit DWO paths, or the objects themselves in single
    // mode. Preserve the optimized objects for rustc's final link and DWP.
    if c.split_debuginfo != rustc_target::spec::SplitDebuginfo::Off
        && !c.module_config.emit_asm
        && !c.output_filenames.outputs.contains_key(&OutputType::Object)
    {
        let first = compiled.remove(0);
        let key = FatScope::key(sess).ok_or("missing split DWARF LTO session")?;
        FAT.lock().unwrap().get_mut(&key).unwrap().split_objects = compiled;
        return Ok(first);
    }
    merge(c, &stem, compiled, FatScope::split_key(sess))
}

fn merge(
    c: &CodegenContext,
    stem: &str,
    compiled: Vec<CompiledModule>,
    split_session: Option<usize>,
) -> Result<CompiledModule> {
    let mut inputs = Vec::new();
    for m in &compiled {
        inputs.push(m.object.as_ref().ok_or("missing Cranelift object")?);
        inputs.extend(m.global_asm_object.as_ref());
    }
    let output = c
        .output_filenames
        .temp_path_for_cgu(OutputType::Object, &format!("{stem}.lto"));
    // BFD defaults to the host emulation. Cross links require the target
    // tools even though the input is relocatable and no libraries are linked.
    let linker = match c.target_arch.as_str() {
        "aarch64" if !cfg!(target_arch = "aarch64") => "aarch64-linux-gnu-ld.bfd",
        "riscv64" if !cfg!(target_arch = "riscv64") => "riscv64-linux-gnu-ld.bfd",
        "x86_64" if !cfg!(target_arch = "x86_64") => "x86_64-linux-gnu-ld.bfd",
        _ => "ld.bfd",
    };
    let status = Command::new(linker)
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
    // For a simultaneous link keep the original objects for rustc's
    // packager. Without a link, skeletons reference the original DWO
    // paths, which in single-file mode are the CGU objects themselves.
    if let Some(key) = split_session {
        let mut map = FAT.lock().unwrap();
        let pending = map
            .get_mut(&key)
            .ok_or("missing split DWARF output session")?;
        pending.replace_merged = true;
        pending.split_objects = compiled;
    } else if !c.save_temps
        && (c.split_debuginfo == rustc_target::spec::SplitDebuginfo::Off
            || c.split_dwarf_kind != rustc_session::config::SplitDwarfKind::Single)
    {
        for path in inputs {
            let _ = fs::remove_file(path);
        }
    }
    let name = format!("{stem}.lto");
    let assembly = if c.module_config.emit_asm {
        let path = c
            .output_filenames
            .temp_path_for_cgu(OutputType::Assembly, &name);
        rustle_emit_asm(&output, &path)
            .map_err(|err| format!("writing CLIF LTO assembly: {err}"))?;
        Some(path)
    } else {
        None
    };
    Ok(CompiledModule {
        name,
        kind: ModuleKind::Regular,
        object: Some(output),
        global_asm_object: None,
        dwarf_object: None,
        bytecode: None,
        assembly,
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
    c: &CodegenContext,
    dcx: DiagCtxtHandle<'_>,
    exports: &[String],
    paths: &[PathBuf],
    inputs: Vec<ThinLtoInput<AotDriver>>,
) -> (Vec<ThinModule<AotDriver>>, Vec<WorkProduct>) {
    // A fatal unwind here can bypass rustc's shared diagnostic receiver.
    // Return no work on failure so the driver can report the queued error.
    match thin_inner(c, exports, paths, inputs) {
        Ok(modules) => (modules, vec![]),
        Err(err) => {
            dcx.err(err);
            (vec![], vec![])
        }
    }
}

fn thin_inner(
    c: &CodegenContext,
    exports: &[String],
    paths: &[PathBuf],
    inputs: Vec<ThinLtoInput<AotDriver>>,
) -> Result<Vec<ThinModule<AotDriver>>> {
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
            return Err("incremental CLIF ThinLTO is unsupported".into());
        };
        let cfg = {
            let guard = buffer.module.lock().unwrap();
            let module = guard.as_ref().unwrap();
            index.split_session = module.split_session;
            index.local(module);
            module.module.target_config()
        };
        config = Some(cfg);
        import(&mut index, buffer.data(), cfg, None)?;
        modules.push(SerializedModule::Local(buffer));
        module_names.push(CString::new(name).unwrap());
    }
    let cfg = config.ok_or("missing local ThinLTO module")?;
    let stem = module_names
        .iter()
        .min()
        .unwrap()
        .to_str()
        .unwrap()
        .to_owned();
    let objects = dependencies(c, paths, &mut index, cfg)?;
    for (i, bytes) in objects.into_iter().enumerate() {
        modules.push(SerializedModule::FromRlib(bytes));
        module_names.push(CString::new(format!("{stem}.upstream.{i}")).unwrap());
    }
    index.preserve_exports(c, exports);
    let shared = Arc::new(ThinShared {
        data: index,
        modules,
        module_names,
    });
    // rustc copies a named object or assembly output only for a single result.
    // Keep ThinLTO's per-unit optimization but schedule one job to
    // collect its objects and perform the relocatable link.
    let jobs = if c.module_config.emit_asm
        || c.output_filenames.outputs.contains_key(&OutputType::Object)
    {
        1
    } else {
        shared.modules.len()
    };
    Ok((0..jobs)
        .map(|idx| ThinModule {
            idx,
            shared: Arc::clone(&shared),
        })
        .collect())
}

pub(super) fn emit_thin(
    c: &CodegenContext,
    prof: &SelfProfilerRef,
    emitter: &SharedEmitter,
    thin: ThinModule<AotDriver>,
) -> CompiledModule {
    if !c.module_config.emit_asm
        && (!c.output_filenames.outputs.contains_key(&OutputType::Object)
            || (thin.shared.modules.len() == 1
                && c.split_debuginfo == rustc_target::spec::SplitDebuginfo::Off))
    {
        return emit_one(c, prof, emitter, thin);
    }
    let mut compiled = Vec::with_capacity(thin.shared.modules.len());
    for idx in 0..thin.shared.modules.len() {
        let unit = ThinModule {
            idx,
            shared: Arc::clone(&thin.shared),
        };
        let module = emit_one(c, prof, emitter, unit);
        if module.object.is_none() {
            return module;
        }
        compiled.push(module);
    }
    compiled.sort_by(|a, b| a.name.cmp(&b.name));
    let stem = compiled[0].name.clone();
    merge(c, &stem, compiled, thin.shared.data.split_session)
        .unwrap_or_else(|err| rustle_failed_module(emitter, stem, ModuleKind::Regular, err))
}

fn emit_one(
    c: &CodegenContext,
    prof: &SelfProfilerRef,
    emitter: &SharedEmitter,
    thin: ThinModule<AotDriver>,
) -> CompiledModule {
    let name = thin.name().to_owned();
    let SerializedModule::Local(buffer) = &thin.shared.modules[thin.idx] else {
        return native(c, name.clone(), thin.data())
            .unwrap_or_else(|err| rustle_failed_module(emitter, name, ModuleKind::Regular, err));
    };
    let mut m = buffer.module.lock().unwrap().take().unwrap();
    if let Err(err) = optimize(&mut m, &thin.shared.data) {
        return rustle_failed_module(emitter, name, ModuleKind::Regular, err);
    }
    AotDriver::codegen(
        c,
        prof,
        emitter,
        ModuleCodegen::new_regular(name, m),
        &c.module_config,
    )
}
