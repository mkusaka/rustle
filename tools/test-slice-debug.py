"""Check the DWARF layout of wide pointer results on the x86-64 host."""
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
