#!/usr/bin/env python3
"""Cargo external subcommand and rustc wrapper for Rustle."""
# rustle-rustdoc loads this file for every doctest. Keep Cargo planning,
# artifact hashing and process management imports off its forwarding path.
import os
import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = str(ROOT / "bin/rustle-ohm-mir")
ARM_HOST = sys.platform == "linux" and os.uname().machine == "aarch64"
TARGET = "aarch64-unknown-linux-gnu" if ARM_HOST else "x86_64-unknown-linux-gnu"
CARGO_HOST_TARGETS = (TARGET, "host-tuple")
ARM64_MUSL = "aarch64-unknown-linux-musl"
RV64_MUSL = "riscv64gc-unknown-linux-musl"
CROSS_LINKERS = {
    RV64_MUSL: "riscv64-linux-gnu-gcc",
    ARM64_MUSL: "aarch64-linux-gnu-gcc",
    "s390x-unknown-linux-gnu": "s390x-linux-gnu-gcc",
    "x86_64-unknown-linux-gnu": "x86_64-linux-gnu-gcc",
    "aarch64-unknown-linux-gnu": "aarch64-linux-gnu-gcc",
    "riscv64gc-unknown-linux-gnu": "riscv64-linux-gnu-gcc",
}
CROSS_LINKERS.pop(TARGET, None)
# Direct compiler jobs only. Cargo's hosted target list stays separate.
BARE_LINKERS = {
    **dict.fromkeys((
        "aarch64-unknown-none", "aarch64-unknown-none-softfloat", "aarch64-unknown-nuttx",
        "aarch64v8r-unknown-none", "aarch64v8r-unknown-none-softfloat",
    ), "ld.bfd" if ARM_HOST else "aarch64-linux-gnu-ld.bfd"),
    **dict.fromkeys((
        "riscv64gc-unknown-none-elf", "riscv64gc-unknown-nuttx-elf",
        "riscv64im-unknown-none-elf", "riscv64imac-unknown-none-elf", "riscv64imac-unknown-nuttx-elf",
    ), "riscv64-linux-gnu-ld.bfd"),
}
NIGHTLY = "nightly-2026-11-13"
MARKER = b"RUSTLE_RUSTC_V1\0"
USAGE = """cargo [+toolchain] rustle build|run [Cargo arguments]
cargo [+toolchain] rustle check [Cargo arguments] (Cranelift only)
cargo [+toolchain] rustle fix [Cargo arguments] (Cranelift only)
cargo [+toolchain] rustle clippy [Cargo arguments] [-- lint flags] (matching Clippy only)
cargo [+toolchain] rustle doc [Cargo arguments] (Cranelift only)
cargo [+toolchain] rustle install --list [Cargo arguments]
cargo [+toolchain] rustle uninstall [Cargo arguments]
cargo [+toolchain] rustle install --path DIR [Cargo arguments] (Cranelift only)
cargo [+toolchain] rustle package [Cargo arguments] (Cranelift only)
cargo [+toolchain] rustle report future-incompatibilities [Cargo arguments]
cargo [+toolchain] rustle report (sessions|timings|rebuilds) -Zbuild-analysis [Cargo arguments]
cargo [+toolchain] rustle rustc [Cargo arguments] [-- rustc arguments] (Cranelift only)
cargo [+toolchain] rustle rustdoc [Cargo arguments] [-- rustdoc arguments] (Cranelift only)
cargo [+toolchain] rustle test [Cargo arguments] [-- libtest arguments]
cargo [+toolchain] rustle bench [Cargo arguments] [-- benchmark arguments] (Cranelift only)
cargo [+toolchain] rustle nextest [global options] (run|r|list) [nextest arguments] (Cranelift only)
cargo [+toolchain] rustle watch [--run | --run-tests] [Cargo arguments]
cargo [+toolchain] rustle (metadata|locate-project|tree|pkgid|vendor|fetch|generate-lockfile) [Cargo arguments]
cargo [+toolchain] rustle (info|config|read-manifest|verify-project) [Cargo arguments]
cargo [+toolchain] rustle (new|init|add|remove|rm|update) [Cargo arguments]
cargo [+toolchain] rustle doctor
cargo [+toolchain] rustle daemon start|status|stop

The b, c, d, r and t aliases select build, check, doc, run and test.
Set RUSTLE_BACKEND to the dylib built with the selected rustc.
Set RUSTLE_TOOLCHAIN to explicitly select a different rustup rustc for this Cargo.
Set RUSTLE_OHM_MIR=1 for the experimental single-bin Ohm MIR text bridge.
Set RUSTLE_MODE=daemon to keep incremental compiler state and RUSTLE_TRACE=1 for counters.
Ordinary builds use Quick plus Cranelift. Bare binaries use Rattle.
Set RUSTLE_CLIF_ONLY=1 with the Cranelift engine to disable Quick.
Use hosted for the optional LLVM build or direct to require Rattle.
Set RUSTLE_ENGINE=baseline or verified with RUSTLE_VERIFIED for reference builds.
Use --release for oneshot O3 builds with the MIR adapter.
Set RUSTLE_EXTENDED=1 for experimental optimized MIR with the native plugin.
Host x86_64-unknown-linux-gnu. Cross-compile with --target aarch64-unknown-linux-gnu, --target aarch64-unknown-linux-musl (static by default), --target riscv64gc-unknown-linux-gnu, --target riscv64gc-unknown-linux-musl (static by default) or --target s390x-unknown-linux-gnu.
"""
if ARM_HOST:
    USAGE = USAGE.split("Set RUSTLE_OHM_MIR", 1)[0] + (
        "Host aarch64-unknown-linux-gnu uses oneshot Cranelift-only builds.\n"
        "Cross-compile with --target x86_64-unknown-linux-gnu, --target aarch64-unknown-linux-musl (static by default), --target riscv64gc-unknown-linux-gnu, --target riscv64gc-unknown-linux-musl (static by default) or --target s390x-unknown-linux-gnu.\n"
    )


class Error(Exception):
    pass


class CargoUsageError(Error):
    """Cargo exits with 101 for failures applying parsed options."""


def option_values(args, name):
    values = iter(args)
    for arg in values:
        if arg.startswith(name + "="):
            yield arg[len(name) + 1:]
        elif arg == name:
            value = next(values, None)
            if value is None:
                raise Error("missing argument to " + name)
            yield value


def option(args, name):
    return next(option_values(args, name), None)


MANIFEST_OPTIONS = ("bindeps", "script", "profile-rustflags", "codegen-backend",
                    "panic-immediate-abort", "feature-unification", "public-dependency",
                    "profile-hint-mostly-unused", "hint-min-opt-level", "minimal-versions",
                    "direct-minimal-versions", "avoid-dev-deps", "sbom", "host-config",
                    "target-applies-to-host")


def manifest_setting(key):
    if key.strip(" \t") == "unstable.allow-features":
        return True
    table, _, name = key.partition(".")
    return table.strip(" \t") == "unstable" and name.strip(" \t") in MANIFEST_OPTIONS


def manifest_opt_in(flags, name):
    # Cargo also parses manifests for metadata --no-deps.
    return any(re.fullmatch(r"-[qvr]*Z=?" + re.escape(name), arg) or
               (re.fullmatch(r"-[qvr]*Z", arg) and flags[i + 1:i + 2] == [name])
               for i, arg in enumerate(flags))


def manifest_path(flags):
    path = option(flags, "--manifest-path")
    if path is not None:
        return path
    args = iter(flags)
    for arg in args:
        if match := re.fullmatch(r"-[qvr]*m(.*)", arg, re.DOTALL):
            if match[1]:
                return match[1].removeprefix("=")
            path = next(args, None)
            if path is None:
                raise Error("missing argument to -m")
            return path
    return None


def build_assignment(text, field):
    key, sep, _ = text.partition("=")
    parts = [part.strip(" \t") for part in key.split(".")]
    return bool(sep) and len(parts) == 2 and all(
        part in (name, f"'{name}'", f'"{name}"') for part, name in zip(parts, ("build", field)))


def target_assignment(text):
    return build_assignment(text, "target")


def directory_assignment(text):
    return build_assignment(text, "target-dir") or build_assignment(text, "build-dir")


def inline_targets(value):
    value = value.strip(" \t")
    if value.startswith("[") and value.endswith("]"):
        items = value[1:-1].rstrip(" \t").removesuffix(",").split(",")
    else:
        items = [value]
    result = []
    for item in items:
        item = item.strip(" \t")
        if not re.fullmatch(r"""(["'])[a-zA-Z0-9_]+(?:-[a-zA-Z0-9_]+)+\1""", item):
            return None
        result.append(item[1:-1])
    return result


def project_targets(cwd, env, track=None, unstable=None):
    # Like Cargo, start in the invocation directory, even with --manifest-path.
    home = Path(env["CARGO_HOME"]) if env.get("CARGO_HOME") else Path.home() / ".cargo"
    paths = []
    for directory in [home, *(parent / ".cargo" for parent in reversed((cwd, *cwd.parents)))]:
        legacy = directory / "config"
        if track:
            track(legacy)
        if legacy.is_file():
            paths.append(legacy)
        else:
            modern = directory / "config.toml"
            if track:
                track(modern)
            if modern.is_file():
                paths.append(modern)

    targets = [env["CARGO_BUILD_TARGET"]] if "CARGO_BUILD_TARGET" in env else []
    seen = set()
    selected = False
    while paths:
        import tomllib

        path = paths.pop()
        if not path.is_file():
            continue
        resolved = path.resolve()
        if track and resolved != path:
            track(resolved)
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            with path.open("rb") as stream:
                table = tomllib.load(stream)
        except tomllib.TOMLDecodeError as exc:
            raise Error(f"invalid Cargo configuration in {path}") from exc
        settings = table.get("unstable", {})
        if unstable is not None and isinstance(settings, dict) and "bindeps" in settings:
            unstable.setdefault("bindeps", settings["bindeps"])
        build = table.get("build", {})
        value = build.get("target") if isinstance(build, dict) else None
        if not selected and isinstance(value, str):
            targets = targets or [value]
            if not track and unstable is None:
                return targets
            selected = True
        if not selected and isinstance(value, list):
            if not all(isinstance(item, str) for item in value):
                raise Error("invalid build.target")
            targets.extend(value)
        includes = table.get("include")
        if not isinstance(includes, list):
            continue
        for item in includes:
            name = item.get("path") if isinstance(item, dict) else item
            if isinstance(name, str):
                include = path.parent / name
                if track:
                    track(include)
                paths.append(include)
    return targets


def selecting_members(flags):
    return any(arg in ("--workspace", "--all", "--package") or arg.startswith("--package=")
               or re.match(r"-[qvr]*p", arg) for arg in flags)


def selection_manifest(flags, install_dir):
    if install_dir:
        path = install_dir / "Cargo.toml"
    elif selected := manifest_path(flags):
        path = Path(selected)
    else:
        cwd = Path.cwd()
        path = next((p / "Cargo.toml" for p in (cwd, *cwd.parents) if (p / "Cargo.toml").is_file()), None)
    return path


def target_manifest(path, *, workspace=False):
    if not path or path.name != "Cargo.toml" or not path.is_file():
        return None
    import tomllib
    try:
        text = path.read_text(encoding="utf-8-sig")
        if "per-package-target" not in text and not (workspace and "workspace" in text):
            return None
        data = tomllib.loads(text)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return None  # Preserve Cargo's manifest diagnostic.
    return data


def package_target(flags, install_dir, configured, *, manifest=None):
    if selecting_members(flags):
        return None
    data = manifest if manifest is not None else target_manifest(selection_manifest(flags, install_dir)) or {}
    # Cargo install --path selects the package at that path, even when
    # workspace.default-members excludes the root package.
    if install_dir is None and isinstance(data.get("workspace"), dict) and "default-members" in data["workspace"]:
        return None
    return member_target(data, configured)


def member_target(data, configured):
    package = data.get("package")
    if (not isinstance(package, dict) or not isinstance(data.get("cargo-features"), list)
            or "per-package-target" not in data["cargo-features"]):
        return None
    target = package.get("forced-target")
    if target is None and not configured:
        target = package.get("default-target")
    return target if isinstance(target, str) and target else None


def cargo_targets(flags, env, cwd=None, track=None, *, report=False, unstable=None):
    targets = []
    omitted = False
    for index, arg in enumerate(flags):
        if arg == "--target":
            if index + 1 == len(flags) or flags[index + 1].startswith("-"):
                # Cargo itself warns about missing values alongside valid targets.
                omitted = True
                continue
            targets.append(flags[index + 1])
        elif arg.startswith("--target="):
            targets.append(arg.partition("=")[2])
    if "" in targets:
        raise CargoUsageError("target was empty")
    if omitted and (not targets or report):
        raise CargoUsageError("missing argument to --target")
    if targets and not track and unstable is None:
        return targets
    defaults = project_targets(cwd or Path.cwd(), env, track, unstable)
    if targets:
        return targets
    targets = defaults
    for config in option_values(flags, "--config"):
        if target_assignment(config):
            value = config.partition("=")[2]
            values = inline_targets(value)
            if not values:
                raise Error("unsupported inline --config override for Cranelift")
            if not value.lstrip().startswith("["):
                targets.clear()
            targets.extend(values)
    return targets


def dependency_path(key):
    return re.fullmatch(r"source\.[A-Za-z0-9_-]+\.(?:directory|local-registry)|patch\.crates-io\.[A-Za-z0-9_-]+\.path", key)


def target_field(key):
    prefix, _, field = key.rpartition(".")
    if prefix.startswith("target.") and (prefix[7:] in (TARGET, *CROSS_LINKERS) or conditional_target(key)):
        return field
    return None


def profile_key(key):
    name = r"[a-zA-Z0-9_-]+"
    spec = rf"(?:\*|{name}(?:[@:][0-9][a-zA-Z0-9.+-]*)?)"
    return re.fullmatch(
        rf"profile\.{name}\."
        rf"(build-override\.|package\.(?:{name}|'{spec}'|\"{spec}\")\.)?([a-z-]+)", key)


def links_field(key):
    parts = key.split(".")
    if (len(parts) == 4 and parts[0] == "target" and parts[1] in (TARGET, *CROSS_LINKERS)
            and re.fullmatch(r"[A-Za-z0-9_-]+", parts[2])
            and parts[3] in ("rustc-link-lib", "rustc-link-search", "rustc-cfg", "root", "include", "libdir")):
        return parts[3]
    return None


def links_args(field, args):
    if field in ("root", "include", "libdir"):
        return (isinstance(args, str) and args.startswith("/") and
                not any(ord(c) < 32 or 127 <= ord(c) < 160 for c in args))
    if not isinstance(args, list) or not config_args(args):
        return False
    if field == "rustc-link-lib":
        return all(re.fullmatch(r"(?:(?:static|dylib)=)?[A-Za-z0-9_][A-Za-z0-9_-]*", s) for s in args)
    if field == "rustc-link-search":
        return all(s.removeprefix("native=").startswith("/") for s in args)
    return field == "rustc-cfg" and all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", s) for s in args)


def flag_key(key):
    return ((key.endswith(".rustflags") and profile_key(key) is not None) or
            key in ("build.rustflags", "build.rustdocflags", "host.rustflags", f"host.{TARGET}.rustflags") or
            target_field(key) in ("rustflags", "rustdocflags"))


def config_args(value):
    args = value.split() if isinstance(value, str) else value
    if (isinstance(args, list) and args and args[0] and
            all(isinstance(arg, str) and not any(c in arg for c in "\0\r\n\x1f") for arg in args)):
        return args
    return None


def allowed_codegen_option(arg, target_rustflags=False):
    # The backend validates the merged set for the selected architecture.
    def valid(name):
        return name != "help" and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name) is not None

    key, equals, value = arg.partition("=")
    key = key.replace("_", "-")
    if key == "symbol-mangling-version":
        return value == "v0"
    if key == "opt-level":
        return value in ("0", "1", "2", "3", "s", "z")
    if key == "codegen-units":
        digits = value.removeprefix("+").lstrip("0")
        return (0 < len(digits) <= 20 and digits.isascii() and digits.isdigit()
                and int(digits) < (1 << 64))
    if key in ("lto", "embed-bitcode"):
        return value in ("no", "off", "false", "n")
    if key == "linker-flavor":
        return value == "gcc"
    if key == "linker-features":
        return value == "-lld"
    if key == "link-self-contained":
        return value in ("no", "off", "n")
    if key in ("link-arg", "link-args"):
        return value == "-fuse-ld=bfd"
    if key in ("profile-use", "profile-sample-use"):
        return target_rustflags and bool(value) and not value.startswith(("@", "-"))
    if key == "panic":
        return target_rustflags and value in ("abort", "unwind")
    if key == "debuginfo":
        return value in ("0", "1", "2", "none", "line-directives-only", "line-tables-only", "limited", "full")
    if key == "split-debuginfo":
        return value in ("off", "packed", "unpacked")
    if key == "code-model":
        return value in ("small", "medium", "large", "kernel")
    if key == "relocation-model":
        return value in ("default", "pic", "pie", "static")
    if key == "strip":
        return value in ("none", "debuginfo", "symbols")
    if key in ("force-frame-pointers", "force-unwind-tables", "debug-assertions", "overflow-checks",
               "link-dead-code", "prefer-dynamic", "rpath"):
        return not equals or value in ("yes", "on", "true", "y", "no", "off", "false", "n")
    if key == "target-cpu":
        return valid(value)
    return key == "target-feature" and all(
        item.startswith(("+", "-")) and valid(item[1:]) for item in value.split(","))


def allowed_flags(value, *, rustdoc=False, target_rustflags=False, target=None):
    # Cargo merges the original settings. Never turn an option value into
    # a response file or a second CARGO_ENCODED_RUSTFLAGS argument.
    def control(text):
        return any(ord(c) < 32 or 127 <= ord(c) < 160 for c in text)

    if isinstance(value, str) and control(value):
        return False
    words = config_args(value)
    if not words:
        return False
    dynamic = dynamic_musl(target, words)
    args = iter(words)
    for word in args:
        if not rustdoc and word in ("-g", "-O"):
            continue
        if rustdoc and word in ("--document-private-items", "--document-hidden-items",
                               "--sort-modules-by-appearance", "--display-doctest-warnings",
                               "--extern-html-root-takes-precedence",
                               "--show-type-layout", "--generate-link-to-definition", "--enable-index-page",
                               "--no-run", "--no-capture", "-Zunstable-options"):
            continue
        if len(word) > 2 and word[:2] in ("-A", "-W", "-D", "-F", "-C", "-L", "-l"):
            option, arg = word[:2], word[2:]
        else:
            option, equals, arg = word.partition("=")
            if not equals:
                arg = next(args, "")
        if control(arg):
            return False
        if option in ("-C", "--codegen"):
            if dynamic and arg.startswith("linker=") and matches_linker(arg[7:], MUSL_LINKERS[target]):
                continue
            if not allowed_codegen_option(arg, target_rustflags):
                return False
        elif option == "-L" or (rustdoc and option == "--library-path"):
            if not arg.startswith("native=/"):
                return False
        elif option == "-l":
            if rustdoc or not re.fullmatch(r"(?:static|dylib)=[A-Za-z0-9_][A-Za-z0-9_-]*", arg):
                return False
        elif option == "-Z":
            if not rustdoc or arg != "unstable-options":
                return False
        elif option in ("--output-format", "-w"):
            if not rustdoc or arg not in ("html", "json"):
                return False
        elif option == "--default-theme":
            if not rustdoc or arg not in ("light", "dark", "ayu"):
                return False
        elif option == "--merge-doctests":
            if not rustdoc or arg not in ("yes", "no", "auto"):
                return False
        elif option == "--test-args":
            if not rustdoc or not arg or arg.startswith("@"):
                return False
        elif option == "--cfg":
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(?:=".*")?', arg):
                return False
        elif option == "--remap-path-prefix":
            if "=" not in arg or arg.startswith(("-", "@")):
                return False
        elif option == "--remap-path-scope":
            scopes = ("macro", "diagnostics", "documentation", "debuginfo", "coverage", "object", "all")
            if any(part not in scopes for part in arg.split(",")):
                return False
        elif option == "--cap-lints":
            if arg not in ("allow", "warn", "deny", "forbid"):
                return False
        elif option in ("-A", "-W", "-D", "-F", "--allow", "--warn", "--deny", "--forbid", "--force-warn"):
            if arg == "help" or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", part)
                                    for part in arg.split("::")):
                return False
        elif option != "--check-cfg" or not (arg.startswith("cfg(") and arg.endswith(")")):
            return False
    return True


def conditional_target(text):
    return text.startswith(('target."cfg(', "target.'cfg("))


def matches_linker(setting, driver):
    if setting == driver:
        return True
    # Only accept the absolute spelling selected by PATH, never another
    # executable with the same basename or an alias pointing at the driver.
    if not isinstance(setting, str) or not setting.startswith("/") or any(c in setting for c in "\n\r\\'\""):
        return False
    import shutil
    return setting == shutil.which(driver)


def inline_config_allowed(text, *, targets_only=False):
    # The first '=' can be inside Cargo's quoted target predicate.
    if re.match(r"^[ \t]*target[ \t]*\.[ \t]*['\"]", text):
        import tomllib
        if any(c in text for c in "\n\r#{}"):
            return False
        try:
            table = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            return False
        targets = table.get("target")
        if len(table) != 1 or not isinstance(targets, dict) or len(targets) != 1:
            return False
        key, settings = next(iter(targets.items()))
        if (not ((key.startswith("cfg(") and key.endswith(")")) or key in (TARGET, *CROSS_LINKERS)) or
                any(ord(c) < 32 or 127 <= ord(c) < 160 for c in key) or
                not isinstance(settings, dict) or len(settings) != 1):
            return False
        field, args = next(iter(settings.items()))
        if field == "runner":
            return config_args(args) is not None
        if field == "linker":
            if not key.startswith("cfg("):
                return matches_linker(args, CROSS_LINKERS.get(key, "gcc"))
            # check_clif_flags also verifies Cargo's choice per compilation.
            return any(matches_linker(args, driver) for driver in ("gcc", *CROSS_LINKERS.values()))
        return field in ("rustflags", "rustdocflags") and allowed_flags(
            args, rustdoc=field == "rustdocflags", target_rustflags=field == "rustflags",
            target=key if field == "rustflags" else None)
    key, _, value = text.partition("=")
    key, value = key.strip(" \t"), value.strip(" \t")
    quoted = value[1:-1] if len(value) >= 2 and value[0] in ("'", '"') and value[0] == value[-1] else None
    boolean = value in ("true", "false")
    number = int(value) if re.fullmatch(r"[+-]?(?:0|[1-9][0-9]{0,9})", value) else None
    runner = target_field(key) == "runner"
    name_list = key in ("unstable.build-std", "unstable.build-std-features", "unstable.allow-features")
    links = links_field(key)
    if runner or name_list or key == "paths" or flag_key(key) or links:
        import tomllib
        if key.startswith("profile.") and not value.startswith("["):
            return False
        if any(c in value for c in "\n\r#"):
            return False
        try:
            table = tomllib.loads("args=" + value)
        except tomllib.TOMLDecodeError:
            return False
        args = table.get("args")
        if name_list:
            return len(table) == 1 and isinstance(args, list) and all(
                isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", s) for s in args)
        if links:
            return len(table) == 1 and links_args(links, args)
        if key == "paths":
            return len(table) == 1 and isinstance(args, list) and config_args(args) is not None and all(args)
        if runner:
            return len(table) == 1 and config_args(args) is not None
        return len(table) == 1 and allowed_flags(
            args, rustdoc=key.endswith(".rustdocflags"),
            target_rustflags=key == "build.rustflags" or target_field(key) == "rustflags",
            target=key[7:-10] if key.startswith("target.") and key.endswith(".rustflags") else None)
    if key == "doc.extern-map.std" and quoted in ("local", "remote"):
        return True
    if key == "doc.extern-map.std" or re.fullmatch(r"doc\.extern-map\.registries\.[A-Za-z0-9_-]+", key):
        return bool(quoted and re.fullmatch(r"https?://[A-Za-z0-9][A-Za-z0-9._:/%~{}-]*", quoted))
    if re.fullmatch(r"source\.[A-Za-z0-9_-]+\.replace-with|patch\.crates-io\.[A-Za-z0-9_-]+\.package", key):
        return bool(quoted and re.fullmatch(r"[A-Za-z0-9_-]+", quoted))
    if (directory_assignment(text) or build_assignment(text, "dep-info-basedir")
            or build_assignment(text, "artifact-dir") or key == "unstable.root-dir" or dependency_path(key)):
        return bool(quoted) and not any(char in quoted for char in "\n\r\\'\"")
    if target_assignment(text):
        items = inline_targets(value)
        return bool(items) and (not targets_only or all(item in CARGO_HOST_TARGETS for item in items))
    if key in ("host.linker", f"host.{TARGET}.linker", f"target.{TARGET}.linker"):
        return matches_linker(quoted, "gcc")
    for target, linker in CROSS_LINKERS.items():
        if key == f"target.{target}.linker":
            return matches_linker(quoted, linker)
    if key == "build.fingerprint":
        return quoted in ("mtime", "content")
    if key == "build.warnings":
        return quoted in ("warn", "allow", "deny")
    if key == "build.jobs":
        return quoted == "default" or (number is not None and -(2**31) <= number < 2**31 and number != 0)
    if key.startswith("env."):
        # Check the name before accepting either the value or the force flag.
        name, dot, field = key[4:].partition(".")
        if name.startswith(("CC_", "AR_")):
            # cc-rs accepts the triple verbatim or with underscores. Only
            # supply defaults, so an inherited tool still takes precedence.
            if dot and field != "value":
                return False
            for target, gcc in {TARGET: "gcc", **CROSS_LINKERS}.items():
                # GNU GCC only drives the musl link. Do not select glibc headers for cc-rs.
                if target not in (ARM64_MUSL, RV64_MUSL) and name[3:] in (target, target.replace("-", "_")):
                    tool = gcc if name.startswith("CC_") else gcc.removesuffix("gcc") + "ar"
                    return matches_linker(quoted, tool)
            return False
        if name in ("RUST_TEST_THREADS", "RAYON_NUM_THREADS", "QUICKCHECK_TESTS", "QUICKCHECK_MAX_TESTS",
                    "QUICKCHECK_MIN_TESTS_PASSED", "QUICKCHECK_GENERATOR_SIZE"):
            digits = (quoted or "").lstrip("0") or "0"
            valid = bool(quoted and quoted.isascii() and quoted.isdecimal() and len(digits) <= 20
                         and int(digits) < 2**64 and (name != "RUST_TEST_THREADS" or digits != "0"))
        elif name == "TERM":
            valid = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*", quoted or "") is not None
        elif name == "COLORTERM":
            valid = quoted in ("", "truecolor", "24bit")
        elif name in ("NO_COLOR", "CLICOLOR", "CLICOLOR_FORCE"):
            valid = quoted in ("", "0", "1")
        elif name in ("RUST_TEST_NOCAPTURE", "RUST_BACKTRACE", "RUST_LIB_BACKTRACE"):
            valid = quoted in ("0", "1") or (name != "RUST_TEST_NOCAPTURE" and quoted == "full")
        else:
            return False
        if field == "force":
            return boolean
        return (not dot or field == "value") and valid
    if key in ("build.incremental", "build.analysis.enabled", "build.sbom", "net.offline",
               "target-applies-to-host", "unstable.any-build-script-metadata", "unstable.dual-proc-macros",
               "unstable.embed-metadata", "unstable.build-dir-new-layout", "unstable.panic-abort-tests",
               "unstable.checksum-freshness", "unstable.fine-grain-locking", "unstable.hint-msrv",
               "unstable.rustc-unicode", "unstable.mtime-on-use",
               "unstable.build-analysis", "unstable.mem-stats", "unstable.section-timings",
               "unstable.binary-dep-depinfo", "unstable.rustdoc-depinfo", "unstable.rustdoc-scrape-examples",
               "unstable.rustdoc-mergeable-info", "unstable.rustdoc-map") or manifest_setting(key):
        return boolean
    if value.startswith("-") or (number is not None and number >= 2**32):
        return False
    if key in ("term.quiet", "term.verbose", "term.hyperlinks", "term.unicode",
               "term.progress.term-integration"):
        return boolean
    if key in ("term.color", "term.progress.when"):
        return quoted in ("auto", "always", "never")
    if key == "term.progress.width":
        return number is not None and number > 0
    if key == "resolver.feature-unification":
        return quoted in ("package", "selected", "workspace")
    if key == "resolver.incompatible-rust-versions":
        return quoted in ("allow", "fallback")
    if key == "net.retry":
        return number is not None
    profile = profile_key(key)
    if not profile:
        return False
    scope, field = profile.groups()
    if field == "opt-level":
        return number in (0, 1, 2, 3) or quoted in ("s", "z")
    if field == "codegen-units":
        return number is not None and number > 0
    if field in ("incremental", "debug-assertions", "overflow-checks", "hint-mostly-unused"):
        return boolean
    if field == "debug":
        return boolean or number in (0, 1, 2) or quoted in (
            "none", "line-directives-only", "line-tables-only", "limited", "full")
    if field == "strip":
        return boolean or quoted in ("none", "debuginfo", "symbols")
    if field == "split-debuginfo":
        return quoted in ("off", "packed", "unpacked")
    if field == "trim-paths":
        return quoted in ("none", "object", "all")
    if field == "inherits" and scope is None:
        return bool(quoted and re.fullmatch(r"[a-zA-Z0-9_-]+", quoted))
    if field == "rpath" and scope is None:
        return boolean
    if field == "panic" and scope is None:
        return quoted in ("unwind", "abort")
    if field == "lto" and scope is None:
        return boolean or quoted in ("off", "thin", "fat")
    return False


def check_inline_configs(flags, *, targets_only=False):
    for value in option_values(flags, "--config"):
        # Strict builds also force an explicit target. Preserve their
        # unrelated overrides while rejecting a silently ignored target.
        if targets_only and re.sub(r"""[ "'\t]""", "", value.partition("=")[0]) != "build.target":
            continue
        # Cargo prefers an existing file even if its name looks like a setting.
        if inline_config_allowed(value, targets_only=targets_only):
            try:
                os.lstat(value)
            except FileNotFoundError:
                continue
            except OSError:
                pass
        if targets_only:
            raise Error("unsupported inline --config build.target")
        raise Error("unsupported inline --config override for Cranelift")


def config_settings(table, base, prefix=""):
    import json

    for key, item in table.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            if ((prefix.startswith("profile.") and prefix.endswith(".package")) or
                    (prefix == "target" and key.startswith("cfg(") and key.endswith(")"))):
                key = json.dumps(key)
            else:
                raise Error("unsupported inline --config file setting")
        name = f"{prefix}.{key}" if prefix else key
        if name == "paths":
            if not isinstance(item, list) or not config_args(item) or not all(item):
                raise Error("unsupported inline --config file setting")
            item = [str(base / path) for path in item]
        elif target_field(name) == "runner":
            args = config_args(item)
            if not args:
                raise Error("unsupported inline --config file setting")
            if "/" in args[0] and not os.path.isabs(args[0]) and base != Path.cwd():
                args[0] = str(base / args[0])
            if isinstance(item, str):
                if any(c.isspace() for c in args[0]):
                    raise Error("use a Cargo runner array for paths containing spaces")
                item = " ".join(args)
        elif isinstance(item, dict):
            yield from config_settings(item, base, name)
            continue
        elif (name in ("build.target-dir", "build.build-dir", "build.dep-info-basedir", "build.artifact-dir")
              or dependency_path(name)):
            if not isinstance(item, str) or not item:
                raise Error("unsupported inline --config file setting")
            # Cargo resolves these roots from the selected workspace or Cargo home.
            # A hash by itself is relative to the config file's normal base.
            anchored = False
            rest = item
            if name == "build.build-dir":
                anchored = item.startswith(("{workspace-root}", "{cargo-cache-home}"))
                rest = item.replace("{workspace-path-hash}", "")
                if anchored:
                    rest = rest.partition("}")[2]
            if "{" in rest or "}" in rest:
                raise Error("unsupported inline --config file setting")
            if not anchored:
                item = str(base / item)
        elif not (isinstance(item, (str, bool, int)) or
                  ((name in ("build.target", "unstable.build-std", "unstable.build-std-features",
                              "unstable.allow-features")
                    or flag_key(name) or links_field(name)) and isinstance(item, list)
                   and all(isinstance(t, str) for t in item))):
            raise Error("unsupported inline --config file setting")
        setting = "--config=" + name + "=" + json.dumps(item, ensure_ascii=False)
        check_inline_configs([setting])
        yield setting


def file_settings(root, track=None):
    import stat
    import tomllib

    # Apply each included file before its containing table. Keep a separate
    # base for each table, including when another file overrides one key.
    pending = [(root, False, None)]
    seen = set()
    invalid = "unsupported inline --config file"
    while pending:
        path, optional, table = pending.pop()
        if table is not None:
            yield from config_settings(table, path.parent.parent)
            continue
        if track:
            track(path)
        try:
            info = path.lstat()
        except FileNotFoundError as exc:
            if optional:
                continue
            raise Error(invalid) from exc
        if not stat.S_ISREG(info.st_mode):
            raise Error(invalid)
        resolved = path.resolve()
        if resolved in seen:
            raise Error("cycle in inline --config include")
        seen.add(resolved)
        try:
            with path.open("rb") as stream:
                table = tomllib.load(stream)
        except (tomllib.TOMLDecodeError, UnicodeError) as exc:
            raise Error("invalid Cargo --config file") from exc
        items = table.pop("include", [])
        if not isinstance(items, list):
            raise Error(invalid)
        pending.append((path, False, table))
        for item in reversed(items):
            optional = False
            if isinstance(item, dict):
                if item.keys() - {"path", "optional"}:
                    raise Error(invalid)
                optional = item.get("optional", False)
                item = item.get("path")
            if not isinstance(optional, bool) or not isinstance(item, str) or not item.endswith(".toml"):
                raise Error(invalid)
            pending.append((path.parent / item, optional, None))


def expand_config_files(flags, track=None):
    # Match Cargo's file-relative base and validate a single snapshot for
    # both the discovery probes and the final build.
    result = []
    args = iter(flags)
    for flag in args:
        if flag == "--config":
            value = next(args, None)
            if value is None:
                raise Error("missing argument to --config")
        elif flag.startswith("--config="):
            value = flag.partition("=")[2]
        else:
            result.append(flag)
            continue
        # Only a slash before the first '=' marks an explicit path.
        if "=" in value and ("/" not in value.partition("=")[0] or inline_config_allowed(value)):
            result.append("--config=" + value)
            continue
        if value.startswith("-"):
            raise Error("unsupported inline --config file")
        result.extend(file_settings(Path.cwd() / value, track))
    return result


def entry_body(text):
    # Return tokens after a top-level no_main inner attribute. Ignore
    # comments, nested attributes and brackets inside quoted literals.
    token = re.compile(r"""\s+|//[^\n]*|/\*|[bc]?r(#*)"|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)'|(?:r#)?\w+|.""", re.S)
    i = depth = 0
    body = None
    start = entry = False
    prefix = "#!["
    while i < len(text):
        match = token.match(text, i)
        item = match[0]
        i = match.end()
        if item.isspace() or item.startswith("//"):
            continue
        if item == "/*":
            nested = 1
            for marker in re.compile(r"/\*|\*/").finditer(text, i):
                nested += 1 if marker[0] == "/*" else -1
                if not nested:
                    i = marker.end()
                    break
            else:
                return None
            continue
        if match[1] is not None:
            close = '"' + match[1]
            end = text.find(close, i)
            if end < 0:
                return None
            item = '"' + text[i:end] + '"'
            i = end + len(close)
        if body is not None:
            # Suppress declarations in doc examples and other quoted text.
            if item.startswith('"') and item[1:-1] not in ("main", "C", "C-unwind", "system", "system-unwind"):
                item = '""'
            body.append(item)
            continue
        if not depth and prefix == "#![" and item == "-" and text.startswith("---", i - 1):
            # Cargo scripts can embed a TOML manifest after the shebang.
            fence = re.match("-+", text[i - 1:])[0]
            close = text.find("\n" + fence, i)
            if close < 0:
                return None
            i = close + 1 + len(fence)
            continue
        if not depth:
            if prefix == "[":
                prefix = "#!["
                if item != "[":  # Script shebang.
                    end = text.find("\n", i - 1)
                    if end < 0:
                        return None
                    i = end + 1
                    continue
                depth = 1
                start, entry = True, False
            elif item == prefix[0]:
                prefix = prefix[1:]
            else:
                return None
            continue
        if item == "]":
            depth -= 1
            if entry and not depth:
                body = []
            continue
        entry = start and item in ("no_main", "r#no_main")
        start = False
        if item == "[":
            depth += 1
    return body


def bare_root(flags, *, build_script=None):
    # Cargo metadata gives the source directly, including extensionless scripts.
    source = flags[0] if len(flags) == 1 else next(
        (s for s in flags if s.endswith(".rs") and not s.startswith("-")), None)
    if source is None and (manifest := os.environ.get("CARGO_MANIFEST_PATH")):
        if Path(manifest).name != "Cargo.toml":
            source = manifest
    if source is not None:
        try:
            body = entry_body(Path(source).read_text(encoding="utf-8-sig"))
            if body is not None:
                # Compare tokens so helpers such as externfnmain stay on the bare path.
                entry = foreign = exported = False
                for i, token in enumerate(body):
                    if token == "extern":
                        j = i + 1
                        if j < len(body) and body[j] in ('"C"', '"C-unwind"', '"system"', '"system-unwind"'):
                            j += 1
                        if j + 2 < len(body) and body[j] == "fn" and body[j + 2] == "(":
                            if body[j + 1] in ("main", "r#main"):
                                return False
                            foreign = True
                    elif token == "fn" and i + 2 < len(body) and body[i + 2] == "(":
                        entry |= body[i + 1] in ("entry", "r#entry")
                    elif token == "#" and body[i + 1:i + 2] == ["["]:
                        j = i + 4 if body[i + 2:i + 4] == ["unsafe", "("] else i + 2
                        if body[j:j + 3] == ["export_name", "=", '"main"']:
                            return False
                        exported |= body[j:j + 2] == ["export_name", "="] or body[j:j + 1] == ["no_mangle"]
                if build_script is None:
                    build_script = "OUT_DIR" in os.environ
                return not (build_script and not entry and foreign and exported)
        except (OSError, UnicodeError):
            pass
    return False


def codegen_arg(arg):
    if arg.startswith("--"):
        key, _, value = arg.partition("=")
        return value if key in ("--codegen", "--C", "--Z") else None
    if arg.startswith("-"):
        short = arg[1:].lstrip("hgOVv")
        if short.startswith(("C", "Z")):
            return short[1:]
    return None


def clif_version_line(version):
    return next((line for line in version.splitlines() if line.startswith("Cranelift version: ")), "")


def clif_crate_types(flags):
    kinds = set()
    for i, arg in enumerate(flags):
        if arg == "--crate-type":
            if i + 1 == len(flags):
                raise Error("missing argument to --crate-type")
            kinds.update(flags[i + 1].split(","))
        elif arg.startswith("--crate-type="):
            kinds.update(arg.partition("=")[2].split(","))
    return kinds


def supported_xray(setting, filters, exits, skip_entry, select):
    if setting in ("", "yes", "y", "on", "true"):
        return select and exits
    seen = set()
    for option in setting.split(","):
        key, _, value = option.partition("=")
        if key in seen:
            return False
        seen.add(key)
        if (option in ("always", "skip-exit") or (filters and option == "ignore-loops")
                or (skip_entry and option == "skip-entry")):
            continue
        digits = value.lstrip("0") or "0"
        if not (filters and key == "instruction-threshold" and value.isascii() and value.isdigit()
                and len(digits) <= 20 and int(digits) < 1 << 64):
            return False
    return ((select or "always" in seen) and (exits or "skip-exit" in seen)
            and not {"skip-entry", "skip-exit"} <= seen)


def cargo_target_info(flags, target):
    # Cargo places RUSTFLAGS here even on unselected platforms. Allow
    # only cfg, lint and profile options before the fixed --target suffix.
    if list(flags[:4]) != ["-", "--crate-name", "___", "--print=file-names"]:
        return False
    args = iter(flags[4:])
    for flag in args:
        if flag == "--target":
            break
        if flag in ("-O", "-g"):
            continue
        if flag in ("-C", "--codegen"):
            setting = next(args, "")
        elif flag.startswith(("-C", "--codegen=")):
            setting = flag[2:] if flag.startswith("-C") else flag.partition("=")[2]
        else:
            setting = None
        if setting is not None:
            key = setting.partition("=")[0].replace("_", "-")
            if (key not in ("opt-level", "codegen-units", "debuginfo", "strip",
                            "debug-assertions", "overflow-checks", "panic",
                            "force-frame-pointers", "force-unwind-tables",
                            "symbol-mangling-version", "embed-bitcode", "split-debuginfo")
                    or (key == "split-debuginfo" and not setting.endswith("=off"))
                    or not allowed_codegen_option(setting, target_rustflags=True)):
                return False
            continue
        if flag.startswith(("-A", "-W", "-D", "-F")):
            value = flag[2:]
        else:
            option, _, value = flag.partition("=")
            if option not in ("--cfg", "--check-cfg", "--cap-lints", "--force-warn",
                              "--allow", "--warn", "--deny", "--forbid"):
                return False
        if not value and not flag.endswith("="):
            value = next(args, "")
        if not value or value.startswith(("-", "@")):
            return False
    else:
        return False
    # ARMv8-M encodes its profile in the architecture component.
    return re.fullmatch(r"(?:thumbv8m\.(?:main|base)-)?[A-Za-z0-9_-]+", target) and list(args) == [
        target,
        "--crate-type", "bin", "--crate-type", "rlib", "--crate-type", "dylib",
        "--crate-type", "cdylib", "--crate-type", "staticlib", "--crate-type", "proc-macro",
        "--print=sysroot", "--print=split-debuginfo", "--print=crate-name", "--print=cfg", "-Wwarnings",
    ]


MUSL_LINKERS = {RV64_MUSL: "riscv64-linux-musl-gcc", ARM64_MUSL: "aarch64-linux-musl-gcc"}


def dynamic_musl(target, flags):
    # Use the same opt-in for discovery, compilation and rustdoc.
    # check_clif_flags rejects conflicting settings on any occurrence.
    if target not in MUSL_LINKERS:
        return False
    linker = dynamic = external = False
    for i, arg in enumerate(flags):
        value = codegen_arg(arg)
        if value is None:
            continue
        if not value and i+1 < len(flags):
            value = flags[i+1]
        key, _, setting = value.partition("=")
        key = key.replace("_", "-")
        if key == "linker":
            linker |= matches_linker(setting, MUSL_LINKERS[target])
        elif key == "target-feature":
            dynamic |= any(f.strip() == "-crt-static" for f in setting.split(","))
        elif key == "link-self-contained":
            external |= setting in ("no", "off", "n")
    return linker and dynamic and external


def check_clif_flags(flags, env, *, rustdoc=False, inherited_target=None):
    line = clif_version_line(env.get("RUSTLE_CLIF_VERSION", ""))
    markers = line.split()
    target = option(flags, "--target")
    if target is None:
        target = inherited_target
    bare = target in BARE_LINKERS
    linker = BARE_LINKERS.get(target) or CROSS_LINKERS.get(target, "gcc")
    dynamic = dynamic_musl(target, flags)
    if dynamic:
        linker = MUSL_LINKERS[target]
    musl = target in (ARM64_MUSL, RV64_MUSL) and not dynamic
    arm = (target or TARGET) in ("aarch64-unknown-linux-gnu", ARM64_MUSL)
    rv64 = (target or TARGET) in ("riscv64gc-unknown-linux-gnu", RV64_MUSL)

    def profile_supported(name):
        return (f"(rustle-{name}-v1)" in markers
                and (not rv64 or f"(rustle-rv64-{name}-v1)" in markers))

    def output_supported(name):
        return (f"(rustle-{name}-v1)" in markers
                and (not arm or f"(rustle-aarch64-{name}-v1)" in markers)
                and (not rv64 or f"(rustle-rv64-{name}-v1)" in markers))

    dwarf = output_supported("dwarf")
    dwo = output_supported("dwo")
    ssp = output_supported("ssp")
    sizes = output_supported("sizes")
    patchable = output_supported("pfe")
    mcount = output_supported("mcount")
    # Cargo passes the profile LTO setting to rustdoc --test without
    # --emit. Its doctest programs still require an executable link.
    emit = option(flags, "--emit")
    lto_link = "(rustle-lto-v1)" in markers and (
        any(k.partition("=")[0] == "link" for k in (emit or "").split(","))
        or (emit is None and (not rustdoc or "--test" in flags)))
    crate_types = clif_crate_types(flags)
    rlib = bool(crate_types) and crate_types <= {"lib", "rlib"}
    debug = split = False
    emits_code = None
    native_lto = dylib_lto = local_lto = False
    relocation = "default"
    address = thread = external_runtime = False
    pre_link = []
    code_model = "small"
    tls_model = "global-dynamic"
    offload = False
    autodiff = []
    obj = assembly = producer = False
    for i, flag in enumerate(flags):
        if flag == "--g" or re.match(r"^-[hgOVv]*g", flag):
            debug = True
        if flag.startswith("--emit=") or (i and flags[i - 1] == "--emit"):
            kinds = flag.removeprefix("--emit=")
            outputs = {item.partition("=")[0] for item in kinds.split(",")}
            emits_code = emits_code or bool(outputs & {"obj", "asm", "link"})
            obj |= "obj" in outputs
            assembly |= "asm" in outputs
            if outputs & {"llvm-ir", "llvm-bc", "thin-link-bitcode"}:
                raise Error("Cranelift cannot emit LLVM IR or bitcode")
        if flag == "--" or flag.startswith(("--sysroot", "--test-builder", "@")):
            raise Error("conflicting sysroot, test builder or response file in Cranelift flags")
        value = codegen_arg(flag)
        if value is None:
            if not i or codegen_arg(flags[i - 1]) != "":
                continue
            value = flag
        key, _, setting = value.partition("=")
        key = key.replace("_", "-")
        if key == "sanitizer":
            address |= setting == "address"
            thread |= setting == "thread"
        elif key == "external-clangrt":
            external_runtime = setting in ("", "yes", "on", "true", "y")
        elif key == "pre-link-arg":
            pre_link.append(setting)
        if key == "debuginfo":
            debug = setting not in ("0", "none")
        elif key == "split-debuginfo":
            split = setting in ("packed", "unpacked")
        elif key == "relocation-model":
            relocation = setting
        elif key == "code-model":
            code_model = setting
        elif key == "tls-model":
            tls_model = setting
        if (key in ("link-arg", "link-args", "pre-link-arg", "pre-link-args")
                and any(arg.startswith("@") for arg in setting.replace(",", " ").split())):
            raise Error("linker response files are unsupported in Cranelift flags")
        if dynamic and key == "target-feature" and any(f.strip() == "+crt-static" for f in setting.split(",")):
            raise Error("conflicting dynamic and static CRT settings")
        if musl and key == "target-feature" and any(f.strip() == "-crt-static" for f in setting.split(",")):
            raise Error(f"{target} requires static CRT")
        # Cargo can supply an explicit target linker. Validate each option
        # separately, including the arguments forwarded to doctest compilers.
        if ((key == "linker" and matches_linker(setting, linker))
                or (key == "linker-flavor" and setting in (("ld", "gnu") if bare else ("gcc", "gnu-cc")))
                or (key == "linker-features" and setting == "-lld")
                or (key == "link-self-contained" and not (dynamic and setting == "-linker") and setting in (
                    ("y", "yes", "on") if musl else ("n", "no", "off", "-linker")))
                or (not bare and key in ("link-arg", "link-args") and setting == "-fuse-ld=bfd")):
            continue
        if (key in ("codegen-backend", "linker", "linker-flavor", "linker-features",
                    "link-self-contained", "llvm-args")
                or "-fuse-ld=" in value or "--ld-path=" in value):
            raise Error("conflicting backend or linker in Cranelift flags")
        if (key == "autodiff" and "(rustle-autodiff-forward-v1)" in markers
                and (not arm or "(rustle-aarch64-autodiff-v1)" in markers)
                and (not rv64 or "(rustle-rv64-autodiff-v1)" in markers)):
            switch = flag.removesuffix(value) or flags[i - 1]
            if switch.endswith("Z") or switch == "--Z=":
                autodiff.extend(setting.split(","))
                continue
        # rustc accumulates repeated modes. Accept exactly one.
        if (key == "offload" and not offload and (not arm or "(rustle-aarch64-offload-v1)" in markers)
                and (not rv64 or "(rustle-rv64-offload-v1)" in markers)):
            test = setting == "Test" and "(rustle-offload-test-v1)" in markers
            host = (not rustdoc and "(rustle-offload-elf-v1)" in markers
                    and setting.startswith("Host=/") and setting.endswith(".elf") and "," not in setting)
            switch = flag.removesuffix(value) or flags[i - 1]
            if (test or host) and (switch.endswith("Z") or switch == "--Z="):
                offload = True
                continue
        if (mcount and key == "instrument-mcount"
                and setting in ("fentry", "fentry-record", "fentry-nop-record")):
            if not arm and not rv64 and setting == "fentry" and "(rustle-fentry-v1)" in markers:
                continue
            raise Error("Cranelift does not support this fentry mode. Use -Zinstrument-mcount=yes for ordinary mcount.")
        disabled = setting in ("n", "no", "off", "false")
        if key == "lto":
            native_lto = not disabled
        if key == "thinlto":
            local_lto = not disabled
        if key == "dylib-lto":
            dylib_lto = not disabled
        if key == "linker-plugin-lto":
            producer = not disabled
        if not disabled and key in ("lto", "dylib-lto", "thinlto", "linker-plugin-lto"):
            if arm and "(rustle-aarch64-lto-v1)" not in markers:
                raise Error("Cranelift requires AArch64 LTO support")
            if rv64 and "(rustle-rv64-lto-v1)" not in markers:
                raise Error("Cranelift requires RV64 LTO support")
        if ((key == "lto" and not disabled and not (
                    "(rustle-lto-v1)" in markers and setting in ("", "fat", "thin", "yes", "on", "true", "y")))
                or (key == "dylib-lto" and not disabled and not (
                    "(rustle-dylib-lto-v1)" in markers and setting in ("", "yes", "on", "true", "y")))
                or (key == "linker-plugin-lto" and not disabled and not (
                    not rustdoc and lto_link and rlib and not setting))
                or (key == "thinlto" and not disabled and not (
                    "(rustle-thin-local-v1)" in markers and setting in ("", "yes", "on", "true", "y")))
                or (key in ("split-lto-unit",
                     "embed-bitcode",
                     "llvm-time-trace", "print-llvm-passes", "time-llvm-passes", "lint-llvm-ir",
                     "verify-llvm-ir", "llvm-writable") and not disabled)
                or (key == "inline-llvm" and disabled)
                or (key in ("indirect-branch-cs-prefix", "retpoline", "retpoline-external-thunk")
                    and not disabled and "(rustle-retpoline-v1)" not in markers)
                or (key == "function-return" and setting != "keep"
                    and (setting != "thunk-extern" or "(rustle-return-thunk-v1)" not in markers))
                or (key == "profile-sample-use" and not profile_supported("samples"))
                or (key == "sanitizer" and not (
                    setting == "leak" and "(rustle-lsan-v1)" in markers
                    or setting == "address" and "(rustle-asan-access-v1)" in markers
                    or setting == "thread" and "(rustle-tsan-access-v1)" in markers
                    and (target or TARGET) == "x86_64-unknown-linux-gnu"))
                or (key in ("profile-use", "profile-generate") and not profile_supported("pgo"))
                or (key in ("llvm-plugins", "llvm-module-flag", "llvm-target-feature", "passes",
                            "offload") and setting.strip())
                or key in ("autodiff", "autodiff-post-passes")
                or (key == "remark" and setting.strip() and "(rustle-remark-v1)" not in markers)
                or (key == "instrument-mcount" and not disabled
                    and (not mcount or setting not in ("", "yes", "on", "true", "y")))
                or (key == "codegen-emit-retag" and not output_supported("retag"))
                or (key == "jump-tables" and disabled and "(rustle-switch-v1)" not in markers)
                or (key == "instrument-xray" and not disabled and setting != "never"
                    and ("(rustle-xray-entry-v1)" not in markers
                         or (arm and "(rustle-aarch64-xray-v1)" not in markers)
                         or not supported_xray(setting, "(rustle-xray-filter-v1)" in markers,
                                               "(rustle-xray-exit-v1)" in markers,
                                               "(rustle-xray-skip-entry-v1)" in markers,
                                               "(rustle-xray-select-v1)" in markers)))
                or (key == "instrument-coverage" and not disabled and setting != "0" and not profile_supported("cov"))
                or (key == "debuginfo-compression" and setting != "none"
                    and (not dwarf or setting not in ("zlib", "zstd")))
                or (key == "stack-protector" and setting != "none"
                    and (not ssp or setting not in ("all", "strong")))
                or (key == "emit-stack-sizes" and not disabled and not sizes)
                or (key == "branch-protection" and (not arm or "(rustle-aarch64-branch-v1)" not in markers
                    or any(item not in ("bti", "pac-ret", "leaf") for item in setting.split(","))))
                or (key == "cf-protection" and not disabled and setting not in ("", "none")
                    and not (setting == "return" and "(rustle-shstk-v1)" in markers)
                    and not (setting == "branch" and "(rustle-ibt-v1)" in markers)
                    and not (setting == "full" and "(rustle-ibt-v1)" in markers
                             and "(rustle-shstk-v1)" in markers))
                or (key == "patchable-function-entry" and not patchable
                    and re.match(r"^\+?0*[1-9]", setting))):
            raise Error(f"Cranelift does not support `{key}`. Remove this flag or select a compatible backend")
        if value == "panic=unwind" and env.get("RUSTLE_CLIF_PANIC") == "abort":
            raise Error("Cranelift abort mode conflicts with panic=unwind")
    if autodiff:
        allowed = {"Enable"}
        if "(rustle-autodiff-nott-v1)" in markers:
            allowed.add("NoTT")
        if "(rustle-autodiff-nopostopt-v1)" in markers:
            allowed.add("NoPostopt")
        if ("Enable" not in autodiff or not set(autodiff) <= allowed
                or len(set(autodiff)) != len(autodiff)):
            raise Error("Cranelift does not support this `autodiff` configuration")
    # Each model can be overridden independently by a later argument.
    if thread and (not external_runtime or pre_link != ["-Wl,--push-state,--no-as-needed,-l:libtsan.so,--pop-state"]):
        raise Error("Cranelift does not support thread checks without explicit system libtsan linkage")
    if address and (not external_runtime or pre_link != ["-Wl,--push-state,--no-as-needed,-l:libasan.so,--pop-state"]):
        raise Error("Cranelift does not support address checks without explicit system libasan linkage")
    large_marker = "(rustle-aarch64-large-static-v1)" if arm else "(rustle-large-static-v1)"
    static_marker = "(rustle-aarch64-static-reloc-v1)" if arm else "(rustle-static-reloc-v1)"
    if rv64:
        static_marker = "(rustle-rv64-static-reloc-v1)"
        if code_model not in ("small", "medium") or code_model == "medium" and static_marker not in markers:
            raise Error("Cranelift requires RV64 small or supported medium code model")
    elif not (code_model == "small"
            or not arm and code_model == "medium" and "(rustle-medium-v1)" in markers
            or not arm and code_model == "kernel" and "(rustle-kernel-v1)" in markers
            or code_model == "large" and relocation == "static" and large_marker in markers):
        raise Error("Cranelift requires -Ccode-model=small or supported kernel, medium or static large mode")
    if relocation not in ("default", "pic", "pie", "static"):
        raise Error("Cranelift supports -Crelocation-model=default, pic, pie or static")
    if relocation == "static" and static_marker not in markers:
        raise Error("Static relocation needs a matching backend")
    exec_marker = "(rustle-aarch64-tls-exec-v1)" if arm else "(rustle-tls-exec-v1)"
    if tls_model != "global-dynamic" and not (
        (tls_model == "local-dynamic" and "(rustle-tls-ld-v1)" in markers)
        or (tls_model == "emulated" and "(rustle-emutls-v1)" in markers
            and (not arm or "(rustle-aarch64-emutls-v1)" in markers))
        or (tls_model in ("initial-exec", "local-exec") and exec_marker in markers)
    ):
        raise Error("Unsupported TLS model for this Cranelift backend")
    if assembly and arm and "(rustle-aarch64-asm-v1)" not in markers:
        raise Error("Cranelift does not support AArch64 assembly output")
    if assembly and rv64 and "(rustle-rv64-asm-v1)" not in markers:
        raise Error("Cranelift does not support RV64 assembly output")
    if (obj or assembly) and (local_lto or dylib_lto) and "(rustle-z-output-v1)" not in markers:
        raise Error("Cranelift does not support local or dylib LTO for this output")
    if producer and obj and "(rustle-obj-lto-v1)" not in markers:
        raise Error("Cranelift does not support linker-plugin LTO object output")
    if native_lto:
        query = emits_code is None and any(s == "--print" or s.startswith("--print=") for s in flags)
        output = lto_link
        if obj or assembly:
            output = (not rustdoc
                      and (not split or "(rustle-split-output-v1)" in markers)
                      and (not obj or "(rustle-obj-lto-v1)" in markers)
                      and (not assembly or "(rustle-asm-lto-v1)" in markers))
        supported = output and (not crate_types or crate_types == {"bin"} or "--test" in flags
                                  or ("(rustle-lto-ffi-v1)" in markers and crate_types <= {"cdylib", "staticlib"})
                                  or (rlib and (dylib_lto or "(rustle-rlib-lto-v1)" in markers))
                                  or (dylib_lto and crate_types == {"dylib"})
                                  or (dylib_lto and "(rustle-proc-lto-v1)" in markers
                                      and crate_types == {"proc-macro"}))
        if not (supported or query):
            raise Error("Cranelift does not support `lto` for this output")
    if debug and split and emits_code is not False and not dwo:
        raise Error("Cranelift does not support split DWARF. Use -Csplit-debuginfo=off")
    if inherited_target and target != inherited_target:
        raise Error("unsupported target")
    if (target and target not in (TARGET, *CROSS_LINKERS)
            and (rustdoc or inherited_target is not None
                 or not (cargo_target_info(flags, target) or (bare and "(rustle-bare-bfd-v1)" in markers)))):
        raise Error("unsupported target")
    return target, native_lto


def native_lto_args(flags):
    # rustc rejects a redundant embed-bitcode=no before loading CLIF.
    # Leave LLVM output requests and unrelated option values untouched.
    i = 0
    while i < len(flags):
        flag = flags[i]
        i += 1
        value = codegen_arg(flag)
        if value is not None:
            prefix = flag[:len(flag) - len(value)]
            split = not value
            if split and i < len(flags):
                value = flags[i]
            if ((prefix.endswith("C") or prefix == "--codegen"
                 or (not split and prefix in ("--codegen=", "--C=")))
                    and re.fullmatch(r"embed[-_]bitcode=(?:n|no|off|false)", value)):
                i += int(split)
                if not prefix.startswith("--") and len(prefix) > 2:
                    yield prefix[:-1]
                continue
        yield flag


def clif_flags(flags, env, *, rustdoc=False):
    # Match Cargo's metadata-only units. Preserve every codegen request,
    # plugin path and forwarded rustdoc option for normal validation.
    if not rustdoc and [arg for arg in flags if arg == "--emit" or arg.startswith("--emit=")] == [
            "--emit=dep-info,metadata"]:
        for i, flag in enumerate(flags[:-1]):
            if flag == "-C" and flags[i + 1] in ("linker-plugin-lto", "lto", "lto=thin", "lto=fat"):
                del flags[i:i + 2]
                break
    # autocfg 1.5 only checks the exit status of these disposable stdin probes.
    if (not rustdoc and len(flags) >= 7 and flags[0] == "--crate-name"
            and re.fullmatch(r"autocfg_[0-9a-fA-F]{16}_[0-9]+", flags[1])
            and flags[2:4] == ["--crate-type=lib", "--out-dir"]
            and flags[5] == "--emit=llvm-ir" and flags[-1] == "-"
            and not any(re.match(r"^(?:--(?:emit|o)(?:=|$)|-[hgOVv]*o)", arg)
                        for arg in flags[6:])):
        flags[5] = "--emit=obj=/dev/null"
    nested = []
    if rustdoc:
        # generate_args_file appends build args after all inherited -C / -Z
        # options. Separate them first so a split child flag cannot be
        # mistaken for an option on rustdoc itself.
        outer = []
        args = iter(flags)
        for arg in args:
            if arg == "--test-args":
                # Preserve libtest filters as values even when they look like flags.
                value = next(args, None)
                if value is None:
                    raise Error("missing argument to --test-args")
                if value.startswith("@"):
                    raise Error("conflicting sysroot, test builder or response file in Cranelift flags")
                outer.append("--test-args=" + value)
            elif arg == "--doctest-build-arg":
                value = next(args, None)
                if value is None:
                    raise Error("missing argument to --doctest-build-arg")
                nested.append(value)
            elif arg.startswith("--doctest-build-arg="):
                nested.append(arg.partition("=")[2])
            else:
                outer.append(arg)
        flags[:] = outer
    target, native_lto = check_clif_flags(flags, env, rustdoc=rustdoc)
    if nested:
        # rustdoc inherits the compilation target without repeating it in the child flags.
        _, child_lto = check_clif_flags(nested, env, inherited_target=target or TARGET)
        # Either stream may add the LTO request or the redundant negative
        # bitcode setting. Validate both before removing any argument.
        native_lto |= child_lto
    if native_lto:
        flags[:] = native_lto_args(flags)
        nested = list(native_lto_args(nested))
    flags.extend("--doctest-build-arg=" + value for value in nested)
    probe = any(f in ("-vV", "-V", "--version", "--print") or f.startswith("--print=")
                for f in flags)
    backend = env["RUSTLE_CLIF_BACKEND"]
    if env.get("RUSTLE_CLIF_PANIC") == "abort":
        flags.extend(["-Cpanic=abort", "-Zpanic-abort-tests"])
    bare = target in BARE_LINKERS
    if ((target in CROSS_LINKERS or (bare and not cargo_target_info(flags, target)))
            and env.get("RUSTLE_CLIF_ONLY") != "1"):
        raise Error("Cross-compilation requires Cranelift-only mode")
    mode = env.get("RUSTLE_HOSTED")
    mixed = mode in ("mixed-rattle", "mixed-o3")
    # A binary artifact for a build dependency runs on the host. Cargo
    # sets CARGO_BIN_NAME for that executable but not its build script.
    strict_bin = (mixed and not rustdoc and not probe and (target or env.get("CARGO_BIN_NAME"))
                  and option(flags, "--crate-type") == "bin" and bare_root(flags))
    if not rustdoc and (target or strict_bin) and not probe:
        remember_profiles(flags, env)
        env["RUSTLE_HOSTED"] = "1"
        if mixed:
            flags.append("-Zalways-encode-mir")
            if strict_bin:
                check_clif_flags(flags, dict(env, RUSTLE_CLIF_PANIC="abort"))
                if env.get("RUSTLE_EXTENDED") == "1":
                    flags.append("-Zmir-opt-level=4")
                flags.append("-Cpanic=abort")
                env.pop("RUSTLE_HOSTED", None)
                env["RUSTLE_ENGINE"] = mode.removeprefix("mixed-")
            elif "RUSTLE_SOCKET" in env and env.get("RUSTLE_MODE") == "daemon":
                # Reserve a custom socket for the bare Rattle graph. Hosted
                # units use the incompatible direct adapter daemon.
                env["RUSTLE_MODE"] = "oneshot"
        backend = env["RUSTLE_BACKEND"]
        if option(flags, "--crate-type") in ("lib", "rlib"):
            env.pop("RUSTLE_MIR_OUT", None)
    elif not probe:
        # Keep host libraries on Cranelift, with MIR for bare build tools.
        if mixed and not rustdoc and clif_crate_types(flags) & {"lib", "rlib"}:
            flags.append("-Zalways-encode-mir")
        if env.get("RUSTLE_TRACE") == "1":
            print("rustle-clif:", "rustdoc" if rustdoc else "host", file=sys.stderr)
    # An incomplete trailing option must not consume the backend or sysroot.
    prefix = ["-Zcodegen-backend=" + backend]
    if "RUSTLE_SYSROOT" in env:
        prefix.extend(["--sysroot", env["RUSTLE_SYSROOT"]])
    flags[:0] = prefix
    if bare:
        flags.extend(["-Clinker=" + BARE_LINKERS[target], "-Clinker-flavor=ld"])
        return
    if dynamic_musl(target, flags):
        flags.append("-Clink-arg=-fuse-ld=bfd")
        return
    linker = CROSS_LINKERS.get(target, "gcc")
    native = ROOT / "crates/cli/target/release/cargo-rustle"
    if (not rustdoc and target and not probe and env.get("RUSTLE_MODE") == "daemon"
            and ("--test" in flags or option(flags, "--crate-type") == "bin") and os.access(native, os.X_OK)):
        linker = str(native)
        env["RUSTLE_MIXED_LINK"] = "1"
        flags.append("-Clinker-flavor=gcc")
    flags.append("-Clinker=" + linker)
    if target == RV64_MUSL:
        # This nightly defaults to a dynamic CRT on RV64 musl.
        flags.extend(["-Ctarget-feature=+crt-static", "-Clink-self-contained=yes"])
    if (target or TARGET) == "x86_64-unknown-linux-gnu":
        flags.append("-Clinker-features=-lld")
    flags.append("-Clink-arg=-fuse-ld=bfd")


def clif_rustdoc(flags):
    clif_flags(flags, os.environ, rustdoc=True)
    rustdoc = os.environ["RUSTLE_REAL_RUSTDOC"]
    os.execvp(rustdoc, [rustdoc, *flags])


def sysroot_manifest(root, key, panic):
    import json

    stamp = root / "rustle-sysroot.json"
    if not stamp.is_file():
        raise Error("missing RUSTLE_SYSROOT/rustle-sysroot.json")
    key.update(file_identity(stamp))
    producer = json.loads(stamp.read_text())
    if not isinstance(producer, dict) or not isinstance(producer.get("version"), str):
        raise Error("invalid RUSTLE_SYSROOT manifest")
    pairing = root / "rustle-consumer.json"
    if not pairing.exists():
        return producer
    key.update(file_identity(pairing))
    consumer = json.loads(pairing.read_text())
    if not isinstance(consumer, dict) or not isinstance(consumer.get("version"), str):
        raise Error("invalid RUSTLE_SYSROOT consumer manifest")

    def commit(info):
        return next((line.removeprefix("commit-hash: ") for line in info.get("version", "").splitlines()
                     if line.startswith("commit-hash: ")), "")

    revision = commit(producer)
    digest = producer.get("backend_sha256", "")
    if (consumer.get("producer_manifest_sha256") != sha256(stamp)
            or consumer.get("producer_version") != producer.get("version")
            or consumer.get("producer_backend_sha256") != digest
            or not isinstance(digest, str) or len(digest) != 64
            or not isinstance(consumer.get("backend_sha256"), str) or not consumer["backend_sha256"]
            or len(revision) != 40 or commit(consumer) != revision
            or any(c not in "0123456789abcdefABCDEF" for c in revision + digest)
            or consumer.get("panic") != panic
            or not isinstance(producer.get("crates"), list) or not producer["crates"]
            or any(consumer.get(k) != producer.get(k) for k in ("backend", "target", "panic", "crates"))):
        raise Error("RUSTLE_SYSROOT consumer pairing mismatch")
    return consumer


def configure_clif(env, key, compiler, version, rustle):
    import mmap
    import shutil

    if env.get("RUSTLE_OHM_MIR") == "1":
        raise Error("hosted builds require a native rustc plugin")
    compiler_root = Path(output(compiler, "--print", "sysroot", env=env))
    directory = compiler_root / "lib/rustlib" / TARGET / "codegen-backends"
    if "RUSTLE_CLIF_BACKEND" in env:
        path = Path(env["RUSTLE_CLIF_BACKEND"])
    else:
        paths = list(directory.glob("librustc_codegen_cranelift-*.so")) + list(directory.glob("librustc_codegen_cranelift.so"))
        if len(paths) != 1:
            raise Error("install rustc-codegen-cranelift-preview for this compiler or set RUSTLE_CLIF_BACKEND")
        path, = paths
    if not path.is_file() or path.resolve() == rustle:
        raise Error("RUSTLE_CLIF_BACKEND must point to the Cranelift dylib")
    with rustle.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as blob:
        if blob.find(b"RUSTLE_CLIF_V1\0\0") < 0:
            raise Error("rebuild Rustle backend with Cranelift support")
    for name, default in (("CC", "gcc"), ("CXX", "g++"), ("AR", "gcc-ar"),
                          ("RANLIB", "gcc-ranlib"), ("NM", "gcc-nm")):
        env.setdefault(name, default)
    # Match the native CLI, including its fallback for an explicit RUSTC.
    # A PATH lookup may load another toolchain's LLVM-linked rustdoc.
    env.update(RUSTLE_CLIF_BACKEND=str(path.resolve()), RUSTLE_HOSTED="1",
               RUSTLE_REAL_RUSTDOC=str(compiler_root / "bin/rustdoc"),
               RUSTDOC=str(ROOT / "bin/rustle-rustdoc"))
    tools = ROOT / "bin/selected"
    for name in ("rustc", "rustdoc"):
        if not os.access(tools / name, os.X_OK):
            raise Error(f"expected executable selected {name} proxy")
        key.update(file_identity(tools / name))
    # A bare "rustc" would recurse into bin/selected/rustc. Keep Cargo's
    # explicit RUSTC wrapper intact, even if it delegates to bare rustc.
    env["RUSTLE_REAL_RUSTC"] = (compiler if env.get("RUSTLE_TOOLCHAIN") and os.path.isabs(compiler)
                                else str(compiler_root / "bin/rustc"))
    search_path = env.get("PATH", os.defpath)
    # Keep the original compiler or custom shim, including the invocation
    # name of rustup symlinks. Never select our own proxy as its delegate.
    executable = shutil.which(compiler, path=search_path)
    if not executable:
        raise Error("missing rustc on PATH")
    proxy = tools / "rustc"
    actual = (env["RUSTLE_REAL_RUSTC"] if proxy.samefile(executable)
              else str(Path(executable).absolute()))
    key.update(file_identity(Path(actual)))
    env["RUSTC"] = actual
    # A parent native launcher may belong to a previous installation.
    # Bare rustdoc must follow the same Python wrapper as Cargo's RUSTDOC.
    for name in ("RUSTLE_RUSTC_PROXY", "RUSTLE_CARGO_RUSTC", "RUSTLE_FORWARDED_BACKEND",
                 "RUSTLE_NATIVE_RUSTC", "RUSTLE_NATIVE_RUSTDOC"):
        env.pop(name, None)
    if not clif_version_line(version):
        env.update(RUSTLE_RUSTC_PROXY=str(proxy), RUSTLE_CARGO_RUSTC=actual)
    env["PATH"] = str(tools) + os.pathsep + search_path
    key.update(file_identity(path.resolve()))
    key.update(file_identity(ROOT / "bin/rustle-rustdoc"))
    panic = "abort"
    path = path.resolve()
    if path.name != "librustc_codegen_cranelift.so" and not (
            path.name.startswith("librustc_codegen_cranelift-") and path.name.endswith(".so")):
        raise Error("RUSTLE_CLIF_BACKEND must point to Cranelift")
    marker = Path(str(path) + ".rustc-version")
    if marker.is_file() or path.parent != directory.resolve():
        if not marker.is_file() or marker.read_text() != version + "\n":
            raise Error("RUSTLE_CLIF_BACKEND needs a matching .rustc-version stamp")
        key.update(file_identity(marker))
        panic = "unwind"
    if "RUSTLE_SYSROOT" in env:
        root = Path(env["RUSTLE_SYSROOT"]).resolve()
        info = sysroot_manifest(root, key, panic)
        if info.get("version") != version or info.get("backend") != "cranelift" or info.get("target") != TARGET:
            raise Error("RUSTLE_SYSROOT compiler or backend mismatch")
        if info.get("panic") != panic:
            raise Error("RUSTLE_SYSROOT panic strategy missing or incompatible with Cranelift")
        if info.get("backend_sha256") != sha256(path):
            raise Error("RUSTLE_SYSROOT backend digest mismatch")
        env["RUSTLE_SYSROOT"] = str(root)
        for lib in sorted((root / "lib/rustlib" / TARGET / "lib").iterdir()):
            key.update(file_identity(lib))
    key.update(panic.encode())
    env["RUSTLE_CLIF_PANIC"] = panic
    if marker.is_file():
        version = output(compiler, f"-Zcodegen-backend={path}", "-vV", env=env)
        if not clif_version_line(version):
            raise Error("could not identify the selected Cranelift plugin")
    env["RUSTLE_CLIF_VERSION"] = clif_version_line(version)
    if panic == "abort":
        if "unwind" in (env.get("CARGO_PROFILE_DEV_PANIC"), env.get("CARGO_PROFILE_RELEASE_PANIC")):
            raise Error("Cranelift abort mode conflicts with panic=unwind")
        print("rustle: Cranelift panic=abort, no catch_unwind recovery; tests use process isolation", file=sys.stderr)
    name = "custom" if "RUSTLE_SYSROOT" in env else "prebuilt"
    print(f"rustle: Cranelift target, host and doctest codegen with {name} sysroot", file=sys.stderr)


def native_defaults(env):
    if ARM_HOST:
        if env.get("RUSTLE_ENGINE", "") in ("", "auto"):
            env["RUSTLE_ENGINE"] = "cranelift"
        env.setdefault("RUSTLE_CLIF_ONLY", "1")


def clif_only(env):
    value = env.get("RUSTLE_CLIF_ONLY", "1" if ARM_HOST else "0")
    if ARM_HOST and (value == "0" or env.get("RUSTLE_MODE") == "daemon"):
        raise Error("Linux ARM64 hosts require oneshot Cranelift-only mode")
    if value == "0":
        return False
    if value != "1":
        raise Error("expected RUSTLE_CLIF_ONLY=0 or 1")
    if env.get("RUSTLE_ENGINE") != "cranelift" or env.get("RUSTLE_OHM_MIR") == "1":
        raise Error("RUSTLE_CLIF_ONLY=1 requires the Cranelift engine")
    if "RUSTLE_MIR_ADAPTER" in env:
        raise Error("RUSTLE_CLIF_ONLY=1 conflicts with RUSTLE_MIR_ADAPTER")
    return True


def wrapper(args):
    """Cargo passes the compiler as argv[1]. Preserve host and probe invocations."""
    rustc, *flags = args
    # Cargo configuration may introduce an adapter after launch.
    clif_only(os.environ)
    if os.environ.get("RUSTLE_ENGINE") == "cranelift":
        # cargo-clippy installs a workspace wrapper inside RUSTC_WRAPPER.
        # Only this verified driver may consume the nested compiler argument.
        if flags and flags[0] == os.environ.get("RUSTC"):
            if rustc != os.environ.get("RUSTLE_CLIPPY_DRIVER"):
                raise Error("remove conflicting rustc wrapper")
            compiler = flags.pop(0)
            clif_flags(flags, os.environ)
            os.execv(rustc, [rustc, compiler, *flags])
        if rustc == os.environ.get("RUSTLE_RUSTC_PROXY"):
            rustc = os.environ["RUSTLE_CARGO_RUSTC"]
        clif_flags(flags, os.environ)
        # A custom compiler can itself invoke bare rustc via bin/selected.
        # Mark only the actual compiler command, never the Cargo process.
        if rustc != os.environ.get("RUSTLE_REAL_RUSTC"):
            os.environ["RUSTLE_FORWARDED_BACKEND"] = flags[0]
        os.execvp(rustc, [rustc, *flags])
    target = option(flags, "--target")
    probe = any(f in ("-vV", "-V", "--version", "--print") or f.startswith("--print=")
                for f in flags)
    if os.environ.get("RUSTLE_OHM_MIR") == "1" and any(
            arg == "--emit" or arg.startswith("--emit=") or arg in ("--print=link-args", "link-args")
            for arg in flags):
        probe = False
    if not probe and target is None and os.environ.get("RUSTLE_OHM_MIR") == "1":
        helper = os.environ.get("RUSTLE_OHM_HOST_WRAPPER")
        if not helper:
            raise Error("Ohm MIR host units require RUSTLE_OHM_HOST_TOOLCHAIN=rustle for build scripts")
        os.execv(helper, [helper, *flags])
    if target and not probe and option(flags, "--crate-name") is not None:
        if target != TARGET:
            raise Error(f"unsupported target {target}")
        if any("codegen-backend" in f for f in flags):
            raise Error("conflicting backend specified in rustflags")
        kind = option(flags, "--crate-type")
        mode = os.environ.get("RUSTLE_HOSTED")
        hosted = mode == "1" or (mode == "auto" and (
            "--test" in flags or kind not in (None, "bin") or not bare_root(flags)))
        if hosted:
            os.environ.update(RUSTLE_HOSTED="1", RUSTLE_ENGINE="rattle")
        else:
            os.environ.pop("RUSTLE_HOSTED", None)
            if any(f.removeprefix("-C").startswith("panic=") and not f.endswith("=abort")
                   for f in flags):
                raise Error("Rustle requires panic=abort")
            if "--test" in flags:
                raise Error("libtest is unsupported for strict engines; use the default engine or a harness=false target")
        if os.environ.get("RUSTLE_OHM_MIR") == "1":
            if option(flags, "--crate-type") != "bin" and not (
                    option(flags, "--crate-type") is None and ("--cfg", "test") in zip(flags, flags[1:])):
                raise Error("Ohm MIR text mode supports only a single target binary")
            os.execv(BRIDGE, [BRIDGE, rustc, *flags, "-Cpanic=abort"])
        if not hosted and os.environ.get("RUSTLE_EXTENDED") == "1":
            flags.append("-Zmir-opt-level=4")
        if option(flags, "--crate-type") in ("lib", "rlib"):
            os.environ.pop("RUSTLE_MIR_OUT", None)
        flags.append("-Zcodegen-backend=" + os.environ["RUSTLE_BACKEND"])
        if not hosted or kind in ("lib", "rlib"):
            flags.append("-Zalways-encode-mir")
        if not hosted:
            flags.append("-Cpanic=abort")
    os.execvp(rustc, [rustc, *flags])


def output(*cmd, env=None, cwd=None):
    import subprocess

    return subprocess.check_output(cmd, env=env, cwd=cwd).decode().strip()


def file_identity(path):
    # Local cache invalidation, not provenance. Avoid rereading the compiler and
    # plugin binaries for every no-op Cargo invocation.
    st = path.stat()
    return repr((str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)).encode()


def sha256(path):
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1 << 20), b""):
            digest.update(data)
    return digest.hexdigest()


def installed():
    return ((ROOT / "rustle-sysroot.json").is_file() or
            (ROOT / "lib/rustle/librustc_codegen_rustle.so").is_file())


def installed_defaults(env):
    # Same package defaults as the native launcher. Explicit selections
    # still pass through the ordinary compiler, plugin and sysroot checks.
    if not installed() or env.get("RUSTLE_OHM_MIR") == "1":
        return
    env.setdefault("RUSTLE_ROOT", str(ROOT))
    env.setdefault("RUSTLE_BACKEND", str(ROOT / "lib/rustle/librustc_codegen_rustle.so"))
    env.setdefault("RUSTLE_SYSROOT", str(ROOT))
    env.setdefault("RUSTLE_ENGINE", "cranelift")
    if not env.get("RUSTUP_TOOLCHAIN"):
        env.setdefault("CARGO", str(ROOT / "bin/cargo"))


def pin_hosted_toolchain(env):
    if (not installed() and env.get("CARGO") and not env.get("RUSTLE_TOOLCHAIN")
            and not env.get("RUSTC") and env.get("RUSTUP_TOOLCHAIN_SOURCE") == "default"
            and env.get("RUSTUP_TOOLCHAIN") not in (NIGHTLY, f"{NIGHTLY}-{TARGET}")):
        env["RUSTLE_TOOLCHAIN"] = NIGHTLY


def configure(env, doctor=False):
    import hashlib
    import mmap
    import shutil

    native_defaults(env)
    mode = env.get("RUSTLE_HOSTED")
    mixed = mode in ("mixed-rattle", "mixed-o3")
    if not mixed and installed() and env.get("RUSTLE_ENGINE") == "cranelift" and "RUSTLE_MIR_ADAPTER" not in env:
        env.setdefault("RUSTLE_CLIF_ONLY", "1")
    only = clif_only(env)
    if env.get("RUSTLE_SYNC", "1") not in ("0", "1"):
        raise Error("expected RUSTLE_SYNC=0 or 1")
    if env.get("RUSTLE_PREWRITE", "0") not in ("0", "1"):
        raise Error("expected RUSTLE_PREWRITE=0 or 1")
    bridge = env.get("RUSTLE_OHM_MIR") == "1"
    if env.get("RUSTLE_EXTENDED", "0") not in ("0", "1"):
        raise Error("expected RUSTLE_EXTENDED=0 or 1")
    if bridge and env.get("RUSTLE_EXTENDED") == "1":
        raise Error("RUSTLE_EXTENDED requires the native rustc plugin")
    if bridge and env.get("RUSTLE_TOOLCHAIN"):
        raise Error("choose either RUSTLE_OHM_MIR or RUSTLE_TOOLCHAIN")
    if selected := env.get("RUSTLE_TOOLCHAIN"):
        # Keep the caller's Cargo. rustup chooses only rustc and rustdoc here.
        for tool in ("rustc", "rustdoc"):
            env[tool.upper()] = output("rustup", "which", "--toolchain", selected, tool)
        lib = Path(env["RUSTC"]).parents[1] / "lib"
        env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, (str(lib), env.get("LD_LIBRARY_PATH"))))
        if "(ohm-" in output(env.get("CARGO", "cargo"), "-V"):
            env["RUSTLE_OHM_HYBRID"] = "1"
        print(f"rustle: using selected Cargo with {selected} rustc", file=sys.stderr)
    elif (env.get("RUSTLE_ENGINE") == "cranelift" and env.get("RUSTLE_ROOT")
          and env.get("RUSTLE_SYSROOT") and not env.get("RUSTC")
          and Path(env.get("CARGO", "")).is_absolute()
          and (not env.get("RUSTUP_TOOLCHAIN")
               or (installed() and Path(env["CARGO"]) == ROOT / "bin/cargo"))):
        # Like the native launcher, keep an installed Cargo paired with its
        # own compiler even if the parent process inherited a rustup default.
        env["RUSTC"] = str(Path(env["CARGO"]).resolve().with_name("rustc"))
        if installed() and Path(env["CARGO"]) == ROOT / "bin/cargo":
            lib = str(ROOT / "lib")
            paths = env.get("LD_LIBRARY_PATH", "").split(os.pathsep)
            env["LD_LIBRARY_PATH"] = os.pathsep.join([lib, *(p for p in paths if p and p != lib)])
    compiler = env.get("RUSTC") or "rustc"
    env["RUSTC"] = compiler
    vv = output(compiler, "-vV", env=env)
    host = next((line[6:] for line in vv.splitlines() if line.startswith("host: ")), "")
    backend = Path(env.get("RUSTLE_BACKEND", ROOT / "crates/backend/target/debug/librustc_codegen_rustle.so")).resolve()
    driver = Path(env.get("RUSTLE_DRIVER", ROOT / "bin/rustle-driver")).resolve()
    if doctor:
        print(vv)
        if not env.get("CI"):
            print("sysroot:", output(compiler, "--print", "sysroot", env=env))
        print("target:", TARGET)
        print("cargo:", output(env.get("CARGO", "cargo"), "-V"), flush=True)
    if host != TARGET:
        raise Error(f"unsupported host {host}")
    if bridge:
        if "(ohm-" not in vv:
            raise Error("RUSTLE_OHM_MIR requires an Ohm compiler")
        print("rustle: using the experimental single-bin Ohm MIR text bridge", file=sys.stderr)
        backend = Path(BRIDGE)
    else:
        if not backend.is_file():
            raise Error("backend not built; build crates/backend or set RUSTLE_BACKEND")
        with backend.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as blob:
            if blob.find(MARKER + vv.encode() + b"\n\0") < 0:
                raise Error("backend/compiler mismatch; rebuild with this rustc and matching rustc-dev")
    if not driver.is_file() or not os.access(driver, os.X_OK):
        raise Error("RUSTLE_DRIVER must be an executable file")
    if driver == (ROOT / "bin/rustle-driver").resolve():
        env["RUSTLE_BUILTIN_DRIVER"] = "1"
    else:
        env.pop("RUSTLE_BUILTIN_DRIVER", None)
    env.update(RUSTLE_BACKEND=str(backend), RUSTLE_DRIVER=str(driver))
    key = hashlib.sha256(file_identity(backend))
    if bridge:
        env.pop("RUSTLE_OHM_HOST_WRAPPER", None)
        env.pop("RUSTLE_OHM_HOST_SPEC", None)
        if env.get("RUSTLE_OHM_HOST_TOOLCHAIN"):
            helper = str(ROOT / "bin/rustle-ohm-host")
            spec = output(helper, "--probe", env=env)
            key.update(spec.encode())
            env.update(RUSTLE_OHM_HOST_WRAPPER=helper, RUSTLE_OHM_HOST_SPEC=spec)
            for name, default in (("CC", "gcc"), ("CXX", "g++"), ("AR", "gcc-ar"),
                                  ("RANLIB", "gcc-ranlib"), ("NM", "gcc-nm")):
                env.setdefault(name, default)
    key.update(vv.encode())
    key.update(output(env.get("CARGO", "cargo"), "-V", env=env).encode())
    key.update(Path(__file__).read_bytes())
    key.update((ROOT / "bin/rustle-wrapper").read_bytes())
    key.update(driver.read_bytes())
    for path in sorted((ROOT / "rustle").glob("*.py")):
        key.update(path.read_bytes())
    if doctor:
        env.pop("RUSTLE_MIR_OUT", None)
    elif dump := env.get("RUSTLE_MIR_OUT"):
        # Cargo may invoke rustc from a workspace member directory.
        env["RUSTLE_MIR_OUT"] = str(Path(dump).absolute())
    for name in ("RUSTLE_TOOLCHAIN", "RUSTLE_ENGINE", "RUSTLE_MODE", "RUSTLE_RATTLE",
                 "RUSTLE_SOCKET", "RUSTLE_SYNC", "RUSTLE_PREWRITE", "RUSTLE_MIR_OUT",
                 "RUSTLE_EXTENDED", "RUSTLE_SHARE_GENERICS", "RUSTLE_HOSTED"):
        key.update(name.encode() + b"=" + env.get(name, "").encode() + b"\0")
    engine = env.get("RUSTLE_ENGINE", "rattle")
    if engine == "o3" and (bridge or not env.get("RUSTLE_BUILTIN_DRIVER")):
        raise Error("O3 requires the native CLI for Ohm and the built-in driver")
    if engine not in ("rattle", "verified", "baseline", "direct", "o3", "cranelift"):
        raise Error("unknown RUSTLE_ENGINE")
    if engine not in ("rattle", "direct", "cranelift") and env.get("RUSTLE_MODE") == "daemon":
        raise Error(f"{engine} only supports oneshot builds")
    if engine == "cranelift":
        configure_clif(env, key, compiler, vv, backend)
        if mixed:
            if only:
                raise Error("Cranelift-only mode cannot produce a Rustle entry binary")
            env["RUSTLE_HOSTED"] = mode
            if mode == "mixed-rattle":
                binary = shutil.which(env.get("RUSTLE_RATTLE", "rattle"))
                if not binary and "RUSTLE_RATTLE" not in env:
                    binary = shutil.which(str(ROOT / "target/tools/rattle"))
                if not binary:
                    raise Error("set RUSTLE_RATTLE to the rattle executable")
                env["RUSTLE_RATTLE"] = str(Path(binary).resolve())
                key.update(file_identity(Path(binary).resolve()))
        if only:
            key.update(b"rustle-clif-only-v1")
            print("rustle: Cranelift only, Quick disabled", file=sys.stderr)
            return key.hexdigest()[:20]
        adapter = shutil.which(env.get("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter"))
        if not adapter and "RUSTLE_MIR_ADAPTER" not in env:
            adapter = shutil.which(str(ROOT / "target/tools/rustle-mir-adapter"))
        if not adapter:
            raise Error("set RUSTLE_MIR_ADAPTER to the rustle-mir-adapter executable")
        env["RUSTLE_MIR_ADAPTER"] = str(Path(adapter).resolve())
        key.update(file_identity(Path(adapter).resolve()))
        return key.hexdigest()[:20]
    variable, default = {
        "rattle": ("RUSTLE_RATTLE", "rattle"),
        "direct": ("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter"),
        "o3": ("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter"),
    }.get(engine, ("RUSTLE_VERIFIED", "verified"))
    if env.get("RUSTLE_HOSTED") in ("1", "auto"):
        for var, name in (("RUSTLE_RATTLE", "rattle"), ("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter")):
            if binary := shutil.which(env.get(var, name)):
                env[var] = str(Path(binary).resolve())
                key.update(file_identity(Path(binary).resolve()))
            else:
                env.pop(var, None)
                if var == "RUSTLE_MIR_ADAPTER":
                    print("rustle: no direct adapter installed, hosted code uses LLVM only", file=sys.stderr)
        return key.hexdigest()[:20]
    path = shutil.which(env.get(variable, default))
    if not path:
        raise Error(f"set {variable} to the {default} executable")
    env[variable] = str(Path(path).resolve())
    key.update(file_identity(Path(path).resolve()))
    if doctor:
        print(default, "sha256:", sha256(Path(path)))
        print("backend sha256:", sha256(backend), flush=True)
    return key.hexdigest()[:20]


def probe(env):
    import subprocess
    import tempfile

    compiler = env.get("RUSTC") or "rustc"
    cmd = [compiler, "--target", TARGET, "-Cpanic=abort"]
    if env.get("RUSTLE_OHM_MIR") == "1":
        cmd.insert(0, BRIDGE)
        print("Ohm text bridge selected (no plugin)", flush=True)
    else:
        cmd += ["-Zcodegen-backend=" + env["RUSTLE_BACKEND"], "-Zalways-encode-mir"]
        subprocess.run([*cmd, "--print", "target-cpus"],
                       env=env, check=True, stdout=subprocess.DEVNULL)
        print("backend load: ok", flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "probe"
        source = b"""#![no_std]
#![no_main]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! { loop {} }
pub fn entry() -> u8 { 42 }
"""
        if env.get("RUSTLE_ENGINE") == "cranelift":
            source = b"fn main() { std::process::exit(42); }"
            cmd.append("-Clinker=gcc")
            if not ARM_HOST:
                cmd.append("-Clinker-features=-lld")
            cmd.append("-Clink-arg=-fuse-ld=bfd")
            if env.get("RUSTLE_SYSROOT"):
                cmd += ["--sysroot", env["RUSTLE_SYSROOT"]]
        path = Path(tmp) / "probe.rs"
        path.write_bytes(source)
        subprocess.run([*cmd, "--crate-name", "probe", "--crate-type", "bin", path, "-o", exe],
                       env=env, check=True)
        if not exe.read_bytes().startswith(b"\x7fELF"):
            raise Error("probe output is not ELF")
        print("ELF generation: ok", flush=True)
        if subprocess.run([exe], timeout=5).returncode != 42:
            raise Error("unexpected exit code from Rustle probe")
        print("ELF execution: ok (42)")


def independent_members(members):
    # Unknown external edges can change workspace feature unification.
    names = {p["name"] for p in members if "name" in p}
    paths = {Path(p["manifest_path"]).parent: p["name"] for p in members if p.get("manifest_path")}
    for p in members:
        if "dependencies" not in p:
            return set()
        for dep in p["dependencies"]:
            if not dep.get("path") or Path(dep["path"]) not in paths:
                return set()
            names.discard(p["name"])
            names.discard(paths[Path(dep["path"])])
    return names


def enabled_bin(flags, package, target):
    required = target.get("required-features", [])
    if not required:
        return True
    features = package.get("features", {})
    enabled = set(features if "--all-features" in flags else ())
    if "--no-default-features" not in flags:
        enabled.add("default")
    args = iter(flags)
    for arg in args:
        if short := re.fullmatch(r"-[qvr]*F(.*)", arg):
            value = short[1].removeprefix("=") if short[1] else next(args, "")
        elif arg == "--features":
            value = next(args, "")
        elif arg.startswith("--features="):
            value = arg.partition("=")[2]
        else:
            continue
        for item in re.split("[, ]", value):
            enabled.update((item, item.removeprefix(package["name"] + "/")))
    optional = {d.get("rename") or d["name"] for d in package.get("dependencies", []) if d.get("optional")}
    dependencies, weak = set(), set()
    pending = list(enabled)
    while pending:
        name = pending.pop()
        edges = features.get(name, [])
        if name.startswith("dep:"):
            dependencies.add(name[4:])
        elif "/" in name:
            dep, feature = name.split("/", 1)
            if dep.endswith("?"):
                weak.add((dep[:-1], feature))
            else:
                dependencies.add(dep)
                if dep in optional and dep in features:
                    edges = [*edges, dep]
        for edge in edges:
            if edge not in enabled:
                enabled.add(edge)
                pending.append(edge)
    enabled.update(f"{dep}/{feature}" for dep, feature in weak if dep in dependencies)
    return enabled.issuperset(required)


def bare_project(metadata, flags, *, running=False):
    return classify_bare(metadata, flags, running=running)[0]


def unit_graph(action, flags, env):
    import json

    # Cargo applies target cfg, dependency kinds, renames and workspace
    # feature unification. Its unit graph does not execute build scripts.
    cargo = env.get("CARGO") or "cargo"
    graph = json.loads(output(cargo, action, "-Zunstable-options", "--unit-graph",
                              *(f for f in flags if f not in ("--unit-graph", "--run", "--run-tests")), env=env))
    if graph.get("version") != 1:
        raise Error("unsupported Cargo unit graph version")
    return graph


def selection_graph_flags(flags):
    # Keep nextest profiles, test filters and fix permissions out of probes.
    args = iter(flags)
    for arg in args:
        key, inline, _ = arg.partition("=")
        short = re.fullmatch(r"-[qvr]*[pZF](.*)", arg)
        if short or key in ("--package", "--exclude", "--manifest-path", "--target",
                            "--features", "--config", "--bin", "--example", "--test", "--bench"):
            yield arg
            if not inline and (not short or not short[1]):
                value = next(args, None)
                if value is None:
                    raise Error("missing argument to " + key)
                yield value
        elif key in ("--offline", "--frozen", "--locked", "--workspace", "--all",
                     "--all-features", "--no-default-features", "--lib", "--bins",
                     "--examples", "--tests", "--benches", "--all-targets"):
            yield arg


def package_list(arg):
    return arg == "--list" or bool(re.fullmatch(r"-[qv]*l[qvl]*", arg))


def verifies_package(flags):
    # File lists and unverified archives need no dependency graph.
    for index, arg in enumerate(flags):
        if arg == "--no-verify" or package_list(arg):
            return False
        if ((arg == "--package" or re.fullmatch(r"-[qvr]*p", arg))
                and (index + 1 == len(flags) or flags[index + 1].startswith("-"))):
            return False
    return True


def bench_manifest(package):
    import tomllib
    try:
        return tomllib.loads(Path(package["manifest_path"]).read_text(encoding="utf-8-sig"))
    except (KeyError, OSError, UnicodeError, tomllib.TOMLDecodeError):
        return None  # Keep unknown manifests conservative.


def bench_enabled(target, data):
    if data is None:
        return True
    kind = target["kind"][0]
    if kind == "custom-build":
        return False
    if kind in ("bin", "test", "bench", "example"):
        entry = next((v for v in data.get(kind, ()) if v.get("name") == target["name"]), {})
    else:
        entry = data.get("lib", {})
    return entry.get("bench", kind not in ("test", "example"))


def workspace_platforms(action, flags, env, metadata, targets):
    configured = bool(targets)
    overrides = {}
    for package in metadata.get("packages", ()):
        path = package.get("manifest_path")
        if path:
            selected = member_target(target_manifest(Path(path)) or {}, configured)
            if selected:
                overrides[package["id"]] = selected
    if not overrides:
        return []

    groups, complex_selection, _, _ = member_options(flags, metadata)
    members = metadata["packages"]
    # A target pattern cannot change the platform when all matched
    # members share it. Keep ambiguous package selectors for Cargo.
    known = all(not selector_needs_graph(spec, members) or any(name_match(spec, p["name"]) for p in members)
                for spec in groups["--package"] | groups["--exclude"])
    if {"--workspace", "--all"} & set(flags):
        selected = [p for p in members if not any(name_match(s, p["name"]) for s in groups["--exclude"])]
    elif groups["--package"]:
        selected = [p for p in members if any(name_match(s, p["name"]) for s in groups["--package"])]
    else:
        selected = [p for p in members if p["id"] in metadata["workspace_default_members"]]
    # Cargo reports the test and doctest settings but not the bench setting.
    tests, doctests, benches = "--tests" in flags, "--doc" in flags, "--benches" in flags
    names = {kind: groups["--" + kind] for kind in ("bin", "example", "test", "bench")}
    for kind in ("bin", "example"):
        if "--" + kind + "s" in flags:
            names[kind] = {"*"}

    explicit = tests or doctests or benches or any(names.values()) or "--lib" in flags
    defaults = not explicit and "--all-targets" not in flags
    default_test = defaults and action == "test"
    if default_test:
        tests = True
        names["example"] = {"*"}
    elif defaults and action == "bench":
        benches = True

    filter_features = action in ("build", "check", "test", "bench", "doc", "fix", "clippy", "nextest")
    isolated = independent_members(members) if filter_features else set()
    restrict = (explicit or tests or benches) and "--all-targets" not in flags

    def matches(package, target, data):
        if target["kind"][0] == "custom-build" or (
                package["name"] in isolated and not enabled_bin(flags, package, target)):
            return False
        if not restrict:
            return True
        if benches and bench_enabled(target, data):
            return True
        if (tests and target.get("test", True)) or (default_test and target.get("doctest", True)):
            return True
        # Explicit --doc also includes doctest=false libraries.
        if doctests and {"lib", "rlib", "proc-macro"}.intersection(target["kind"]):
            return True
        kind = target["kind"][0]
        if (kind == "test" and tests) or (kind == "bench" and benches):
            return False
        if kind in names:
            return any(name_match(spec, target["name"]) is not False for spec in names[kind])
        return "--lib" in flags

    def selected_target(package):
        data = bench_manifest(package) if benches else None
        return "targets" not in package or any(matches(package, t, data) for t in package["targets"])

    if restrict or isolated:
        selected = list(filter(selected_target, selected))
    platforms = set()
    for package in selected:
        if package["id"] in overrides:
            platforms.add(overrides[package["id"]])
        else:
            platforms.update(targets or [TARGET])
    if complex_selection and not (known and (len(selected) == 1 or len(platforms) == 1)):
        # Use Cargo's package spec and glob resolution. The pinned Cargo
        # cannot run the run subcommand with --unit-graph.
        check_inline_configs(flags)
        if action == "watch":
            action = "test" if "--run-tests" in flags else "build"
        if action in ("nextest", "fix", "clippy", "package"):
            flags = selection_graph_flags(flags)
            action = {"nextest": "test", "package": "build"}.get(action, "check")
        graph = unit_graph("build" if action == "run" else action, flags, env)
        return sorted({graph["units"][i]["platform"] or TARGET for i in graph["roots"]})
    return sorted(platforms)


def build_roots(flags, env, *, harness=None):
    if harness:
        check_inline_configs(flags)
    graph = unit_graph(harness or "build", flags, env)
    # A non-root binary or FFI library can be a -Zbindeps artifact.
    selected = set(graph["roots"])
    host_units = any(
        unit["target"]["kind"][0] in ("custom-build", "proc-macro")
        or (i not in selected and (unit["target"]["kind"][0] in ("staticlib", "cdylib")
            or (unit["target"]["kind"][0] == "bin"
                and not bare_root([unit["target"]["src_path"]], build_script=False))))
        for i, unit in enumerate(graph["units"])
    )
    if harness:
        # CARGO_BIN_EXE_* binaries can be dependencies of the test roots.
        roots = [unit for unit in graph["units"] if unit["mode"] == "build"
                 and unit["target"]["kind"][0] in ("bin", "example")]
    else:
        roots = [graph["units"][i] for i in graph["roots"]]
    bare_artifact = any(i not in selected and unit["mode"] == "build"
                        and unit["target"]["kind"][0] == "bin" and bare_executable(unit["target"], False)
                        for i, unit in enumerate(graph["units"]))
    return roots, host_units, bare_artifact


HARNESS_FLAGS = ("--all-targets", "--test", "--tests", "--bench", "--benches")


def path_member(spec, members):
    # Match only a URL already present in metadata, without decoding paths.
    source, _, fragment = spec.removeprefix("path+").partition("#")
    if not source.startswith("file://"):
        return None
    for p in members:
        if p.get("id", "").partition("#")[0] != "path+" + source:
            continue
        name = p["name"]
        if fragment == name or fragment.startswith((name + "@", name + ":")):
            return fragment
        # Cargo uses the final URL segment as the implicit package name.
        if source.rsplit("/", 1)[-1] == name:
            return name + "@" + fragment if fragment else name
        return spec
    return None


def selector_needs_graph(spec, members):
    if path_member(spec, members) is not None:
        return False
    if any(c in spec for c in "#/*?["):
        return True
    if match := re.match(r"([^@:]+)[@:]", spec):
        return not any(p["name"] == match[1] and p.get("version") for p in members)
    return False


def selection_options(flags, harness=None):
    complex_selection = glob = False
    groups = {key: set() for key in ("--package", "--exclude", "--bin", "--example", "--test", "--bench")}
    args = iter(flags)
    for arg in args:
        if short := re.fullmatch(r"-[qvr]*p(.*)", arg):
            key, inline, value = "--package", short[1], short[1].removeprefix("=")
        else:
            key, inline, value = arg.partition("=")
        if key in HARNESS_FLAGS:
            harness = harness or "build"
        if key not in groups:
            continue
        if not inline:
            value = next(args, None)
            if value is None:
                raise Error("missing argument to " + key)
        glob |= any(c in value for c in "*?[")
        complex_selection |= glob or any(c in value for c in "@:#/")
        groups[key].add(value)
    return groups, complex_selection, glob, harness


def member_options(flags, metadata, harness=None):
    groups, complex_selection, glob, harness = selection_options(flags, harness)
    # Cargo permits omitting build metadata but requires an exact pre-release tag.
    if complex_selection:
        names = {}
        for package in metadata["packages"]:
            name = package["name"]
            if "id" in package:
                names[package["id"]] = name
            if version := package.get("version"):
                release = version.partition("+")[0]
                versions = {version, release}
                if "-" not in release:
                    versions.update((release.split(".")[0], release.rsplit(".", 1)[0]))
                for spec in versions:
                    names[f"{name}@{spec}"] = names[f"{name}:{spec}"] = name
        for key in ("--package", "--exclude"):
            values = (path_member(value, metadata["packages"]) or value for value in groups[key])
            groups[key] = {names.get(value, value) for value in values}
        # Leave unmatched versions for Cargo's own package diagnostics.
        complex_selection = any(selector_needs_graph(value, metadata["packages"])
                                for values in groups.values() for value in values)
    return groups, complex_selection, glob, harness


def may_build_artifact(members, selected, *, external=True):
    # metadata --no-deps gives us local workspace edges, but not the
    # transitive dependencies of packages outside this workspace.
    packages = {str(Path(p["manifest_path"]).parent): p for p in members if p.get("manifest_path")}
    pending = [p for p in members if selected(p)]
    seen = set()
    while pending:
        package = pending.pop()
        if package["name"] in seen:
            continue
        seen.add(package["name"])
        for dep in package.get("dependencies", ()):
            if dep.get("artifact") is not None:
                return True
            if dep.get("path") in packages:
                pending.append(packages[dep["path"]])
            elif external:
                return True
    return False


def name_match(spec, name):
    # Leave recursive wildcards and package URLs to Cargo.
    if any(c in spec for c in "/#:@\\") or "**" in spec:
        return None
    if not any(c in spec for c in "*?["):
        return spec == name
    from fnmatch import fnmatchcase
    return fnmatchcase(name, spec)


def bare_executable(target, build_script):
    # A library example may contain #![no_main] without an executable entry.
    return "bin" in target.get("crate_types", ["bin"]) and bare_root([target["src_path"]], build_script=build_script)


def classify_bare(metadata, flags, *, running=False, env=None, harness=None, config_bindeps=False):
    groups, complex_selection, glob, harness = member_options(flags, metadata, harness)
    workspace = bool({"--workspace", "--all"} & set(flags))
    resolved = host_units = None

    def selected(package):
        if resolved is not None:
            return any(unit["pkg_id"] == package["id"] for unit in resolved)
        if workspace:
            return not any(name_match(spec, package["name"]) for spec in groups["--exclude"])
        if groups["--package"]:
            for spec in groups["--package"]:
                matched = name_match(spec, package["name"])
                if matched or (matched is None and selector_needs_graph(spec, metadata["packages"])):
                    return True
            return False
        return package["id"] in metadata["workspace_default_members"]

    bins, examples = groups["--bin"], groups["--example"]
    include_dev = bool(examples) or "--examples" in flags
    hosted = bool(harness) or "--lib" in flags
    defaults = not bins and not examples and "--bins" not in flags and "--examples" not in flags and not hosted

    # A package outside --no-deps metadata can itself require a binary.
    setting = (env if env is not None else os.environ).get("CARGO_UNSTABLE_BINDEPS")
    for config in option_values(flags, "--config"):
        name, _, value = config.partition("=")
        if "".join(name.split()) == "unstable.bindeps":
            setting = value.strip()
    bindeps = manifest_opt_in(flags, "bindeps") or (config_bindeps if setting is None else setting == "true")
    declared = bindeps or any(d.get("artifact") for p in metadata["packages"] for d in p.get("dependencies", ()))
    scan_all = declared and may_build_artifact(metadata["packages"], selected, external=bindeps)
    # Explicit unit tests and doctests have no CARGO_BIN_EXE_* dependencies.
    # Integration tests, benches and binary artifact edges still need Cargo.
    direct = bins or examples or any(f in ("--lib", "--doc", "--bins", "--examples") for f in flags)
    filtered = any(flag.partition("=")[0] in HARNESS_FLAGS for flag in flags)
    if harness and direct and not scan_all and not filtered:
        return False, False
    # test and bench compile binary unit tests in test mode. Only
    # integration tests, benchmarks and artifacts pull in regular binaries.
    # Aggregate selectors supersede names for their own kind only.
    all_targets = "--all-targets" in flags
    test_defaults = all_targets or "--tests" in flags or (harness == "test" and not direct and not filtered)
    bench_defaults = all_targets or "--benches" in flags or (harness == "bench" and not direct and not filtered)
    bare_artifact = False

    def integration(target, data):
        kind = target["kind"][0]
        if kind not in ("test", "bench"):
            return False
        if (test_defaults and target.get("test", True)) or (bench_defaults and bench_enabled(target, data)):
            return True
        if (kind == "test" and test_defaults) or (kind == "bench" and bench_defaults):
            return False
        return any(name_match(spec, target["name"]) is not False for spec in groups["--" + kind])

    def candidate(target, needs_bins):
        kind = target["kind"][0]
        if kind == "bin":
            if needs_bins:
                return True
            if harness and harness != "build":
                return False
            aggregate, names = defaults or "--bins" in flags or all_targets, bins
        elif kind == "example":
            # Only unfiltered cargo test implicitly builds ordinary
            # examples. Explicit test/bench examples are harnesses.
            if harness in ("test", "bench"):
                return harness == "test" and not direct and not filtered
            aggregate, names = all_targets or "--examples" in flags, examples
        else:
            return False
        return aggregate or any(name_match(spec, target.get("name", "")) is not False for spec in names)

    # Run must still consider disabled binaries for ambiguity diagnostics.
    isolated = set() if running or scan_all else independent_members(metadata["packages"])

    def possible():
        for p in metadata["packages"]:
            if not (scan_all or selected(p)):
                continue
            # CARGO_BIN_EXE_* is local to the integration test's package.
            # Binary artifacts can still cross that boundary via bindeps.
            data = bench_manifest(p) if bench_defaults and not scan_all else None
            targets = [t for t in p["targets"] if p.get("name") not in isolated or enabled_bin(flags, p, t)]
            needs_bins = scan_all or (harness and any(integration(t, data) for t in targets))
            if any(candidate(t, needs_bins) and bare_executable(t, False) for t in targets):
                return True
        return False

    if complex_selection or harness or scan_all:
        if (running and glob) or not metadata.get("workspace_root"):
            return False, False
        # Cargo omits external artifact packages from --no-deps metadata.
        if not (scan_all or possible()):
            return False, False
        resolved, host_units, bare_artifact = build_roots(flags, env if env is not None else os.environ, harness=harness)
    members = [p for p in metadata.get("packages", []) if selected(p)]
    # A run uses its own default-run and ambiguity rules even when
    # Cargo resolved the package IDs in a build graph.
    if running:
        resolved = None
    choices = [p["default_run"] for p in members if p.get("default_run")] if running and defaults else []
    if len(choices) > 1:
        return False, False
    roots = resolved
    found = needs_hosted = run_seen = has_dependencies = False
    for p in members:
        build_script = any(t["kind"][0] == "custom-build" for t in p["targets"])
        member_selected = False
        for target in p["targets"]:
            if target["kind"][0] == "bin":
                if choices and target.get("name") != choices[0]:
                    continue
                named, aggregate = target.get("name") in bins, defaults or "--bins" in flags
            elif target["kind"][0] == "example":
                named, aggregate = target.get("name") in examples, "--examples" in flags
            else:
                continue
            if resolved is None and not named and not aggregate:
                continue
            if resolved is not None or (not named and not running):
                # Workspace-wide unification also includes unselected members.
                required = target.get("required-features", [])
                need_graph = (p.get("name") not in isolated and len(metadata["packages"]) > 1 and bool(required)) or any(
                    "/" in f for f in required)
                if resolved is None and not need_graph:
                    active = enabled_bin(flags, p, target)
                else:
                    if roots is None:
                        if not possible():
                            return False, False
                        roots, host_units, bare_artifact = build_roots(flags, env if env is not None else os.environ)
                    active = any(unit["pkg_id"] == p["id"] and all(
                        unit["target"][k] == target[k] for k in ("kind", "name", "src_path"))
                        for unit in roots)
                if not active:
                    continue
            if running:
                if run_seen:
                    return False, False
                run_seen = True
            if not bare_executable(target, build_script):
                hosted = True
                continue
            member_selected = True
        hosted |= defaults and not running and not member_selected
        # Cargo builds FFI-only libraries by default, but skips them when
        # building an explicit binary. A multi-output library can list rlib last.
        # Build scripts and procedural macros also require hosted codegen.
        needs_hosted |= member_selected and (build_script or any(
            kind in ("lib", "rlib", "dylib", "proc-macro") or
            (defaults and not running and kind in ("cdylib", "staticlib"))
            for t in p["targets"] for kind in t["kind"]))
        has_dependencies |= member_selected and any(
            include_dev or dep.get("kind") != "dev" for dep in p.get("dependencies", []))
        found |= member_selected
    if has_dependencies and not (hosted or needs_hosted):
        if host_units is None:
            check_inline_configs(flags)
            _, host_units, bare_artifact = build_roots(flags, env if env is not None else os.environ)
        needs_hosted = host_units
    return found and not hosted, (found and (hosted or needs_hosted)) or (not found and bare_artifact)


def profile_inputs(env, metadata, targets=()):
    # Global flags override every target. Resolve Cargo's build fallback
    # separately for each target in a multi-target watch.
    if "CARGO_ENCODED_RUSTFLAGS" in env:
        groups = [env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f")]
    elif "RUSTFLAGS" in env:
        groups = [env["RUSTFLAGS"].split(" ")]
    else:
        groups = []
        for target in targets or [TARGET]:
            if target == "host-tuple":
                target = TARGET
            key = "CARGO_TARGET_" + target.upper().replace("-", "_") + "_RUSTFLAGS"
            groups.append(env.get(key, env.get("CARGO_BUILD_RUSTFLAGS", "")).split(" "))
    # Relative paths are resolved from each Cargo package directory.
    paths = set()
    for group in groups:
        for path in profile_args(filter(None, group)):
            if path.is_absolute():
                paths.add(path)
            else:
                paths.update(Path(p["manifest_path"]).parent / path for p in metadata["packages"])
    return paths


def profile_args(flags):
    flags = iter(flags)
    for arg in flags:
        option = codegen_arg(arg)
        if option is None:
            continue
        key, _, value = (option or next(flags, "")).partition("=")
        if value and key.replace("_", "-") in ("profile-use", "profile-sample-use"):
            yield Path(value)


def input_stamp(path, *, follow_symlinks=True):
    try:
        st = path.stat(follow_symlinks=follow_symlinks)
        return (st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size)
    except (OSError, ValueError):
        return None


def profile_stamp(path):
    # The persisted registry format is shared with the native CLI.
    try:
        st = path.stat()
        return [st.st_dev, st.st_ino, *divmod(st.st_mtime_ns, 1_000_000_000)]
    except (OSError, ValueError):
        return None


def profile_directory(out, workspace):
    import hashlib

    key = hashlib.sha256(os.fsencode(workspace) + b"\0" + os.fsencode(out)).hexdigest()
    return Path(out) / ".rustle-profiles" / key


def remember_profiles(flags, env):
    # Record only final target arguments after Cargo applied its cfg and
    # config merges. Keep the index in the private target, even for warm builds.
    registry = env.get("RUSTLE_WATCH_PROFILES")
    package = env.get("CARGO_MANIFEST_DIR")
    if not registry or not package:
        return
    directory = Path(registry)
    inputs = {str(path.absolute()): profile_stamp(path) for path in profile_args(flags)}
    if not inputs and not directory.exists():
        return
    import hashlib
    import json
    import tempfile

    # Targets of the same package can finish in either order. Retire the
    # package-wide record when replacing it with per-target entries.
    key = hashlib.sha256(os.fsencode(package))
    if target := option(flags, "--target"):
        (directory / (key.hexdigest() + ".json")).unlink(missing_ok=True)
        key.update(b"\0" + os.fsencode(target))
    file = directory / (key.hexdigest() + ".json")
    if not inputs:
        file.unlink(missing_ok=True)
        return
    try:
        if json.loads(file.read_bytes()) == inputs:
            return
    except (OSError, ValueError):
        pass
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as tmp:
        json.dump(inputs, tmp)
    Path(tmp.name).replace(file)


class ProfileRegistry:
    def __init__(self, directory):
        self.directory = Path(directory) if directory else None
        self.stamp = None
        self.inputs = {}
        self.generation = 0
        self.poll()

    def poll(self):
        if self.directory is None:
            return 0
        # Concurrent publishers can share one directory timestamp tick.
        # Compare the identities of the atomically replaced records.
        stamp = {file: profile_stamp(file) for file in self.directory.glob("*.json")}
        if self.stamp != stamp:
            self.stamp = stamp
            inputs = {}
            import json

            for file in stamp:
                try:
                    data = json.loads(file.read_bytes())
                except (OSError, ValueError):
                    continue
                if isinstance(data, dict):
                    inputs.update(data)
            self.inputs = {name: self.inputs.get(name, old) for name, old in inputs.items()}
        current = {name: profile_stamp(Path(name)) for name in self.inputs}
        if current != self.inputs:
            self.inputs = current
            self.generation += 1
        return self.generation


def clippy_query(flags):
    # Never forward build options such as --fix to an informational command.
    # The caller already split off rustc/lint arguments following --.
    for index, flag in enumerate(flags):
        if flag in ("-h", "--help", "-V", "--version"):
            return [flag]
        if flag == "--explain" and index + 1 < len(flags) and not flags[index + 1].startswith("-"):
            return [flag, flags[index + 1]]
    return []


def clippy_tools(env, key):
    import hashlib
    import subprocess

    # rustup which can return the registered bundle's bin/rustc symlink.
    # Find both tools beside the actual compiler, never in the proxy dir.
    compiler = Path(env["RUSTLE_REAL_RUSTC"]).resolve()
    frontend = compiler.with_name("cargo-clippy")
    driver = compiler.with_name("clippy-driver")
    stamp = hashlib.sha256(key.encode())
    # Check a clean host's manifest before executing either binary. Do
    # not fall back to a rustup proxy or an LLVM-linked distribution tool.
    if installed() or "RUSTLE_RUSTC_PROXY" not in env:
        import json
        manifest = compiler.parents[1] / "lib/rustlib/rustle-clippy.json"
        if not manifest.is_file() or manifest.is_symlink():
            raise Error("this Rustle host does not ship a matching Clippy driver")
        expected = json.loads(manifest.read_text())
        if any(not tool.is_file() or tool.is_symlink() for tool in (compiler, frontend, driver)) or (
                expected != {tool.name: sha256(tool) for tool in (compiler, frontend, driver)}):
            raise Error("staged Clippy tool digest mismatch")
    for tool in (frontend, driver):
        if not tool.is_file() or not os.access(tool, os.X_OK) or tool.is_symlink():
            raise Error("install the clippy component for the selected nightly compiler")
        stamp.update(file_identity(tool))
    backend = "-Zcodegen-backend=" + env["RUSTLE_CLIF_BACKEND"]

    def version(*cmd):
        return subprocess.check_output([*cmd, backend, "-vV"], env=env, text=True,
                                       stderr=subprocess.PIPE, timeout=30).strip()

    try:
        probe = version(driver, "--rustc")
        if probe != version(compiler) or not clif_version_line(probe):
            raise Error("Clippy driver and compiler versions differ")
    except (OSError, subprocess.SubprocessError) as exc:
        raise Error("Clippy driver cannot use the selected Cranelift backend") from exc
    env["RUSTLE_CLIPPY_DRIVER"] = str(driver)
    return str(frontend), stamp.hexdigest()[:20]


def target_directory(flags):
    # This option is removed before Cargo can validate its argument.
    for index, flag in enumerate(flags):
        if flag == "--target-dir" and index + 1 < len(flags):
            value = flags[index + 1]
            if value.startswith("-") and value != "-":
                raise Error("missing argument to --target-dir")
    directories = list(option_values(flags, "--target-dir"))
    if len(directories) > 1:
        raise Error("--target-dir cannot be used multiple times")
    return (directories[0] or ".") if directories else None


def alias_command(words):
    args = iter(enumerate(words))
    for index, word in args:
        if word in ("--locked", "--offline", "--frozen", "--quiet", "-q", "--verbose") or re.fullmatch("-v+", word):
            continue
        # A clustered -Z consumes the next word only without an attached value.
        unstable = re.match(r"-(?:q|v*)Z", word)
        if word in ("--color", "--config") or (unstable and unstable.end() == len(word)):
            _, value = next(args, (None, "-"))
            if value.startswith("-"):
                raise Error("missing Cargo alias option value")
            if word != "--color":
                continue
        elif word.startswith("--color="):
            value = word.partition("=")[2]
        elif word.startswith("--config=") or unstable:
            continue
        else:
            return index
        if value not in ("always", "never", "auto"):
            raise Error("invalid --color in Cargo alias")
    raise Error("missing Cargo alias command")


def alias_name(name):
    return re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_][A-Za-z0-9_-]*)*", name)


def has_cargo_config(directory):
    cwd = Path(directory).resolve() if directory else Path.cwd()
    # As in the native launcher, defer a missing -C directory to chdir.
    if directory and not cwd.is_dir():
        return False
    home = cwd / os.environ["CARGO_HOME"] if os.environ.get("CARGO_HOME") else Path.home() / ".cargo"
    dirs = [home, *(parent / ".cargo" for parent in (cwd, *cwd.parents))]
    return any((d / "config").is_file() or (d / "config.toml").is_file() for d in dirs)


def build_alias(name, directory):
    # Alias discovery precedes explicit --config overrides, which are
    # validated by the normal build path.
    import json
    import subprocess

    cargo = os.environ.get("CARGO") or "cargo"
    seen = set()
    flags = []
    while True:
        if len(seen) >= 8 or name in seen:
            raise CargoUsageError("recursive or excessive Cargo alias expansion")
        seen.add(name)
        if not alias_name(name) or name in (
                "add", "remove", "new", "init", "update", "clean", "install", "uninstall",
                "fix", "publish", "package", "rustc", "rustdoc", "clippy", "nextest", "rustle",
                "config", "metadata", "tree", "vendor", "fetch", "report", "watch"):
            raise Error("unsupported Rustle command or alias")
        short = name in ("b", "c", "d", "r", "t", "rm")
        default = short and (name != "rm" or len(seen) == 1)
        # Cargo includes environment overrides only in exact-key queries.
        from_env = short and "CARGO_ALIAS_" + name.upper() in os.environ
        if default and not from_env and not has_cargo_config(directory):
            return [name, *flags]
        # Make an absent alias table distinguishable from a config error.
        # The empty name cannot match a command and never reaches the build.
        marker = ['--config=alias.""=""'] if name.endswith(".rs") or (short and not from_env) else []
        # Dots in a key would be interpreted as nested tables by config get.
        key = "alias" if marker or "." in name else "alias." + name
        try:
            result = subprocess.run([cargo, *marker, "config", "get", "-Zunstable-options", "--offline",
                                     "--format=json", key], capture_output=True, cwd=directory)
        except OSError as exc:
            if directory and not Path(directory).is_dir():
                raise CargoUsageError("could not change to requested directory") from exc
            raise
        if result.returncode:
            if short:
                raise Error("could not determine Cargo alias override")
            raise Error("unsupported Rustle command or alias")
        aliases = json.loads(result.stdout).get("alias")
        if not isinstance(aliases, dict):
            raise Error("invalid Cargo alias table")
        if from_env and name not in aliases:
            raise Error("could not determine Cargo alias override")
        # Only an absent top-level alias can be an implicit script.
        if name not in aliases:
            if default:
                return [name, *flags]
            if len(seen) == 1 and name.endswith(".rs"):
                return ["run", "--manifest-path=" + name, "--"]
            raise Error("unsupported Rustle command or alias")
        value = aliases[name]
        if isinstance(value, str):
            value = value.split()
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise Error("invalid Cargo alias")
        index = alias_command(value)
        name = value[index]
        # Keep outer alias arguments, but never leak its Cargo prefix into
        # a nested command's application or test arguments.
        flags = value[index + 1:] + flags
        if name in ("build", "check", "doc", "test", "run", "bench", "rustc", "rustdoc", "clippy"):
            return [name, *value[:index], *flags]


def cargo_globals(args, *, changed=None):
    # Leave application and compiler arguments after the subcommand intact.
    flags = enumerate(args)
    for index, arg in flags:
        # Expand only outer short options. Keep -C paths and -Z values intact.
        if match := re.fullmatch(r"-(q|v+)([CZ].*)", arg, re.DOTALL):
            args[index:index + 1] = ["-" + match[1], "-" + match[2]]
            continue
        if arg in ("--quiet", "-q", "--verbose", "--offline", "--frozen", "--locked"):
            continue
        if arg in ("--color", "--config", "-Z"):
            if next(flags, (None, "-"))[1].startswith("-"):
                if changed and arg == "-Z":
                    raise Error("missing value for -Z")
                return
            continue
        if arg.startswith("-C"):
            if changed:
                raise Error("duplicate -C option")
            directory = arg[2:].removeprefix("=")
            if arg == "-C":
                directory = next(flags, (None, ""))[1]
                if directory.startswith("-") and directory != "-":
                    directory = ""
            if not directory:
                raise Error("missing value for -C")
            del args[index:index + (2 if arg == "-C" else 1)]
            if not args:
                raise CargoUsageError("Cargo -C requires -Zunstable-options")
            cargo_globals(args, changed=directory)
            return directory
        if arg.startswith(("--config=", "--color=", "-Z")) or re.fullmatch(r"-v+", arg):
            continue
        if arg in ("build", "check", "clippy", "doc", "run", "test", "bench", "rustc", "rustdoc", "fix", "install", "package",
                             "report", "watch", "metadata", "locate-project", "tree", "pkgid", "vendor",
                             "fetch", "generate-lockfile", "info", "config", "read-manifest",
                             "verify-project", "new", "init", "add", "remove", "update", "uninstall"):
            if index:
                # Built-ins resolve --config and -Z groups independently.
                # Aliases and external subcommands keep both.
                args.insert(0, args.pop(index))
                if arg not in ("watch", "clippy"):
                    inner, _ = split_arguments(arg, args[index + 1:])
                    config = any(flag.partition("=")[0] == "--config" for flag in inner)
                    unstable = any(re.match(r"-[qvr]*Z", flag) for flag in inner)
                    prefix = iter(args[1:index + 1])
                    kept = []
                    for flag in prefix:
                        if (config and flag == "--config") or (unstable and flag == "-Z"):
                            next(prefix)
                        elif not ((config and flag.startswith("--config=")) or (unstable and flag.startswith("-Z"))):
                            kept.append(flag)
                    args[1:index + 1] = kept
        elif index and arg == "nextest":
            pos = nextest_position(args[index + 1:])
            if pos is None:
                return
            # Translate only the outer Cargo verbosity, not nextest's own -v.
            end = index + 2 + pos
            routed = args[index:end]
            for flag in args[:index]:
                if flag in ("-q", "--quiet"):
                    routed.append("--cargo-quiet")
                elif flag == "--verbose" or flag.startswith("-v"):
                    routed.extend(["--cargo-verbose"] * (1 if flag == "--verbose" else len(flag) - 1))
                else:
                    routed.append(flag)
            args[:end] = routed
        elif not arg.startswith("-") and arg not in ("doctor", "daemon", "nextest", "help"):
            if changed and not manifest_opt_in(args[:index], "unstable-options"):
                raise CargoUsageError("Cargo -C requires -Zunstable-options before an alias")
            # Cargo checks the script opt-in for embedded manifests. Never
            # interpret the script's arguments as Cargo options.
            name = arg.rpartition("/")[2]
            if (arg.endswith(".rs") and not alias_name(arg)) or ("/" in arg and name and "." not in name):
                args[:index + 1] = ["run", *args[:index], "--manifest-path=" + arg, "--"]
                return
            args[index:index + 1] = build_alias(arg, changed)
            args.insert(0, args.pop(index))
            if args[0] == "clippy" and "--fix" in args[:args.index("--") if "--" in args else len(args)]:
                raise Error("use clippy --fix directly, outside a Cargo alias")
        return


def nextest_position(flags):
    # A global option's value can itself be a subcommand name.
    args = enumerate(flags)
    for index, arg in args:
        if arg == "--":
            return None
        if arg in ("-h", "--help", "-V", "--version"):
            return index
        if arg in ("--color", "--manifest-path", "--config-file", "--user-config-file",
                   "--tool-config-file", "--profile") or re.fullmatch(r"-v*P", arg):
            value = next(args, (None, None))[1]
            if value is None or (value != "-" and value.startswith("-")):
                return None
        elif not arg.startswith("-"):
            return index
    return None


def nextest_command(flags):
    pos = nextest_position(flags)
    return flags[pos] if pos is not None else None


def run_argument_start(args, *, compiler=False):
    # The first positional starts trailing application or compiler arguments.
    values = {"--bin", "--example", "--package", "--features", "--jobs", "--profile",
              "--manifest-path", "--target", "--target-dir", "--config", "--color", "--message-format"}
    if compiler:
        values.update(("--test", "--bench", "--print", "--crate-type", "--output-format"))
    flags = enumerate(args)
    for index, arg in flags:
        if arg == "-" or not arg.startswith("-"):
            return index
        if arg == "--target" and index + 1 < len(args) and args[index + 1].startswith("-"):
            continue
        if arg in values or re.fullmatch(r"-[qvr]*[mpFjZ]", arg):
            next(flags, None)
    return len(args)


def split_arguments(command, args):
    split = args.index("--") if "--" in args else len(args)
    flags, tail = args[:split], args[split:]
    compiler = command in ("rustc", "rustdoc")
    if compiler or command in ("run", "watch"):
        start = run_argument_start(flags, compiler=compiler)
        if start < split and (command != "watch" or "--run" in flags[:start]):
            flags, tail = flags[:start], ["--", *args[start:]]
    return flags, tail


def local_overrides(root, configs, files):
    # metadata --no-deps reports the declared dependency, not its replacement.
    import tomllib

    def paths(table, base, manifest=False):
        def values(item):
            return item.values() if isinstance(item, dict) else ()

        def replacements(section):
            for dep in values(section):
                if isinstance(dep, dict) and isinstance(dep.get("path"), str) and dep["path"]:
                    yield base / dep["path"]

        for section in values(table.get("patch")):
            yield from replacements(section)
        if manifest:
            yield from replacements(table.get("replace"))
        elif isinstance(table.get("paths"), list):
            for path in table["paths"]:
                if isinstance(path, str) and path:
                    yield base / path

    def read(path):
        try:
            if path.is_file():
                with path.open("rb") as stream:
                    return tomllib.load(stream)
        except (OSError, ValueError):
            pass
        return {}

    yield from paths(read(root / "Cargo.toml"), root, manifest=True)
    for file in files:
        yield from paths(read(file), file.parent.parent)
    for setting in configs:
        try:
            table = tomllib.loads(setting.removeprefix("--config="))
        except ValueError:
            continue
        yield from paths(table, Path.cwd())


def dependency_sources(metadata, inputs, track=None, resolve=None, overrides=()):
    # Follow explicit path edges from Cargo's direct dependencies. Canonical
    # directories deduplicate diamonds and stop cycles before reading again.
    root = Path(metadata["workspace_root"]).resolve()
    def record(manifest):
        if track:
            track(manifest)
            if manifest.is_symlink():
                track(manifest.resolve())
        else:
            inputs.add(manifest)

    inherited_paths = {}
    sources = set()
    pending = [Path(dep["path"]) for package in metadata.get("packages", [])
               for dep in package.get("dependencies", []) if dep.get("path")]
    pending.extend(overrides)
    while pending:
        try:
            directory = pending.pop().resolve(strict=True)
        except (OSError, ValueError, RuntimeError):
            continue
        if directory.is_relative_to(root) or root.is_relative_to(directory):
            continue
        manifest = directory / "Cargo.toml"
        if not manifest.is_file() or directory / "src" in sources:
            continue
        sources.add(directory / "src")
        inputs.update((directory / "build.rs", directory / "src"))
        record(manifest)
        import tomllib
        try:
            with manifest.open("rb") as stream:
                table = tomllib.load(stream)
        except (OSError, ValueError):
            continue
        inherited = False
        targets = table.get("target", {})
        sections = [table, *targets.values()] if isinstance(targets, dict) else [table]
        for section in sections:
            if not isinstance(section, dict):
                continue
            for key in ("dependencies", "build-dependencies", "build_dependencies"):
                deps = section.get(key)
                if isinstance(deps, dict):
                    for dep in deps.values():
                        if not isinstance(dep, dict):
                            continue
                        if isinstance(dep.get("path"), str):
                            pending.append(directory / dep["path"])
                        elif dep.get("workspace") is True:
                            inherited = True
        if inherited and resolve:
            # Cargo resolves inherited paths once per external workspace.
            if manifest not in inherited_paths:
                external = resolve(manifest)
                if external:
                    record(Path(external["workspace_root"]) / "Cargo.toml")
                    for member in external["packages"]:
                        inherited_paths[Path(member["manifest_path"])] = [
                            Path(dep["path"]) for dep in member["dependencies"]
                            if dep.get("path") and dep.get("kind") != "dev"]
            pending.extend(inherited_paths.get(manifest, ()))
        # Watch only the named files, not their entire parent directories.
        entries = [(table.get("lib"), "path"), (table.get("package"), "build")]
        if isinstance(table.get("bin"), list):
            entries.extend((binary, "path") for binary in table["bin"])
        for settings, key in entries:
            value = settings.get(key) if isinstance(settings, dict) else None
            if isinstance(value, str) and value and not Path(value).is_absolute() and ".." not in Path(value).parts:
                inputs.add(directory / value)
    return sources


def plan(command, args, env, watch_inputs=None, config_files=None, workspace=None):
    import json
    import shutil

    flags, tail = split_arguments(command, args)
    def track(path):
        config_files.setdefault(path, input_stamp(path, follow_symlinks=False))

    record = track if config_files is not None else None
    # Preserve Cargo's own config handling for the explicit legacy hosted engine.
    if env.get("RUSTLE_ENGINE") != "hosted":
        flags = expand_config_files(flags, record)
    target_dir = target_directory(flags)
    if any(env.get(k) for k in ("RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER",
                                "CARGO_BUILD_RUSTC_WRAPPER", "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER")):
        raise Error("remove conflicting rustc wrapper before launching Rustle")
    native_defaults(env)
    requested = env.get("RUSTLE_ENGINE", "")
    bridge = env.get("RUSTLE_OHM_MIR") == "1"
    retest = command == "watch" and "--run-tests" in flags
    if retest and "--run" in flags:
        raise Error("choose either --run or --run-tests")
    env.pop("RUSTLE_CLIPPY_DRIVER", None)
    env.pop("RUSTLE_CLIPPY_FIX_CARGO", None)
    env.pop("RUSTLE_CLIPPY_FIX", None)
    nextest = command == "nextest"
    if nextest:
        if bridge or requested not in ("", "auto", "cranelift") or nextest_command(flags) not in ("run", "r", "list"):
            raise Error("use RUSTLE_ENGINE=cranelift with cargo rustle nextest run or list")
        if any(arg.partition("=")[0] in (
                "--archive-file", "--binaries-metadata", "--cargo-metadata",
                "--workspace-remap", "--target-dir-remap", "--build-dir-remap") for arg in flags):
            raise Error("nextest reuse options cannot verify Rustle codegen")
    testing = command in ("test", "bench") or nextest or retest

    # Cargo install --path discovers configuration in the package directory.
    # Keep Cargo's original cwd for relative --root and --target-dir arguments.
    install_dir = None
    if command == "install":
        paths = list(option_values(flags, "--path"))
        if len(paths) != 1 or not paths[0] or any(
                f.partition("=")[0] in ("--git", "--index", "--registry") for f in flags):
            raise Error("rustle install requires a single local --path")
        install_dir = Path(paths[0]).resolve()
        if not (install_dir / "Cargo.toml").is_file():
            raise Error("expected Cargo.toml in install --path directory")

    configs = ["--config=" + value for value in option_values(flags, "--config")]

    def workspace_metadata(overrides, flags=flags, env=env, member=None):
        cargo = env.get("CARGO") or "cargo"
        manifest = member or manifest_path(flags)
        # Metadata lacks --target-dir. Let Cargo resolve whether build-dir
        # follows that override or has its own value in the config file.
        probe = dict(env, CARGO_TARGET_DIR=target_dir) if target_dir else env
        # Even a dormant profile needs its opt-in while parsing the manifest.
        unstable = ["-Z" + name for name in MANIFEST_OPTIONS if manifest_opt_in(flags, name)]
        if install_dir:
            probe = probe.copy()
            for key in ("CARGO_HOME", "CARGO_TARGET_DIR", "CARGO_BUILD_TARGET_DIR", "CARGO_BUILD_BUILD_DIR"):
                if probe.get(key):
                    probe[key] = str(Path(probe[key]).absolute())
        return json.loads(output(cargo, "metadata", *unstable, "--format-version=1", "--no-deps",
                                 *(["--manifest-path", manifest] if manifest else []), *overrides,
                                 env=probe, cwd=install_dir))

    unstable_settings = {}
    targets = cargo_targets(flags, env, install_dir, record, report=command == "report",
                            unstable=unstable_settings if not bridge and requested in ("", "auto") else None)
    explicit_target = bool(targets)
    requested_targets = {TARGET if t == "host-tuple" else t for t in targets}
    # Report targets select an existing cache. The package option only
    # filters diagnostics within it, so infer the normal default members.
    report_target = command == "report" and option(flags, "--target") is not None
    # Cargo's rustc --print queries requested targets without selecting
    # packages. A compiler argument after -- still uses the package target.
    print_query = command == "rustc" and any(arg.partition("=")[0] == "--print" for arg in flags)
    member_flags = [] if command == "report" or print_query else flags
    data = {}
    if not (print_query or report_target):
        data = target_manifest(selection_manifest(flags, install_dir), workspace=True) or {}
    package_triple = package_target(member_flags, install_dir, explicit_target, manifest=data)
    supported = (*CARGO_HOST_TARGETS, *CROSS_LINKERS)
    if any(t not in supported for t in targets) or (package_triple and package_triple not in supported):
        raise CargoUsageError("unsupported target for Rustle code generation; expected " +
                              ", ".join((TARGET, *CROSS_LINKERS)))
    metadata = selection = None

    def selection_metadata():
        nonlocal metadata, selection
        if selection is None:
            # Only validated manifest opt-ins belong in the first probe.
            permissions = [arg for arg in configs if manifest_setting(arg[len("--config="):].partition("=")[0])]
            check_inline_configs(permissions)
            selection = workspace_metadata(permissions)
            if permissions == configs:
                metadata = selection
        return selection

    if package_triple:
        targets = [package_triple]
    elif ((command in ("build", "run", "check", "rustc", "rustdoc", "doc", "test", "bench",
                       "nextest", "fix", "clippy", "report", "watch")
           or command == "package" and verifies_package(flags))
          and not (command == "clippy" and clippy_query(flags))
          and (selecting_members(member_flags) or isinstance(data.get("workspace"), dict) and (
              "package" not in data or "default-members" in data["workspace"]))):
        platforms = workspace_platforms(command, member_flags, env, selection_metadata(), targets)
        if platforms:
            if any(t not in supported for t in platforms):
                raise CargoUsageError("unsupported target for Rustle code generation")
            targets = platforms
            # Mixed workspaces must keep Cargo's per-member choices.
            if len(platforms) == 1:
                package_triple = platforms[0]
            else:
                explicit_target = True
    if any(t in CROSS_LINKERS for t in targets):
        if (bridge or requested not in ("", "auto", "cranelift")
                or command not in ("build", "check", "rustc", "run", "test", "doc", "rustdoc",
                                   "report", "bench", "fix", "install", "package", "clippy", "nextest", "watch")
                or env.get("RUSTLE_MODE") == "daemon" or env.get("RUSTLE_CLIF_ONLY") == "0"):
            raise Error("Cross-compilation requires a oneshot Cranelift-only build, check, run, test, "
                        "bench, fix, install, package, clippy, nextest run/list, non-resident watch, doc, rustdoc, report or rustc")
        requested = env["RUSTLE_ENGINE"] = "cranelift"
        env.setdefault("RUSTLE_CLIF_ONLY", "1")
        env.pop("RUSTLE_MIR_ADAPTER", None)
    mixed = False
    if not bridge and not env.get("RUSTLE_DRIVER") and requested in ("", "auto"):
        project = selection_metadata() if command in ("build", "run", "watch", "test", "bench") else None
        running = command == "run" or (command == "watch" and "--run" in flags)
        harness = "test" if retest else command if command in ("test", "bench") else None
        bare, mixed = classify_bare(project, flags, running=running, env=env,
                                    harness=harness, config_bindeps=unstable_settings.get("bindeps", False)) if project else (False, False)
        if not bare or mixed:
            requested = env["RUSTLE_ENGINE"] = "cranelift"
        else:
            requested = env["RUSTLE_ENGINE"] = "rattle"
    if command in ("bench", "check", "fix", "clippy", "doc", "install", "package", "rustc", "rustdoc") and requested != "cranelift":
        raise Error(f"use RUSTLE_ENGINE=cranelift with cargo rustle {command}")
    check_inline_configs(flags, targets_only=requested != "cranelift")
    if bridge and requested in ("hosted", "cranelift"):
        raise Error("hosted builds require a native rustc plugin")
    hosted = requested in ("hosted", "cranelift")
    env["RUSTLE_HOSTED"] = "1" if hosted else "0"
    if requested in ("", "auto", "hosted"):
        env["RUSTLE_ENGINE"] = "rattle"
    profile = option(flags, "--cargo-profile" if nextest else "--profile")
    if requested != "cranelift" and profile not in (None, "dev", "release"):
        raise Error("expected --profile dev or release")
    short_release = any(flag.startswith("-") and flag[1:].lstrip("qv").startswith("r") for flag in flags)
    release = "--release" in flags or short_release or profile == "release"
    if mixed:
        env["RUSTLE_HOSTED"] = "mixed-o3" if release else "mixed-rattle"
    if release and (mixed or requested != "cranelift") and (env.get("RUSTLE_MODE") == "daemon" or command == "watch"):
        raise Error("release only supports oneshot builds")
    if not hosted and release:
        if env.get("RUSTLE_ENGINE", "rattle") not in ("rattle", "direct", "o3"):
            raise Error("--release requires the O3 adapter")
        env["RUSTLE_ENGINE"] = "o3"
    clif_build = requested == "cranelift" and (command in ("build", "check", "fix", "clippy", "rustc", "rustdoc") or (
        command == "watch" and "--run" not in flags))
    if not (hosted and testing or clif_build) and (
            {"--bench", "--benches", "--all-targets", "--doc"} & set(flags) or
            (command != "test" and ("--tests" in flags or option(flags, "--test") is not None))):
        raise Error("use cargo rustle test for harness=false test targets")
    if (command == "test" or retest) and not hosted:
        if "--tests" not in flags and option(flags, "--test") is None:
            flags.append("--tests")
        flags.append("-Zpanic-abort-tests")
    if env.get("RUSTLE_MODE", "oneshot") not in ("oneshot", "daemon"):
        raise Error("expected RUSTLE_MODE=oneshot or daemon")
    if command == "watch":
        if requested == "cranelift":
            if env.get("RUSTLE_RESIDENT") == "1":
                raise Error("resident watch requires the native CLI")
            env.setdefault("RUSTLE_MODE", "oneshot")
        else:
            env["RUSTLE_MODE"] = "daemon"
        command = "test" if retest else ("run" if "--run" in flags else "build")
        flags = [flag for flag in flags if flag not in ("--run", "--run-tests")]
    if hosted:
        pin_hosted_toolchain(env)
    key = configure(env)
    cross = sorted(set(targets).intersection(CROSS_LINKERS))
    if cross:
        import hashlib
        selection = "+".join(cross)
        if any(t in CARGO_HOST_TARGETS for t in targets):
            selection = "host+" + selection
        key = hashlib.sha256((key + selection).encode()).hexdigest()[:20]
    if command == "clippy":
        clippy, key = clippy_tools(env, key)
        # Keep the same verified sibling tools outside a Cargo workspace.
        if query := clippy_query(flags):
            env["CARGO"] = env.get("CARGO") or "cargo"
            return [clippy, "clippy", *query], None, None
    if command in ("rustc", "clippy"):
        # Cargo applies the tail to every requested target. Validate the same
        # options per target before any host-side build scripts can run.
        if not cross or any(t in CARGO_HOST_TARGETS for t in targets):
            check_clif_flags(tail[1:], env)
        for target in cross:
            check_clif_flags(tail[1:], env, inherited_target=target)
    if requested == "cranelift" and env["RUSTLE_CLIF_PANIC"] == "abort":
        if command == "bench" and not profile:
            profile = "bench"
        if profile and env.get(f"CARGO_PROFILE_{profile.upper().replace('-', '_')}_PANIC") == "unwind":
            raise Error("Cranelift abort mode conflicts with panic=unwind")
        if testing or (clif_build and any(arg.partition("=")[0] in HARNESS_FLAGS for arg in flags)):
            flags.append("-Zpanic-abort-tests")
    cargo = env.get("CARGO") or "cargo"
    if env.get("RUSTLE_OHM_HYBRID") == "1" or env.get("RUSTLE_OHM_MIR") == "1":
        # Ohm defaults include rustc-only flags and relink-only artifacts.
        # Nextest's metadata probe does not forward the Cargo -Z flag.
        env["CARGO_UNSTABLE_OHM_DEFAULTS"] = "false"
        flags.append("-Zohm-defaults=no")
    if metadata is None:
        metadata = workspace_metadata(configs)
    if watch_inputs is not None and requested == "cranelift":
        watch_inputs.update(profile_inputs(env, metadata, targets))
    if workspace is not None and watch_inputs is not None:
        def member_metadata(manifest):
            import subprocess
            try:
                return workspace_metadata(configs, member=manifest)
            except (OSError, ValueError, subprocess.CalledProcessError):
                return None

        overrides = local_overrides(Path(metadata["workspace_root"]), configs, config_files or ())
        workspace["dirs"] = dependency_sources(metadata, watch_inputs, record, member_metadata, overrides)
        # Include the virtual workspace root. Scripts use their own source as
        # the manifest and must not replan on every ordinary source edit.
        paths = {Path(metadata["workspace_root"]) / "Cargo.toml"}
        paths.update(Path(pkg["manifest_path"]) for pkg in metadata["packages"]
                     if Path(pkg["manifest_path"]).name == "Cargo.toml")
        watch_inputs.update(path for path in paths if path.is_symlink())
        stamps = {path: input_stamp(path) for path in paths}
        probe_flags, probe_env = flags.copy(), env.copy()

        def refresh():
            if all(input_stamp(path) == stamp for path, stamp in stamps.items()):
                return False
            workspace_metadata(configs, probe_flags, probe_env)
            return True

        workspace["refresh"] = refresh
    base = target_dir or metadata["target_directory"]
    if "--target-dir" in flags:
        index = flags.index("--target-dir")
        del flags[index:index + 2]
    flags = [f for f in flags if not f.startswith("--target-dir=")]
    # Cargo uses the requested target for runners and install records.
    # A forced-target can change it even with an explicit --target.
    if (package_triple and len(requested_targets) == 1
            and (TARGET if package_triple == "host-tuple" else package_triple) not in requested_targets
            and (command in ("run", "test", "bench", "install") or nextest or retest
                 or command == "watch" and "--run" in flags)):
        explicit_target = False
        for i, arg in enumerate(flags):
            if arg.startswith("--target="):
                flags[i] = "--target=" + package_triple
                explicit_target = True
            elif arg == "--target" and i + 1 < len(flags) and not flags[i + 1].startswith("-"):
                flags[i + 1] = package_triple
                explicit_target = True
    if not explicit_target and command != "report":
        flags.extend(["--target", package_triple or TARGET])
    base = Path(base).resolve()
    # Consume directory overrides resolved by metadata to preserve isolation.
    overrides = {value for value in option_values(flags, "--config")
                 if directory_assignment(value)}
    if overrides or command == "report":
        forwarded = []
        it = iter(flags)
        for arg in it:
            if command == "report" and arg == "--target":
                next(it)
            elif command == "report" and arg.startswith("--target="):
                continue
            elif arg == "--config":
                value = next(it)
                if value not in overrides:
                    forwarded.extend((arg, value))
            elif not (arg.startswith("--config=") and arg[len("--config="):] in overrides):
                forwarded.append(arg)
        flags = forwarded
    build_base = Path(metadata.get("build_directory", base)).resolve()
    if build_base != base:
        # A fresh target must never reuse another target's intermediate artifacts.
        import hashlib
        key = hashlib.sha256(key.encode() + os.fsencode(base) + b"\0" +
                             os.fsencode(build_base)).hexdigest()[:20]
    out = str(base / "rustle" / key)
    build_out = str(build_base / "rustle" / key)
    if hosted and requested != "cranelift":
        print("rustle: hosted compatibility uses LLVM for the Rust runtime and unsupported code",
              file=sys.stderr)
    elif not hosted:
        env.update(CARGO_PROFILE_DEV_PANIC="abort", CARGO_PROFILE_RELEASE_PANIC="abort")
    # Dash removes non-shell identifiers such as CARGO_BIN_EXE_my-program.
    # Preserve Cargo's complete environment on the way to hosted libtest.
    wrapper_path = Path(__file__).resolve() if hosted or bridge else ROOT / "bin/rustle-wrapper"
    if requested == "cranelift":
        env.pop("RUSTLE_WATCH_PROFILES", None)
        if "RUSTFLAGS" not in env and "CARGO_ENCODED_RUSTFLAGS" not in env:
            env["RUSTLE_WATCH_PROFILES"] = str(profile_directory(out, metadata["workspace_root"]))
    clippy_fix = command == "clippy" and "--fix" in flags
    if (command == "fix" or clippy_fix) and "RUSTLE_RUSTC_PROXY" not in env:
        # Cargo fix takes over RUSTC_WRAPPER, including on portable hosts.
        env.update(RUSTLE_RUSTC_PROXY=str(ROOT / "bin/selected/rustc"), RUSTLE_CARGO_RUSTC=env["RUSTC"])
    if requested == "cranelift" and "RUSTLE_RUSTC_PROXY" in env:
        # Build scripts may invoke $RUSTC without Cargo's outer wrapper.
        env["RUSTC"] = env["RUSTLE_RUSTC_PROXY"]
    # Scope isolated caches to this Cargo invocation. A nested Cargo in a
    # build script must never inherit the outer build directory lock.
    if requested == "cranelift" and command != "report":
        flags.extend(["--target-dir", out, "--config=build.build-dir=" + json.dumps(build_out, ensure_ascii=False)])
    else:
        env.update(CARGO_TARGET_DIR=out, CARGO_BUILD_BUILD_DIR=build_out)
    if workspace is not None:
        workspace.update(output=Path(out), build=Path(build_out))
    env.update(RUSTC_WRAPPER=str(wrapper_path), RUSTLE_WRAPPING="1")
    if command == "clippy":
        env["CARGO"] = cargo
        if clippy_fix:
            # cargo-clippy supplies the workspace driver and lint arguments.
            # Interpose only on its call to Cargo fix, which takes over the
            # outer rustc wrapper and would otherwise skip backend selection.
            env.update(CARGO=str(wrapper_path), RUSTLE_CLIPPY_FIX_CARGO=cargo)
        cargo = clippy
    if nextest:
        env["CARGO"] = cargo
        cargo = shutil.which("cargo-nextest", path=env.get("PATH"))
        if not cargo:
            raise Error("missing executable cargo-nextest")
    cmd = [cargo, command, *flags, *tail]
    return cmd, Path(metadata["workspace_root"]), Path(metadata["target_directory"])


def fingerprint(root, excludes, inputs=()):
    values = []
    for directory, dirs, files in os.walk(root):
        path = Path(directory)
        dirs[:] = sorted(d for d in dirs if d not in (".git", "target") and path / d not in excludes)
        for name in sorted(files):
            p = path / name
            try:
                if not p.is_symlink() and p.is_file():
                    st = p.stat()
                    # File restores and editor replacements can preserve both size
                    # and mtime. Wake Cargo so it can check the content checksum.
                    values.append((p, st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size))
            except FileNotFoundError:
                pass
    for path in sorted(inputs):
        values.append((path, input_stamp(path)))
    return values


def qemu_guest(cmdline):
    # Stop at the program. Never infer it from an option value or a guest argument.
    if not cmdline.endswith(b"\0"):
        return None
    args = iter(os.fsdecode(cmdline[:-1]).split("\0")[1:])
    for arg in args:
        if arg == "--":
            return next(args, None)
        if not arg.startswith("-"):
            return arg
        option = arg[2:] if arg.startswith("--") else arg[1:]
        if option in ("strace", "one-insn-per-tb", "singlestep", "perfmap", "jitdump"):
            continue
        if option in ("g", "L", "s", "cpu", "E", "U", "0", "r", "B", "R", "t", "d", "dfilter",
                      "D", "p", "tb-size", "seed", "trace"):
            next(args, None)
        else:
            return None
    return None


def running_application(proc, target):
    try:
        exe = (proc / "exe").readlink()
        if exe.is_relative_to(target):
            return True
        if exe.name not in ("qemu-x86_64", "qemu-x86_64-static", "qemu-s390x", "qemu-s390x-static",
                            "qemu-aarch64", "qemu-aarch64-static", "qemu-riscv64", "qemu-riscv64-static"):
            return False
        guest = qemu_guest((proc / "cmdline").read_bytes())
        if not guest:
            return False
        path = (proc / "cwd" / guest).resolve(strict=True)
        return path.is_relative_to(target) and path.is_file() and os.access(path, os.X_OK)
    except (OSError, RuntimeError):
        return False


def watch(cmd, root, excludes, env, inputs, config_files, workspace):
    import subprocess
    import time

    registry = ProfileRegistry(env.get("RUSTLE_WATCH_PROFILES"))

    def snapshot():
        changed = bool(config_files) and any(
            input_stamp(path, follow_symlinks=False) != stamp for path, stamp in config_files.items())
        files = fingerprint(root, excludes, inputs)
        for directory in sorted(workspace["dirs"]):
            if not directory.is_symlink() and not any(directory.is_relative_to(path) for path in excludes):
                files.extend(fingerprint(directory, excludes))
        return files, registry.poll(), changed

    previous = None
    while True:
        state = snapshot()
        if state != previous:
            time.sleep(0.1)
            previous = snapshot()
            if previous[2]:
                print("rustle: Cargo configuration changed, refreshing build plan", file=sys.stderr)
                return
            if env.get("RUSTLE_ENGINE") == "cranelift":
                check_inline_configs(cmd[:cmd.index("--")] if "--" in cmd else cmd)
            try:
                if workspace["refresh"]():
                    print("rustle: workspace manifest changed, refreshing build plan", file=sys.stderr)
                    return
            except subprocess.CalledProcessError:
                print("rustle: invalid workspace, waiting for edits", file=sys.stderr)
                continue
            if cmd[1] == "run":
                with subprocess.Popen(cmd, env=env) as child:
                    try:
                        while child.poll() is None:
                            time.sleep(0.1)
                            if snapshot() != previous and running_application(Path(f"/proc/{child.pid}"), workspace["output"]):
                                child.kill()
                                break
                    finally:
                        if child.poll() is None:
                            child.kill()
                        status = child.wait()
                    print(f"rustle: cargo run exit status: {status}, waiting for edits", file=sys.stderr)
            elif cmd[1] == "test":
                status = subprocess.run(cmd, env=env).returncode
                print(f"rustle: cargo test exit status: {status}, waiting for edits", file=sys.stderr)
            elif subprocess.run(cmd, env=env).returncode:
                print("rustle: build failed, waiting for edits", file=sys.stderr)
        time.sleep(0.25)


def main(args):
    if os.environ.get("RUSTLE_WRAPPING") == "1" and args and args[0] != "rustle":
        driver = os.environ.get("RUSTLE_CLIPPY_DRIVER")
        if cargo := os.environ.pop("RUSTLE_CLIPPY_FIX_CARGO", None):
            if args[0] != "fix" or not driver or os.environ.get("RUSTC_WORKSPACE_WRAPPER") != driver:
                raise Error("expected verified Clippy driver for cargo fix")
            # The selected rustc proxy handles ordinary dependencies. Only
            # Cargo workspace jobs enter this script with the proxy as argv[1].
            os.environ.pop("RUSTC_WRAPPER", None)
            os.environ.update(CARGO=cargo, RUSTC_WORKSPACE_WRAPPER=str(Path(__file__).resolve()),
                              RUSTLE_CLIPPY_FIX="1")
            os.execvp(cargo, [cargo, *args])
        if driver and os.environ.get("RUSTLE_CLIPPY_FIX") == "1" and args[0] == os.environ.get("RUSTC"):
            args = [driver, *args]
        wrapper(args)
    if args and args[0] == "rustle":
        args = args[1:]
    if not args or args[0] in ("help", "-h", "--help"):
        print(USAGE)
        return
    directory = cargo_globals(args)
    command, *rest = args
    command = {"b": "build", "c": "check", "d": "doc", "r": "run", "t": "test",
               "rm": "remove"}.get(command, command)
    if directory is not None:
        flags, _ = split_arguments(command, rest)
        if not manifest_opt_in(flags, "unstable-options"):
            raise CargoUsageError("Cargo -C requires -Zunstable-options")
        try:
            os.chdir(directory)
        except OSError as exc:
            raise CargoUsageError("could not change to requested directory") from exc
    env = os.environ.copy()
    installed_defaults(env)
    if command in ("install", "package"):
        # Force list mode before forwarding options. A command after -- or
        # a value ending in --list must never turn a build into a query.
        for index, arg in enumerate(rest):
            if arg == "--":
                break
            if arg == "--list" or (command == "package" and package_list(arg)):
                cargo = env.get("CARGO") or "cargo"
                del rest[index]
                os.execvpe(cargo, [cargo, command, arg, *rest], env)
    if command in ("metadata", "locate-project", "tree", "pkgid", "vendor", "fetch", "generate-lockfile",
                   "info", "config", "read-manifest", "verify-project",
                   "new", "init", "add", "remove", "update", "uninstall"):
        cargo = env.get("CARGO") or "cargo"
        os.execvpe(cargo, [cargo, command, *rest], env)
    if command == "nextest":
        flags, _ = split_arguments(command, rest)
        query = next((arg for arg in flags if arg in ("-h", "--help")), None)
        if flags and flags[0] in ("-V", "--version"):
            query = flags[0]
        if query:
            # Keep workspace aliases and build arguments out of help calls.
            sub = nextest_command(flags[:flags.index(query)])
            prefix = [sub] if sub in ("run", "r", "list") else []
            os.execvpe("cargo-nextest", ["cargo-nextest", "nextest", *prefix, query], env)
    # Cargo's built-in help works outside a workspace and before the backend exists.
    # Forward only the help request. The executable may have its own --help.
    if command in ("build", "check", "fix", "doc", "install", "package", "rustc", "rustdoc",
                   "run", "test", "bench", "report"):
        sub = []
        flags, _ = split_arguments(command, rest)
        for arg in flags:
            if command == "report" and arg in ("future-incompatibilities", "sessions", "timings", "rebuilds"):
                sub = [arg]
            if arg == "--help" or re.fullmatch(r"-[qv]*h", arg):
                cargo = env.get("CARGO") or "cargo"
                os.execvpe(cargo, [cargo, command, *sub, arg], env)
    if command == "doctor":
        # Doctor has no project target to classify. Explicit automatic
        # selection uses the same hosted probe as an ordinary library.
        if env.get("RUSTLE_OHM_MIR") != "1":
            if env.get("RUSTLE_ENGINE") in ("", "auto") or (
                    "RUSTLE_ENGINE" not in env and env.get("RUSTLE_CLIF_ONLY") == "1"):
                env["RUSTLE_ENGINE"] = "cranelift"
            if env.get("RUSTLE_ENGINE") == "cranelift":
                pin_hosted_toolchain(env)
        configure(env, doctor=True)
        probe(env)
        return
    if command == "daemon" and rest in (["start"], ["status"], ["stop"]):
        driver = env.get("RUSTLE_DRIVER", str(ROOT / "bin/rustle-driver"))
        os.execvp(driver, [driver, command, *rest])
    if command not in ("build", "check", "fix", "clippy", "doc", "install", "package", "rustc", "rustdoc", "run", "watch", "test", "bench", "nextest", "report"):
        raise Error(f"unsupported command {command}; see cargo rustle help")
    if command != "watch":
        cmd, _, _ = plan(command, rest, env)
        os.execvpe(cmd[0], cmd, env)
    while True:
        # Reset derived wrappers, targets and cache directories on each replan.
        current = env.copy()
        inputs, config_files, workspace = set(), {}, {}
        cmd, root, target = plan(command, rest, current, inputs, config_files, workspace)
        build = workspace["build"]
        excludes = {target, workspace["output"], build.parent, build}
        watch(cmd, root, excludes, current, inputs, config_files, workspace)


if __name__ == "__main__":
    import subprocess

    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        sys.exit(130)
    except CargoUsageError as exc:
        print(f"rustle: {exc}", file=sys.stderr)
        sys.exit(101)
    except (Error, OSError, subprocess.SubprocessError, ValueError) as exc:
        # Cargo already printed its diagnostic for a failed metadata or unit
        # graph query. Preserve its exit status without echoing the command.
        if isinstance(exc, subprocess.CalledProcessError):
            if (tuple(exc.cmd[1:2]) == ("metadata",)
                    or tuple(exc.cmd[2:4]) == ("-Zunstable-options", "--unit-graph")):
                sys.exit(exc.returncode if exc.returncode > 0 else 1)
        sys.exit(f"rustle: {exc}")
