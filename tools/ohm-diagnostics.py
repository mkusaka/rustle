"""Reduce private Ohm build output to fixed checks and rustc diagnostic codes."""
from pathlib import Path
import re
import sys

CARGO_PHASES = ("seed", "compile", "artifact", "libraries", "version", "revision",
                "flags", "subcommand", "output", "loader", "guard")
PROBES = ("rustdoc", "cli", "resident", "cargo", "instrumentation", "edits",
          "benchmark", "shlex", "build-std")
PACKAGES = ("cargo", "cargo-rustle", "rustle-rustc", "rustc_driver", "rustc_codegen_cranelift",
            "rustc_codegen_rustle", "rustdoc", "libgit2-sys", "libssh2-sys", "openssl-sys",
            "curl-sys", "libsqlite3-sys", "libz-sys", "libnghttp2-sys", "cranelift-codegen")
MARKERS = {
    "source": (b"Git could not stage", b"Ohm Cargo tree mismatch", b"Ohm Cargo lock blob mismatch"),
    "lock": (b"lock file needs to be updated", b"lockfile needs to be updated", b"--locked was passed",
             b"cannot update the lock file", b"cannot update the lockfile"),
    "registry": (b"failed to download", b"failed to get successful HTTP", b"failed to fetch",
                 b"no matching package named", b"failed to query replaced source registry"),
    "build-script": (b"failed to run custom build command",),
    "native-link": (b"undefined reference", b"linking with ", b"cannot find -l", b"multiple definition"),
    "compiler-crash": (b"internal compiler error", b"the compiler unexpectedly panicked"),
    "compiler-mismatch": (b"compiled by an incompatible version", b"compiled by a newer version",
                          b"Expected the pinned Cranelift host", b"Unexpected Ohm compiler revision"),
    "toolchain": (b"Conflicting compiler or linker configuration", b"Unexpected runtime dependency"),
    "loader-trace": (b"loader observation", b"dynamic loader observation", b"staged program observation"),
    "loader-llvm": (b"compiler subprocess used LLVM", b"Unexpected LLVM tool fallback"),
    "disk": (b"No space left on device",),
    "killed": (b"signal: 9", b"SIGKILL"),
    "timeout": (b"TimeoutExpired", b"timed out after"),
}
PREFIX = b"Ohm check: "
KNOWN = {label.encode() for label in MARKERS}
KNOWN.update(b"package " + pkg.encode() for pkg in PACKAGES)
KNOWN.update(b"instrumentation " + step.encode() for step in (
    "setup", "coverage", "train-positive", "train-negative", "use-positive",
    "use-negative", "layout-positive", "layout-negative", "trace", "guard"))
KNOWN.update(b"frontend " + stage.encode() for stage in CARGO_PHASES)


def classify(lines):
    # Never print the original lines, even if they start with one of our
    # own markers. Fork diagnostics pass this filter twice, before cleanup
    # of the private target and again at the outer seed job boundary.
    labels = set()
    for raw in lines:
        line = raw.rstrip(b"\r\n")
        if line.startswith(PREFIX) and line[len(PREFIX):] in KNOWN:
            labels.add(line)
        elif match := re.match(rb"(?:error\[(E[0-9]{4})\]|compiler error (E[0-9]{4})$)", line):
            labels.add(b"compiler error " + (match[1] or match[2]))
        elif line.startswith(b"Ohm probe failed ["):
            for probe in PROBES:
                if line == b"Ohm probe failed [" + probe.encode() + b"]":
                    labels.add(b"failed Ohm check " + probe.encode())
        if line.startswith(b"error: could not compile "):
            for package in PACKAGES:
                if line.startswith(b"error: could not compile " + b"`" + package.encode() + b"`"):
                    labels.add(PREFIX + b"package " + package.encode())
        for label, markers in MARKERS.items():
            if any(marker in line for marker in markers):
                labels.add(PREFIX + label.encode())
    return [item.decode("ascii") for item in sorted(labels)]


if __name__ == "__main__":
    try:
        with Path(sys.argv[1]).open("rb") as stream:
            for item in classify(stream):
                print(item)
    except OSError:
        print("Ohm check: diagnostic log unavailable")
