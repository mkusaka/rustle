"""Check wide pointer and record type information on the x86-64 host."""
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile

compiler, backend = sys.argv[1:]
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
source = """
#![no_std]
#[unsafe(no_mangle)] pub fn text(x: &str) -> &str { x }
#[unsafe(no_mangle)] pub fn words(x: &[u32]) -> &[u32] { x }
#[unsafe(no_mangle)] pub fn units(x: &mut [()]) -> &mut [()] { x }
#[unsafe(no_mangle)] pub fn raw(x: *const [i16]) -> *const [i16] { x }
#[unsafe(no_mangle)] pub fn pair(x: (i32, i32)) -> (i32, i32) { x }
"""
with tempfile.TemporaryDirectory() as tmp:
    obj = Path(tmp, "types.o")
    for level in ("0", "3"):
        subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
                        "--crate-type=lib", "--emit=obj", "-g", "-Copt-level=" + level,
                        "-", "-o", obj], env=env, input=source, text=True, check=True)
        info = subprocess.check_output(["readelf", "--debug-dump=info", obj], text=True, env=env)
        records = re.split(r"(?m)^\s*<1><", info)
        for ty in ("&str", "&[u32]", "&mut [()]", "*const [i16]"):
            matches = [r for r in records if "DW_TAG_structure_type" in r and
                       re.search(r"DW_AT_name\s*:.*: " + re.escape(ty) + r"$", r, re.M)]
            if len(matches) != 1:
                raise SystemExit(f"Missing unique DWARF record for {ty}")
            head, *members = matches[0].split("DW_TAG_member")
            if len(members) != 2 or not re.search(r"DW_AT_byte_size\s*:\s*16\b", head):
                raise SystemExit(f"Wrong wide pointer size or member count for {ty}")
            for field, name, offset in zip(members, ("data_ptr", "length"), (0, 8)):
                if not (re.search(r"DW_AT_name\s*:.*: " + name + r"$", field, re.M)
                        and re.search(r"DW_AT_data_member_location\s*:\s*" + str(offset) + r"\b", field)
                        and "DW_AT_type" in field):
                    raise SystemExit(f"Wrong {name} metadata for {ty}")
        for index in range(2):
            if not re.search(r"DW_AT_name\s*:.*: __" + str(index) + "$", info, re.M):
                raise SystemExit("Missing tuple member in DWARF")

    records_source = """#![no_std]
#[repr(C)]
pub union RustlePayload {
    pub bits: u32,
    pub single: f32,
}
#[repr(C)]
pub struct RustleNode {
    pub payload: RustlePayload,
    pub next: *const RustleNode,
}
#[unsafe(no_mangle)] pub fn echo(node: RustleNode) -> RustleNode { node }
#[repr(u8)]
pub enum RustleByte {
    Small = 3,
    High = 250,
    Higher,
}
#[repr(i32)]
pub enum RustleSigned {
    Low = -100000,
    Successor,
    Positive = 70000,
}
#[unsafe(no_mangle)] pub fn byte(x: RustleByte) -> RustleByte { x }
#[unsafe(no_mangle)] pub fn signed(x: RustleSigned) -> RustleSigned { x }
"""
    for version, enabled in ((4, False), (4, True), (5, True)):
        subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
                        "--crate-type=lib", "--emit=obj", "-g", f"-Zdwarf-version={version}",
                        "-Zdebug-info-type-line-numbers=" + ("yes" if enabled else "no"),
                        "-", "-o", obj], env=env, input=records_source, text=True, check=True)
        info = subprocess.check_output(["readelf", "--debug-dump=info", obj], text=True, env=env)
        if not re.search(r"Version:\s+" + str(version) + r"\b", info):
            raise SystemExit("Requested DWARF version was not emitted")
        records = re.split(r"(?m)^\s*<1><", info)
        for ty, tag, size, line, fields in (
                ("RustleNode", "structure", 16, 8, (("payload", 0), ("next", 8))),
                ("RustlePayload", "union", 4, 3, (("bits", 0), ("single", 0)))):
            matches = [r for r in records if f"DW_TAG_{tag}_type" in r and
                       re.search(r"DW_AT_name\s*:.*\b" + ty + "$", r, re.M)]
            if not enabled:
                if any("DW_AT_decl_line" in r for r in matches):
                    raise SystemExit("Unexpected type source locations when disabled")
                continue
            if len(matches) != 1:
                raise SystemExit(f"Expected one record for recursive type graph member {ty}")
            head, *members = matches[0].split("DW_TAG_member")
            if len(members) != 2 or not re.search(rf"DW_AT_byte_size\s*:\s*{size}\b", head):
                raise SystemExit(f"Incorrect size or member count for {ty}")
            for i, die in enumerate([head, *members]):
                if ("DW_AT_decl_file" not in die
                        or not re.search(rf"DW_AT_decl_line\s*:\s*{line + i}\b", die)):
                    raise SystemExit(f"Incorrect source location on {ty} entry {i}")
            for field, (name, offset) in zip(members, fields):
                if (not re.search(rf"DW_AT_name\s*:.*\b{name}$", field, re.M)
                        or not re.search(rf"DW_AT_data_member_location\s*:\s*{offset}\b", field)
                        or "DW_AT_type" not in field):
                    raise SystemExit(f"Incorrect record field {ty}.{name}")

        for ty, base, size, values in (
                ("RustleByte", "u8", 1, (("Small", 3), ("High", 250), ("Higher", 251))),
                ("RustleSigned", "i32", 4,
                 (("Low", -100000), ("Successor", -99999), ("Positive", 70000)))):
            matches = [r for r in records if "DW_TAG_enumeration_type" in r and
                       re.search(rf"DW_AT_name\s*:.*\b{ty}$", r, re.M)]
            if len(matches) != 1:
                raise SystemExit(f"Expected one enumeration for {ty}")
            head, *items = matches[0].split("DW_TAG_enumerator")
            ref = re.search(r"DW_AT_type\s*:\s*<0x([0-9a-f]+)>", head)
            if (len(items) != len(values) or not re.search(rf"DW_AT_byte_size\s*:\s*{size}\b", head)
                    or not ref or not any(r.startswith(ref[1] + ">") and "DW_TAG_base_type" in r
                                         and re.search(rf"DW_AT_name\s*:.*\b{base}$", r, re.M)
                                         for r in records)):
                raise SystemExit(f"Incorrect enum representation for {ty}")
            line = records_source[:records_source.index("pub enum " + ty)].count("\n") + 1
            for i, die in enumerate([head, *items]):
                if enabled:
                    if ("DW_AT_decl_file" not in die
                            or not re.search(rf"DW_AT_decl_line\s*:\s*{line + i}\b", die)):
                        raise SystemExit(f"Incorrect source location for {ty} entry {i}")
                elif "DW_AT_decl_line" in die:
                    raise SystemExit(f"Unexpected source location for {ty} entry {i}")
            for item, (name, value) in zip(items, values):
                const = re.search(r"DW_AT_const_value\s*:\s*(-?(?:0x[0-9a-f]+|\d+))$", item, re.M)
                if (not re.search(rf"DW_AT_name\s*:.*\b{name}$", item, re.M)
                        or not const or int(const[1], 0) != value):
                    raise SystemExit(f"Incorrect discriminant for {ty}::{name}")
