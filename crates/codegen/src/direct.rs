//! RSU1 stream for tools/mir-adapter.rt. Parameters precede the return slot
//! in Rattle MIR, whereas rustc assigns the return slot local zero.
use super::{Result, index, list, name, validate_calls};
use serde_json::Value;
use std::collections::BTreeMap;

const OPS: [&str; 24] = [
    "const", "copy", "not", "add", "sub", "and", "or", "xor", "eq", "ne", "lt", "le", "gt", "ge",
    "return", "jump", "branch", "call", "abort", "box", "alloc", "store", "load", "free",
];

pub fn encode(program: &str) -> Result<Vec<u8>> {
    let data: Value = serde_json::from_str(program).map_err(|e| e.to_string())?;
    validate_calls(&data)?;
    let entry = name(&data["entry"])?;
    let functions = data["functions"].as_object().ok_or("missing functions")?;
    let names = std::iter::once(entry)
        .chain(functions.keys().map(String::as_str).filter(|k| *k != entry))
        .collect::<Vec<_>>();
    let ids = names
        .iter()
        .copied()
        .enumerate()
        .map(|(i, k)| (k, i))
        .collect::<BTreeMap<_, _>>();
    let mut raw = b"RSU1".to_vec();
    let mut put = |word: usize| -> Result<()> {
        if word > 65535 || raw.len() >= 64 << 20 {
            return Err("direct MIR limit exceeded".into());
        }
        raw.extend_from_slice(&(word as u32).to_le_bytes());
        Ok(())
    };
    put(names.len())?;
    for key in names {
        let f = &functions[key];
        let types = list(&f["locals"])?;
        let argc = index(&f["args"], types.len())?;
        let blocks = list(&f["blocks"])?;
        put(types.len())?;
        put(argc)?;
        for i in (1..=argc).chain([0]).chain(argc + 1..types.len()) {
            put(usize::from(types[i] == "bool"))?;
        }
        put(blocks.len())?;
        let ty = |v: &Value| -> Result<&Value> { Ok(&types[index(v, types.len())?]) };
        let local = |v: &Value| -> Result<usize> {
            let i = index(v, types.len())?;
            Ok(if i == 0 {
                argc
            } else if i <= argc {
                i - 1
            } else {
                i
            })
        };
        for block in blocks {
            let code = list(block)?;
            let mut capacity = 0;
            let mut initialized = 0;
            for (j, ins) in code.iter().enumerate() {
                let (op, args) = list(ins)?.split_first().ok_or("missing instruction")?;
                let tag = OPS.iter().position(|&s| op == s).ok_or("invalid opcode")?;
                if (14..=18).contains(&tag) != (j + 1 == code.len()) {
                    return Err("invalid terminator".into());
                }
                if capacity != 0 && (14..=20).contains(&tag) {
                    return Err("buffer must be released within one block".into());
                }
                put(tag)?;
                match (tag, args) {
                    (0, [d, v]) => {
                        put(local(d)?)?;
                        put(index(v, if ty(d)? == "bool" { 2 } else { 256 })?)?;
                    }
                    (1 | 2, [d, x]) if ty(d)? == ty(x)? => {
                        put(local(d)?)?;
                        put(local(x)?)?;
                    }
                    (3..=13, [d, x, y]) => {
                        let input = ty(x)?;
                        if ty(y)? != input
                            || (tag <= 4 && input != "u8")
                            || (if tag >= 8 {
                                ty(d)? != "bool"
                            } else {
                                ty(d)? != input
                            })
                        {
                            return Err("invalid operand type".into());
                        }
                        for v in [d, x, y] {
                            put(local(v)?)?;
                        }
                    }
                    (14, [v]) if ty(v)? == &types[0] => put(local(v)?)?,
                    (15, [target]) => put(index(target, blocks.len())?)?,
                    (16, [v, a, b]) if ty(v)? == "bool" => {
                        put(local(v)?)?;
                        put(index(a, blocks.len())?)?;
                        put(index(b, blocks.len())?)?;
                    }
                    (17, [d, callee, argv, target]) => {
                        put(local(d)?)?;
                        put(ids[name(callee)?])?;
                        let args = list(argv)?;
                        put(args.len())?;
                        for v in args {
                            put(local(v)?)?;
                        }
                        put(index(target, blocks.len())?)?;
                    }
                    (18, []) => (),
                    (19, [d, x]) if ty(d)? == "u8" && ty(x)? == "u8" => {
                        put(local(d)?)?;
                        put(local(x)?)?;
                    }
                    (20, [n]) => {
                        capacity = index(n, 4097)?;
                        if capacity == 0 {
                            return Err("empty allocation".into());
                        }
                        initialized = 0;
                        put(capacity)?;
                    }
                    (21 | 22, [slot, byte]) if ty(slot)? == "u8" => {
                        let offset = index(byte, capacity)?;
                        if offset > initialized || (tag == 22 && offset == initialized) {
                            return Err("uninitialized heap byte".into());
                        }
                        if offset == initialized {
                            initialized += 1;
                        }
                        put(local(slot)?)?;
                        put(offset)?;
                    }
                    (23, []) if capacity != 0 => capacity = 0,
                    _ => return Err("invalid instruction arguments".into()),
                }
            }
        }
    }
    Ok(raw)
}
