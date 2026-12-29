"""Provide weak SysV memory primitives for a freestanding Cranelift executable."""
from pathlib import Path
import sys

driver = Path(sys.argv[1]) / "src/driver/aot.rs"
before = driver.read_text()
anchor = "    crate::main_shim::maybe_create_entry_wrapper(tcx, &mut module.module, false, cgu.is_primary());"
if before.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift primary CGU anchor")

# Cranelift's generated core can reference C memory operations even if
# user MIR has no copies. Keep the fallback out of std and every library.
# In particular a raw-dylib import of selected libc versions is not a
# license to add a dependency on the build machine's default libc.
driver.write_text(before.replace(anchor, r'''
    if cgu.is_primary()
        && tcx.sess.opts.output_types.should_link()
        && tcx.crate_types().contains(&rustc_structures::CrateType::Executable)
        && tcx.sess.opts.target_triple.to_string() == "x86_64-unknown-linux-gnu"
        && !tcx.crates(()).iter().any(|&cnum| tcx.crate_name(cnum).as_str() == "std")
    {
        let asm = &mut module.global_asm;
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
        let ret = crate::rustle_return(tcx.sess);
        let (begin, end) = if tcx.sess.must_emit_unwind_tables() {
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
                .ifndef {name}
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
                .endif
            "#));
        }
    }
''' + anchor))
