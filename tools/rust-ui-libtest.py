"""Compile pinned --test run-pass fixtures with Cargo's test profile."""
from pathlib import Path
import re
import runpy

AUX = runpy.run_path(str(Path(__file__).with_name("rust-ui-aux.py")))
CASES = {name: [] for name in """
macros/stringify.rs
proc-macro/derive-test.rs
process/core-run-destroy.rs
threads-sendsync/mpsc_stress.rs
attributes/reexport-test-harness-entry-point.rs
custom_test_frameworks/dynamic.rs
custom_test_frameworks/full.rs
enum-discriminant/issue-46519.rs
lint/test-allow-dead-extern-static-no-warning.rs
macros/rfc-2011-nicer-assert-messages/assert-with-custom-errors-does-not-create-unnecessary-code.rs
macros/rfc-2011-nicer-assert-messages/feature-gate-generic_assert.rs
rfcs/rfc-1937-termination-trait/termination-trait-in-test.rs
test-attrs/custom_test_frameworks_simple.rs
test-attrs/issue-16597-empty.rs
test-attrs/issue-16597.rs
test-attrs/issue-20823.rs
test-attrs/issue-34932.rs
test-attrs/issue-36768.rs
test-attrs/issue-52557.rs
test-attrs/test-filter-multiple.rs
test-attrs/test-fn-signature-verification-for-explicit-return-type.rs
test-attrs/test-main-not-dead-attr.rs
test-attrs/test-main-not-dead.rs
test-attrs/test-panic-while-printing.rs
test-attrs/test-passed.rs
test-attrs/test-runner-hides-buried-main.rs
test-attrs/test-runner-hides-main.rs
test-attrs/test-should-fail-good-message.rs
test-attrs/test-type.rs
test-attrs/tests-listing-format-default.rs
test-attrs/tests-listing-format-json.rs
test-attrs/tests-listing-format-terse.rs
""".split()}
CASES["custom_test_frameworks/dynamic.rs"] = ["dynamic_runner.rs"]
CASES["custom_test_frameworks/full.rs"] = ["example_runner.rs"]

MATRIX = runpy.run_path(str(Path(__file__).with_name("rust-ui-revisions.py")))["matrix"]
REVISED = ("coroutine/smoke.rs", "macros/macro-comma-behavior-rpass.rs", "macros/macro-comma-support-rpass.rs")
CASES.update({name: [] for name in REVISED})
INCLUDE = "ui/macros/auxiliary/macro-comma-support.rs"

CHECKED = {
    "test-attrs/test-filter-multiple.rs": ("--test-threads=1", "test1", "test2"),
    "test-attrs/test-passed.rs": ("--test-threads=1",),
    "test-attrs/test-type.rs": ("--test-threads=1",),
    "test-attrs/tests-listing-format-default.rs": ("--list",),
    "test-attrs/tests-listing-format-json.rs": ("--list", "--format", "json", "-Zunstable-options"),
    "test-attrs/tests-listing-format-terse.rs": ("--list", "--format", "terse"),
}


def files(case):
    case = case.partition(":")[0]
    members = AUX["files"](case, CASES)
    if case == "macros/macro-comma-support-rpass.rs":
        members.append(INCLUDE)
    if case in CHECKED:
        members.append("ui/" + case.removesuffix(".rs") + ".run.stdout")
    return members


COMPILE = re.compile(r"compile-flags:\s*--test(?: (-O|-Zpanic_abort_tests|-Zpanic-abort-tests|-C debug_assertions=yes))?")


def driver(case, source):
    source = AUX["driver"](case, source, CASES)
    # Cargo test --no-run adds --test. Retain the fixture's other compiler
    # options and reject unknown run flags before executing either binary.
    args = CHECKED.get(case)
    lines = []
    seen = set()
    for line in re.findall(r"^//@[ \t]*(.+)$", source.decode(), re.M):
        if COMPILE.fullmatch(line):
            seen.add("compile")
        elif case == "proc-macro/derive-test.rs" and line == "no-prefer-dynamic":
            continue
        elif case == "process/core-run-destroy.rs" and line in {
            "ignore-vxworks no 'cat' and 'sleep'", "ignore-fuchsia no 'cat'",
            "ignore-ios no 'cat' and 'sleep'", "ignore-tvos no 'cat' and 'sleep'",
            "ignore-watchos no 'cat' and 'sleep'", "ignore-visionos no 'cat' and 'sleep'",
        }:
            continue
        elif args and line == "run-flags: " + " ".join(args):
            seen.add("run")
        elif args and line == "check-run-results":
            seen.add("check")
        elif args and line in {
            "no-prefer-dynamic", "only-nightly",
            r'normalize-stdout: "finished in \d+\.\d+s" -> "finished in $$TIME"',
            r'normalize-stdout: "fake-test-src-base/test-attrs/" -> "$$DIR/"',
            r'normalize-stdout: "fake-test-src-base\\test-attrs\\" -> "$$DIR/"',
        }:
            continue
        else:
            lines.append(line)
    if seen != ({"compile", "run", "check"} if args else {"compile"}):
        raise RuntimeError("Missing libtest directives")
    return "".join("//@ " + line + "\n" for line in lines).encode()


def expand(sources):
    cases = []
    for name in CASES:
        if name in REVISED:
            for label in MATRIX(driver(name, sources["ui/" + name])):
                cases.append(f"{name}:{label}")
        else:
            cases.append(name)
    return cases


def stage(root, case, sources):
    if case == "macros/macro-comma-support-rpass.rs":
        (root / INCLUDE).parent.mkdir(parents=True)
        (root / INCLUDE).write_bytes(sources[INCLUDE])
    AUX["stage"](root, case, sources, CASES)


def compile_flags(source):
    static = b"//@ no-prefer-dynamic\n" in source and b'#![crate_type = "proc-macro"]' in source
    values = [match[1] for line in re.findall(r"^//@[ \t]*(.+)$", source.decode(), re.M)
              if (match := COMPILE.fullmatch(line))]
    if len(values) != 1:
        raise RuntimeError("Expected one libtest compiler directive")
    flags = values[0].split() if values[0] else []
    return [*flags, "-Cprefer-dynamic=no"] if static else flags


def arguments(case):
    # Serial execution preserves the order of the test output. Custom
    # frameworks use their own runners and take no libtest arguments.
    if case.startswith("custom_test_frameworks/") or case == "test-attrs/custom_test_frameworks_simple.rs":
        return ()
    return CHECKED.get(case, ("--test-threads=1",))


def output(case, sources, stdout):
    stdout = re.sub(rb"(?m)^(test result: ok\..*; finished in )\d+\.\d+s$", rb"\g<1>$TIME", stdout)
    if case in CHECKED:
        if case == "test-attrs/tests-listing-format-json.rs":
            stdout = stdout.replace(b'"source_path": "ui/test-attrs/', b'"source_path": "$DIR/')
        expected = sources["ui/" + case.removesuffix(".rs") + ".run.stdout"]
        if stdout.strip(b"\n") != expected.strip(b"\n"):
            raise RuntimeError("libtest output differs from the upstream fixture")
    return stdout
