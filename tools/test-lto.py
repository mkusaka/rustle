"""Check cross-crate CLIF inlining, native fallbacks and both LTO drivers."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "--emit=link",
       "-Copt-level=3", "-Ccodegen-units=4", "-Clinker=gcc", "-Clinker-features=-lld",
       "-Clink-arg=-fuse-ld=bfd"]
with tempfile.TemporaryDirectory() as tmp:
    # An unsummarized weak definition in another rlib makes the strong
    # symbol ineligible for substitution. Leave the choice to ld.
    other = Path(tmp, "other.rs")
    other.write_text("""
#![feature(linkage)]
#[unsafe(export_name = "rustle_shared")]
#[linkage = "weak"]
pub extern "C" fn alternate(x: u64) -> u64 { x + 100 }
#[inline(never)]
pub fn marker() -> u64 { 5 }
""")
    # Model two versions of the same crate with distinct metadata.
    subprocess.run([*cmd, "--crate-type=rlib", "--crate-name=dep", "-Cmetadata=other",
                    other, "-o", "libother.rlib"], cwd=tmp, env=env, check=True, timeout=120)
    dep = Path(tmp, "dep.rs")
    dep.write_text("""
#[unsafe(no_mangle)]
pub extern "C" fn rustle_rotate(x: u64, n: u32) -> u64 { !x.rotate_left(n) }
#[unsafe(no_mangle)]
pub extern "C" fn rustle_shift(x: i32, y: u32) -> i64 { ((x >> y) as i64) << 2 }
#[unsafe(no_mangle)]
pub extern "C" fn rustle_narrow(x: u64) -> u32 { (x as u32).swap_bytes() }
#[unsafe(no_mangle)]
pub extern "C" fn rustle_zero(x: u32) -> u64 { x as u64 + 1 }
#[unsafe(no_mangle)]
pub extern "C" fn rustle_bits(x: u32) -> u32 { (x.count_ones() + x.leading_zeros()) ^ x.trailing_zeros() }
#[unsafe(no_mangle)]
pub fn rustle_word(x: u8) -> bool {
    matches!(x, b'_' | b'0'..=b'9' | b'a'..=b'z' | b'A'..=b'Z')
}
#[unsafe(no_mangle)]
#[cold]
pub extern "C" fn rustle_predicate(x: i8, flip: bool) -> bool {
    if flip { x < -120 } else { x >= 120 }
}
#[unsafe(no_mangle)]
pub extern "C" fn rustle_signed(x: i8, y: i16) -> i32 {
    if x < 0 { x as i32 } else { y as i32 }
}
#[unsafe(no_mangle)]
pub extern "C" fn rustle_byte(x: u16) -> u8 { (x as u8).count_ones() as u8 }
#[unsafe(no_mangle)]
pub extern "C" fn rustle_merge(x: u8) -> i16 {
    let k = if x < 128 { x as i16 } else { -300i16 };
    k + x as i16
}
#[unsafe(no_mangle)]
pub extern "C" fn rustle_guarded(x: u8) -> u8 {
    if x == 0 { 0 } else { 255 / x }
}
#[unsafe(no_mangle)]
pub extern "C" fn rustle_shared(x: u64) -> u64 { x + 4 }
#[unsafe(no_mangle)]
pub extern "C" fn rustle_transform(x: u64) -> u64 { x * 7 + 3 }
#[unsafe(no_mangle)]
#[inline(never)]
pub extern "C" fn rustle_unchanged(x: u64) -> u64 { x * 2 }
""")
    main = Path(tmp, "main.rs")
    main.write_text("""
fn main() {
    let n = std::hint::black_box(other::marker());
    assert_eq!(dep::rustle_shared(n), 9);
    for x in 0..=255u8 {
        assert_eq!(dep::rustle_word(x), x.is_ascii_alphanumeric() || x == b'_');
        for flip in [false, true] {
            let expected = if flip { (128..136).contains(&x) } else { (120..128).contains(&x) };
            assert_eq!(dep::rustle_predicate(x as i8, flip), expected);
        }
        assert_eq!(dep::rustle_signed(x as i8, -300), if x < 128 { -300 } else { x as i8 as i32 });
        assert_eq!(dep::rustle_byte(x as u16 + 256), x.count_ones() as u8);
        assert_eq!(dep::rustle_merge(x), if x < 128 { x as i16 * 2 } else { x as i16 - 300 });
        assert_eq!(dep::rustle_guarded(x), 255u8.checked_div(x).unwrap_or(0));
    }
    assert_eq!(dep::rustle_rotate(n, 65), !10u64);
    assert_eq!(dep::rustle_shift(-(n as i32), 1), -12);
    assert_eq!(dep::rustle_narrow(n + (1 << 32)), 5u32 << 24);
    assert_eq!(dep::rustle_zero(!(n as u32)), 4294967291);
    assert_eq!(dep::rustle_bits(n as u32), 31);
    println!("{} {}", dep::rustle_transform(n), dep::rustle_unchanged(n));
}
""")
    subprocess.run([*cmd, "--crate-type=rlib", "-Clinker-plugin-lto", dep],
                   cwd=tmp, env=env, check=True, timeout=120)
    for mode in ("off", "thin", "fat"):
        subprocess.run([*cmd, "--crate-type=bin", "--extern", "dep=libdep.rlib",
                        "--extern", "other=libother.rlib", f"-Clto={mode}", main],
                       cwd=tmp, env=env, check=True, timeout=120)
        binary = Path(tmp, "main")
        if subprocess.check_output([binary], timeout=10) != b"38 10\n":
            raise SystemExit(f"Incorrect CLIF LTO result for {mode}")
        symbols = subprocess.check_output(["gcc-nm", "--defined-only", binary], text=True).split()
        for leaf in ("transform", "rotate", "shift", "narrow", "zero", "bits", "word", "signed", "byte", "merge", "predicate"):
            if (f"rustle_{leaf}" in symbols) != (mode == "off"):
                raise SystemExit(f"Incorrect CLIF LTO inlining of {leaf} for {mode}")
        if not {"rustle_unchanged", "rustle_shared", "rustle_guarded"}.issubset(symbols):
            raise SystemExit(f"Missing native CLIF LTO definition for {mode}")

    version = subprocess.check_output([compiler, f"-Zcodegen-backend={backend}", "-vV"],
                                      env=env, text=True, timeout=60)
    if "(rustle-worker-errors-v1)" in version.split():
        # Failure must reach the driver as a diagnostic, even from a worker.
        # Returning a failed module must never produce an executable.
        def reject(mode, expected, *args):
            out = Path(tmp, "rejected")
            result = subprocess.run([*cmd, "--error-format=json", f"-Clto={mode}",
                                     *args, "-o", out], cwd=tmp, env=env,
                                    stderr=subprocess.PIPE, text=True, timeout=120)
            diagnostics = [json.loads(line) for line in result.stderr.splitlines() if line.startswith('{"')]
            if (result.returncode != 1 or out.exists()
                    or not any(d.get("level") == "error" and expected in d["message"] for d in diagnostics)):
                raise SystemExit(f"Incorrect {mode} failure for {expected}: {result.stderr}")

        # Preserve the Rust metadata and corrupt only the private CLIF payload.
        archive = Path(tmp, "libbroken.rlib")
        archive.write_bytes(Path(tmp, "libdep.rlib").read_bytes())
        members = subprocess.check_output(["gcc-ar", "t", archive], cwd=tmp, text=True).splitlines()
        Path(tmp, "broken.clif").write_bytes(b"truncated")
        for member in members:
            if not member.endswith(".o"):
                continue
            subprocess.run(["gcc-ar", "x", archive, member], cwd=tmp, check=True, timeout=30)
            if ".rustle.clif.v3" in subprocess.check_output(["readelf", "-SW", member], cwd=tmp, text=True):
                subprocess.run(["objcopy", "--update-section", ".rustle.clif.v3=broken.clif", member],
                               cwd=tmp, check=True, timeout=30)
                subprocess.run(["gcc-ar", "r", archive, member], cwd=tmp, check=True, timeout=30)
                break
        else:
            raise SystemExit("Missing CLIF summary in rlib")
        for mode in ("thin", "fat"):
            reject(mode, "invalid CLIF symbol", "--extern", "dep=libbroken.rlib",
                   "--extern", "other=libother.rlib", main)

        invalid = Path(tmp, "invalid.rs")
        invalid.write_text('core::arch::global_asm!(r#".error "rustle-test-error""#); fn main() {}')
        for mode in ("off", "thin", "fat"):
            reject(mode, "Failed to assemble", f"-Cincremental=failed-{mode}", invalid)

    if "(rustle-mixed-rlib-v1)" in version.split():
        # Cargo omits -Clinker-plugin-lto for a mixed-output library.
        # Its rlib is still an input to the integration test's LTO link.
        mixed = Path(tmp, "mixed.rs")
        mixed.write_text("""
#[unsafe(no_mangle)]
pub extern "C" fn mixed_leaf(x: u32) -> u32 { x * 9 + 1 }
""")
        integration = Path(tmp, "integration.rs")
        integration.write_text("""
fn main() { assert_eq!(mixed::mixed_leaf(std::hint::black_box(3)), 28); }
""")
        subprocess.run([*cmd[:3], "-O", "--crate-type=rlib,cdylib", "--emit=asm", mixed],
                       cwd=tmp, env=env, check=True, timeout=120)
        if ".rustle.clif." in Path(tmp, "mixed.s").read_text():
            raise SystemExit("Unexpected LTO summary in assembly-only output")
        for companion, mode in (("cdylib", "thin"), ("dylib", "fat")):
            subprocess.run([*cmd, "--crate-type=rlib", f"--crate-type={companion}", mixed],
                           cwd=tmp, env=env, check=True, timeout=120)
            symbols = subprocess.check_output(["gcc-nm", "-D", "--defined-only", "libmixed.so"],
                                              cwd=tmp, text=True).split()
            sections = subprocess.check_output(["readelf", "-SW", "libmixed.so"], cwd=tmp, text=True)
            if "mixed_leaf" not in symbols or ".rustle.clif." in sections:
                raise SystemExit(f"Incorrect mixed {companion} exports or sections")
            subprocess.run([*cmd, f"-Clto={mode}", "--extern", "mixed=libmixed.rlib", integration],
                           cwd=tmp, env=env, check=True, timeout=120)
            subprocess.run(["./integration"], cwd=tmp, check=True, timeout=10)
            symbols = subprocess.check_output(["gcc-nm", "--defined-only", "integration"],
                                              cwd=tmp, text=True).split()
            if "mixed_leaf" in symbols:
                raise SystemExit(f"Missed {mode} LTO import from mixed rlib and {companion}")

    if "(rustle-obj-lto-v1)" in version.split():
        # A pure object request can include global assembly. A simultaneous
        # link also brings in the selected rlibs and exercises cross-crate
        # inlining before the single relocatable output is published.
        obj_cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
                   "-O", "-Ccodegen-units=1", "-Clinker=gcc", "-Clinker-features=-lld",
                   "-Clink-arg=-fuse-ld=bfd"]
        subprocess.run([*obj_cmd, "--crate-name=producer", "--crate-type=rlib",
                        "-Clinker-plugin-lto", "--emit=obj=producer.o,link=libproducer.rlib", dep],
                       cwd=tmp, env=env, check=True, timeout=120)
        symbols = subprocess.check_output(["gcc-nm", "--defined-only", "producer.o"],
                                          cwd=tmp, text=True).split()
        if "rustle_transform" not in symbols or not Path(tmp, "libproducer.rlib").is_file():
            raise SystemExit("Missing native object or rlib in CLIF producer output")
        Path(tmp, "obj_api.rs").write_text("""
core::arch::global_asm!(".text", ".globl obj_asm", "obj_asm:", "mov eax, 17", "ret");
#[unsafe(no_mangle)] pub extern "C" fn obj_rust(x: u32) -> u32 { x * 3 + 3 }
""")
        Path(tmp, "obj_caller.c").write_text("""
extern unsigned obj_rust(unsigned);
extern unsigned obj_asm(void);
int main(void) { return obj_rust(13) != 42 || obj_asm() != 17; }
""")
        for mode in ("thin", "fat"):
            subprocess.run([*obj_cmd, f"-Clto={mode}", "--crate-type=cdylib",
                            "--emit=obj=api.o", "obj_api.rs"], cwd=tmp, env=env, check=True, timeout=120)
            subprocess.run(["gcc", "-fuse-ld=bfd", "-Wl,--gc-sections", "obj_caller.c", "api.o",
                            "-lpthread", "-ldl", "-lm", "-o", "obj_caller"], cwd=tmp, check=True, timeout=60)
            subprocess.run(["./obj_caller"], cwd=tmp, check=True, timeout=10)
            subprocess.run([*obj_cmd, f"-Clto={mode}", "--extern", "dep=libdep.rlib",
                            "--extern", "other=libother.rlib", "--emit=obj=app.o,link=app", main],
                           cwd=tmp, env=env, check=True, timeout=120)
            if "rustle_transform" in subprocess.check_output(
                    ["gcc-nm", "--defined-only", "app"], cwd=tmp, text=True).split():
                raise SystemExit(f"Missed CLIF import in simultaneous {mode} object and link")
            subprocess.run(["gcc", "-fuse-ld=bfd", "-Wl,--gc-sections", "app.o",
                            "-lpthread", "-ldl", "-lm", "-o", "relinked"], cwd=tmp, check=True, timeout=60)
            for name in ("app", "relinked"):
                if subprocess.check_output([Path(tmp, name)], timeout=10) != b"38 10\n":
                    raise SystemExit(f"Incorrect {mode} LTO executable from {name}")
            Path(tmp, "app.o").unlink()
            Path(tmp, "api.o").unlink()

        if "(rustle-asm-lto-v1)" in version.split():
            # Reassemble a COMDAT group from global_asm and repeat a source
            # edit with the same incremental cache and output filename.
            source = r'''
core::arch::global_asm!(r#"
    .section .text.obj_asm,"axG",@progbits,obj_asm,comdat
    .globl obj_asm
obj_asm:
    mov eax, 17
    ret
    .text
"#);
#[unsafe(no_mangle)] pub extern "C" fn obj_rust(x: u32) -> u32 { x * 3 + ADDEND }
'''
            caller = Path(tmp, "obj_caller.c").read_text().replace("!= 42", "!= EXPECTED")
            Path(tmp, "asm_caller.c").write_text(caller)
            for mode in ("thin", "fat"):
                debug = []
                if "(rustle-split-output-v1)" in version.split():
                    kind = "single" if mode == "fat" else "split"
                    debug = ["-g", "-Cdwarf-version=5", "-Csplit-debuginfo=unpacked",
                             f"-Zsplit-dwarf-kind={kind}"]
                for value in (3, 4):
                    Path(tmp, "asm_api.rs").write_text(source.replace("ADDEND", str(value)))
                    subprocess.run([*obj_cmd, f"-Clto={mode}", "--crate-type=cdylib",
                                    *debug, f"-Cincremental=inc-{mode}", "--emit=asm=api.s", "asm_api.rs"],
                                   cwd=tmp, env=env, check=True, timeout=120)
                    subprocess.run(["as", "--64", "--fatal-warnings", "-o", "api.o", "api.s"],
                                   cwd=tmp, check=True, timeout=60)
                    if debug:
                        info = subprocess.check_output(["readelf", "-wN", "-wi", "api.o"], cwd=tmp, text=True)
                        units = [line.partition(":")[2].strip() for line in info.splitlines()
                                 if "DW_AT_dwo_name" in line]
                        if not units or not all(Path(tmp, path).is_file() for path in units):
                            raise SystemExit(f"Missing debug units for reassembled {mode} output")
                    groups = subprocess.check_output(["readelf", "--section-groups", "api.o"],
                                                     cwd=tmp, text=True)
                    if "COMDAT" not in groups or "obj_asm" not in groups:
                        raise SystemExit(f"Missing COMDAT group after {mode} assembly")
                    subprocess.run(["gcc", "-fuse-ld=bfd", "-Wl,--gc-sections", f"-DEXPECTED={39 + value}",
                                    "asm_caller.c", "api.o", "-lpthread", "-ldl", "-lm", "-o", "asm_caller"],
                                   cwd=tmp, check=True, timeout=60)
                    subprocess.run(["./asm_caller"], cwd=tmp, check=True, timeout=10)

        if "(rustle-z-output-v1)" in version.split():
            # Exercise the local pass with multiple CGUs. Using -o would
            # force the pinned driver to disable the pass before codegen.
            for flags in (["--crate-type=rlib", "-Zthinlto", "-Ccodegen-units=4"],
                          ["--crate-type=dylib", "-Zdylib-lto", "-Cprefer-dynamic", "-Clto=thin"],
                          ["--crate-type=dylib", "-Zdylib-lto", "-Cprefer-dynamic", "-Clto=fat"]):
                subprocess.run([*obj_cmd, *flags, "--emit=obj=z.o,asm=z.s", "obj_api.rs"],
                               cwd=tmp, env=env, check=True, timeout=120)
                subprocess.run(["as", "--64", "--fatal-warnings", "-o", "again.o", "z.s"],
                               cwd=tmp, check=True, timeout=60)
                for obj in ("z.o", "again.o"):
                    subprocess.run(["gcc", "-fuse-ld=bfd", "-Wl,--gc-sections", "obj_caller.c",
                                    obj, "-lpthread", "-ldl", "-lm", "-o", "z_caller"],
                                   cwd=tmp, check=True, timeout=60)
                    subprocess.run(["./z_caller"], cwd=tmp, check=True, timeout=10)
                    Path(tmp, obj).unlink()
                Path(tmp, "z.s").unlink()

    # Both crates refer to dep. Rustc links it into the dylib, so the
    # executable must use that definition, not absorb a second copy.
    dynapi = Path(tmp, "dynapi.rs")
    dynapi.write_text("""
pub fn answer(n: u64) -> String { format!("dyn={}", dep::rustle_transform(n)) }
pub fn address() -> usize { dep::rustle_transform as *const () as usize }
""")
    consumer = Path(tmp, "consumer.rs")
    consumer.write_text("""
fn main() {
    assert_eq!(dep::rustle_transform as *const () as usize, dynapi::address());
    println!("{} {}", dynapi::answer(5), dep::rustle_transform(3));
}
""")
    libdir = subprocess.check_output([*cmd[:2], "--print", "target-libdir"], env=env, text=True).strip()
    runtime = dict(env, LD_LIBRARY_PATH=os.pathsep.join(filter(None, (tmp, libdir, env.get("LD_LIBRARY_PATH")))))
    for mode in ("thin", "fat"):
        link = [*cmd, "-Cprefer-dynamic", "-Zdylib-lto", f"-Clto={mode}", "--extern", "dep=libdep.rlib"]
        outputs = []
        if "(rustle-z-output-v1)" in version.split() and mode == "thin":
            outputs = ["--emit=obj=dynapi.o,asm=dynapi.s"]
        subprocess.run([*link, "--crate-type=dylib", *outputs, dynapi],
                       cwd=tmp, env=env, check=True, timeout=120)
        if outputs:
            subprocess.run(["as", "--64", "--fatal-warnings", "-o", "dynapi-again.o", "dynapi.s"],
                           cwd=tmp, check=True, timeout=60)
            for obj in ("dynapi.o", "dynapi-again.o"):
                names = subprocess.check_output(["gcc-nm", "--defined-only", obj], cwd=tmp, text=True)
                if "rustle_transform" not in names.split():
                    raise SystemExit("Missing statically linked dependency in Rust dylib LTO output")
        subprocess.run([*link, "--extern", "dynapi=libdynapi.so", "-Ldependency=.", consumer],
                       cwd=tmp, env=env, check=True, timeout=120)
        dynamic = subprocess.check_output(["readelf", "-d", "consumer"], cwd=tmp, text=True)
        if not any("NEEDED" in line and "libdynapi.so" in line for line in dynamic.splitlines()):
            raise SystemExit(f"Missing Rust dylib dependency for {mode} LTO")
        if subprocess.check_output(["./consumer"], cwd=tmp, env=runtime, timeout=10) != b"dyn=38 24\n":
            raise SystemExit(f"Incorrect Rust dylib result for {mode} LTO")

    # Compile a procedural macro, then load it into a separate rustc process.
    # Its helper comes from the summarized rlib used above.
    macro = Path(tmp, "expand.rs")
    macro.write_text("""
extern crate proc_macro;
use proc_macro::TokenStream;
#[proc_macro]
pub fn calculate(input: TokenStream) -> TokenStream {
    let n = input.to_string().parse::<u64>().unwrap();
    dep::rustle_transform(n).to_string().parse().unwrap()
}
""")
    consumer.write_text('fn main() { println!("{}", expand::calculate!(5)); }')
    for mode in ("thin", "fat"):
        subprocess.run([*cmd, "--crate-type=proc-macro", "-Zdylib-lto", f"-Clto={mode}",
                        "--extern", "dep=libdep.rlib", macro],
                       cwd=tmp, env=env, check=True, timeout=120)
        subprocess.run([*cmd, "--extern", "expand=libexpand.so", consumer],
                       cwd=tmp, env=env, check=True, timeout=120)
        if subprocess.check_output(["./consumer"], cwd=tmp, env=runtime, timeout=10) != b"38\n":
            raise SystemExit(f"Incorrect procedural macro expansion for {mode} LTO")

    # A native caller must be able to use both C-facing library types.
    api = Path(tmp, "api.rs")
    api.write_text("""
#[unsafe(no_mangle)]
pub extern "C" fn rustle_answer(x: u64) -> u64 {
    dep::rustle_transform(x) + dep::rustle_unchanged(x)
}
""")
    caller = Path(tmp, "caller.c")
    caller.write_text("""
#include <stdint.h>
extern uint64_t rustle_answer(uint64_t);
#ifdef INTERPOSE
uint64_t rustle_transform(uint64_t x) { return x + 100; }
int main(void) { return rustle_answer(5) != 115; }
#else
int main(void) { return rustle_answer(5) != 48; }
#endif
""")
    for mode in ("thin", "fat"):
        split = ["-g", "-Csplit-debuginfo=packed", "-Zsplit-dwarf-kind=single"] if mode == "fat" else []
        if split:
            subprocess.run([*cmd, *split, "--crate-type=rlib", "-Clinker-plugin-lto", dep],
                           cwd=tmp, env=env, check=True, timeout=120)
        subprocess.run([*cmd, *split, "--crate-type=staticlib,cdylib", "--extern", "dep=libdep.rlib",
                        f"-Clto={mode}", api], cwd=tmp, env=env, check=True, timeout=120)
        if split:
            members = subprocess.check_output(["gcc-ar", "t", "libapi.a"], cwd=tmp, text=True)
            if (not any(name.endswith(".dwo") for name in members.splitlines())
                    or not Path(tmp, "libapi.so.dwp").stat().st_size):
                raise SystemExit("Missing upstream debug units for simultaneous staticlib and cdylib")
        for suffix in ("a", "so"):
            subprocess.run(["gcc", "-fuse-ld=bfd", caller, f"./libapi.{suffix}", "-lpthread",
                            "-ldl", "-lm", "-o", "caller"], cwd=tmp, check=True, timeout=60)
            subprocess.run(["./caller"], cwd=tmp, check=True, timeout=10)

        # An exported helper inside a shared library can resolve to a
        # definition provided by the executable at load time.
        subprocess.run(["gcc", "-fuse-ld=bfd", "-DINTERPOSE", "-Wl,-E", caller,
                        "./libapi.so", "-o", "override"], cwd=tmp, check=True, timeout=60)
        subprocess.run(["./override"], cwd=tmp, check=True, timeout=10)

    # A dependency's body can change while the local caller is unchanged.
    # Never reload an inlined caller compiled from a previous summary.
    main.write_text("""
fn main() { println!("{}", dep::transform(std::hint::black_box(5))); }
""")
    for mode in ("thin", "fat"):
        for scale in (2, 3, 3):
            dep.write_text(f"""
    #[unsafe(no_mangle)]
    pub extern "C" fn transform(x: u32) -> u32 {{ x * {scale} }}
    """)
            subprocess.run([*cmd, "--crate-type=rlib", "-Clinker-plugin-lto", "-Cincremental=dep-cache", dep],
                           cwd=tmp, env=env, check=True, timeout=120)
            subprocess.run([*cmd, "--crate-type=bin", "--extern", "dep=libdep.rlib",
                            f"-Cincremental=caller-{mode}", f"-Clto={mode}", main],
                           cwd=tmp, env=env, check=True, timeout=120)
            if subprocess.check_output([binary], timeout=10, text=True).strip() != str(5 * scale):
                raise SystemExit(f"Stale incremental CLIF {mode} LTO result")
            if "transform" in subprocess.check_output(["gcc-nm", "--defined-only", binary], text=True).split():
                raise SystemExit(f"Incremental CLIF {mode} LTO did not inline the updated body")
