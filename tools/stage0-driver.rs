//! Bootstrap the GNU-as backend with the pinned nightly's Cranelift preview.
//! The preview re-executes the current compiler with a synthetic global_asm!
//! crate. Decode only its exact GNU/Linux requests, before rustc selects LLVM.
//! The nightly driver itself still links libLLVM.
#![feature(rustc_private)]
extern crate rustc_driver;

use std::io::{self, Read, Write};
use std::os::unix::process::CommandExt;
use std::process::{Command, ExitCode, Stdio};

// Keep the envelope in sync with rustc_codegen_cranelift/src/global_asm.rs.
// Strip the indentation supplied by that driver, preserving all user bytes.
const PREFIX: &str = concat!(
    "\n                #![feature(decl_macro, no_core, rustc_attrs)]",
    "\n                #![allow(internal_features)]",
    "\n                #![no_core]",
    "\n                #[rustc_builtin_macro]",
    "\n                #[rustc_macro_transparency = \"semiopaque\"]",
    "\n                macro global_asm() { /* compiler built-in */ }",
    "\n                global_asm!(r###\"\n                ",
);
const SUFFIX: &str = "\n                \"###);\n                ";

fn assemble(target: &str, out: &str) -> io::Result<ExitCode> {
    let mut input = String::new();
    io::stdin().read_to_string(&mut input)?;
    let body = input
        .strip_prefix(PREFIX)
        .and_then(|s| s.strip_suffix(SUFFIX))
        .ok_or_else(|| io::Error::other("Unexpected Cranelift assembly wrapper"))?;
    let code = body.replace("{{", "{").replace("}}", "}");
    if code.replace('{', "{{").replace('}', "}}") != body {
        return Err(io::Error::other("Unexpected Cranelift assembly escaping"));
    }
    let (assembler, abi) = match target {
        "x86_64-unknown-linux-gnu" if cfg!(target_arch = "x86_64") => ("as", "--64"),
        "aarch64-unknown-linux-gnu" if cfg!(target_arch = "aarch64") => ("as", "-mabi=lp64"),
        "aarch64-unknown-linux-gnu" => ("aarch64-linux-gnu-as", "-mabi=lp64"),
        _ => return Err(io::Error::other("Unexpected stage0 assembler target")),
    };
    let mut child = Command::new(assembler)
        .args([abi, "-o", out])
        .stdin(Stdio::piped())
        .spawn()?;
    let write = child.stdin.take().unwrap().write_all(code.as_bytes());
    let status = child.wait()?;
    write?;
    Ok(if status.success() {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    })
}

fn main() -> io::Result<ExitCode> {
    let argv: Vec<_> = std::env::args().skip(1).collect();
    let args: Vec<_> = argv.iter().map(String::as_str).collect();
    match args.as_slice() {
        [
            "--target",
            target @ ("x86_64-unknown-linux-gnu" | "aarch64-unknown-linux-gnu"),
            "--crate-type",
            "staticlib",
            "--emit",
            "obj",
            "-o",
            out,
            "-",
            "-Abad_asm_style",
            "-Zcodegen-backend=llvm",
            "-Zunstable-options",
        ] => assemble(target, out),
        // Cargo uses clif-rustc. Some build scripts invoke RUSTC directly,
        // even when probing features or compiling a small test program.
        _ if args.iter().any(|s| {
            s.starts_with("-Zcodegen-backend=") && *s != "-Zcodegen-backend=cranelift"
        }) =>
        {
            Err(io::Error::other("Expected the stage0 Cranelift backend"))
        }
        _ if args.contains(&"-Zcodegen-backend=cranelift") => Ok(rustc_driver::main()),
        _ => {
            let wrapper = std::env::var_os("RUSTC_WRAPPER")
                .ok_or_else(|| io::Error::other("Missing stage0 compiler wrapper"))?;
            Err(Command::new(wrapper)
                .arg(std::env::current_exe()?)
                .args(args)
                .exec())
        }
    }
}
