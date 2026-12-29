#[derive(Copy, Clone)]
struct IndirectThunk {
    symbol: &'static str,
    prefix: bool,
}

const INTERNAL_THUNK: &str = "__rustle_retpoline_r11";

fn rustle_indirect(sess: &Session) -> Option<IndirectThunk> {
    let z = &sess.opts.unstable_opts;
    let symbol = if z.retpoline_external_thunk {
        "__x86_indirect_thunk_r11"
    } else if z.retpoline {
        INTERNAL_THUNK
    } else {
        return None;
    };
    Some(IndirectThunk {
        symbol,
        prefix: z.indirect_branch_cs_prefix,
    })
}

fn rustle_branch(thunk: Option<IndirectThunk>, opcode: &str, operand: &str) -> String {
    let Some(thunk) = thunk else {
        return format!("{opcode} *{operand}");
    };
    let prefix = if thunk.prefix { ".byte 0x2e\n" } else { "" };
    format!("movq {operand}, %r11\n{prefix}{opcode} {}", thunk.symbol)
}

fn rustle_retpoline_asm(thunk: Option<IndirectThunk>) -> String {
    if !thunk.is_some_and(|thunk| thunk.symbol == INTERNAL_THUNK) {
        return String::new();
    }
    // Use one hidden COMDAT per final binary. The speculative return path
    // stays in the capture loop. The architectural return consumes R11.
    format!(
        r#"
.pushsection .text.{name},"axG",@progbits,{name},comdat
.att_syntax prefix
.weak {name}
.hidden {name}
.type {name},@function
.p2align 4
{name}:
.cfi_startproc
    call .Lrustle_retpoline_target
.Lrustle_retpoline_capture:
    pause
    lfence
    jmp .Lrustle_retpoline_capture
.p2align 4
.Lrustle_retpoline_target:
.cfi_adjust_cfa_offset 8
    movq %r11, (%rsp)
    ret
.cfi_endproc
.size {name},.-{name}
.popsection
"#,
        name = INTERNAL_THUNK
    )
}
