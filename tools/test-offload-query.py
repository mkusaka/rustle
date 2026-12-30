#!/usr/bin/env python3
"""Exercise OpenMP query and launch ABIs, host manifest and unavailable transforms."""
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile

HEADER = """#![feature(core_intrinsics)]
#![allow(internal_features)]
"""

QUERY = HEADER + """
fn main() {
    assert_eq!(core::intrinsics::offload_get_num_devices(), 0);
    assert_eq!(core::intrinsics::offload_get_num_devices(), 37);
}
"""

REJECT = {
    "offload": """
fn kernel() -> u64 { 7 }
pub fn invoke() -> u64 {
    core::intrinsics::offload(kernel, [1; 3], [1; 3], 0, -1, ())
}
""",
    "autodiff": """
fn square(x: f64) -> f64 { x * x }
pub fn derivative(x: f64) -> f64 {
    core::intrinsics::autodiff(square, derivative, (x,))
}
""",
}


LAUNCH = HEADER + """
#![feature(gpu_offload)]

#[core::offload::offload_kernel]
fn rustle_launch(value: u32, input: &u32, output: &mut u32, data: &mut [u16]) {
    *output = value.wrapping_add(*input);
    *data.last_mut().unwrap() = 0x4567;
}

unsafe extern "C" { fn verify_calls(); }

#[inline(never)]
fn launch(i: u32) {
    let value = 0x8000_0042u32 + i;
    let input = 31 + i;
    let mut output = 0u32;
    let mut data = [0x1234u16; 6];
    let len = 3 + i as usize;
    let () = core::intrinsics::offload(
        rustle_launch, [2 + i, 3, 5], [7, 4 + i, 2], 192 + i, -1 + 4 * i as i32,
        (value, &input, &mut output, &mut data[1..=len]),
    );
    assert_eq!(output, value + input);
    assert_eq!(data[len], 0x4567);
    data[len] = 0x1234;
    assert_eq!(data, [0x1234; 6]);
}

fn main() {
    for i in 0..2 { launch(std::hint::black_box(i)); }
    unsafe { verify_calls(); }
}
"""

# Mirror the pinned rustc OpenMP host layouts and check the final linked
# registration record against the region ID supplied at runtime.
RUNTIME = r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>

struct entry {
    uint64_t reserved;
    uint16_t version, kind;
    uint32_t flags;
    void *address;
    const char *name;
    uint64_t size, data;
    void *aux;
};
extern const struct entry __start_llvm_offload_entries[], __stop_llvm_offload_entries[];

struct kernel {
    uint32_t version, count;
    uintptr_t *base;
    void **ptr;
    uint64_t *size, *type;
    void *names, *mappers;
    uint64_t tripcount, flags;
    uint32_t grid[3], threads[3], cache;
};

static unsigned phase, i;

static void check_args(uintptr_t *base, void **ptr, uint64_t *size, uint64_t *type) {
    const uint64_t masks[3][5] = {
        {0x300, 1, 1, 1, 0x300}, {0x320, 0x20, 0x20, 0x20, 0x320}, {0, 0, 2, 2, 0}
    };
    const uint64_t len = 3 + i;
    const uint64_t sizes[5] = {4, 4, 4, 2 * len, 8};
    assert(i < 2 && base && ptr && size && type);
    for (int j = 0; j < 5; ++j) {
        assert(size[j] == sizes[j] && type[j] == masks[phase][j]);
        assert(ptr[j]);
        if (j && j != 4) assert(base[j] == (uintptr_t)ptr[j]);
    }
    assert(base[4] == len && *(uint64_t *)ptr[4] == len);
    assert(((uint16_t *)ptr[3])[len - 1] == (phase == 2 ? 0x4567 : 0x1234));
    assert(base[0] == 0x80000042u + i && *(uint64_t *)ptr[0] == base[0]);
    assert(*(uint32_t *)ptr[1] == 31 + i);
    assert(*(uint32_t *)ptr[2] == (phase == 2 ? base[0] + 31 + i : 0));
}

void __tgt_target_data_begin_mapper(void *id, int64_t dev, int32_t count,
        uintptr_t *base, void **ptr, uint64_t *size, uint64_t *type, void *names, void *mappers) {
    assert(phase == 0 && id && dev == -1 && count == 5 && !names && !mappers);
    check_args(base, ptr, size, type);
    phase = 1;
}

int32_t __tgt_target_kernel(void *id, int64_t dev, int32_t teams, int32_t threads,
                            void *region, struct kernel *k) {
    assert(phase == 1 && id && dev == -1 + 4 * (int)i);
    const struct entry *e = __start_llvm_offload_entries;
    assert((uintptr_t)__stop_llvm_offload_entries - (uintptr_t)e == sizeof(*e));
    assert(!e->reserved && e->version == 1 && e->kind == 1 && !e->flags);
    assert(region && e->address == region && e->name && strstr(e->name, "rustle_launch"));
    assert(!e->size && !e->data && !e->aux);
    assert(k && k->version == 3 && k->count == 5);
    assert(!k->names && !k->mappers && !k->tripcount && k->flags == 64);
    assert(k->grid[0] == 2 + i && k->grid[1] == 3 && k->grid[2] == 5);
    assert(k->threads[0] == 7 && k->threads[1] == 4 + i && k->threads[2] == 2);
    assert(teams == (2 + (int)i) * 15 && threads == 14 * (4 + (int)i));
    assert(k->cache == 192 + i);
    check_args(k->base, k->ptr, k->size, k->type);
    *(uint32_t *)k->ptr[2] = k->base[0] + *(uint32_t *)k->ptr[1];
    ((uint16_t *)k->ptr[3])[k->base[4] - 1] = 0x4567;
    phase = 2;
    return 0;
}

void __tgt_target_data_end_mapper(void *id, int64_t dev, int32_t count,
        uintptr_t *base, void **ptr, uint64_t *size, uint64_t *type, void *names, void *mappers) {
    assert(phase == 2 && id && dev == -1 && count == 5 && !names && !mappers);
    check_args(base, ptr, size, type);
    phase = 0;
    ++i;
}

void verify_calls(void) { assert(!phase && i == 2); }
"""


def build_failure(result):
    # Never expose source paths, linker command lines or arbitrary stderr in CI.
    codes = sorted(set(re.findall(r"error\[(E[0-9]{4})\]", result.stderr)))
    if codes:
        return ", ".join(codes)
    for token, label in (
        ("unsupported offload Region field order", "field order"),
        ("unsupported offload kernel argument ABI", "argument ABI"),
        ("offload argument type mismatch", "layout"),
        ("type mismatch in offload kernel", "type check"),
        ("-Zoffload is not supported", "options"),
        ("expected a little-endian ELF64", "image header"),
        ("internal compiler error", "compiler panic"),
        ("panicked at", "panic"),
        ("undefined reference", "undefined symbol"),
        ("cannot find -l", "missing library"),
        ("relocation truncated", "relocation range"),
        ("relocation R_AARCH64", "AArch64 relocation"),
        ("multiple definition", "duplicate symbol"),
        ("linking with", "linker"),
        ("Assembler messages:", "assembler"),
    ):
        if token in result.stderr:
            return label
    return "compiler"


def check_launch(cmd, run, linker="gcc", runner=()):
    flags = [*cmd, "-Zunstable-options", "-Csymbol-mangling-version=v0",
             "-Zoffload=Test", "--crate-name", "host_launch"]
    if run([*flags, "--emit=metadata", "-"], LAUNCH).returncode:
        raise SystemExit("Offload Test metadata emission failed")
    if run([linker, "-x", "c", "-std=c11", "-c", "-", "-o", "runtime.o"], RUNTIME).returncode:
        raise SystemExit("Could not compile OpenMP launch test provider")
    # The runtime can reference symbols from libc and the ELF loader.
    # Put it ahead of rustc's system libraries so GNU ld resolves them.
    for level in ("0", "3"):
        build = run([*flags, "-Clinker=" + linker, "-Clinker-features=-lld",
                     "-Clink-arg=-fuse-ld=bfd", "-Zpre-link-arg=runtime.o",
                     "-Ccodegen-units=1", f"-Copt-level={level}", "-o", "launch", "-"], LAUNCH)
        if build.returncode:
            raise SystemExit(f"OpenMP Test host build failed at opt-level {level} "
                             f"({build_failure(build)}, exit {build.returncode})")
        sections = run(["readelf", "-SW", "launch"])
        if sections.returncode or "llvm_offload_entries" not in sections.stdout.split():
            raise SystemExit("Missing OpenMP Test registration section")
        probe = run([*runner, "./launch"])
        if probe.returncode:
            raise SystemExit(f"OpenMP Test launch failed at opt-level {level} ({probe.returncode})")


HOST_RUNTIME = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
struct image { unsigned char *first, *last; void *begin, *end; };
struct descriptor { int count; struct image *images; void *begin, *end; };
static struct descriptor *active;
void __tgt_register_lib(struct descriptor *d) {
    assert(!active && d && d->count == 1 && d->images);
    struct image *img = d->images;
    assert(d->begin && (uintptr_t)d->end - (uintptr_t)d->begin == 56);
    assert(img->begin == d->begin && img->end == d->end);
    FILE *file = fopen("reference.elf", "rb");
    assert(file && (uintptr_t)img->last > (uintptr_t)img->first);
    for (unsigned char *p = img->first; p != img->last; ++p) assert(fgetc(file) == *p);
    assert(fgetc(file) == EOF && feof(file));
    fclose(file);
    active = d;
    puts("register");
    fflush(stdout);
}
void __tgt_unregister_lib(struct descriptor *d) {
    assert(d && d == active);
    active = NULL;
    puts("unregister");
}
"""


# The same C provider must see pointer, element count and byte extent
# regardless of how the caller constructed the mapped argument.
RAW_KERNEL = """
#[core::offload::offload_kernel]
fn rustle_launch(_: u32, _: *const u32, _: *mut u32, _: *mut [u16]) {}
"""
REGION_KERNEL = """
use core::offload::{LaunchError, PartitioningStrategy, Region};
use core::ptr::NonNull;

// This ABI fixture never exposes a device view, so its views are disjoint.
struct NoView;
unsafe impl PartitioningStrategy for NoView {
    type View<'a, T: 'a> = &'a T;
    type ViewMut<'a, T: 'a> = &'a mut T;
    fn index() -> usize { 0 }
    unsafe fn get<'a, T>(_: NonNull<T>, _: usize) -> Option<Self::View<'a, T>> { None }
    unsafe fn get_mut<'a, T>(_: NonNull<T>, _: usize) -> Option<Self::ViewMut<'a, T>> { None }
    fn check_launch(_: usize, _: [u32; 3], _: [u32; 3]) -> Result<(), LaunchError> { Ok(()) }
}

#[core::offload::offload_kernel]
fn rustle_launch(_: u32, _: &u32, _: &mut u32, _: Region<'_, u16, NoView>) {}
"""


def check_mapper_forms(cmd, run, linker="gcc", runner=()):
    flags = [*cmd, "-Zunstable-options", "-Csymbol-mangling-version=v0",
             "-Zoffload=Test", "--crate-name", "mapper", "-Clinker=" + linker,
             "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-Zpre-link-arg=runtime.o",
             "-Ccodegen-units=1", "-o", "mapper", "-"]
    forms = [("raw", RAW_KERNEL, "&raw const input, &raw mut output, &raw mut data[1..=len]")]
    # Ohm 1.100 has no Region type or diagnostic item.
    version = run([*cmd, "-vV"])
    if version.returncode:
        raise SystemExit("Could not identify OpenMP mapper compiler")
    if "release: 1.100." not in version.stdout:
        forms.append(("Region", REGION_KERNEL,
                      "&input, &mut output, Region::<u16, NoView>::new(&mut data[1..=len])"))
    for name, kernel, args in forms:
        source = LAUNCH[:LAUNCH.index("#[core::offload::offload_kernel]")] + kernel
        source += LAUNCH[LAUNCH.index('unsafe extern "C"'):].replace(
            "&input, &mut output, &mut data[1..=len]", args)
        build = run(flags, source)
        if build.returncode:
            detail = build_failure(build)
            raise SystemExit(f"OpenMP {name} mapper compilation failed ({detail})")
        if run([*runner, "./mapper"]).returncode:
            raise SystemExit(f"OpenMP {name} mapper ABI mismatch")


def check_host_image(cmd, run, linker, runner, folder, *, musl=False):
    # Exercise rustc's built-in -lomptarget / -lomp link path with private
    # providers. The mock device payload is a real ELF, never executed.
    root = Path(folder)
    image = root / "device image.elf"
    for name, source in (("libomptarget", HOST_RUNTIME), ("libomp", "int stub;")):
        if musl:
            ar = linker.removesuffix("gcc") + "ar"
            if (run([linker, "-x", "c", "-ffreestanding", "-c", "-", "-o", name + ".o"], source).returncode
                    or run([ar, "rcs", name + ".a", name + ".o"]).returncode):
                raise SystemExit("Static OpenMP Host fixture failed to build")
        elif run([linker, "-x", "c", "-fPIC", "-shared", "-", "-o", name + ".so"], source).returncode:
            raise SystemExit("OpenMP Host fixture failed to build")
    flags = [*cmd, "-Zunstable-options", "-Csymbol-mangling-version=v0",
             "--crate-name=host_image", "-Clinker=" + linker, "-Clinker-features=-lld",
             "-Clink-arg=-fuse-ld=bfd", "-Zpre-link-arg=runtime.o", f"-Lnative={root}",
             "-Ccodegen-units=2", "-o", "host"]
    if musl:
        # Keep both provider archives static and use a separate ELF payload.
        if run([linker, "-shared", "-nostdlib", "libomp.o", "-o", "fixture.so"]).returncode:
            raise SystemExit("OpenMP device image fixture failed to build")
        payload = (root / "fixture.so").read_bytes()
    else:
        flags.append(f"-Clink-arg=-Wl,-rpath,{root}")
        payload = (root / "libomp.so").read_bytes()
    unsupported = "-Zoffload is not supported"
    invalid_header = "expected a little-endian ELF64 OpenMP device image"
    (root / "device.ptx").write_bytes(payload)
    paths = [root / f"broken{c}path.elf" for c in ("\n", "\r", "\t", "\u2003")]
    for path in paths:
        path.write_bytes(payload)
    image.write_bytes(b"invalid")
    for label, path, expected in (
        ("truncated", image, invalid_header),
        ("relative", image.name, unsupported),
        ("missing", root / "missing.elf", unsupported),
        ("extension", root / "device.ptx", unsupported),
        *(("whitespace", path, "OpenMP device path contains unsupported whitespace")
          for path in paths),
        ("corrupt", image, invalid_header),
    ):
        if label == "corrupt":
            image.write_bytes(payload[:16] + bytes(48))
        # No launch site: reject at session initialization before dep-info.
        failed = run([*flags, "--emit=link,dep-info=invalid.d", f"-Zoffload=Host={path}", "-"],
                     "fn main() {}")
        if (failed.returncode != 1 or (root / "host").exists() or (root / "invalid.d").exists()
                or expected not in failed.stderr or "internal compiler error" in failed.stderr
                or "panicked at" in failed.stderr):
            raise SystemExit(f"Missing OpenMP Host image diagnostic ({label})")
    image.write_bytes(payload)
    for invalid in ("--emit=obj", "--emit=link,metadata", "-Cincremental=work", "-Zno-link"):
        failed = run([*flags, f"-Zoffload=Host={image}", invalid, "-"], LAUNCH)
        if failed.returncode != 1 or "-Zoffload is not supported" not in failed.stderr:
            raise SystemExit("Expected rejection of a non-final OpenMP Host link")
    source = LAUNCH.replace("unsafe { verify_calls(); }", 'unsafe { verify_calls(); } println!("main");')
    built = run([*flags, "--emit=link,dep-info=image.d", f"-Zoffload=Host={image}", "-"], source)
    if built.returncode:
        stage = build_failure(built)
        raise SystemExit(f"OpenMP Host image build failed ({stage}, exit {built.returncode})")
    depfile = (root / "image.d").read_text()
    if str(image) not in depfile.replace(r"\ ", " "):
        raise SystemExit("OpenMP Host dependency tracking omitted the device image")
    image.rename(root / "reference.elf")
    probe = run([*runner, "./host"])
    if probe.returncode or probe.stdout.splitlines() != ["register", "main", "unregister"]:
        raise SystemExit("OpenMP Host image lifecycle or byte comparison failed")


def check_invalid_launches(flags, run, folder):
    # The intrinsic takes an unconstrained function item, tuple and return
    # type. Check both rustc's signature checks and CLIF's ABI restrictions.
    abi_error = "unsupported offload kernel argument ABI"
    cases = [
        ("result", REJECT["offload"], "offload requires a unit result"),
    ]
    for name, ty, args, message in (
        ("arity", "u32", "()", "offload kernel expects 1 arguments"),
        ("type", "u32", "(7u64,)", "type mismatch in offload kernel argument 0"),
        ("wide", "u128", "(7u128,)", abi_error),
        ("array", "[u32; 8]", "([7u32; 8],)", abi_error),
        # An i64 register containing an integer is not a pointer, even
        # when the ADT's mapping flags describe a transfer to the device.
        ("transparent", "Word", "(Word(7),)", abi_error),
        ("lookalike", "Region", "(Region(core::ptr::null_mut(), 1),)", abi_error),
    ):
        source = f"""
#[repr(transparent)]
struct Word(u64);
struct Region(*mut u16, usize);
fn kernel(_: {ty}) {{}}
pub fn invoke() {{
    let () = core::intrinsics::offload(kernel, [1; 3], [1; 3], 0, -1, {args});
}}
"""
        cases.append((name, source, message))
    for name, source, message in cases:
        obj = Path(folder) / f"invalid_{name}.o"
        result = run([*flags, "-Zoffload=Test", "-Zmir-opt-level=0",
                      "--emit=obj", "-o", obj, "-"], HEADER + source)
        if (result.returncode != 1 or obj.exists() or message not in result.stderr
                or "internal compiler error" in result.stderr or "panicked at" in result.stderr):
            raise SystemExit(f"Expected clean rejection of offload Test {name} without an object")


def check(compiler, backend, target=None):
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")
    cmd = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024"]
    runner, linker = [], "gcc"
    musl = target is not None and target.endswith("-musl")
    if target is not None:
        if target not in ("aarch64-unknown-linux-gnu", "riscv64gc-unknown-linux-gnu",
                          "aarch64-unknown-linux-musl", "riscv64gc-unknown-linux-musl"):
            raise SystemExit("Expected an AArch64 or RV64 GNU or musl target")
        arch = "riscv64" if target.startswith("riscv64") else "aarch64"
        report = subprocess.check_output([compiler, "-vV"], env=env, text=True, timeout=120)
        gnu_target = target.removesuffix("musl") + "gnu" if musl else target
        if f"host: {target}" not in report and f"host: {gnu_target}" not in report:
            guest_lib = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
            runner = [f"qemu-{arch}"]
            if not musl:
                runner += ["-L", guest_lib]
            linker = f"{arch}-linux-gnu-gcc"
        cmd.extend(["--target=" + target, "-Zunstable-options", "-Clinker=" + linker])
        if musl:
            cmd.extend(["-Clink-self-contained=yes", "-Ctarget-feature=+crt-static"])
    with tempfile.TemporaryDirectory() as folder:
        def run(args, source=""):
            return subprocess.run(args, cwd=folder, env=env, text=True, input=source,
                                  capture_output=True, timeout=120)

        # A deterministic provider verifies the C symbol and repeated calls
        # without requiring an OpenMP installation or any offload hardware.
        provider_obj = Path(folder) / "provider.o"
        provider = "int omp_get_num_devices(void) { static int n; return n++ ? 37 : 0; }"
        if run([linker, "-x", "c", "-c", "-", "-o", provider_obj], provider).returncode:
            raise SystemExit("Could not compile OpenMP query test provider")
        for level in ("0", "3"):
            build = run([*cmd, "-Clinker=" + linker, "-Clinker-features=-lld",
                         "-Clink-arg=-fuse-ld=bfd", f"-Zpre-link-arg={provider_obj}",
                         f"-Copt-level={level}", "-o", "query", "-"], QUERY)
            if build.returncode or run([*runner, "./query"]).returncode:
                raise SystemExit(f"OpenMP query ABI check failed at opt-level {level}")
        check_launch(cmd, run, linker, runner)
        check_mapper_forms(cmd, run, linker, runner)
        check_host_image(cmd, run, linker, runner, folder, musl=musl)
        if musl:
            for binary in ("query", "launch", "mapper", "host"):
                headers = run(["readelf", "-lW", binary])
                dynamic = run(["readelf", "-dW", binary])
                if headers.returncode or dynamic.returncode or "INTERP" in headers.stdout or "NEEDED" in dynamic.stdout:
                    raise SystemExit(f"Expected a static musl executable for {binary}")
        # The host pass runs before backend codegen and writes a list of
        # kernel instances. Use a real kernel attribute and no runtime.
        metadata = [*cmd, "-Zunstable-options", "-Csymbol-mangling-version=v0",
                    "--crate-type=lib", "--crate-name", "host_probe"]
        check_invalid_launches(metadata, run, folder)
        kernel = """#![feature(gpu_offload)]
#[core::offload::offload_kernel]
pub fn rustle_manifest_kernel(value: u32) { let _ = value; }
"""
        empty = Path(folder) / "empty.manifest"
        populated = Path(folder) / "kernels.manifest"
        for path, src in ((empty, "pub fn plain() {}"), (populated, kernel)):
            result = run([*metadata, "--emit=metadata", f"-Zoffload=HostMetadata={path.name}", "-"],
                         src)
            if result.returncode or not path.is_file() or (Path(folder) / "host_probe.o").exists():
                raise SystemExit("Host-only offload manifest emission failed")
        if (populated.stat().st_size <= empty.stat().st_size
                or b"rustle_manifest_kernel" not in populated.read_bytes()):
            raise SystemExit("Host-only offload manifest lost its kernel")

        for emit, settings in (
            ("metadata", ["HostMetadata="]),
            ("metadata", ["HostMetadata=a", "HostMetadata=b"]),
            ("metadata", ["HostMetadata=a,Device"]),
            ("metadata", ["Test,Device"]),
            ("metadata", ["Test", "Test"]),
            ("metadata", ["Host=a"]),
            ("metadata", ["Device"]),
            ("metadata,obj", ["HostMetadata=a"]),
            ("link", ["HostMetadata=a"]),
        ):
            flags = ["-Zoffload=" + value for value in settings]
            result = run([*metadata, "--emit=" + emit, *flags, "-"], "pub fn plain() {}")
            if (result.returncode != 1 or "-Zoffload is not supported" not in result.stderr
                    or any((Path(folder) / name).exists() for name in ("a", "b", "host_probe.o"))):
                raise SystemExit("Expected rejection before offload output was written")

        for name, source in REJECT.items():
            obj = Path(folder) / f"{name}.o"
            result = run([*cmd, "--crate-type=lib", "-Zmir-opt-level=0",
                          "--emit=obj", "-o", obj, "-"], HEADER + source)
            message = f"Cranelift does not support the {name} intrinsic"
            if (result.returncode != 1 or obj.exists() or message not in result.stderr
                    or "internal compiler error" in result.stderr or "panicked at" in result.stderr):
                raise SystemExit(f"Expected clean rejection of {name} without an object")


if __name__ == "__main__":
    check(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:3]), *sys.argv[3:])
