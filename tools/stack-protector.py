"""Lower Rust stack protection on x86-64, ARM64 and RV64 ELF AOT backends."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(name, old, new):
    path = src / name
    text = path.read_text()
    if text.count(old) != 1:
        raise SystemExit(f"Unexpected stack protection anchor in {name}")
    path.write_text(text.replace(old, new))


# Preserve the profiling suffix for existing Cargo wrappers.
replace("lib.rs", " (rustle-mcount-v1)", " (rustle-ssp-v1) (rustle-aarch64-ssp-v1) (rustle-rv64-ssp-v1) (rustle-mcount-v1)")
anchor = "    let target_tuple = crate::target_tuple(sess);"
replace("lib.rs", anchor, anchor + """
    if sess.stack_protector() != rustc_target::spec::StackProtector::None {
        let triple = sess.opts.target_triple.to_string();
        let x86_gnu = sess.target.arch == rustc_target::spec::Arch::X86_64
            && sess.target.os == rustc_target::spec::Os::Linux
            && sess.target.env == rustc_target::spec::Env::Gnu;
        if jit || sess.target.pointer_width != 64
            || !(x86_gnu || rustle_linux_arm64(&triple) || rustle_linux_rv64(&triple)
                || crate::toolchain::rustle_bare_binutils(&triple))
        {
            sess.dcx().fatal("stack protection requires a supported Linux, bare-metal or NuttX ELF64 AOT target");
        }
    }""")

# Run after tail lowering, which can turn a normal return into a tail call.
anchor = "    crate::abi::rustle_tail_exits(&mut fx);"
replace("base.rs", anchor, anchor + "\n    crate::abi::rustle_protect_stack(&mut fx);")
with (src / "abi/mod.rs").open("a") as abi:
    abi.write("\n" + Path(__file__).with_suffix(".rs").read_text())
