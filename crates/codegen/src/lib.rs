//! Validate Rustle IR and emit a scalar Rattle translation unit in memory.
pub mod direct;
use serde_json::Value;
use std::fmt::Write;

type Result<T> = std::result::Result<T, String>;

fn list(v: &Value) -> Result<&[Value]> {
    v.as_array()
        .map(Vec::as_slice)
        .ok_or_else(|| "expected array".into())
}

fn index(v: &Value, limit: usize) -> Result<usize> {
    v.as_u64()
        .and_then(|n| usize::try_from(n).ok())
        .filter(|&n| n < limit)
        .ok_or_else(|| "invalid index".into())
}

fn ident(name: &str) -> Result<&str> {
    if name.is_empty()
        || name
            .bytes()
            .enumerate()
            .any(|(i, c)| !(c == b'_' || c.is_ascii_alphabetic() || (i != 0 && c.is_ascii_digit())))
    {
        return Err("invalid function name".into());
    }
    Ok(name)
}

fn name(v: &Value) -> Result<&str> {
    ident(v.as_str().ok_or("expected function name")?)
}

pub fn validate_calls(data: &Value) -> Result<()> {
    if data["version"] != 1 {
        return Err("unsupported Rustle IR version".into());
    }
    let functions = data["functions"].as_object().ok_or("missing functions")?;
    let entry = functions
        .get(name(&data["entry"])?)
        .ok_or("missing entry")?;
    if entry["args"] != 0 || entry["locals"][0] != "u8" {
        return Err("expected fn entry() -> u8".into());
    }
    for (caller, f) in functions {
        ident(caller)?;
        let types = list(&f["locals"])?;
        index(&f["args"], types.len())?;
        let blocks = list(&f["blocks"])?;
        if blocks.is_empty() || types.iter().any(|ty| ty != "u8" && ty != "bool") {
            return Err(format!("{caller}: unsupported function"));
        }
        for block in blocks {
            let term = list(block)?.last().ok_or("empty block")?;
            if term[0] == "call" {
                let callee = name(&term[2])?;
                let target = functions
                    .get(callee)
                    .ok_or_else(|| format!("{caller}: unresolved call to {callee}"))?;
                let signature = list(&target["locals"])?;
                let args = list(&term[3])?;
                if index(&target["args"], signature.len())? != args.len() {
                    return Err(format!("{caller}: wrong argument count for {callee}"));
                }
                for (actual, expected) in std::iter::once(&term[1]).chain(args).zip(signature) {
                    if types[index(actual, types.len())?] != *expected {
                        return Err(format!("{caller}: incompatible call to {callee}"));
                    }
                }
            }
        }
    }
    Ok(())
}

pub fn source(program: &str) -> Result<String> {
    let graph: Value = serde_json::from_str(program).map_err(|e| e.to_string())?;
    validate_calls(&graph)?;
    let mut out = String::with_capacity(program.len());
    for (key, f) in graph["functions"].as_object().ok_or("missing functions")? {
        emit(&mut out, key, f)?;
    }
    writeln!(out, "fn main() -> u8 {{ rs_{}() }}", name(&graph["entry"])?).unwrap();
    Ok(out)
}

fn emit(out: &mut String, key: &str, f: &Value) -> Result<()> {
    let types = list(&f["locals"])?;
    let count = index(&f["args"], types.len())?;
    let blocks = list(&f["blocks"])?;
    let ty = |i: usize| types[i].as_str().expect("validated scalar type");
    write!(out, "fn rs_{key}(").unwrap();
    for i in 1..=count {
        if i > 1 {
            out.push_str(", ");
        }
        write!(out, "a{i}: {}", ty(i)).unwrap();
    }
    writeln!(out, ") -> {} {{", ty(0)).unwrap();
    for i in 0..types.len() {
        let val = if (1..=count).contains(&i) {
            format!("a{i}")
        } else if ty(i) == "bool" {
            "false".into()
        } else {
            "0".into()
        };
        writeln!(out, "let mut v{i}: {} = {val};", ty(i)).unwrap();
    }
    out.push_str("let mut pc: u32 = 0; loop { match pc {\n");
    let local = |v: &Value| index(v, types.len());
    let dest = |v: &Value| index(v, blocks.len());
    for (i, block) in blocks.iter().enumerate() {
        writeln!(out, "{i} => {{").unwrap();
        let code = list(block)?;
        for (j, ins) in code.iter().enumerate() {
            let (tag, args) = list(ins)?.split_first().ok_or("empty instruction")?;
            let op = tag.as_str().ok_or("expected opcode")?;
            if matches!(op, "jump" | "call" | "branch" | "return") != (j + 1 == code.len()) {
                return Err("invalid terminator".into());
            }
            match (op, args) {
                ("return", [v]) => writeln!(out, "return v{};", local(v)?).unwrap(),
                ("jump", [target]) => writeln!(out, "pc = {};", dest(target)?).unwrap(),
                ("branch", [v, a, b]) => writeln!(
                    out,
                    "if v{} {{ pc = {}; }} else {{ pc = {}; }}",
                    local(v)?,
                    dest(a)?,
                    dest(b)?
                )
                .unwrap(),
                ("call", [dst, callee, argv, target]) => {
                    write!(out, "v{} = rs_{}(", local(dst)?, name(callee)?).unwrap();
                    for (k, v) in list(argv)?.iter().enumerate() {
                        if k > 0 {
                            out.push_str(", ");
                        }
                        write!(out, "v{}", local(v)?).unwrap();
                    }
                    writeln!(out, "); pc = {};", dest(target)?).unwrap();
                }
                ("const", [dst, val]) => {
                    let d = local(dst)?;
                    if ty(d) == "bool" {
                        writeln!(out, "v{d} = {};", index(val, 2)? == 1).unwrap();
                    } else {
                        writeln!(out, "v{d} = {};", index(val, 256)?).unwrap();
                    }
                }
                ("not" | "copy", [dst, v]) => writeln!(
                    out,
                    "v{} = {}v{};",
                    local(dst)?,
                    if op == "not" { "!" } else { "" },
                    local(v)?
                )
                .unwrap(),
                (_, [dst, a, b]) => {
                    let (d, x, y) = (local(dst)?, local(a)?, local(b)?);
                    write!(out, "v{d} = ").unwrap();
                    // Never overflow in Rattle, even for wrapping Rust arithmetic.
                    match op {
                        "add" => writeln!(out,"if v{x} > (255 - v{y}) {{ (v{x} - (255 - v{y})) - 1 }} else {{ v{x} + v{y} }};").unwrap(),
                        "sub" => writeln!(out,"if v{x} < v{y} {{ (255 - (v{y} - v{x})) + 1 }} else {{ v{x} - v{y} }};").unwrap(),
                        _ => {
                            let token = match op {
                                "xor"=>"^","and"=>"&","or"=>"|","lt"=>"<","le"=>"<=","gt"=>">","ge"=>">=","eq"=>"==","ne"=>"!=",
                                _=>return Err(format!("unsupported operation {op}"))
                            };
                            writeln!(out,"v{x} {token} v{y};").unwrap();
                        }
                    }
                }
                _ => return Err(format!("invalid instruction {op}")),
            }
        }
        out.push_str("},\n");
    }
    out.push_str("_ => { pc = 0; } } } }\n");
    Ok(())
}

#[cfg(test)]
mod tests;
