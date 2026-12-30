//! Exercise the built dylib through the same rustc that built it.
use std::io::Write;
use std::process::{Command, Output, Stdio};
use std::{env, fs, path::PathBuf};

fn extract(body: &str) -> Output {
    let plugin = env::var_os("RUSTLE_BACKEND")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            let exe = env::current_exe().expect("locate plugin integration test");
            // Cargo uses either deps/ or build/<crate>/<hash>/out/ under the profile.
            let dir = exe.parent().unwrap();
            let depth = match dir.file_name().and_then(|s| s.to_str()) {
                Some("deps") => 1,
                Some("out") => 4,
                _ => panic!("set RUSTLE_BACKEND for a custom Cargo build directory"),
            };
            dir.ancestors()
                .nth(depth)
                .expect("locate Cargo profile directory")
                .join("librustc_codegen_rustle.so")
        });
    assert!(
        plugin.is_file(),
        "missing backend plugin at {}",
        plugin.display()
    );
    let dir = env::temp_dir().join(format!(
        "rustle-test-{}-{:?}",
        std::process::id(),
        std::thread::current().id()
    ));
    fs::create_dir(&dir).unwrap();
    let ir = dir.join("graph.json");
    let mut child = Command::new("rustc")
        .args([
            "--crate-type=rlib",
            "--crate-name=sample",
            "-Cpanic=abort",
            "-Zalways-encode-mir",
        ])
        .arg(format!("-Zcodegen-backend={}", plugin.display()))
        .arg("-")
        .current_dir(&dir)
        .env("RUSTLE_MIR_OUT", &ir)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    writeln!(child.stdin.take().unwrap(), "#![no_std]\n{body}").unwrap();
    let mut result = child.wait_with_output().unwrap();
    if result.status.success() {
        result.stdout = fs::read(ir).unwrap();
    } else {
        assert!(!ir.exists(), "failed compilation left partial IR");
    }
    fs::remove_dir_all(dir).unwrap();
    result
}

#[test]
fn extracts_reachable_mir_only() {
    let result = extract("pub fn entry() -> u8 { 42 } pub fn unused(x: u8) -> u8 { x * 3 }");
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let graph = String::from_utf8(result.stdout).unwrap();
    assert!(graph.contains(r#""version":1"#));
    assert!(graph.contains(r#"["const",1,42]"#));
    assert_eq!(graph.matches(r#""blocks":"#).count(), 1);
}

#[test]
fn rejects_reachable_unsupported_mir() {
    let result = extract("pub fn entry() -> u8 { times(5) } fn times(x:u8) -> u8 { x * 3 }");
    assert!(!result.status.success());
    assert!(String::from_utf8_lossy(&result.stderr).contains("Rustle: unsupported"));
}
