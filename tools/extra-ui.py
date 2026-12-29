"""Compare standalone language fixtures in a dedicated validation branch."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib, json, re, runpy, subprocess, sys, tempfile
from pathlib import Path

tools = Path(__file__).resolve().parent
root = tools.parent
suite = runpy.run_path(str(tools / "test-rust-run-pass.py"))
rustc = Path(sys.argv[1]).resolve()
archive = Path(sys.argv[2]).resolve()
backend = root / "crates/backend/target/release/librustc_codegen_rustle.so"
env = dict(PATH="/usr/bin:/bin", LD_LIBRARY_PATH=str(rustc.parent.parent / "lib"),
           RUSTC_BOOTSTRAP="1", RUSTLE_TRACE="1", RUSTLE_HOSTED="1",
           RUSTLE_MIR_ADAPTER=str(root / "target/tools/rustle-mir-adapter"), RUSTLE_ENGINE="cranelift",
           RUSTLE_CLIF_BACKEND=str(root / "target/tools/librustc_codegen_cranelift.so"))
excluded = (b"std::fs", b"std::net", b"Command::", b"include!", b"include_bytes!",
            b"#[path", b"include_str!", b"asm!", b"extern crate libc", b"process::", b"no_main")


def run_one(case):
    path, name, year, flags = case
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "main.rs").write_bytes(path.read_bytes())
        results = []
        try:
            for label, extra in (("control", []), ("rustle", [f"-Zcodegen-backend={backend}"])):
                cmd = [rustc, "main.rs", "--crate-name", path.stem.replace("-", "_"),
                       "--edition=" + year, "-o", "probe", "-Cdebuginfo=0",
                       "-Cembed-bitcode=no", "-Clinker=gcc", "-Clinker-features=-lld",
                       "-Clink-arg=-fuse-ld=bfd", *flags, *extra]
                build = subprocess.run(cmd, cwd=d, env=env, capture_output=True, timeout=90)
                if build.returncode:
                    return label + "-compile", name
                if extra:
                    trace = [json.loads(line[8:]) for line in build.stderr.splitlines()
                             if line.startswith(b"rustle: {")]
                    if not trace or any(t["llvm"] or t["llvm_items"] for t in trace):
                        return "wrong-backend", name

                def execute():
                    r = subprocess.run(["./probe"], cwd=d, capture_output=True, timeout=20,
                                       env=dict(HOME=d, PATH="/usr/bin:/bin", RUST_BACKTRACE="0"))
                    return r.returncode, r.stdout, suite["normalize_thread_ids"](r.stderr)

                one = execute()
                if one[0]:
                    return label + "-run", name
                if results and one != results[0]:
                    if execute() != one or control_variable:
                        return "variable-output", name
                    return "different-output", name
                if not results:
                    control_variable = execute() != one
                results.append(one)
            return "equal", name
        except subprocess.TimeoutExpired:
            return label + "-timeout", name


with archive.open("rb") as f:
    if hashlib.file_digest(f, "sha256").hexdigest() != suite["SHA256"]:
        raise SystemExit("Invalid source archive")
with tempfile.TemporaryDirectory() as folder:
    tree = Path(folder)
    subprocess.run(["tar", "-xJf", archive, "--strip-components=3", "--wildcards",
                    "rustc-nightly-src/tests/ui/*.rs"], cwd=tree, check=True)
    counts = Counter()
    cases = []
    for path in sorted(tree.rglob("*.rs")):
        data = path.read_bytes()
        name = str(path.relative_to(tree))
        if name in suite["CASES"] or name in suite["AUXILIARY"] or b"//@ run-pass" not in data:
            continue
        try:
            year, flags = suite["options"](data, "")
        except RuntimeError:
            continue
        if any(token in data for token in excluded):
            counts["excluded"] += 1
            continue
        cases.append((path, name, year, flags))
    print("Selected", len(cases), flush=True)
    with ThreadPoolExecutor(3) as pool:
        for outcome, name in pool.map(run_one, cases):
            counts[outcome] += 1
            if outcome != "equal" and re.fullmatch(r"[-A-Za-z0-9_./]+", name):
                print(outcome, name, flush=True)
    print(json.dumps(counts, sort_keys=True))
    if counts["equal"] < 2300 or any(counts[k] for k in counts if k.startswith("rustle-")
                                       or k in ("wrong-backend", "different-output")):
        raise SystemExit(1)
