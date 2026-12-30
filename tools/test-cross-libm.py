"""Compare libm 0.2.16 arithmetic on GNU/Linux without Cargo dev dependencies."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

PACKAGE = "libm-0.2.16"
SHA256 = "b6d2cec3eae94f9f509c767b45932f1ada8350c4bdb85af2fcab4a3c14807981"


def calls(width):
    groups = {
        "x": "ceil fabs floor rint round roundeven sqrt trunc",
        "x,y": "copysign fdim fmin fmax fminimum fmaximum fminimum_num fmaximum_num fmod",
        "x,n": "ldexp scalbn",
    }
    if width != 16:
        groups["x,y,-x"] = "fma"
    if width in (32, 64):
        groups["x"] += (" acos acosh asin asinh atan atanh cbrt cos cosh erf erfc exp exp2 exp10 expm1"
                        " j0 y0 j1 y1 lgamma log log1p log2 log10 sin sinh tan tanh tgamma")
        groups["x,y"] += " atan2 hypot nextafter pow remainder"
        groups["n,x"] = "jn yn"
    suffix = {16: "f16", 32: "f", 64: "", 128: "f128"}[width]
    floats = [f"libm::{name}{suffix}({args})" for args, names in groups.items() for name in names.split()]
    integers = []
    setup = ""
    if width in (32, 64):
        for name in ("frexp", "modf", "sincos", "lgamma_r", "remquo"):
            symbol = "lgammaf_r" if name == "lgamma_r" and width == 32 else name + suffix
            args = "x,y" if name == "remquo" else "x"
            setup += f"let ({name}0,{name}1) = libm::{symbol}({args});\n"
            floats.append(name + "0")
            (floats if name in ("modf", "sincos") else integers).append(name + "1")
        integers.append(f"libm::ilogb{suffix}(x)")
    return setup, floats, integers


def probe():
    src = """#![feature(f16, f128)]
use std::io::{Write, BufWriter};
use std::hint::black_box;
fn main() {
    let mut w = BufWriter::new(std::io::stdout().lock());
"""
    layout = []
    for width, count in [(16, 65536), (32, 1024), (64, 1024), (128, 4096)]:
        setup, floats, integers = calls(width)
        if width == 16:
            inputs = """
                let x = f16::from_bits(i as u16);
                let y = f16::from_bits((i as u16).rotate_left(3) ^ 0xa5a5);
                let n = i % 67 - 33;"""
        elif width == 128:
            inputs = """
                let x = f128::from_bits(key);
                let y = f128::from_bits(key.rotate_left(43));
                let n = i * 9 - 18432;"""
        else:
            inputs = f"""
                let x = if i < 512 {{ f{width}::from_bits(key as u{width}) }}
                        else {{ (i - 768) as f{width} / 83.0 }};
                let y = if i < 512 {{ f{width}::from_bits(key.rotate_left(43) as u{width}) }}
                        else {{ (i - 880) as f{width} / 17.0 }};
                let n = i % 13 - 6;"""
        src += f"""
        let mut key = 16u128;
        for i in 0..{count}i32 {{
            key = key.wrapping_mul(0x872d59f2a6f3df156f32e07ef3b03fbd).wrapping_add(1);
            {inputs}
            let (x, y, n) = black_box((x, y, n));
            {setup}
            for v in [{','.join(floats)}] {{
                let bits = if v.is_nan() {{ f{width}::NAN.to_bits() }} else {{ v.to_bits() }};
                w.write_all(&bits.to_le_bytes()).unwrap();
            }}
"""
        if integers:
            src += f"for v in [{','.join(integers)}] {{ w.write_all(&v.to_le_bytes()).unwrap(); }}\n"
        src += "}\n"
        fields = [(name, width // 8) for name in floats] + [(name, 4) for name in integers]
        layout.append((width, count, fields))
    return src + "w.flush().unwrap();\n}\n", layout


def mismatch(layout, offset):
    for width, count, fields in layout:
        stride = sum(size for _, size in fields)
        row, col = divmod(offset, stride)
        if row < count:
            for name, size in fields:
                if col < size:
                    return f"f{width} input {row}, {name}"
                col -= size
        offset -= stride * count
    raise AssertionError("offset beyond output")


def main(compiler, plugin, archive, arch="aarch64"):
    target = ("riscv64gc" if arch == "riscv64" else arch) + "-unknown-linux-gnu"
    display = {"aarch64": "AArch64", "riscv64": "RV64"}.get(arch, arch)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise SystemExit(f"Expected the published {PACKAGE}.crate")
    native = f"host: {target}" in subprocess.check_output([compiler, "-vV"], text=True, timeout=60)
    prefix = os.getenv(f"QEMU_{arch.upper()}_LD_PREFIX", os.getenv("QEMU_LD_PREFIX", f"/usr/{arch}-linux-gnu"))
    runner = [] if native else [f"qemu-{arch}", "-L", prefix]
    gcc = "gcc" if native else f"{arch}-linux-gnu-gcc"
    source, layout = probe()
    expected = sum(count * sum(size for _, size in fields) for _, count, fields in layout)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with tarfile.open(archive) as crate:
            crate.extractall(root, filter="data")
        (root / "probe.rs").write_text(source)
        opts = dict(cwd=root, timeout=480, env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        for level in (0, 3):
            for label, backend in (("stock", "llvm"), ("rustle", plugin)):
                compiler_args = [compiler, "--target", target, "--edition=2021", "-Ccodegen-units=1",
                                 f"-Copt-level={level}", f"-Zcodegen-backend={backend}", f"-Clinker={gcc}", "-Clink-arg=-fuse-ld=bfd"]
                lib = f"libm_{label}.rlib"
                subprocess.run([*compiler_args, "--crate-type=rlib", "--crate-name=libm", "-Awarnings",
                                "--cfg", "arch_enabled", "--cfg", 'feature="arch"', "--cfg", "f16_enabled",
                                "--cfg", "f128_enabled", "--cfg", 'feature="unstable-float"',
                                f"{PACKAGE}/src/lib.rs", "-o", lib], check=True, **opts)
                subprocess.run([*compiler_args, "--extern", f"libm={lib}", "probe.rs", "-o", label], check=True, **opts)
                result = subprocess.check_output([*runner, "./" + label], **opts)
                if len(result) != expected:
                    raise SystemExit(f"{label} produced {len(result)} bytes, expected {expected}")
                if label == "stock":
                    reference = result
                elif reference != result:
                    offset = next(i for i, (x, y) in enumerate(zip(reference, result)) if x != y)
                    raise SystemExit(f"{display} O{level} {PACKAGE} output mismatch at {mismatch(layout, offset)}")
            print(f"{display} O{level} {PACKAGE}: {expected} matching bytes, NaNs normalized")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("compiler", "plugin", "archive"):
        parser.add_argument(name, type=lambda arg: Path(arg).resolve(strict=True))
    parser.add_argument("--arch", choices=("aarch64", "s390x", "riscv64", "x86_64"), default="aarch64")
    main(**vars(parser.parse_args()))
