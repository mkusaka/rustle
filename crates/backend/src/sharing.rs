//! Optional sharing after monomorphization. Identical scalar signatures and
//! control flow allow us to lift instance-specific literals into arguments.
//! A pair of different static method targets can use a boolean selector.
use serde_json::{Value, json};
use std::collections::BTreeMap;

type Bodies = BTreeMap<String, Value>;

pub(crate) fn merge(
    raw: &mut BTreeMap<String, String>,
    families: impl Iterator<Item = Vec<String>>,
) {
    let mut groups: Vec<_> = families.filter(|n| n.len() > 1).collect();
    if groups.is_empty() {
        return;
    }
    let mut bodies: Bodies = raw
        .iter()
        .map(|(name, s)| {
            (
                name.clone(),
                serde_json::from_str(s).expect("compiler-generated body"),
            )
        })
        .collect();
    let before = bodies.len();
    for names in &mut groups {
        names.sort();
    }
    groups.sort();
    for names in groups {
        share(&mut bodies, &names);
    }
    if bodies.len() != before {
        if std::env::var("RUSTLE_TRACE").as_deref() == Ok("1") {
            eprintln!(
                "rustle sharing: {before} instances -> {} bodies",
                bodies.len()
            );
        }
        *raw = bodies
            .into_iter()
            .map(|(name, b)| (name, b.to_string()))
            .collect();
    }
}

fn num(x: &Value) -> usize {
    x.as_u64().unwrap() as usize
}

fn share(bodies: &mut Bodies, names: &[String]) {
    let mut shared = bodies[&names[0]].clone();
    let argc = num(&shared["args"]);
    let mut params = Vec::new();
    let mut values = vec![Vec::new(); names.len()];
    let mut branches = Vec::new();
    // Only combine complete matches after abstracting literal operands and
    // compatible static call targets. Partial matches stay monomorphized.
    for name in &names[1..] {
        let other = &bodies[name];
        if shared["args"] != other["args"]
            || shared["locals"] != other["locals"]
            || shared["blocks"].as_array().unwrap().len()
                != other["blocks"].as_array().unwrap().len()
        {
            return;
        }
    }
    let types = shared["locals"].clone();
    let blocks = shared["blocks"].as_array_mut().unwrap();
    for (i, block) in blocks.iter_mut().enumerate() {
        let code = block.as_array_mut().unwrap();
        if names
            .iter()
            .any(|n| bodies[n]["blocks"][i].as_array().unwrap().len() != code.len())
        {
            return;
        }
        for (j, ins) in code.iter_mut().enumerate() {
            let variants: Vec<_> = names.iter().map(|n| &bodies[n]["blocks"][i][j]).collect();
            if variants.iter().all(|v| *v == ins) {
                continue;
            }
            if ins[0] == "const" && variants.iter().all(|v| v[0] == "const" && v[1] == ins[1]) {
                params.push(types[num(&ins[1])].clone());
                for (args, v) in values.iter_mut().zip(variants) {
                    args.push(v[2].clone());
                }
                *ins = json!(["literal_arg", ins[1], argc + params.len()]);
            } else if ins[0] == "call"
                && names.len() == 2
                && variants[1][0] == "call"
                && [1, 3, 4].iter().all(|&k: &usize| variants[1][k] == ins[k])
            {
                branches.push((i, variants[1][2].clone()));
            } else {
                return;
            }
        }
    }
    if !branches.is_empty() {
        params.push(json!("bool"));
        values[0].push(json!(0));
        values[1].push(json!(1));
    }
    if params.len() > 8 {
        return;
    }
    // Insert new parameters immediately after existing parameters. Remap
    // local operands only. Literal values and block indices are unchanged.
    let shift = |x: &mut Value| {
        if num(x) > argc {
            *x = json!(num(x) + params.len());
        }
    };
    for block in blocks.iter_mut() {
        for ins in block.as_array_mut().unwrap() {
            let op = ins[0].as_str().unwrap();
            match op {
                "jump" | "abort" => (),
                "literal_arg" => {
                    ins[0] = json!("copy");
                    shift(&mut ins[1]);
                }
                "const" | "return" | "branch" => shift(&mut ins[1]),
                "call" => {
                    shift(&mut ins[1]);
                    ins[3].as_array_mut().unwrap().iter_mut().for_each(shift);
                }
                "box" | "not" | "copy" | "add" | "sub" | "and" | "or" | "xor" | "eq" | "ne"
                | "lt" | "le" | "gt" | "ge" => {
                    ins.as_array_mut().unwrap()[1..].iter_mut().for_each(shift)
                }
                _ => return,
            }
        }
    }
    for (i, target) in branches {
        let base = blocks.len();
        let term = blocks[i].as_array_mut().unwrap().last_mut().unwrap();
        let mut call =
            std::mem::replace(term, json!(["branch", argc + params.len(), base + 1, base]));
        blocks.push(json!([call]));
        call[2] = target;
        blocks.push(json!([call]));
    }
    shared["locals"]
        .as_array_mut()
        .unwrap()
        .splice(argc + 1..argc + 1, params.clone());
    shared["args"] = json!(argc + params.len());
    for name in names {
        bodies.remove(name);
    }
    bodies.insert(names[0].clone(), shared);
    for body in bodies.values_mut() {
        let mut locals = body["locals"].take();
        let slots = locals.as_array_mut().unwrap();
        for block in body["blocks"].as_array_mut().unwrap() {
            let code = block.as_array_mut().unwrap();
            let term = code.last().unwrap();
            if term[0] != "call" {
                continue;
            }
            let Ok(k) = names.binary_search_by(|n| n.as_str().cmp(term[2].as_str().unwrap()))
            else {
                continue;
            };
            let mut call = code.pop().unwrap();
            call[2] = json!(names[0]);
            for (ty, v) in params.iter().zip(&values[k]) {
                let slot = slots.len();
                slots.push(ty.clone());
                code.push(json!(["const", slot, v]));
                call[3].as_array_mut().unwrap().push(json!(slot));
            }
            code.push(call);
        }
        body["locals"] = locals;
    }
}
