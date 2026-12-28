use super::*;
use serde_json::json;

fn sample() -> Value {
    json!({"version":1, "entry":"entry","functions":{
        "entry":{"args":0,"locals":["u8","u8"],"blocks":[
            [["const",1,41],["call",0,"choose",[1],1]],[["return",0]]]},
        "choose":{"args":1,"locals":["u8","u8","u8","bool"],"blocks":[
            [["const",2,9],["gt",3,1,2],["branch",3,1,2]],
            [["const",2,3],["xor",0,1,2],["return",0]],
            [["copy",0,1],["return",0]]]}
    }})
}

#[test]
fn translates_call_and_branch() {
    let out = source(&sample().to_string()).unwrap();
    assert!(out.contains("v0 = rs_choose(v1); pc = 1;"));
    assert!(out.contains("if v3 { pc = 1; } else { pc = 2; }"));
    assert!(out.contains("v0 = v1 ^ v2;"));
}

#[test]
fn rejects_broken_definitions() {
    for inst in [
        json!(["call", 0, "missing", [1], 1]),
        json!(["call", 0, "choose", [], 1]),
        json!(["jump", 2]),
        json!(["jump", -1]),
        json!(["copy", 0, 1]),
        json!(["return", 9]),
    ] {
        let mut data = sample();
        data["functions"]["entry"]["blocks"][0][1] = inst;
        assert!(source(&data.to_string()).is_err());
    }
    let mut data = sample();
    data["functions"]["choose"]["locals"][1] = json!("bool");
    assert!(source(&data.to_string()).is_err());
    data["entry"] = json!("bad-name");
    assert!(validate_calls(&data).is_err());
}

#[test]
fn rejects_bad_literals_and_instructions() {
    for inst in [
        json!(["const", 1, 256]),
        json!(["const", 1, true]),
        json!(["const", 3, 2]),
        json!(["mul", 0, 1, 1]),
        json!(["jump", 0]),
    ] {
        let mut data = sample();
        data["functions"]["choose"]["blocks"][0][0] = inst;
        assert!(source(&data.to_string()).is_err());
    }
}

#[test]
fn direct_entry_and_parameter_order() {
    let mut f = sample();
    let raw = direct::encode(&f.to_string()).unwrap();
    assert_eq!(&raw[..4], b"RSU1");
    let words: Vec<u32> = raw[4..]
        .as_chunks::<4>()
        .0
        .iter()
        .map(|c| u32::from_le_bytes(*c))
        .collect();
    assert_eq!(
        &words[..17],
        &[2, 2, 0, 0, 0, 2, 0, 1, 41, 17, 0, 1, 1, 1, 1, 14, 0]
    );
    assert_eq!(&words[17..24], &[4, 1, 0, 0, 0, 1, 3]);
    f["functions"]["choose"]["blocks"][0][2] = json!(["branch", 1, 1, 2]);
    assert!(direct::encode(&f.to_string()).is_err());
}
