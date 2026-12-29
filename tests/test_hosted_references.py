"""Check the hosted caller and Quick callee agree on reference and field layout."""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from test_hosted import ROOT, requires_llvm
from test_mixed_abi import ADAPTER, BACKEND, NIGHTLY


POSITIVE = """
// A Rust-layout pair can have different declaration and memory orders.
#[derive(Copy, Clone)]
struct Pair { first: u8, second: i64 }
struct Tiny(i16);
#[inline(never)]
fn by_value(p: Pair, b: u16) -> i64 { p.second ^ (p.first as i64) ^ (b as i64) }
#[inline(never)]
fn shared(p: &Pair) -> i64 { (p.first as i64) ^ p.second }
#[inline(never)]
fn mutate(p: &mut Pair, b: &i64) -> u8 {
    p.second ^= *b;
    p.first ^= 41;
    p.first
}
#[inline(never)]
fn swap(a: &mut u32, b: &mut u32) {
    let t = *a;
    *a = *b;
    *b = t;
}
#[inline(never)]
fn tiny(x: Tiny) -> Tiny { Tiny(!x.0) }
#[inline(never)]
fn cond(x: &mut bool, y: &u8) -> bool {
    if *y > 11 { *x = !*x; }
    *x
}
#[inline(never)]
fn six(a: i32, b: (i64, u16), c: &u16, d: u32, e: u8) -> i64 {
    a as i64 ^ b.0 ^ b.1 as i64 ^ *c as i64 ^ d as i64 ^ e as i64
}
fn main() {
    for i in 0..64 {
        let x = std::hint::black_box((i as u64).wrapping_mul(0x9e3779b97f4a7c15));
        let mut p = Pair { first: x as u8, second: x.rotate_left(15) as i64 };
        let s = shared(&p);
        let m = mutate(&mut p, &(!x as i64));
        let mut a = x as u32;
        let mut b = (x >> 32) as u32;
        swap(&mut a, &mut b);
        let mut flag = x & 1 != 0;
        let f = cond(&mut flag, &p.first);
        let total = six(a as i32, (p.second, b as u16), &(x as u16), b, p.first);
        println!("{} {} {} {} {} {} {} {} {} {} {}", s, m, p.first, p.second,
                 by_value(p, x as u16), a, b, tiny(Tiny(x as i16)).0, f, flag, total);
    }
}
"""

NEGATIVE = """
#[repr(packed)]
struct Packed(u8, u64);
#[inline(never)]
fn packed(p: &Packed) -> u64 { p.1 }
#[inline(never)]
fn fat(x: &[u8]) -> usize { x.len() }
#[inline(never)]
fn stack(x: (u64, u64), a: u8, b: u8, c: u8, d: u8, e: u8) -> u64 {
    x.0 ^ x.1 ^ (a ^ b ^ c ^ d ^ e) as u64
}
#[inline(never)]
fn escape(x: &mut u8) -> &mut u8 { x }
fn main() {
    let mut x = std::hint::black_box(13u8);
    *escape(&mut x) ^= 4;
    println!("{} {} {}", packed(&Packed(0, x as u64)), fat(&[x, 2, 3]),
             stack((1, 2), 3, 4, x, 6, 7));
}
"""


@unittest.skipUnless(ADAPTER and BACKEND.is_file(), "build Rustle backend and adapter")
@requires_llvm
class HostedReferences(unittest.TestCase):
    def compare(self, code, count, level):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "main.rs").write_text(code)
            env = {k: v for k, v in os.environ.items() if not k.startswith("RUSTLE_")}
            cmd = ["rustc", NIGHTLY, "--edition=2024", "main.rs", "-Clto=off",
                   "-Ccodegen-units=1", f"-Copt-level={level}", "-o", "app"]
            for hosted in (False, True):
                if hosted:
                    env.update(RUSTLE_HOSTED="1", RUSTLE_TRACE="1",
                               RUSTLE_MIR_ADAPTER=str(Path(ADAPTER).resolve()))
                    cmd.append("-Zcodegen-backend=" + str(BACKEND.resolve()))
                build = subprocess.run(cmd, cwd=root, env=env, capture_output=True,
                                       timeout=90, text=True)
                self.assertEqual(build.returncode, 0, "rustc failed" if env.get("CI") else build.stderr)
                result = subprocess.run([root / "app"], cwd=root, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0)
                if hosted:
                    trace, = [json.loads(s[8:]) for s in build.stderr.splitlines()
                              if s.startswith("rustle: {")]
                    self.assertEqual(trace["rattle_functions"], count)
                    self.assertEqual(result.stdout, expected)
                else:
                    expected = result.stdout
                    self.assertTrue(expected)

    def test_registers_and_memory(self):
        for level in (0, 3):
            with self.subTest(level=level):
                self.compare(POSITIVE, 7, level)

    def test_signed_and_unsigned_stores(self):
        declarations, calls = [], []
        for sign in ("u", "i"):
            for width in (8, 16, 32, 64):
                ty = f"{sign}{width}"
                declarations.append(f"""
                    #[inline(never)]
                    fn update_{ty}(x: &mut {ty}, y: &{ty}) -> {ty} {{
                        let old = *x;
                        *x ^= *y;
                        old
                    }}
                """)
                calls.append(f"""
                    let mut x = value as {ty};
                    let y = value.rotate_left(13) as {ty};
                    let previous = update_{ty}(&mut x, &y);
                    println!("{{previous}} {{x}}");
                """)
        code = "".join(declarations) + """
            fn main() {
                for i in 0u64..64 {
                    let value = std::hint::black_box(i.wrapping_mul(0x9e3779b97f4a7c15));
        """ + "".join(calls) + "} }"
        self.compare(code, 8, 0)

    def test_unsupported_calling_conventions_stay_with_llvm(self):
        self.compare(NEGATIVE, 0, 0)


@unittest.skipUnless(ADAPTER and BACKEND.is_file(), "build Rustle backend and adapter")
class QuickBoolReferences(unittest.TestCase):
    # The stock compiler is only the control. This test does not require
    # Rustle to be built with the optional LLVM backend.
    SOURCE = """
#[repr(C)]
#[derive(Clone, Copy)]
struct Flags(u8, bool, u8);

#[inline(never)]
fn mix(p: &mut Flags, q: &bool, x: bool) -> u64 {
    p.1 = !((p.1 & *q) ^ x);
    (p.1 | *q) as u64
}

fn main() {
    use std::hint::black_box;
    for bits in 0u8..8 {
        let mut p = Flags(0xa5, black_box(bits & 1 != 0), 0x5a);
        let q = Flags(0xc3, black_box(bits & 2 != 0), 0x3c);
        let result = mix(&mut p, &q.1, black_box(bits & 4 != 0));
        // Inspect the stored byte directly, before a typed bool load
        // could mask noncanonical high bits. repr(C) has no padding here.
        let dst = black_box(std::ptr::addr_of!(p)).cast::<[u8; 3]>();
        let src = black_box(std::ptr::addr_of!(q)).cast::<[u8; 3]>();
        let [a, b, c] = unsafe { dst.read() };
        let [d, e, f] = unsafe { src.read() };
        println!("{a} {b} {c} {d} {e} {f} {result}");
    }
}
"""

    def test_bool_field_store_and_widen(self):
        expected = []
        for bits in range(8):
            p, q, x = (bool(bits & mask) for mask in (1, 2, 4))
            stored = int((p and q) == x)
            expected.append(f"165 {stored} 90 195 {int(q)} 60 {int(stored or q)}")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src/main.rs").write_text(self.SOURCE)
            (root / "Cargo.toml").write_text(
                '[package]\nname="bool_fields"\nversion="0.1.0"\nedition="2024"\n[workspace]\n')
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("RUSTLE_", "RUSTC", "CARGO_BUILD_", "CARGO_PROFILE_"))
                   and k not in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "CARGO_TARGET_DIR")}
            if not os.getenv("RUSTLE_CLIF_BACKEND"):
                sysroot = subprocess.check_output(["rustc", NIGHTLY, "--print", "sysroot"],
                                                  env=env, text=True).strip()
                if not list(Path(sysroot).glob("lib/rustlib/*/codegen-backends/librustc_codegen_cranelift*.so")):
                    self.skipTest("install the matching Cranelift component")
            clif = dict(env, PATH=str(ROOT / "bin") + os.pathsep + env["PATH"],
                        RUSTLE_ENGINE="cranelift", RUSTLE_TRACE="1",
                        RUSTLE_BACKEND=str(BACKEND.resolve()),
                        RUSTLE_MIR_ADAPTER=str(Path(ADAPTER).resolve()))
            for key in ("RUSTLE_SYSROOT", "RUSTLE_CLIF_BACKEND"):
                if os.getenv(key):
                    clif[key] = str(Path(os.environ[key]).resolve())
            for level in (0, 3):
                with self.subTest(level=level):
                    flags = [f"-Copt-level={level}", "-Ccodegen-units=1", "-Clto=off", "-Cpanic=abort"]
                    result = subprocess.run(["cargo", NIGHTLY, "rustle", "run", "--offline"],
                                            cwd=root, env=dict(clif, RUSTFLAGS=" ".join(flags)),
                                            text=True, capture_output=True, timeout=120)
                    self.assertEqual(result.returncode, 0,
                                     "Cranelift run failed" if env.get("CI") else result.stderr)
                    self.assertEqual(result.stdout.splitlines(), expected)
                    trace, = [json.loads(line[8:]) for line in result.stderr.splitlines()
                              if line.startswith("rustle: {")]
                    self.assertEqual(trace["backend"], "cranelift")
                    self.assertFalse(trace["llvm"] or trace["llvm_items"])
                    self.assertGreater(trace["cranelift_items"], 0)
                    self.assertEqual(trace["rattle_functions"], 1)
                    subprocess.run(["rustc", NIGHTLY, "--edition=2024", "src/main.rs", *flags,
                                    "-o", "control"], cwd=root, env=env, capture_output=True,
                                   check=True, timeout=90)
                    control = subprocess.check_output([root / "control"], cwd=root, env=env,
                                                      text=True, timeout=10)
                    self.assertEqual(result.stdout, control)


@unittest.skipUnless(ADAPTER, "build Rustle adapter")
class LeafServer(unittest.TestCase):
    def test_frame_metadata_survives_register_pressure(self):
        # Keep sixteen loads live across the first store. The pinned Quick
        # allocator must save registers and spill, even though this is a leaf.
        ops = []
        for i in range(16):
            ops.extend((22, 2+i, 0, 8*i))
        for i in range(16):
            ops.extend((23, 2+i, 0, 8*(15-i)))
        body = [18, 1, 9, 10, *([4]*16), 1, 32, *ops, 14]

        def compile_leaf(words):
            packet = b"RSL2" + struct.pack(f"<{len(words)+1}I", 1, *words)
            reply = subprocess.check_output([ADAPTER, "--leaves"], input=packet, timeout=10)
            self.assertEqual(struct.unpack_from("<I", reply)[0], len(reply)-4)
            return reply[4:]

        plain = compile_leaf(body)
        self.assertTrue(plain)
        body[0] |= 1 << 31
        tagged = compile_leaf(body)
        magic, begin, count = struct.unpack_from("<4sII", tagged)
        self.assertEqual(magic, b"CFI1")
        self.assertGreater(begin, 0)
        self.assertEqual(count, 1)
        end, = struct.unpack_from("<I", tagged, 12)
        self.assertEqual(tagged[16:], plain)
        self.assertLess(begin, end)
        self.assertLess(end, len(plain))
        self.assertEqual(plain[-1], 0xc3)
        add_rsp = (bytes.fromhex("48 83 c4"), bytes.fromhex("48 81 c4"))
        self.assertTrue(plain[end:].startswith(add_rsp))

    def test_multiple_batches(self):
        frames, replies = [], []
        for value in (0, 42, 255):
            # A zero-argument function returning a byte.
            packet = b"RSL2" + struct.pack("<11I", 1, 1, 0, 1, 1, 1, 0, 0, value, 0, 14)
            reply = subprocess.check_output([ADAPTER, "--leaves"], input=packet, timeout=10)
            self.assertGreater(len(reply), 4)
            frames.append(struct.pack("<I", len(packet)) + packet)
            replies.append(struct.pack("<I", len(reply)) + reply)
        cmd = [ADAPTER, "--leaves-server"]
        actual = subprocess.check_output(cmd, input=b"".join(frames), timeout=10)
        self.assertEqual(actual, b"".join(replies))
        for malformed in (b"\x00", bytes(4), frames[0][:-1], struct.pack("<I", 2**30)):
            result = subprocess.run(cmd, input=malformed, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(result.stdout)
