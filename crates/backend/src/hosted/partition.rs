//! Keep the compiler's partitioner and take ownership only of functions
//! accepted by Quick. The other items remain in their original CGUs.
use super::leaf;
use rustc_middle::{
    mono::{CodegenUnit, MonoItemPartitions},
    ty::TyCtxt,
    util::Providers,
};
use rustc_session::{
    Session,
    config::{CFProtection, FunctionReturn, InstrumentMcount, Lto, OutputType},
};
use rustc_structures::CrateType;
use rustc_target::spec::{FramePointer, StackProtector};
use std::{
    collections::BTreeMap,
    env,
    io::{self, Read, Write},
    path::Path,
    process::{Command, Stdio},
    sync::{Mutex, OnceLock},
};

type Partition = for<'tcx> fn(TyCtxt<'tcx>, ()) -> MonoItemPartitions<'tcx>;
static STOCK: OnceLock<Partition> = OnceLock::new();
// rustc's provider is a function pointer. Key owned output by live session;
// the backend consumes it once before starting the second backend.
static PLANS: Mutex<BTreeMap<usize, Plan>> = Mutex::new(BTreeMap::new());
fn key(sess: &Session) -> usize {
    std::ptr::from_ref(sess).addr()
}
pub fn install(p: &mut Providers) {
    STOCK.get_or_init(|| p.queries.collect_and_partition_mono_items);
    p.queries.collect_and_partition_mono_items = partition;
}
#[derive(Default)]
pub struct Plan {
    pub count: usize,
    pub remaining: usize,
    asm: Vec<u8>,
}
pub fn take(tcx: TyCtxt<'_>) -> Plan {
    let _ = tcx.collect_and_partition_mono_items(());
    PLANS
        .lock()
        .unwrap()
        .remove(&key(tcx.sess))
        .unwrap_or_default()
}

impl Plan {
    pub fn assemble(self, path: &Path) -> io::Result<()> {
        let mut cc = Command::new("as")
            .args(["--64", "-o"])
            .arg(path)
            .arg("-")
            .stdin(Stdio::piped())
            .spawn()?;
        let write = cc.stdin.take().unwrap().write_all(&self.asm);
        if !cc.wait()?.success() {
            return Err(io::Error::other("could not assemble Quick object"));
        }
        write
    }
}
fn quick(leaves: &[leaf::Leaf], path: &Path) -> io::Result<Vec<Vec<u8>>> {
    if env::var("RUSTLE_MODE").as_deref() == Ok("daemon")
        && matches!(
            env::var("RUSTLE_ENGINE").as_deref(),
            Ok("direct" | "cranelift")
        )
        && let Ok(code) = rustle_transport::mixed::leaves(
            &leaves
                .iter()
                .map(|f| f.words.as_slice())
                .collect::<Vec<_>>(),
        )
    {
        return Ok(code);
    }
    let mut packet = Vec::from(*b"RSL2");
    packet.extend((leaves.len() as u32).to_le_bytes());
    for f in leaves {
        for word in &f.words {
            packet.extend(word.to_le_bytes());
        }
    }
    let mut child = Command::new(path)
        .arg("--leaves")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    let written = child.stdin.take().unwrap().write_all(&packet);
    let output = child.wait_with_output()?;
    written?;
    if !output.status.success() {
        return Err(io::Error::other(
            "Quick leaf adapter failed, rebuild the Rustle tools",
        ));
    }
    let mut bytes = output.stdout.as_slice();
    let mut results = Vec::new();
    for _ in leaves {
        let mut len = [0u8; 4];
        bytes.read_exact(&mut len)?;
        let size = u32::from_le_bytes(len) as usize;
        let Some((code, rest)) = bytes.split_at_checked(size) else {
            return Err(io::Error::other("truncated Quick result"));
        };
        results.push(code.to_vec());
        bytes = rest;
    }
    if !bytes.is_empty() {
        return Err(io::Error::other("trailing Quick output"));
    }
    Ok(results)
}

// Quick emits raw leaf instructions. Leave requests for additional entry,
// return, frame or profiling instructions with the compiler that implements them.
fn plain_codegen(s: &Session) -> bool {
    let cg = &s.opts.cg;
    let opts = &s.opts.unstable_opts;
    !cg.linker_plugin_lto.enabled()
        && cg.force_frame_pointers == FramePointer::MayOmit
        && cg.force_unwind_tables != Some(true)
        && opts.cf_protection == CFProtection::None
        && opts.function_return == FunctionReturn::Keep
        && !opts.indirect_branch_cs_prefix
        && opts.instrument_mcount == InstrumentMcount::Disabled
        && opts.instrument_xray.is_none()
        && opts.patchable_function_entry == Default::default()
        && !opts.emit_stack_sizes
        && s.stack_protector() == StackProtector::None
}

fn partition(tcx: TyCtxt<'_>, (): ()) -> MonoItemPartitions<'_> {
    let mut timer = super::PhaseTimer::start();
    let mut parts = STOCK.get().unwrap()(tcx, ());
    timer.mark("stock_partition");
    let s = tcx.sess;
    let mut plan = Plan {
        remaining: parts.codegen_units.iter().map(|u| u.items().len()).sum(),
        ..Plan::default()
    };
    let adapter = env::var_os("RUSTLE_MIR_ADAPTER");
    if let Some(path) = adapter
        && s.opts.target_triple.to_string() == "x86_64-unknown-linux-gnu"
        && matches!(
            tcx.crate_types(),
            [CrateType::Executable] | [CrateType::Rlib]
        )
        // A downstream LTO link extracts bitcode from every Rust object in
        // the rlib, including any supplemental object registered by Rustle.
        && !(tcx.crate_types() == [CrateType::Rlib] && s.opts.cg.embed_bitcode)
        && plain_codegen(s)
        && matches!(s.lto(), Lto::No | Lto::ThinLocal)
        && s.opts.output_types.should_link()
        && s.opts.output_types.keys().all(|o| {
            matches!(
                o,
                OutputType::Exe | OutputType::Metadata | OutputType::DepInfo
            )
        })
        && !s.instrument_coverage()
        && s.sanitizers().is_empty()
        && matches!(
            s.opts.cg.profile_generate,
            rustc_session::config::SwitchWithOptPath::Disabled
        )
        && s.opts.cg.profile_use.is_none()
    {
        let mut items = vec![];
        let mut leaves = vec![];
        for unit in parts.codegen_units {
            for (&item, &data) in unit.items() {
                if let Some(leaf) = leaf::lower(tcx, item, data) {
                    leaves.push(leaf);
                    items.push(item);
                }
            }
        }
        timer.mark("leaf_scan");
        if !leaves.is_empty() && leaves.len() < 65536 {
            let result = quick(&leaves, Path::new(&path))
                .unwrap_or_else(|e| s.dcx().fatal(format!("Rustle: {e}")));
            timer.mark("quick_compile");
            let mut selected = std::collections::HashSet::new();
            for ((f, item), code) in leaves.into_iter().zip(items).zip(result) {
                if code.is_empty() {
                    continue;
                }
                if !selected.insert(item) {
                    s.dcx().fatal("Rustle: duplicate Quick symbol");
                }
                let n = f.name;
                writeln!(plan.asm,".section .text.rustle.{n},\"ax\",@progbits\n.p2align 4\n.globl {n}\n.type {n},@function").unwrap();
                if f.hidden {
                    writeln!(plan.asm, ".hidden {n}").unwrap();
                }
                writeln!(plan.asm, "{n}:").unwrap();
                for chunk in code.chunks(24) {
                    let values = chunk
                        .iter()
                        .map(u8::to_string)
                        .collect::<Vec<_>>()
                        .join(",");
                    writeln!(plan.asm, ".byte {values}").unwrap();
                }
                writeln!(plan.asm, ".size {n},.-{n}").unwrap();
            }
            timer.mark("quick_format");
            plan.count = selected.len();
            plan.remaining -= plan.count;
            if plan.count != 0 {
                writeln!(plan.asm, ".section .note.GNU-stack,\"\",@progbits").unwrap();
                parts.codegen_units =
                    tcx.arena
                        .alloc_from_iter(parts.codegen_units.iter().map(|u| {
                            let mut copy = CodegenUnit::new(u.name());
                            copy.set_symbol_name(u.symbol_name());
                            if u.is_primary() {
                                copy.make_primary();
                            }
                            if u.is_code_coverage_dead_code_cgu() {
                                copy.make_code_coverage_dead_code_cgu();
                            }
                            for (&item, &data) in u.items() {
                                if !selected.contains(&item) {
                                    copy.items_mut().insert(item, data);
                                }
                            }
                            copy.compute_size_estimate();
                            copy
                        }));
                timer.mark("repartition");
            }
        }
    }
    PLANS.lock().unwrap().insert(key(s), plan);
    parts
}
