"""Compile pinned --test run-pass fixtures with Cargo's test profile."""
from pathlib import Path
import re
import runpy

AUX = runpy.run_path(str(Path(__file__).with_name("rust-ui-aux.py")))
CASES = {name: [] for name in """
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

CHECKED = {
    "test-attrs/test-filter-multiple.rs": ("--test-threads=1", "test1", "test2"),
    "test-attrs/test-passed.rs": ("--test-threads=1",),
    "test-attrs/test-type.rs": ("--test-threads=1",),
    "test-attrs/tests-listing-format-default.rs": ("--list",),
    "test-attrs/tests-listing-format-json.rs": ("--list", "--format", "json", "-Zunstable-options"),
    "test-attrs/tests-listing-format-terse.rs": ("--list", "--format", "terse"),
}


def files(case):
    members = AUX["files"](case, CASES)
    if case in CHECKED:
        members.append("ui/" + case.removesuffix(".rs") + ".run.stdout")
    return members


COMPILE = re.compile(r"compile-flags:\s*--test(?: (-O|-Zpanic_abort_tests|-Zpanic-abort-tests))?")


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


def stage(root, case, sources):
    AUX["stage"](root, case, sources, CASES)


def compile_flags(source):
    values = [match[1] for line in re.findall(r"^//@[ \t]*(.+)$", source.decode(), re.M)
              if (match := COMPILE.fullmatch(line))]
    if len(values) != 1:
        raise RuntimeError("Expected one libtest compiler directive")
    return [values[0]] if values[0] else []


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
