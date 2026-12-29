"""Provide weak SysV memory primitives at the end of a freestanding ELF link."""
from pathlib import Path
import sys

source = Path(sys.argv[1]) / "src/lib.rs"
before = source.read_text()
anchor = "        rustc_codegen_ssa::back::link::link_binary("
if before.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift final link anchor")

# Compiler-builtins is always linked last among Rust crates. Add an ordinary
# archive there so an earlier user-provided library satisfies references first.
# A weak object in the primary CGU would prevent extraction of such a member.
before = before.replace(anchor, """        let _fallback = rustle_memory_archive(sess, &mut info, outputs);
""" + anchor)
source.write_text(before + r'''
extern crate rustc_crate_store;

struct RustleMemoryArchive(std::path::PathBuf);

impl Drop for RustleMemoryArchive {
    fn drop(&mut self) {
        for member in ["memory.o", "memory.a"] {
            let _ = std::fs::remove_file(self.0.join(member));
        }
        let _ = std::fs::remove_dir(&self.0);
    }
}

fn rustle_memory_archive(
    sess: &Session,
    info: &mut CrateInfo,
    outputs: &OutputFilenames,
) -> Option<RustleMemoryArchive> {
    use rustc_codegen_ssa::back::archive::{
        ArArchiveBuilderBuilder, ArchiveBuilderBuilder, ArchiveEntryKind,
    };

    if info.crate_types != [rustc_structures::CrateType::Executable]
        || sess.opts.target_triple.to_string() != "x86_64-unknown-linux-gnu"
        || !sess.opts.unstable_opts.link_native_libraries
        || info.used_crates.iter().any(|cnum| info.crate_name[cnum].as_str() == "std")
    {
        return None;
    }
    let builtins = info.compiler_builtins?;
    // A precompiled, unwind-enabled core can retain real cleanup edges even
    // when this executable uses panic=abort. Import the GNU unwinder through
    // rustc's ELF import library mechanism, as needed. Linking the build
    // host's libgcc_s directly against a selective raw libc import would
    // require *all* of libgcc_s's glibc dependencies in the libc stub.
    use rustc_structures::NativeLibKind;
    let raw = |name: &str| {
        info.used_libraries.iter().chain(info.native_libraries.values().flatten()).any(|lib| {
            matches!(lib.kind, NativeLibKind::RawDylib { .. })
                && lib.verbatim && lib.name.as_str() == name
        })
    };
    if !sess.crt_static(Some(rustc_structures::CrateType::Executable))
        && raw("libc.so.6") && !raw("libgcc_s.so.1")
    {
        info.used_libraries.push(rustc_codegen_ssa::NativeLib {
            kind: NativeLibKind::RawDylib { as_needed: Some(true) },
            name: Symbol::intern("libgcc_s.so.1"),
            verbatim: true,
            cfg: None,
            dll_imports: vec![rustc_crate_store::DllImport {
                name: Symbol::intern("_Unwind_Resume"),
                import_name_type: None,
                calling_convention: rustc_crate_store::DllCallingConvention::C,
                span: rustc_span::DUMMY_SP,
                symbol_type: rustc_crate_store::DllImportSymbolType::Function,
                size: rustc_abi::Size::ZERO,
            }],
        });
    }
    let mut asm = String::new();
    let cet = rustle_cet(sess);
    if cet != 0 {
        asm.push_str(&format!(
            ".pushsection .note.gnu.property,\"a\",@note\n.balign 8\n\
             .long 4,16,5,0x00554e47,0xc0000002,4,{cet},0\n.popsection\n",
        ));
    }
    let compare = r"
        xor %eax, %eax
        mov %rdx, %rcx
        test %rcx, %rcx
        je 2f
        repe cmpsb
        je 2f
        movzbl -1(%rdi), %eax
        movzbl -1(%rsi), %edx
        sub %edx, %eax
    2:";
    // The SysV ABI guarantees DF is clear at entry. Copy overlaps
    // backwards without setting DF, including in the presence of signals.
    let copy = r"
        mov %rdi, %rax
        mov %rdx, %rcx
        rep movsb";
    let move_bytes = r"
        mov %rdi, %rax
        mov %rdx, %rcx
        mov %rdi, %r8
        sub %rsi, %r8
        cmp %rcx, %r8
        jae 2f
    1:
        dec %rcx
        movb (%rsi,%rcx), %dl
        movb %dl, (%rdi,%rcx)
        test %rcx, %rcx
        jne 1b
        jmp 3f
    2:
        rep movsb
    3:";
    let fill = r"
        mov %rdi, %r8
        mov %esi, %eax
        mov %rdx, %rcx
        rep stosb
        mov %r8, %rax";
    let ret = crate::rustle_return(sess);
    let (begin, end) = if sess.must_emit_unwind_tables() {
        (".cfi_startproc", ".cfi_endproc")
    } else {
        ("", "")
    };
    for (name, body) in [
        ("memcpy", copy), ("memmove", move_bytes), ("memset", fill),
        ("memcmp", compare), ("bcmp", compare),
    ] {
        // GNU ld can discard each unused definition independently.
        // A user-provided strong symbol has precedence over this leaf.
        asm.push_str(&format!(r#"
            .att_syntax prefix
            .pushsection .text.rustle.{name},"ax",@progbits
            .weak {name}
            .type {name}, @function
            .p2align 4
        {name}:
            {begin}
            endbr64
            {body}
            {ret}
            {end}
            .size {name}, .-{name}
            .popsection
        "#));
    }

    let error = || -> ! { sess.dcx().fatal("cannot prepare the freestanding memory archive") };
    let dir = outputs.temp_path_ext_for_cgu("tmp", "rustle_memory");
    let dir = std::path::absolute(dir).unwrap_or_else(|_| error());
    std::fs::create_dir(&dir).unwrap_or_else(|_| error());
    let guard = RustleMemoryArchive(dir);
    let object = guard.0.join("memory.o");
    let archive = guard.0.join("memory.a");
    let config = crate::global_asm::GlobalAsmConfig::new(sess);
    crate::global_asm::compile_global_asm(&config, asm, &object)
        .unwrap_or_else(|_| error());
    let mut builder = ArArchiveBuilderBuilder.new_archive_builder(sess);
    builder.add_file(&object, ArchiveEntryKind::Other);
    if !builder.build(&archive, None) {
        error();
    }
    let name = rustc_span::Symbol::intern(archive.to_str().unwrap_or_else(|| error()));
    info.native_libraries.entry(builtins).or_default().push(rustc_codegen_ssa::NativeLib {
        kind: rustc_structures::NativeLibKind::LinkArg,
        name,
        verbatim: true,
        cfg: None,
        dll_imports: Vec::new(),
    });
    Some(guard)
}
''')
