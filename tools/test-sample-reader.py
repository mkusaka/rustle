"""Compile the standalone sample reader with rustc [optional backend]."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


TESTS = r'''
fn main() {
    let rows = read_samples(
        "# ignored\n\ncrate::a:18446744073709551615:0\r\n 0.0: 0\r\n\
         \x20# comment\n 65535: 18446744073709551615\n\
         _RNv1:2:1\n 0: 2\n 7.0: 1\nempty:0:0"
    ).unwrap();
    assert_eq!(rows.len(), 3);
    assert_eq!(rows["crate::a"].len(), 2);
    assert_eq!(rows["crate::a"][&0], 0);
    assert_eq!(rows["crate::a"][&65535], u64::MAX);
    assert_eq!(rows["_RNv1"][&0], 2);
    assert_eq!(rows["_RNv1"][&7], 1);
    assert!(rows["empty"].is_empty());

    for input in ["", "   \n# comments only\n", " 0: 1"] {
        assert!(read_samples(input).is_err(), "accepted {input:?}");
    }
    for bad in [
        "foo", "foo:123", ":0:0", "foo:2:3:4", "name::2:1", "x:0:0",
        "123:2:1", "[caller:2 @ callee]:1:1", "[callee]:1:1", "a\0b:2:1",
        "foo:0x10:1", "foo:-1:1", "foo:1:+1", "foo:18446744073709551616:0",
        "foo:1:18446744073709551616", " 0.0: 7", " 000: 3", "  1: 7",
        "\t1: 6", " 7.1: 7", " 1.0.0: 7", " 1.: 7", " 65536: 1",
        " 65536.0: 1", " 4294967296: 1", " -1: 1", " 1: 18446744073709551616",
        " 1: -1", " 1: +1", " 1: 0x10", " 1: 1.0", " 1: 0_1", " 1: NaN",
        " 1: 5 target:4", " 1: callee:4", " 1: 3 # comment", " !CFGChecksum: 1",
        " 1:2", " 1:  2", " 1: ", " 1:\t2", " 1: 2 ", " 1: 2\r3",
    ] {
        let input = format!("x:3:0\n# comment\n 0: 3\n{bad}\n");
        let error = read_samples(&input).expect_err(bad);
        assert!(error.contains("line 4:"), "{bad:?}: {error}");
    }
}
'''


def main():
    compiler = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("RUSTC", "rustc")
    cmd = [compiler, "--edition=2021", "--crate-name=sample_reader", "-Dwarnings"]
    if len(sys.argv) > 2:
        cmd += [f"-Zcodegen-backend={sys.argv[2]}", "-Clinker=gcc", "-Clinker-features=-lld",
                "-Clink-arg=-fuse-ld=bfd"]
    source = Path(__file__).with_name("sample-profile.rs").read_text()
    with tempfile.TemporaryDirectory() as tmp:
        binary = Path(tmp) / "reader"
        subprocess.run([*cmd, "-o", binary, "-"], input=source + "\n" + TESTS, text=True,
                       env=dict(os.environ, RUSTC_BOOTSTRAP="1"), check=True, timeout=120)
        subprocess.run([binary], check=True, timeout=30)


if __name__ == "__main__":
    main()
