// For these x86-64 SysV targets, the host assembler need not support the
// target file format. Emit a local adapter through the target object writer.
pub(crate) fn rustle_local_sysv(tcx: TyCtxt<'_>) -> bool {
    use rustc_target::spec::Os;
    tcx.sess.target.is_like_darwin || matches!(tcx.sess.target.os,
        Os::Android | Os::Dragonfly | Os::FreeBsd | Os::Fuchsia | Os::Haiku |
        Os::Hurd | Os::Illumos | Os::NetBsd | Os::OpenBsd | Os::Redox | Os::Solaris)
}

// A local adapter uses the same register contract as rustle_stack_transfer.
// This function needs no relocations:
// the last private argument carries the original callee, and all jumps are local.
fn rustle_local_x64_call(gp: usize, fp: usize, alignment: u64, stack: u64) -> Vec<u8> {
    assert!(alignment.is_power_of_two() && alignment >= 16 && stack % 8 == 0 && fp <= 8);
    let stack = i32::try_from(stack).unwrap();
    let align = i32::try_from(alignment).unwrap();
    // mov %rdi/%rsi/%rdx/%rcx/%r8/%r9, %r11
    let mut code = Vec::new();
    if let Some(&index) = [7u8, 6, 2, 1, 8, 9].get(gp) {
        code.extend([if index < 8 { 0x49 } else { 0x4d }, 0x89, 0xc3 | (index & 7) << 3]);
    } else {
        // mov stack+8(%rsp), %r11
        code.extend([0x4c, 0x8b, 0x9c, 0x24]);
        code.extend(stack.checked_add(8).unwrap().to_le_bytes());
    }
    if align > 16 {
        assert!(stack > 0);
        code.extend([
            0x55, 0x48, 0x89, 0xe5, // push rbp, mov rbp,rsp
            0x4c, 0x8d, 0x94, 0x24, // lea r10,[rsp-stack]
        ]);
        code.extend((-stack).to_le_bytes());
        code.extend([0x49, 0x81, 0xe2]); // and r10,-align
        code.extend((-align).to_le_bytes());
        code.extend([
            // Probe one page at a time down to the aligned allocation.
            0x48, 0x8d, 0x84, 0x24, 0x00, 0xf0, 0xff, 0xff, // lea rax,[rsp-4096]
            0x4c, 0x39, 0xd0, 0x76, 0x09, // cmp rax,r10; jbe aligned
            0x48, 0x89, 0xc4, // mov rsp,rax
            0xc6, 0x04, 0x24, 0x00, 0xeb, 0xea, // mov byte [rsp],0; jmp probe
            0x4c, 0x89, 0xd4, // aligned: mov rsp,r10
            0xc6, 0x04, 0x24, 0x00, // mov byte [rsp],0
            0x41, 0xba, // mov r10d,stack
        ]);
        code.extend(stack.to_le_bytes());
        code.extend([
            0x49, 0x83, 0xea, 0x08, // copy: sub r10,8
            0x4a, 0x8b, 0x44, 0x15, 0x10, // mov rax,[rbp+r10+16]
            0x4a, 0x89, 0x04, 0x14, 0x75, 0xf1, // mov [rsp+r10],rax; jnz copy
        ]);
    }
    code.extend([0xb8, fp as u8, 0, 0, 0]); // mov eax,number of XMM arguments
    if align == 16 {
        code.extend([0x41, 0xff, 0xe3]); // jmp r11
    } else {
        code.extend([0x41, 0xff, 0xd3, 0xc9, 0xc3]); // call r11; leave; ret
    }
    code
}
