//! Experimental Ohm-only bridge. Request text MIR on stdout and translate only
//! the reachable scalar functions. Reject unfamiliar syntax instead of guessing.
use super::{Result, option};
use serde_json::{Value, json};
use std::{
    collections::BTreeMap,
    path::PathBuf,
    process::{Command, Stdio},
};

fn local(token: &str) -> Result<usize> {
    Ok(token.strip_prefix('_').ok_or("expected local")?.parse()?)
}

fn scalar(ty: &str) -> Result<&str> {
    match ty {
        "bool" | "u8" => Ok(ty),
        _ => Err("unsupported Ohm type".into()),
    }
}

fn operand(value: &str, types: &mut Vec<&str>, block: &mut Vec<Value>) -> Result<usize> {
    if let Some(place) = value
        .strip_prefix("move ")
        .or_else(|| value.strip_prefix("copy "))
    {
        return local(place);
    }
    let (ty, val) = match value {
        "const u8::MAX" => ("u8", u8::MAX),
        "const u8::MIN" => ("u8", u8::MIN),
        "const true" => ("bool", 1u8),
        "const false" => ("bool", 0u8),
        _ => (
            "u8",
            value
                .strip_prefix("const ")
                .and_then(|s| s.strip_suffix("_u8"))
                .ok_or("unsupported Ohm operand")?
                .parse()?,
        ),
    };
    let index = types.len();
    types.push(ty);
    block.push(json!(["const", index, val]));
    Ok(index)
}

fn instruction(line: &str, types: &mut Vec<&str>, block: &mut Vec<Value>) -> Result<Value> {
    let line = line
        .strip_suffix(';')
        .ok_or("unterminated Ohm instruction")?;
    if line == "return" {
        return Ok(json!(["return", 0]));
    }
    if let Some(next) = line.strip_prefix("goto -> bb") {
        return Ok(json!(["jump", next.parse::<usize>()?]));
    }
    if let Some(switch) = line.strip_prefix("switchInt(") {
        let (arg, edges) = switch
            .split_once(") -> [0: bb")
            .ok_or("unsupported Ohm switch")?;
        let (no, yes) = edges
            .strip_suffix(']')
            .and_then(|s| s.split_once(", otherwise: bb"))
            .ok_or("invalid switch edges")?;
        let test = operand(arg, types, block)?;
        if types.get(test) != Some(&"bool") {
            return Err("non-boolean switch".into());
        }
        return Ok(json!([
            "branch",
            test,
            yes.parse::<usize>()?,
            no.parse::<usize>()?
        ]));
    }
    let (dst, expr) = line
        .split_once(" = ")
        .ok_or("unsupported Ohm instruction")?;
    let dst = local(dst)?;
    if let Some((call, target)) = expr.split_once(" -> [return: bb") {
        let target = target
            .strip_suffix(", unwind unreachable]")
            .ok_or("unsupported unwind edge")?
            .parse::<usize>()?;
        let (callee, args) = call
            .strip_suffix(')')
            .and_then(|s| s.split_once('('))
            .ok_or("unsupported call")?;
        let mut actual = vec![];
        if !args.is_empty() {
            for arg in args.split(", ") {
                actual.push(operand(arg, types, block)?);
            }
        }
        return Ok(json!(["call", dst, callee, actual, target]));
    }
    if let Some((op, args)) = expr.strip_suffix(')').and_then(|s| s.split_once('(')) {
        if op == "Not" {
            return Ok(json!(["not", dst, operand(args, types, block)?]));
        }
        let (a, b) = args.split_once(", ").ok_or("unsupported unary operation")?;
        let op = match op {
            "BitAnd" => "and",
            "BitOr" => "or",
            "BitXor" => "xor",
            "Eq" => "eq",
            "Ne" => "ne",
            "Lt" => "lt",
            "Le" => "le",
            "Gt" => "gt",
            "Ge" => "ge",
            "Add" => "add",
            "Sub" => "sub",
            _ => return Err(format!("unsupported Ohm operation {op}").into()),
        };
        return Ok(json!([
            op,
            dst,
            operand(a, types, block)?,
            operand(b, types, block)?
        ]));
    }
    Ok(json!(["copy", dst, operand(expr, types, block)?]))
}

fn parse(params: &str, ret: &str, body: &str, pending: &mut Vec<String>) -> Result<Value> {
    let mut types = vec![scalar(ret)?];
    if !params.is_empty() {
        for arg in params.split(", ") {
            let (place, ty) = arg.split_once(": ").ok_or("unsupported parameter")?;
            if local(place)? != types.len() {
                return Err("non-contiguous parameters".into());
            }
            types.push(scalar(ty)?);
        }
    }
    let argc = types.len() - 1;
    let mut blocks: Vec<Vec<Value>> = vec![];
    let mut inside = false;
    for raw in body.lines() {
        let line = raw.trim_ascii();
        if line.is_empty() || line.starts_with("debug ") || line.starts_with("scope ") {
            continue;
        }
        if line == "}" {
            inside = false;
            continue;
        }
        if let Some(decl) = line.strip_prefix("let ") {
            if !blocks.is_empty() {
                return Err("unexpected Ohm local".into());
            }
            let (place, ty) = decl
                .strip_suffix(';')
                .and_then(|s| s.split_once(": "))
                .ok_or("invalid Ohm local")?;
            let idx = local(place.strip_prefix("mut ").unwrap_or(place))?;
            if idx == types.len() {
                types.push(scalar(ty)?);
            } else if types.get(idx) != Some(&ty) {
                return Err("invalid local type".into());
            }
            continue;
        }
        if let Some(num) = line.strip_prefix("bb").and_then(|s| s.strip_suffix(": {")) {
            if inside || num.parse::<usize>()? != blocks.len() {
                return Err("non-contiguous Ohm blocks".into());
            }
            blocks.push(vec![]);
            inside = true;
            continue;
        }
        if !inside {
            return Err(format!("unsupported Ohm declaration {line}").into());
        }
        // Release MIR may keep lifetime markers. Scalar locals have no
        // address identity or destructor. Validate the operand before erasing.
        if let Some(place) = line
            .strip_prefix("StorageLive(")
            .or_else(|| line.strip_prefix("StorageDead("))
            .and_then(|s| s.strip_suffix(");"))
        {
            types.get(local(place)?).ok_or("unknown storage local")?;
            continue;
        }
        let block = blocks.last_mut().ok_or("missing Ohm block")?;
        let inst = instruction(line, &mut types, block)?;
        if inst[0] == "call" {
            pending.push(inst[2].as_str().unwrap().to_owned());
        }
        block.push(inst);
    }
    // Move the decoded arrays into the graph. json! would serialize each
    // nested instruction a second time.
    let mut function = json!({"args":argc,"locals":types});
    function["blocks"] = Value::Array(blocks.into_iter().map(Value::Array).collect());
    Ok(function)
}

fn convert(text: &str) -> Result<String> {
    let mut defs = BTreeMap::new();
    for chunk in text.split("\nfn ").skip(1) {
        let Some((signature, body)) = chunk.split_once(" {\n") else {
            continue;
        };
        let Some((name, signature)) = signature.split_once('(') else {
            continue;
        };
        let Some((params, result)) = signature.split_once(") -> ") else {
            continue;
        };
        if scalar(result).is_err() {
            continue;
        }
        let body = body.split_once("\n}").ok_or("invalid Ohm function")?.0;
        if defs.insert(name, (params, result, body)).is_some() {
            return Err("ambiguous Ohm function".into());
        }
    }
    if !matches!(defs.get("entry"), Some(("", "u8", _))) {
        return Err("expected fn entry() -> u8".into());
    }
    let mut pending = vec!["entry".to_string()];
    let mut functions = serde_json::Map::new();
    while let Some(name) = pending.pop() {
        if functions.contains_key(&name) {
            continue;
        }
        let &(params, result, body) = defs
            .get(name.as_str())
            .ok_or_else(|| format!("unknown function {name}"))?;
        functions.insert(name, parse(params, result, body, &mut pending)?);
    }
    let mut graph = json!({"version":1,"entry":"entry"});
    graph["functions"] = Value::Object(functions);
    Ok(graph.to_string())
}

pub fn build(compiler: &str, flags: &[String]) -> Result<()> {
    let out = if let Some(path) = option(flags, "-o")? {
        PathBuf::from(path)
    } else {
        let root = option(flags, "--out-dir")?.ok_or("missing output directory")?;
        let name = option(flags, "--crate-name")?.ok_or("missing crate name")?;
        let suffix = flags
            .iter()
            .find_map(|f| f.trim_start_matches("-C").strip_prefix("extra-filename="))
            .unwrap_or("");
        PathBuf::from(root).join(format!("{name}{suffix}"))
    };
    let mut cmd = Command::new(compiler);
    let mut emit = "--emit=mir=-".to_owned();
    for f in flags {
        match f.as_str() {
            "--emit=dep-info,link" => emit.push_str(&format!(",dep-info={}.d", out.display())),
            "--emit=link" => (),
            _ if f.starts_with("--emit=") => return Err("unsupported emit flags".into()),
            _ => {
                cmd.arg(f);
            }
        }
    }
    let output = cmd
        .args([
            "-Cpanic=abort",
            "-Zmir-opt-level=1",
            "-Zmir-strip-debuginfo=all-locals",
            &emit,
        ])
        .stderr(Stdio::inherit())
        .output()?;
    if !output.status.success() {
        return Err("Ohm compiler failed".into());
    }
    let parse_started = std::time::Instant::now();
    let graph = convert(std::str::from_utf8(&output.stdout)?)?;
    let mir_ns = parse_started.elapsed().as_nanos();
    if let Some(path) = std::env::var_os("RUSTLE_MIR_OUT") {
        std::fs::write(path, &graph)?;
    }
    rustle_transport::compile_measured(&graph, &out, mir_ns)?;
    if flags
        .iter()
        .any(|f| f.starts_with("--json=") && f.contains("artifacts"))
    {
        eprintln!(
            "{}",
            json!({"$message_type":"artifact","artifact":out,"emit":"link"})
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    const EXAMPLE: &str = "\nfn choose(_1: u8) -> u8 {\n    let mut _0: u8;\n    bb0: {\n        _0 = BitXor(copy _1, const 3_u8);\n        return;\n    }\n}\nfn entry() -> u8 {\n    let mut _0: u8;\n    bb0: {\n        _0 = choose(const 41_u8) -> [return: bb1, unwind unreachable];\n    }\n    bb1: {\n        return;\n    }\n}";
    #[test]
    fn reachable_calls() {
        let graph: Value = serde_json::from_str(&convert(EXAMPLE).unwrap()).unwrap();
        assert_eq!(
            graph["functions"]["choose"]["blocks"][0][1],
            json!(["xor", 0, 1, 2])
        );
        assert_eq!(
            graph["functions"]["entry"]["blocks"][0][1],
            json!(["call", 0, "choose", [1], 1])
        );
    }
    #[test]
    fn fails_closed() {
        for invalid in [
            EXAMPLE.replace("BitXor", "Mul"),
            EXAMPLE.replace("unwind unreachable", "unwind continue"),
            EXAMPLE.replace("fn choose", "fn missing"),
            EXAMPLE.replace("fn entry()", "fn entry(_1: u8)"),
        ] {
            assert!(convert(&invalid).is_err());
        }
    }
}
