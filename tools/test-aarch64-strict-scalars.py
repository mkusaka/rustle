"""Check packed and volatile scalar transfers under ARM64 emulation."""
import argparse
from pathlib import Path
import runpy

from unicorn import (UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ, UC_MEM_WRITE)
from unicorn.arm64_const import (UC_ARM64_REG_PC, UC_ARM64_REG_Q0, UC_ARM64_REG_SP, UC_ARM64_REG_X0,
                                UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3)

fpcr = runpy.run_path(str(Path(__file__).with_name("test-aarch64-fpcr.py")))
TARGETS = ("aarch64v8r-unknown-none", "aarch64-unknown-hermit", "aarch64-unknown-hyperlight",
           "aarch64-unknown-nuttx", "aarch64-unknown-qtee", "aarch64-unknown-teeos")
DATA = 0x30000
FIELDS = ((16, 1), (32, 3), (64, 7), (128, 15))


EXTRA = {"bf": ("BFloat", 16), "triple": ("Triple", 24), "pair": ("Pair", 128),
         "bool": ("bool", 8), "char": ("char", 32), "ptr": ("*const u8", 64),
         "mut": ("*mut u8", 64), "func": ('extern "C" fn(u32) -> u32', 64), "ref": ("&'static u8", 64)}


def scalars():
    for prefix in ("", "u", "i"):
        if prefix:
            yield prefix, 8, 0
        for width, offset in FIELDS:
            yield prefix, width, offset
    for prefix, (_, width) in EXTRA.items():
        yield prefix, width, None


RECORDS = {6: 2, 12: 4, 24: 8, 32: 8}


def records(strict):
    # Odd lengths exercise byte-only copies in strict mode. Unrestricted
    # targets can use an external memcpy for those lengths.
    return {**RECORDS, **({17: 1, 31: 1} if strict else {})}


def fixture(strict=False):
    lines = ["#![feature(f16, f128, intrinsics)]", fpcr["BASE"].decode(), """
#[lang = "freeze"] pub unsafe trait Freeze {}
#[lang = "unpin"] pub trait Unpin {}
#[repr(C, packed)] pub struct P { pad:u8, h:f16, s:f32, d:f64, q:f128 }
#[rustc_intrinsic] unsafe fn volatile_load<T>(src:*const T)->T;
#[rustc_intrinsic] unsafe fn volatile_store<T>(dst:*mut T, value:T);
#[rustc_intrinsic] unsafe fn unaligned_volatile_load<T>(src:*const T)->T;
#[rustc_intrinsic] unsafe fn unaligned_volatile_store<T>(dst:*mut T, value:T);
"""]
    for (w, _), name in zip(FIELDS, "hsdq"):
        lines.append(f"""
impl Copy for f{w} {{}}
#[unsafe(no_mangle)] pub extern "C" fn read_{w}(p:&P)->f{w} {{ p.{name} }}
#[unsafe(no_mangle)] pub extern "C" fn send_{w}(p:&mut P, x:f{w}) {{ p.{name} = x; }}
""")
    for prefix, w, _ in scalars():
        ty = EXTRA[prefix][0] if prefix in EXTRA else (prefix or "f") + str(w)
        if w == 8 or prefix in ("bf", "char", "ref", "triple"):
            lines.append(f"impl Copy for {ty} {{}}")
        # The no_core fixture cannot implement Copy for function pointers.
        other = f", y:{ty}" if prefix == "func" else ""
        second = "y" if prefix == "func" else "x"
        lines.append(f"""
impl Copy for *const {ty} {{}}
impl Copy for *mut {ty} {{}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_discard{prefix}{w}(p:*const {ty}) {{
    unsafe {{ volatile_load(p); }}
}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_repeat{prefix}{w}(p:*const {ty})->{ty} {{
    unsafe {{ volatile_load(p); volatile_load(p) }}
}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_repeat{prefix}{w}(p:*mut {ty}, x:{ty}{other}) {{
    unsafe {{ volatile_store(p,x); volatile_store(p,{second}); }}
}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_unaligned{prefix}{w}(p:*const {ty})->{ty} {{
    unsafe {{ unaligned_volatile_load(p) }}
}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_unaligned{prefix}{w}(p:*mut {ty}, x:{ty}) {{
    unsafe {{ unaligned_volatile_store(p,x); }}
}}
""")
    for prefix in ("u", "i"):
        lines.append(f"""
#[repr(C, packed)] pub struct P{prefix} {{
    pad:u8, h:{prefix}16, s:{prefix}32, d:{prefix}64, q:{prefix}128
}}
""")
        for (w, _), name in zip(FIELDS, "hsdq"):
            ty = f"{prefix}{w}"
            lines.append(f"""
impl Copy for {ty} {{}}
#[unsafe(no_mangle)] pub extern "C" fn read_{ty}(p:&P{prefix})->{ty} {{ p.{name} }}
#[unsafe(no_mangle)] pub extern "C" fn send_{ty}(p:&mut P{prefix}, x:{ty}) {{ p.{name} = x; }}
""")
    lines.append("""
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_fat128(p:*const *const [u8])->*const [u8] {
    unsafe { volatile_load(p) }
}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_fat128(p:*mut *const [u8], value:*const [u8]) {
    unsafe { volatile_store(p,value); }
}
#[lang = "f16b"] #[repr(transparent)] pub struct BFloat(u16);
#[repr(C)] pub struct Triple(u8, u8, u8);
#[repr(C)] pub struct Pair { a:u64, b:u64 }
impl Copy for Pair {}
#[repr(C, packed)] pub struct Mixed { pad:u8, pair:Pair, wide:u128 }
#[unsafe(no_mangle)] pub extern "C" fn send_copy_pair(dst:&mut Mixed, src:&Mixed) { dst.pair = src.pair; }
#[unsafe(no_mangle)] pub extern "C" fn send_copy_wide(dst:&mut Mixed, src:&Mixed) { dst.wide = src.wide; }
""")
    for size, align in records(strict).items():
        fields = ",".join([f"u{8 * align}"] * (size // align))
        lines.append(f"""
#[repr(C)] pub struct Block{size}({fields});
impl Copy for Block{size} {{}}
#[repr(C, packed)] pub struct Packed{size}(u8, Block{size});
#[unsafe(no_mangle)] pub extern "C" fn send_block{size}(d:&mut Packed{size}, s:&Packed{size}) {{
    d.1 = s.1;
}}
""")
    return "\n".join(lines).encode()


def check(cpu, addresses, width, offset, store, kind, strict, prefix, apple=False, soft=False):
    name = ("send_" if store else "read_") + kind + prefix + str(width)
    accesses = []
    hook = cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE,
                        lambda cpu, op, addr, size, value, ctx: accesses.append((op, addr, size)),
                        begin=DATA, end=DATA + 127)
    initial = cpu.context_save()
    size = width // 8
    count = 0
    integer = prefix not in ("", "bf") or soft
    aligned = kind in ("repeat", "discard")
    times = 2 if kind == "repeat" else 1
    # Slice pointers and the u64 pair both have eight-byte alignment.
    if prefix in ("fat", "pair") and (aligned or not kind):
        step = 8
    elif aligned and prefix != "triple":
        step = size
    else:
        step = 1
    for skew in range(0, 16, step):
        base = DATA + skew
        address = base + offset if not kind else base
        original = bytes(range(128))
        # Use only valid representations, including an actual function and
        # a reference to live, initialized storage outside the access range.
        if prefix == "fat":
            bits = (DATA + 256) | (8 << 64)
        elif prefix == "bool":
            bits = skew & 1
        elif prefix == "bf":
            bits = (1, 0x8000, 0x7f81, 0xffc7)[(skew // 2) % 4]
        elif prefix == "char":
            bits = (0, 0xd7ff, 0xe000, 0x10ffff)[(skew // 4) % 4]
        elif prefix == "func":
            bits = addresses["rustle_identity"]
        elif prefix in ("ptr", "mut", "ref"):
            bits = DATA + 256
        else:
            bits = 0xFFFF800012345678FEDCBA987C017F81 & ((1 << width) - 1)
        value = bits.to_bytes(size, "little")
        memory = bytearray(original)
        memory[address - DATA:address - DATA + size] = value
        cpu.context_restore(initial)
        cpu.mem_write(DATA, original if store else bytes(memory))
        cpu.reg_write(UC_ARM64_REG_X0, base)
        if store and integer:
            # AAPCS64 aligns i128 to the even register pair. Slice pointers
            # and Darwin i128 arguments start at the next register instead.
            if width == 128:
                adjacent = apple or prefix in ("fat", "pair")
                cpu.reg_write(UC_ARM64_REG_X1 if adjacent else UC_ARM64_REG_X2, bits & ((1 << 64) - 1))
                cpu.reg_write(UC_ARM64_REG_X2 if adjacent else UC_ARM64_REG_X3, bits >> 64)
            else:
                cpu.reg_write(UC_ARM64_REG_X1, bits)
                if prefix == "func":
                    cpu.reg_write(UC_ARM64_REG_X2, bits)
        else:
            cpu.reg_write(UC_ARM64_REG_Q0, bits if store else 0)
        accesses.clear()
        cpu.emu_start(addresses[name], fpcr["END"], count=512)
        if cpu.reg_read(UC_ARM64_REG_PC) != fpcr["END"] or cpu.reg_read(UC_ARM64_REG_SP) != fpcr["SP"]:
            raise AssertionError(f"invalid return from {name}")
        if cpu.mem_read(DATA, 128) != memory:
            raise AssertionError((name, skew, "unexpected field or guard contents"))
        if not store and kind != "discard":
            result = cpu.reg_read(UC_ARM64_REG_X0 if integer else UC_ARM64_REG_Q0)
            if integer and width == 128:
                result |= cpu.reg_read(UC_ARM64_REG_X1) << 64
            if result & ((1 << width) - 1) != bits:
                raise AssertionError((name, skew, "wrong result bits"))
        touched = []
        for op, addr, length in accesses:
            if op != (UC_MEM_WRITE if store else UC_MEM_READ) or (strict and addr % length):
                raise AssertionError((name, skew, accesses))
            touched.extend(range(addr, addr + length))
        if sorted(touched) != sorted(list(range(address, address + size)) * times):
            raise AssertionError((name, skew, "wrong byte coverage", accesses))
        if not strict and not kind and skew == 0 and size <= 8 and len(accesses) != 1:
            raise AssertionError((name, "strict-align override ignored", accesses))
        # Unicorn can report a single Q transfer as two eight-byte hooks.
        if aligned and size <= 8 and size != 3 and len(accesses) != times:
            raise AssertionError((name, skew, "split aligned volatile access", accesses))
        count += 1
    cpu.hook_del(hook)
    cpu.context_restore(initial)
    return count


def check_copy(cpu, addresses, name, offset, strict, size=16):
    # Sweep both source and destination alignments. The odd multiplier
    # makes the two addresses follow different permutations.
    initial = cpu.context_save()
    accesses = []
    hook = cpu.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE,
                        lambda cpu, op, addr, size, value, ctx: accesses.append((op, addr, size)),
                        begin=DATA, end=DATA + 127)
    for skew in range(32):
        dst = skew % 16
        src = 64 + (skew * 5 + skew // 16) % 16
        expected = bytearray(range(128))
        cpu.context_restore(initial)
        cpu.mem_write(DATA, bytes(expected))
        expected[dst + offset:dst + offset + size] = expected[src + offset:src + offset + size]
        cpu.reg_write(UC_ARM64_REG_X0, DATA + dst)
        cpu.reg_write(UC_ARM64_REG_X1, DATA + src)
        accesses.clear()
        cpu.emu_start(addresses[name], fpcr["END"], count=1024)
        if cpu.reg_read(UC_ARM64_REG_PC) != fpcr["END"] or cpu.reg_read(UC_ARM64_REG_SP) != fpcr["SP"]:
            raise AssertionError(f"invalid return from {name}")
        if cpu.mem_read(DATA, 128) != expected:
            raise AssertionError((name, skew, "copy damaged guards or value"))
        for op, base in ((UC_MEM_READ, src), (UC_MEM_WRITE, dst)):
            touched = []
            for action, address, length in accesses:
                if action == op:
                    if strict and address % length:
                        raise AssertionError((name, skew, accesses))
                    touched.extend(range(address, address + length))
            start = DATA + base + offset
            if sorted(touched) != list(range(start, start + size)):
                raise AssertionError((name, skew, "copy coverage", accesses))
    cpu.hook_del(hook)
    cpu.context_restore(initial)
    return 32


def main(compiler, plugin, linker="aarch64-linux-gnu-ld"):
    soft_targets = ("aarch64-unknown-none-softfloat", "aarch64v8r-unknown-none-softfloat")
    cases = [(t, "", True) for t in (*soft_targets, *TARGETS)]
    cases.extend((("aarch64-unknown-linux-gnu", "", False),
                  ("aarch64-unknown-fuchsia", "", False),
                  ("aarch64-unknown-linux-gnu", "+strict-align", True),
                  ("aarch64-unknown-linux-gnu", "-strict-align,+strict-align", True),
                  (TARGETS[0], "-strict-align", False),
                  (TARGETS[0], "+strict-align,-strict-align", False)))
    for target, flags, strict in cases:
        soft = target.endswith("-softfloat")
        for level in (0, 3):
            opts = ["-Ctarget-feature=" + flags] if flags else []
            cpu, addresses = fpcr["link"](compiler, plugin, linker, target, level, fixture(strict), "read_16", opts)
            count = sum(check(cpu, addresses, w, offset, store, kind, strict, prefix, soft=soft)
                        for prefix, w, offset in scalars() for store in (False, True)
                        for kind in ("", "unaligned", "repeat", "discard")
                        if not (store and kind == "discard") and (kind or (offset is not None and w != 8)))
            count += sum(check(cpu, addresses, 128, 0, store, "", strict, "fat") for store in (False, True))
            count += check_copy(cpu, addresses, "send_copy_pair", 1, strict)
            count += check_copy(cpu, addresses, "send_copy_wide", 17, strict)
            for size in records(strict):
                count += check_copy(cpu, addresses, f"send_block{size}", 1, strict, size)
            print(f"{target} {flags or 'defaults'} O{level}: {count} field accesses passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--linker", default="aarch64-linux-gnu-ld")
    args = parser.parse_args()
    main(str(args.compiler.resolve(strict=True)), str(args.plugin.resolve(strict=True)), args.linker)
