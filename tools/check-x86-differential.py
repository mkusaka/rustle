#!/usr/bin/env python3
"""Opt-in differential check of legacy x86 intrinsics against pinned rustc/LLVM."""
import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import random
import struct
import subprocess
import tempfile


NIGHTLY = b"8eb778d04094d3af4b26580cab327e0413eb1e02"
# A case holds up to three independent 256-bit operands in little-endian order.
STRIDE = 96
TYPES = {
    "F": ("f32", 4), "D": ("f64", 2), "I": ("i32", 4), "H": ("i16", 8),
    "F8": ("f32", 8), "D4": ("f64", 4), "I8": ("i32", 8), "H16": ("i16", 16),
    "i32": ("i32", 1), "i64": ("i64", 1),
}


def width(ty):
    lane, count = TYPES[ty]
    return int(lane[1:]) // 8 * count


@dataclass(frozen=True)
class Probe:
    name: str
    result: str
    args: tuple
    mode: int | None = None
    control_type: str = "i32"

    @property
    def feature(self):
        # SSE spellings share AVX's extended 128-bit predicates.
        if ".cmp." in self.name and self.mode >= 8:
            return "avx"
        prefix = self.name.split(".")[0]
        return "sse4.1" if prefix == "sse41" else prefix


def probes():
    for feature, scalar, ty in (("sse", "ss", "F"), ("sse2", "sd", "D")):
        for op in ("add", "sub", "mul", "div"):
            yield Probe(f"{feature}.{op}.{scalar}", ty, (ty, ty))
        yield Probe(f"{feature}.sqrt.{scalar}", ty, (ty,))
        yield Probe(f"{feature}.cvtsi2{scalar}", ty, (ty, "i32"))
        yield Probe(f"{feature}.cvtsi642{scalar}", ty, (ty, "i64"))
        for mode in (8, 9, 10, 11, 12):
            yield Probe(f"sse41.round.{scalar}", ty, (ty, ty), mode)
    yield from comparisons()
    yield Probe("sse2.cvtss2sd", "D", ("D", "F"))
    yield Probe("sse2.cvtsd2ss", "F", ("F", "D"))
    for name, source, dest in (
        ("sse2.cvtdq2ps", "I", "F"), ("sse2.cvtdq2pd", "I", "D"),
        ("sse2.cvtps2pd", "F", "D"), ("sse2.cvtpd2ps", "D", "F"),
        ("avx.cvtdq2.ps.256", "I8", "F8"), ("avx.cvtdq2.pd.256", "I", "D4"),
        ("avx.cvt.ps2.pd.256", "F", "D4"), ("avx.cvt.pd2.ps.256", "D4", "F"),
    ):
        yield Probe(name, dest, (source,))
    for wide in (False, True):
        suffix = ".256" if wide else ""
        for size, ty, base in (("ps", "F8" if wide else "F", "sse"),
                               ("pd", "D4" if wide else "D", "sse2")):
            yield Probe(f"{'avx' if wide else base}.sqrt.{size}{suffix}", ty, (ty,))
            for op in ("hadd", "hsub", "addsub"):
                yield Probe(f"{'avx' if wide else 'sse3'}.{op}.{size}{suffix}", ty, (ty, ty))
            yield Probe(f"fma.vfmaddsub.{size}{suffix}", ty, (ty, ty, ty))
            for mode in (8, 9, 10, 11, 12):
                yield Probe(f"{'avx' if wide else 'sse41'}.round.{size}{suffix}", ty, (ty,), mode)
        for op in ("phadd", "phsub"):
            for size, ty in (("w", "H"), ("sw", "H"), ("d", "I")):
                if wide:
                    ty = "I8" if ty == "I" else "H16"
                name = f"avx2.{op}.{size}" if wide else f"ssse3.{op}.{size}.128"
                yield Probe(name, ty, (ty, ty))


def comparisons():
    for isa, scalar, packed, ty, wide in (("sse", "ss", "ps", "F", "F8"),
                                          ("sse2", "sd", "pd", "D", "D4")):
        for kind in ("comi", "ucomi"):
            for op in ("eq", "lt", "le", "gt", "ge", "neq"):
                yield Probe(f"{isa}.{kind}{op}.{scalar}", "i32", (ty, ty))
        for op in ("cvt", "cvtt"):
            yield Probe(f"{isa}.{op}{scalar}2si", "i32", (ty,))
            yield Probe(f"{isa}.{op}{scalar}2si64", "i64", (ty,))
            yield Probe(f"sse2.{op}{packed}2dq", "I", (ty,))
            yield Probe(f"avx.{op}.{packed}2dq.256", "I8" if ty == "F" else "I", (wide,))
        for prefix, suffix, vec in ((isa, scalar, ty), (isa, packed, ty),
                                    ("avx", packed + ".256", wide)):
            for op in ("min", "max"):
                yield Probe(f"{prefix}.{op}.{suffix}", vec, (vec, vec))
            for predicate in range(32):
                yield Probe(f"{prefix}.cmp.{suffix}", vec, (vec, vec), predicate,
                            "u8" if prefix == "avx" else "i8")
            if ty == "F":
                for op in ("rcp", "rsqrt"):
                    yield Probe(f"{prefix}.{op}.{suffix}", vec, (vec,))
        for mode in (0, 0x11, 0x32, 0xff):
            yield Probe(f"sse41.dp{packed}", ty, (ty, ty), mode, "u8")
            if ty == "F":
                yield Probe("avx.dp.ps.256", wide, (wide, wide), mode, "i8")


def source(groups):
    # Compile the same direct declarations twice. Keep feature-enabled
    # code out of main so unsupported groups are never executed.
    code = ['#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]',
            '#![allow(internal_features, improper_ctypes)]',
            'use std::io::{Read, Write};']
    for ty, (lane, n) in TYPES.items():
        if n > 1:
            code.append(f'#[repr(simd)] struct {ty}([{lane}; {n}]);')
    main = ['fn main() { let mut data = Vec::new(); let mut out = Vec::new();',
            'std::io::stdin().read_to_end(&mut data).unwrap();']
    for index, (feature, ops) in enumerate(groups.items()):
        main += [f'if is_x86_feature_detected!("{feature}") {{',
                 f'out.push(1u8); unsafe {{ group{index}(&data, &mut out) }}',
                 '} else { out.push(0u8); }']
        code += [f'#[target_feature(enable="{feature}")]',
                 f'unsafe fn group{index}(data: &[u8], out: &mut Vec<u8>) {{']
        for op in ops:
            params = [f'x{i}: {ty}' for i, ty in enumerate(op.args)]
            args = [f'row.as_ptr().add({i * 32}).cast::<{ty}>().read_unaligned()'
                    for i, ty in enumerate(op.args)]
            if op.mode is not None:
                params.append(f'mode: {op.control_type}')
                args.append(f'{op.mode}u8 as {op.control_type}')
            code += [f'for row in data.chunks_exact({STRIDE}) {{ unsafe {{',
                     'unsafe extern "llvm-intrinsic" {',
                     f'#[link_name="llvm.x86.{op.name}"]',
                     f'fn run({", ".join(params)}) -> {op.result}; }}',
                     f'let value = run({", ".join(args)});',
                     f'let bytes: [u8; {width(op.result)}] = std::mem::transmute(value);',
                     'out.extend_from_slice(&bytes); }}']
        code.append('}')
    return '\n'.join(code + main + ['std::io::stdout().write_all(&out).unwrap(); }'])


def cases(seed, samples):
    # Ensure NaNs, signed zero, tiny inputs and integer rounding boundaries
    # are exercised even by a short smoke run.
    special = (
        (0x8000000000000000, 0x8000000000000000, 0x0000000000000001),
        (0x7ff000007f800001, 0x3ff000003f800000, 0x4000000040000000),
        (0xfff00000ff800000, 0x3ff000003f800000, 0x0000000000000000),
        (0x8000000080000000, 0, 0),
        (0, 0x8000000080000000, 0),
        (0x3ff000003f800000, 0xfff00001ff800001, 0),
        (0x7ff800007fc00001, 0x3ff000003f800000, 0),
        (0x0010000000800000, 0x0000000000000001, 0x8000000080000000),
        (0x0100000301000001, 0x0020000000000001, 0xffffffffffffffff),
    )
    edge = b''.join(struct.pack('<Q', value) * 4 for row in special for value in row)
    return edge + random.Random(seed).randbytes(STRIDE * samples)


def invoke(cmd, phase, folder, data=b''):
    try:
        run = subprocess.run(cmd, cwd=folder, input=data, capture_output=True, timeout=180,
                             env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
    except subprocess.TimeoutExpired:
        raise SystemExit(f"{phase} timed out") from None
    except OSError as error:
        raise SystemExit(f"{phase} failed (errno {error.errno})") from None
    if run.returncode:
        # Never dump compiler/linker output, which can contain absolute paths.
        names = sorted({op.name for op in probes() if f"llvm.x86.{op.name}".encode() in run.stderr})
        hint = f" involving llvm.x86.{names[0]}" if len(names) == 1 else ""
        raise SystemExit(f"{phase} failed (exit {run.returncode}){hint}")
    return run.stdout


def nan_choice(op, lane, inputs, expected, actual, size):
    # LLVM can reorder commutative operands or negate one in a fused
    # operation. Accept only quiet NaNs derived from participating inputs.
    kind = op.name.split(".")[1]
    if kind in ("add", "sub", "mul", "div"):
        if lane != 0:
            return False
    elif kind not in ("hadd", "hsub", "addsub", "vfmaddsub"):
        return False
    quiet = 0x00400000 if size == 4 else 0x0008000000000000
    infinity = 0x7f800000 if size == 4 else 0x7ff0000000000000
    magnitude = (1 << (8 * size - 1)) - 1
    if kind in ("hadd", "hsub"):
        # Each 128-bit half independently takes consecutive pairs from
        # the first source followed by consecutive pairs from the second.
        half = 8 // size
        block, within = divmod(lane, 2 * half)
        arg, pair = divmod(within, half)
        start = 32 * arg + 16 * block + size * 2 * pair
        positions = (start, start + size)
    else:
        positions = (32 * i + lane * size for i in range(len(op.args)))
    allowed = set()
    for pos in positions:
        bits = int.from_bytes(inputs[pos:pos + size], "little") & magnitude
        if bits > infinity:
            allowed.add(bits | quiet)
    return all(int.from_bytes(value, "little") & magnitude in allowed
               for value in (expected, actual))


def compare(groups, data, expected, actual, label, require_all, strict_nans=False):
    offset = 0
    count = len(data) // STRIDE
    choices = 0
    skipped = []
    checked = []
    for feature, ops in groups.items():
        flag = expected[offset:offset + 1]
        if flag not in (b'\x00', b'\x01') or flag != actual[offset:offset + 1]:
            raise SystemExit(f"{label} invalid or inconsistent CPU feature flag for {feature}")
        offset += 1
        if flag == b'\x00':
            if feature in ("sse", "sse2") or require_all:
                raise SystemExit(f"{label} missing required CPU feature {feature}")
            skipped.append(feature)
            continue
        for op in ops:
            size = width(op.result)
            end = offset + size * count
            mode = "" if op.mode is None else f" control={op.mode}"
            context = f"{label} llvm.x86.{op.name}{mode}"
            if min(len(expected), len(actual)) < end:
                raise SystemExit(f"{context} truncated result stream")
            if expected[offset:end] != actual[offset:end]:
                lane_size = size // TYPES[op.result][1]
                for pos in range(offset, end, lane_size):
                    a = expected[pos:pos + lane_size]
                    b = actual[pos:pos + lane_size]
                    if a == b:
                        continue
                    row, within = divmod(pos - offset, size)
                    lane = within // lane_size
                    inputs = data[row * STRIDE:(row + 1) * STRIDE]
                    if not strict_nans and nan_choice(op, lane, inputs, a, b, lane_size):
                        choices += 1
                        continue
                    operands = " ".join(
                        f"arg{i}=0x{inputs[32*i:32*i+width(ty)][::-1].hex()}"
                        for i, ty in enumerate(op.args))
                    raise SystemExit(f"{context} case={row} lane={lane} {operands} "
                                     f"LLVM=0x{a[::-1].hex()} Rustle=0x{b[::-1].hex()}")
            checked.append(op.name)
            offset = end
    if len(expected) != offset or len(actual) != offset:
        raise SystemExit(f"{label} trailing data after final operation")
    print(f"{label} passed {len(set(checked))} names, {len(checked) * count} vectors, "
          f"NaN choices={choices}, skipped features={','.join(skipped) or 'none'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path, help="stock nightly-2026-11-13 rustc binary")
    parser.add_argument("backend", type=Path, help="staged Rustle Cranelift shared library")
    parser.add_argument("--seed", type=lambda x: int(x, 0), default=0x52555354)
    parser.add_argument("--samples", type=int, default=4096, help="random cases plus nine edge cases")
    parser.add_argument("--strict-nans", action="store_true", help="compare every NaN bit strictly")
    parser.add_argument("--require-all", action="store_true", help="fail on any skipped CPU feature")
    args = parser.parse_args()
    if not 1 <= args.samples <= 16384 or not 0 <= args.seed < 2**64:
        parser.error("expected 1..16384 samples and an unsigned 64-bit seed")
    compiler = args.compiler.absolute()
    backend = args.backend.absolute()
    if not compiler.is_file() or not backend.is_file():
        raise SystemExit("expected existing compiler and backend files")
    groups = {}
    for op in probes():
        groups.setdefault(op.feature, []).append(op)
    data = cases(args.seed, args.samples)
    with tempfile.TemporaryDirectory() as folder:
        version = invoke([compiler, "-vV"], "nightly probe", folder).splitlines()
        if (b"commit-hash: " + NIGHTLY not in version
                or b"host: x86_64-unknown-linux-gnu" not in version
                or not any(line.startswith(b"LLVM version:") for line in version)):
            raise SystemExit("expected stock x86_64-unknown-linux-gnu nightly-2026-11-13")
        Path(folder, "probe.rs").write_text(source(groups))
        for opt in (0, 3):
            label = f"O{opt} seed={args.seed:#x} samples={args.samples}"
            results = []
            for name, selection in (("LLVM", "llvm"), ("Rustle", backend)):
                cmd = [compiler, "--edition=2024", "-Ctarget-cpu=x86-64", "-Ccodegen-units=1",
                       f"-Copt-level={opt}", "-Clinker=gcc", "-Clinker-features=-lld",
                       "-Clink-arg=-fuse-ld=bfd", f"-Zcodegen-backend={selection}", "probe.rs", "-o", name]
                invoke(cmd, f"{label} {name} build", folder)
                results.append(invoke(["./" + name], f"{label} {name} execution", folder, data))
            compare(groups, data, *results, label, args.require_all, args.strict_nans)


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        raise SystemExit(f"differential check I/O failure (errno {error.errno})") from None
