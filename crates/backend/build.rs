use std::{env, fs, path::PathBuf, process::Command};

fn main() {
    let rustc = env::var_os("RUSTC").expect("Cargo did not supply RUSTC");
    let output = Command::new(&rustc).arg("-vV").output().expect("rustc -vV");
    assert!(output.status.success(), "cannot identify rustc");
    let mut bytes = b"RUSTLE_RUSTC_V1\0".to_vec();
    bytes.extend_from_slice(&output.stdout);
    bytes.push(0);
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    fs::write(out.join("rustc-version"), bytes).unwrap();
    println!("cargo:rerun-if-env-changed=RUSTC");
    println!("cargo:rerun-if-changed=build.rs");
}
