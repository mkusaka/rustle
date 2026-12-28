use std::io::Write;
use std::process::{Command, Stdio};

#[test]
fn filters_binary_input() {
    let mut child = Command::new(env!("CARGO_BIN_EXE_byte-filter"))
        .arg("255")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(&[0, 10, 13, 255])
        .unwrap();
    let output = child.wait_with_output().unwrap();
    assert!(output.status.success());
    assert_eq!(output.stdout, [255, 10, 13, 0]);
}
