"""Export native Rustle coverage as LCOV or source-span JSON."""
import argparse
from collections import Counter, defaultdict
import json
import os
import re
from pathlib import Path
import struct
import subprocess
import tempfile


def _records(data):
    pos = 0
    while pos < len(data):
        hits, length = struct.unpack_from("<QQ", data, pos)
        end = pos + length
        if length <= 16 or length % 8 or end > len(data):
            raise ValueError("Invalid coverage record")
        pos += 16
        while pos < end:
            start, low, last, high, size = struct.unpack_from("<5Q", data, pos)
            pos += 40
            if pos + size > end or not size or not start or last < start:
                raise ValueError("Invalid source region")
            kind, low = divmod(low, 1 << 62)
            payload = data[pos:pos + size]
            function = None
            if kind == 3:
                payload, _, symbol = payload.partition(b"\0")
                if not symbol or any(ch in symbol for ch in b"\r\n\0,"):
                    raise ValueError("Invalid LCOV function name")
                function = symbol.decode("utf-8")
            name = os.fsdecode(payload)
            if not name or any(ch in name for ch in "\r\n\0"):
                raise ValueError("Invalid LCOV file name")
            yield (name, start, low, last, high), kind, hits, function
            pos += (size + 7) & ~7


def read_regions(data):
    for region, side, hits, _ in _records(data):
        if not side:
            yield region, hits


def _source_name(name, root, source_prefix=None):
    path = Path(name)
    if root is None:
        # The temporary runner and bundle disappear when rustdoc exits.
        # Keep real sources even if the directory and file names match.
        if (path.parent.name.startswith("rustdoctest") and
                re.fullmatch(r"doctest_(bundle|runner)_[0-9]{4}\.rs", path.name)
                and not path.is_file()):
            return None
        return name
    try:
        if source_prefix is not None:
            # Prefixes from rustc's --remap-path-prefix are logical paths.
            # Strip them before resolving any directories on this machine.
            suffix = path.relative_to(source_prefix)
            if ".." in suffix.parts:
                return None
            path = root / suffix
        source = path.resolve(strict=True)
        relative = source.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    if not source.is_file() or any(ch in str(relative) for ch in "\r\n"):
        return None
    return relative.as_posix()


def _line_counts(regions):
    # LCOV counts the region continuing from the previous line and any
    # regions starting here. Resuming an outer scope midway through a line
    # is not a new entry. In particular a taken outer scope must not turn
    # all continuation lines of an untaken inner expression into hits.
    starts = defaultdict(lambda: defaultdict(list))
    for (name, first, low, last, high), hits in regions.items():
        starts[name][first].append((low, last, high, hits))

    files = defaultdict(Counter)
    for name, by_line in starts.items():
        counts = files[name]
        pending = sorted(by_line, reverse=True)
        active = []
        while pending or active:
            if not active:
                line = pending[-1]  # Skip unmapped gaps between functions.
            hits = active[-1][1] if active else 0
            if pending and pending[-1] == line:
                spans = by_line[pending.pop()]
                # For a shared start location only the innermost region
                # begins a segment. The others may resume on later lines.
                entries = {}
                for low, last, high, count in sorted(spans, key=lambda s: (s[0], -s[1], -s[2])):
                    entries[low] = count
                    # Rustc's end column is exclusive, with byte offsets
                    # starting at zero. Do not count the next empty line.
                    active.append((last - int(high == 0), count))
                hits = max(hits, max(entries.values()))
            counts[line] = hits
            line += 1
            while active and active[-1][0] < line:
                active.pop()
    return files


def _counts(folder, source_root, source_prefix=None):
    if source_prefix is not None and source_root is None:
        raise ValueError("--source-prefix requires --source-root")
    root = Path(source_root).resolve(strict=True) if source_root is not None else None
    names = {}
    regions = Counter()
    entries = defaultdict(lambda: defaultdict(Counter))
    branches = defaultdict(lambda: defaultdict(Counter))
    for record in folder.glob("regions.*"):
        for region, side, count, function in _records(record.read_bytes()):
            raw = region[0]
            if raw not in names:
                names[raw] = _source_name(raw, root, source_prefix)
            if names[raw] is None:
                continue
            region = (names[raw], *region[1:])
            if function is not None:
                entries[region[0]][function][region[1:3]] += count
            elif side:
                branches[region[0]][region[1:]][side] += count
            else:
                regions[region] += count
    # Unit and integration tests can select different #[cfg] definitions
    # of the same function. Combine monomorphizations at one declaration,
    # but do not credit a hit to a different definition in the same file.
    functions = defaultdict(dict)
    for name, definitions in entries.items():
        for function, locations in definitions.items():
            for (line, column), hits in locations.items():
                label = function if len(locations) == 1 else f"{function}@{line}:{column}"
                functions[name][label] = line, hits
    if not regions and not branches and not functions:
        if root is not None and names:
            raise ValueError("No source files matched --source-root")
        raise ValueError("No coverage records. Run an instrumented executable or test.")
    return regions, functions, branches


def _span(first, low, last, high):
    return dict(start_line=first, start_byte=low, end_line=last, end_byte=high)


def span_report(folder, source_root=None, source_prefix=None):
    regions, functions, branches = _counts(folder, source_root, source_prefix)
    code = defaultdict(list)
    for (name, *span), hits in sorted(regions.items()):
        code[name].append(dict(_span(*span), hits=hits))
    files = []
    for name in sorted(code.keys() | branches.keys() | functions.keys()):
        edges = []
        for block, (span, pair) in enumerate(sorted(branches[name].items())):
            # These are marginal counts. The compiler does not emit joint
            # truth vectors or a count of short-circuited evaluations.
            evaluated = pair[1] + pair[2]
            edges.append(dict(_span(*span), block=block, true_hits=pair[1], false_hits=pair[2],
                              evaluated=evaluated, never_evaluated=evaluated == 0))
        entries = [dict(name=fn, line=line, hits=hits)
                   for fn, (line, hits) in sorted(functions[name].items())]
        files.append(dict(path=name, regions=code[name], functions=entries, branches=edges))
    return dict(format="rustle-spans-v1", files=files)


def lcov(folder, source_root=None, source_prefix=None):
    regions, functions, branches = _counts(folder, source_root, source_prefix)
    files = _line_counts(regions)
    for name in sorted(files.keys() | branches.keys() | functions.keys()):
        counts = files[name]
        yield "SF:" + name
        if name in functions:
            entries = sorted(functions[name].items(), key=lambda item: (item[1][0], item[0]))
            for function, (line, _) in entries:
                yield f"FN:{line},{function}"
            for function, (_, hits) in entries:
                yield f"FNDA:{hits},{function}"
            yield f"FNF:{len(entries)}"
            yield f"FNH:{sum(hits > 0 for _, (_, hits) in entries)}"
        for line, hits in sorted(counts.items()):
            yield f"DA:{line},{hits}"
        yield f"LF:{len(counts)}"
        yield f"LH:{sum(hits > 0 for hits in counts.values())}"
        if name in branches:
            taken = 0
            # Stable block IDs distinguish conditions sharing the same line.
            for block, (span, pair) in enumerate(sorted(branches[name].items())):
                executed = pair[1] or pair[2]
                for edge, hits in enumerate((pair[1], pair[2])):
                    taken += int(hits > 0)
                    yield f"BRDA:{span[0]},{block},{edge},{hits if executed else '-'}"
            yield f"BRF:{2 * len(branches[name])}"
            yield f"BRH:{taken}"
        yield "end_of_record"


LEVELS = ("block", "branch", "condition")


def _coverage_level(flags):
    # rustc processes comma lists and repeated options in order. The last
    # level wins. Internal controls such as discard-all-spans-in-codegen
    # neither select a level nor belong in the other driver's arguments.
    level = None
    args = iter(flags)
    for arg in args:
        if arg == "-Z":
            option = next(args, "")
        elif arg.startswith("-Z"):
            option = arg[2:]
        else:
            continue
        name, _, values = option.partition("=")
        if name.replace("_", "-") == "coverage-options":
            for value in values.split(","):
                if value in LEVELS:
                    level = value
    return level


def _doc_flags(flags):
    # rustdoc appends doctest build arguments after its own -Z flags.
    # Keep split values together even across repeated --doctest-build-arg.
    direct, nested = [], []
    args = iter(flags)
    for arg in args:
        if arg == "--doctest-build-arg":
            nested.append(next(args, ""))
        elif arg.startswith("--doctest-build-arg="):
            nested.append(arg.partition("=")[2])
        else:
            direct.append(arg)
    return direct, nested


def coverage_levels(env, requested):
    rust = "CARGO_ENCODED_RUSTFLAGS"
    doc = "CARGO_ENCODED_RUSTDOCFLAGS"
    direct, nested = _doc_flags(env[doc].split("\x1f"))
    levels = {rust: _coverage_level(env[rust].split("\x1f")), doc: _coverage_level(direct)}
    selected = {requested, *levels.values(), _coverage_level(nested)} - {None}
    if len(selected) > 1:
        raise ValueError("conflicting coverage levels in --level, compiler or doctest flags")
    if selected:
        level, = selected
        for key, current in levels.items():
            if current is None:
                env[key] += "\x1f-Zcoverage-options=" + level


def _check_snippet_coverage(flags):
    # The collector's -C flag follows direct rustdoc options, but rustdoc
    # appends --doctest-build-arg values after it in its rustc response file.
    # A successful test could otherwise produce a report of library hits only.
    enabled = True
    args = iter(flags)
    for arg in args:
        if arg in ("-C", "--codegen", "-Z"):
            unstable = arg == "-Z"
            option = next(args, "")
        elif arg.startswith(("-C", "-Z")):
            unstable = arg.startswith("-Z")
            option = arg[2:]
        elif arg.startswith("--codegen="):
            unstable = False
            option = arg.partition("=")[2]
        else:
            continue
        name, _, value = option.partition("=")
        name = name.replace("_", "-")
        if not unstable and name == "instrument-coverage":
            enabled = value not in ("0", "n", "no", "off", "false")
        if unstable and name == "coverage-options" and "discard-all-spans-in-codegen" in value.split(","):
            raise ValueError("--standalone-doctests conflicts with discard-all-spans-in-codegen")
    if not enabled:
        raise ValueError("--standalone-doctests requires coverage in doctest builds")


def standalone_doctests(env):
    # native_flags.instrument has already resolved encoded/plain flag
    # precedence. Only rustdoc accepts the merge option.
    key = "CARGO_ENCODED_RUSTDOCFLAGS"
    flags = env[key].split("\x1f")
    direct, nested = _doc_flags(flags)
    _check_snippet_coverage([*direct, *nested])
    merge = False
    unstable = False
    for i, flag in enumerate(direct):
        name, sep, value = flag.partition("=")
        if name == "--merge-doctests":
            if not sep:
                value = direct[i + 1] if i + 1 < len(direct) else ""
            if merge or value not in ("n", "no", "off", "false"):
                raise ValueError("--standalone-doctests conflicts with --merge-doctests")
            merge = True
        if name == "-Zunstable-options" or (name == "unstable-options" and i and direct[i - 1] == "-Z"):
            if sep and value not in ("yes", "on", "true", "y", "1"):
                raise ValueError("--standalone-doctests requires -Zunstable-options")
            unstable = True
    if not unstable:
        flags.append("-Zunstable-options")
    if not merge:
        flags.append("--merge-doctests=no")
    env[key] = "\x1f".join(flags)


def main():
    from native_flags import collector_compiler, counter_flags, instrument

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", type=Path, required=True, help="new coverage report")
    parser.add_argument("--format", choices=("lcov", "json"), default="lcov",
                        help="LCOV (default) or JSON with exact source spans")
    parser.add_argument("--source-root", type=Path,
                        help="include only existing files under this directory and emit relative paths")
    parser.add_argument("--source-prefix", type=Path,
                        help="map this recorded source prefix to --source-root before filtering")
    parser.add_argument("--standalone-doctests", action="store_true",
                        help="compile doctests separately so snippet hits map to the original files")
    parser.add_argument("--level", choices=LEVELS,
                        help="choose the pinned compiler's coverage instrumentation level")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- cargo +rustle test")
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.o.exists():
        parser.error("provide a test or run command and a fresh output path")
    if args.source_prefix is not None and args.source_root is None:
        parser.error("--source-prefix requires --source-root")
    if args.source_root is not None and not args.source_root.is_dir():
        parser.error("--source-root must be an existing directory")
    if os.environ.get("RUSTFLAGS"):
        parser.error("use CARGO_ENCODED_RUSTFLAGS for additional compiler flags")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        collector = folder / "coverage.o"
        subprocess.run([collector_compiler(command), "-fPIC", "-c", Path(__file__).with_name("native-coverage.c"),
                        "-o", collector], check=True)
        flags = ["-Cinstrument-coverage", "-Zno-profiler-runtime", *counter_flags(collector)]
        env = dict(os.environ, RUSTLE_COVERAGE_DIR=str(folder))
        instrument(env, flags)
        try:
            coverage_levels(env, args.level)
            if args.standalone_doctests:
                standalone_doctests(env)
        except ValueError as exc:
            parser.error(str(exc))
        if code := subprocess.call(command, env=env):
            raise SystemExit(code)
        if args.format == "json":
            report = json.dumps(span_report(folder, args.source_root, args.source_prefix), indent=2) + "\n"
        else:
            report = "\n".join(lcov(folder, args.source_root, args.source_prefix)) + "\n"
        with args.o.open("x", errors="surrogateescape") as out:
            out.write(report)


if __name__ == "__main__":
    main()
