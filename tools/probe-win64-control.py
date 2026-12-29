#!/usr/bin/env python3
"""Isolate a stock x86-64 ELF caller's cleanup and the tag live across an invoke."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

# Keep the live value scalar. If the landing pad loses its register, no
# memory address is derived from the stale value and no value is printed.
SOURCE = r"""
use std::hint::black_box;
use std::panic::{catch_unwind, resume_unwind};
use std::process::ExitCode;
use std::sync::atomic::{AtomicU64, Ordering::SeqCst};

static CALLS: AtomicU64 = AtomicU64::new(0);
static TAG: AtomicU64 = AtomicU64::new(0);

struct Guard(u64);
impl Drop for Guard {
    #[inline(always)]
    fn drop(&mut self) {
        CALLS.fetch_add(1, SeqCst);
        TAG.store(self.0, SeqCst);
    }
}

#[unsafe(no_mangle)]
#[inline(never)]
pub extern "@ABI@" fn rustle_raise(fail: bool) {
    if fail {
        resume_unwind(Box::new(42u64));
    }
}

#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C-unwind" fn rustle_probe(tag: u64, fail: bool) {
    let _guard = Guard(tag);
    rustle_raise(fail);
}

fn main() -> ExitCode {
    let result = catch_unwind(|| rustle_probe(black_box(1234567), black_box(true)));
    let code: u8 = match result {
        Ok(()) => 10,
        Err(err) if err.downcast_ref::<u64>() != Some(&42) => 11,
        Err(_) if CALLS.load(SeqCst) == 0 => 12,
        Err(_) if CALLS.load(SeqCst) != 1 => 13,
        Err(_) if TAG.load(SeqCst) != 1234567 => 14,
        Err(_) => 0,
    };
    ExitCode::from(code)
}
"""

STATUS = {0: "passed", 10: "no unwind", 11: "wrong payload", 12: "no cleanup",
          13: "multiple cleanups", 14: "cleanup ran with wrong tag"}


def ir_summary(text):
    match = re.search(r"^define [^\n]*@rustle_probe\(.*?^\}", text, re.M | re.S)
    if not match:
        return {"probe": "not found"}
    body = match[0]
    return {
        "invoke": bool(re.search(r"\binvoke\b[^\n]*@rustle_raise\(", body)),
        "win64cc": "win64cc" in body,
        "landingpad": "landingpad" in body,
        "resume": "resume " in body,
        "inline_counter": "atomicrmw add" in body,
        "inline_tag": "store atomic" in body or "atomicrmw xchg" in body,
    }


def tag_source(reg, block):
    # Trace plain moves back to a register or spill at the call. Never
    # include arbitrary operands, addresses or symbol names in output.
    for insn in reversed(block):
        if insn.startswith(("ret", "jmp", "call")):
            break
        op, _, operands = insn.partition(" ")
        dst, _, src = operands.strip().partition(",")
        if dst.strip() != reg:
            continue
        if op not in ("mov", "movq", "vmovq"):
            return "unknown"
        reg = src.strip()
        if "[rsp" in reg or "[rbp" in reg:
            return "stack reload"
    if reg in ("rdi", "rsi") or re.fullmatch(r"xmm(?:[6-9]|1[0-5])", reg):
        return reg
    if reg in ("rbx", "rbp", "r12", "r13", "r14", "r15"):
        return "SysV nonvolatile"
    return "unknown"


def asm_summary(text):
    # At O3 the scalar SeqCst store typically becomes a memory xchg.
    # Report all observed copies, without assuming basic block order.
    insns = re.findall(r"^\s*[0-9a-f]+:\s+(.+)$", text, re.M)
    insns = [" ".join(insn.split()) for insn in insns]
    calls = [i for i, insn in enumerate(insns) if insn.startswith("call")]
    named = [i for i in calls if "<rustle_raise>" in insns[i]]
    if not calls:
        return {"call": "not found"}
    start = (named or calls)[0]
    stores = []
    for i, insn in enumerate(insns[start + 1:], start + 1):
        if not insn.startswith("xchg ") or "[" not in insn:
            continue
        parts = insn.partition("#")[0].split(None, 1)[1].split(",")
        reg = next((part.strip() for part in parts if "[" not in part), "")
        stores.append(tag_source(reg, insns[start + 1:i]))
    return {"call": "named" if named else "first call only", "tag_sources": stores}


def check(compiler, folder, env, abi, level):
    def run(args):
        return subprocess.run(args, cwd=folder, env=env, timeout=120, capture_output=True)

    source = folder / "probe.rs"
    source.write_text(SOURCE.replace("@ABI@", abi))
    build = run([compiler, "--edition=2024", "-Cpanic=unwind", "-Ccodegen-units=1",
                 f"-Copt-level={level}", "-Clinker=gcc", "-Clinker-features=-lld",
                 "-Clink-arg=-fuse-ld=bfd", "--emit=link,llvm-ir", "probe.rs"])
    if build.returncode:
        return {"status": "compile failed"}
    result = run(["./probe"])
    status = STATUS.get(result.returncode, "signal" if result.returncode < 0 else "execution failed")
    asm = run(["objdump", "-d", "--no-show-raw-insn", "-Mintel", "--disassemble=rustle_probe", "probe"])
    return {"status": status, "ir": ir_summary((folder / "probe.ll").read_text(errors="replace")),
            "asm": asm_summary(asm.stdout.decode(errors="replace"))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rustc", type=Path, help="stock nightly rustc binary")
    compiler = parser.parse_args().rustc.absolute()
    env = dict(os.environ, LC_ALL="C", RUST_BACKTRACE="0")
    for key in ("LD_DEBUG", "LD_DEBUG_OUTPUT", "RUSTC_LOG"):
        env.pop(key, None)
    failed = False
    for abi in ("C-unwind", "win64-unwind"):
        for level in (0, 3):
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    row = check(compiler, Path(tmp), env, abi, level)
            except subprocess.TimeoutExpired:
                row = {"status": "timeout"}
            except OSError:
                row = {"status": "tool or output unavailable"}
            print(json.dumps(dict(row, abi=abi, opt=level)), flush=True)
            failed |= row["status"] != "passed"
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
