"""Instrument x86-64, AArch64 and RV64 Linux MIR function entries for mcount."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def insert_after(file, anchor, code):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected Cranelift profiling anchor in {file}")
    path.write_text(text.replace(anchor, anchor + code))


# rustc_codegen_ssa already passes -pg to the GCC linker driver. The
# SysV tail-call lowering enables frame pointers for every x86-64 CGU.
insert_after("lib.rs", "    let target_tuple = crate::target_tuple(sess);", """
    use rustc_session::config::InstrumentMcount;
    match sess.opts.unstable_opts.instrument_mcount {
        InstrumentMcount::Disabled => {}
        InstrumentMcount::Mcount(opts)
            if !jit && !opts.no_call && !opts.record
                && ((sess.target.arch == rustc_target::spec::Arch::X86_64
                        && sess.target.env == rustc_target::spec::Env::Gnu)
                    || matches!(sess.opts.target_triple.to_string().as_str(),
                        "aarch64-unknown-linux-gnu" | "riscv64gc-unknown-linux-gnu"
                        | "aarch64-unknown-linux-musl" | "riscv64gc-unknown-linux-musl"))
                && sess.target.os == rustc_target::spec::Os::Linux
                && sess.target.pointer_width == 64 => {}
        InstrumentMcount::Mcount(_) => sess.dcx().fatal(
            "mcount requires AOT on x86-64 GNU/Linux or on AArch64 or RV64GC Linux with GNU or musl"),
        InstrumentMcount::Fentry(opts)
            if !jit && !opts.no_call && !opts.record && crate::rustle_can_pad(sess) => {}
        InstrumentMcount::Fentry(_) => sess.dcx().fatal(
            "Cranelift supports only plain fentry on x86-64 GNU/Linux AOT"),
    }
""")

# Use a normal CLIF call. Register allocation then preserves live integer,
# SIMD and variadic parameters even if a custom mcount clobbers registers.
# Naked functions and global assembly bypass this MIR prelude entirely.
insert_after("abi/mod.rs", "    fx.bcx.switch_to_block(start_block);", """
    if matches!(fx.tcx.sess.opts.unstable_opts.instrument_mcount,
                rustc_session::config::InstrumentMcount::Mcount(_))
        && !matches!(fx.tcx.codegen_instance_attrs(fx.instance.def).instrument_fn,
                     Some(rustc_attr_ir::InstrumentFnAttr::Off))
    {
        let hook = fx.tcx.sess.target.mcount.as_ref();
        if matches!(fx.tcx.sess.target.arch, Arch::AArch64 | Arch::RiscV64) {
            // The profiling hook receives the caller PC in x0 (AArch64) or
            // a0 (RV64). Some target specs use a symbol prefix
            // which is not part of the ELF name.
            let caller = fx.bcx.ins().get_return_address(types::I64);
            let name = hook.strip_prefix(char::from(1)).unwrap_or(hook);
            let _ = fx.lib_call(name, vec![AbiParam::new(types::I64)], vec![], &[caller]);
        } else {
            let _ = fx.lib_call(hook, vec![], vec![], &[]);
        }
    }
""")

# The Cargo driver must distinguish patched compilers from upstream
# Cranelift builds which accept this flag but omit instrumentation.
lib = src / "lib.rs"
text = lib.read_text()
version = "Cranelift version: {}"
if text.count(version) != 1:
    raise SystemExit("Unexpected Cranelift version output")
lib.write_text(text.replace(version, version + " (rustle-fentry-v1) (rustle-mcount-v1) (rustle-aarch64-mcount-v1) (rustle-rv64-mcount-v1)"))
