//! Scalar overrides. The launcher consumes directory overrides before the actual build.
use std::{fs, io};

pub(crate) fn directory(text: &str) -> bool {
    build_assignment(text, "build-dir") || build_assignment(text, "target-dir")
}

fn bare_name(text: &str) -> bool {
    !text.is_empty()
        && text
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
}

// Cargo accepts a quoted package ID in addition to a bare dependency name.
// Only join the portion between "package" and the known scalar field. Dots
// inside the quotes belong to the version, not to additional config keys.
fn package_key(parts: &[&str]) -> bool {
    if let [name] = parts
        && bare_name(name)
    {
        return true;
    }
    let key = parts.join(".");
    let Some(spec) = key
        .strip_prefix('"')
        .and_then(|s| s.strip_suffix('"'))
        .or_else(|| key.strip_prefix('\'').and_then(|s| s.strip_suffix('\'')))
    else {
        return false;
    };
    if let Some((name, version)) = spec.split_once(['@', ':']) {
        bare_name(name)
            && version.starts_with(|c: char| c.is_ascii_digit())
            && version
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'+'))
    } else {
        spec == "*" || bare_name(spec)
    }
}

fn unquote(value: &str) -> Option<&str> {
    value
        .strip_prefix('"')
        .and_then(|s| s.strip_suffix('"'))
        .or_else(|| value.strip_prefix('\'').and_then(|s| s.strip_suffix('\'')))
}

// Only the two known TOML key segments are accepted, with optional
// quotes and horizontal whitespace around the dot.
fn build_assignment(text: &str, field: &str) -> bool {
    let Some((key, _)) = text.split_once('=') else {
        return false;
    };
    key.split('.')
        .map(|part| {
            let part = part.trim_matches([' ', '\t']);
            unquote(part).unwrap_or(part)
        })
        .eq(["build", field])
}

pub(crate) fn target_assignment(text: &str) -> bool {
    build_assignment(text, "target")
}

// Target triples contain neither commas nor escapes. Reject empty entries
// and extra assignments before handing an inline override to Cargo.
pub(crate) fn targets(value: &str) -> Option<Vec<&str>> {
    let value = value.trim_matches([' ', '\t']);
    let items = if let Some(array) = value.strip_prefix('[').and_then(|s| s.strip_suffix(']')) {
        let array = array.trim_end_matches([' ', '\t']);
        array.strip_suffix(',').unwrap_or(array)
    } else {
        unquote(value)?;
        if value.contains(',') {
            return None;
        }
        value
    };
    items
        .split(',')
        .map(|item| {
            let target = unquote(item.trim_matches([' ', '\t']))?;
            // --target or a later scalar can override a target. target_set
            // verifies backend support after Cargo's precedence rules.
            (target.contains('-') && target.split('-').all(bare_name)).then_some(target)
        })
        .collect()
}

// Dependency roots follow Cargo's config-file base. They must reach the
// final build unchanged, unlike target-dir and build-dir overrides.
fn dependency_path(key: &[&str]) -> bool {
    matches!(key, ["source", name, "directory" | "local-registry"] | ["patch", "crates-io", name, "path"] if bare_name(name))
}

fn target_field(key: &str) -> Option<&str> {
    let (target, field) = key.strip_prefix("target.")?.rsplit_once('.')?;
    (target == crate::TARGET || crate::cross_linker(target).is_some() || conditional_target(key))
        .then_some(field)
}

// Cargo skips the build script of a package declaring `links` when a
// concrete target provides the native library. Keep arbitrary rustc flags,
// environment overrides and linker arguments outside this subset.
fn links_field(key: &str) -> Option<&str> {
    let (target, rest) = key.strip_prefix("target.")?.split_once('.')?;
    let (library, field) = rest.split_once('.')?;
    ((target == crate::TARGET || crate::cross_linker(target).is_some())
        && bare_name(library)
        && matches!(
            field,
            "rustc-link-lib" | "rustc-link-search" | "rustc-cfg" | "root" | "include" | "libdir"
        ))
    .then_some(field)
}

fn links_args(field: &str, value: &toml::Value) -> bool {
    // Cargo passes native library metadata to dependent build scripts as
    // DEP_<LINKS>_* variables. It does not resolve relative metadata paths.
    if matches!(field, "root" | "include" | "libdir") {
        return value
            .as_str()
            .is_some_and(|path| path.starts_with('/') && !path.contains(char::is_control));
    }
    value.is_array()
        && config_args(value).is_some_and(|args| {
            args.into_iter().all(|arg| match field {
                "rustc-link-lib" => {
                    let name = arg
                        .strip_prefix("static=")
                        .or_else(|| arg.strip_prefix("dylib="))
                        .unwrap_or(arg);
                    bare_name(name) && !name.starts_with('-')
                }
                "rustc-link-search" => arg.strip_prefix("native=").unwrap_or(arg).starts_with('/'),
                "rustc-cfg" => {
                    bare_name(arg)
                        && !arg.contains('-')
                        && !arg.starts_with(|c: char| c.is_ascii_digit())
                }
                _ => false,
            })
        })
}

fn flag_key(key: &str) -> bool {
    if key == "host.rustflags"
        || key
            .strip_prefix("host.")
            .and_then(|s| s.strip_suffix(".rustflags"))
            == Some(crate::TARGET)
    {
        return true;
    }
    if let Some(profile) = key
        .strip_prefix("profile.")
        .and_then(|s| s.strip_suffix(".rustflags"))
    {
        let mut parts = profile.split('.');
        return parts.next().is_some_and(bare_name)
            && match parts.next() {
                None => true,
                Some("build-override") => parts.next().is_none(),
                Some("package") => package_key(&parts.collect::<Vec<_>>()),
                _ => false,
            };
    }
    matches!(
        key.strip_prefix("build.").or_else(|| target_field(key)),
        Some("rustflags" | "rustdocflags")
    )
}

fn config_args(value: &toml::Value) -> Option<Vec<&str>> {
    let args = match value {
        toml::Value::String(s) => s.split_whitespace().collect::<Vec<_>>(),
        toml::Value::Array(a) => a
            .iter()
            .map(toml::Value::as_str)
            .collect::<Option<Vec<_>>>()?,
        _ => return None,
    };
    (!args.first()?.is_empty()
        && !args
            .iter()
            .any(|arg| arg.contains(['\0', '\r', '\n', '\x1f'])))
    .then_some(args)
}

fn lint_name(name: &str) -> bool {
    // -W help lists lints and exits instead of compiling the crate.
    name != "help"
        && name.split("::").all(|part| {
            bare_name(part) && part.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
        })
}

pub(crate) fn uses_profile(text: &str) -> bool {
    let uses = |table: &toml::Value| {
        table
            .get("rustflags")
            .and_then(config_args)
            .is_some_and(|args| !super::watch::parse_profiles(&mut args.into_iter()).is_empty())
    };
    toml::from_str::<toml::Table>(text).is_ok_and(|table| {
        table.get("build").is_some_and(uses)
            || table
                .get("target")
                .and_then(toml::Value::as_table)
                .is_some_and(|targets| targets.values().any(uses))
    })
}

// Validate option boundaries here. The selected backend checks CPU names,
// feature availability and ABI requirements after Cargo merges all flags.
pub(super) fn allowed_codegen_option(arg: &str, target_rustflags: bool) -> bool {
    let valid = |name: &str| {
        name != "help"
            && name.starts_with(|c: char| c.is_ascii_alphanumeric())
            && name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.'))
    };
    let (key, value) = arg
        .split_once('=')
        .map_or((arg, None), |(k, v)| (k, Some(v)));
    match (key.replace('_', "-").as_str(), value) {
        (
            "force-frame-pointers"
            | "force-unwind-tables"
            | "debug-assertions"
            | "overflow-checks"
            | "link-dead-code"
            | "prefer-dynamic"
            | "rpath",
            value,
        ) => {
            matches!(
                value,
                None | Some("yes" | "on" | "true" | "y" | "no" | "off" | "false" | "n")
            )
        }
        ("symbol-mangling-version", Some("v0")) => true,
        ("opt-level", Some("0" | "1" | "2" | "3" | "s" | "z")) => true,
        ("codegen-units", Some(n)) => n.parse::<usize>().is_ok_and(|n| n > 0),
        ("profile-use" | "profile-sample-use", Some(path)) => {
            target_rustflags && !path.is_empty() && !path.starts_with(['@', '-'])
        }
        ("panic", Some("abort" | "unwind")) => target_rustflags,
        ("lto" | "embed-bitcode", Some("no" | "off" | "false" | "n"))
        | ("linker-flavor", Some("gcc"))
        | ("linker-features", Some("-lld"))
        | ("link-self-contained", Some("no" | "off" | "n"))
        | ("link-arg" | "link-args", Some("-fuse-ld=bfd")) => true,
        (
            "debuginfo",
            Some(
                "0"
                | "1"
                | "2"
                | "none"
                | "line-directives-only"
                | "line-tables-only"
                | "limited"
                | "full",
            ),
        )
        | ("split-debuginfo", Some("off" | "packed" | "unpacked")) => true,
        ("code-model", Some("small" | "medium" | "large" | "kernel"))
        | ("relocation-model", Some("default" | "pic" | "pie" | "static"))
        | ("strip", Some("none" | "debuginfo" | "symbols")) => true,
        ("target-cpu", Some(cpu)) => valid(cpu),
        ("target-feature", Some(features)) => features
            .split(',')
            .all(|item| item.strip_prefix(['+', '-']).is_some_and(valid)),
        _ => false,
    }
}

// Keep Cargo in charge of merging rustflags and choosing their precedence.
// Accept only complete options. Keep response files, backend selectors and
// encoded argument separators out of both compiler and rustdoc flags.
fn allowed_flags(
    value: &toml::Value,
    rustdoc: bool,
    target_rustflags: bool,
    target: Option<&str>,
) -> bool {
    if value.as_str().is_some_and(|s| s.contains(char::is_control)) {
        return false;
    }
    let Some(words) = config_args(value) else {
        return false;
    };
    // Only an explicit musl target may name its dynamic cross driver.
    // Reject incomplete combinations before handing the config to Cargo.
    let dynamic = crate::cranelift::dynamic_musl_linker(target, &words);
    let mut args = words.into_iter();
    while let Some(word) = args.next() {
        if !rustdoc && matches!(word, "-g" | "-O") {
            continue;
        }
        if rustdoc
            && matches!(
                word,
                "--document-private-items"
                    | "--document-hidden-items"
                    | "--sort-modules-by-appearance"
                    | "--show-type-layout"
                    | "--extern-html-root-takes-precedence"
                    | "--generate-link-to-definition"
                    | "--enable-index-page"
                    | "--display-doctest-warnings"
                    | "--no-run"
                    | "--no-capture"
                    | "-Zunstable-options"
            )
        {
            continue;
        }
        let (option, arg) = if matches!(
            word.as_bytes(),
            [b'-', b'A' | b'W' | b'D' | b'F' | b'C' | b'L' | b'l', _, ..]
        ) {
            word.split_at(2)
        } else if let Some(pair) = word.split_once('=') {
            pair
        } else if let Some(arg) = args.next() {
            (word, arg)
        } else {
            return false;
        };
        if arg.contains(char::is_control) {
            return false;
        }
        match option {
            "-C" | "--codegen"
                if arg.strip_prefix("linker=").is_some_and(|setting| {
                    dynamic.is_some_and(|driver| crate::matches_linker(setting, driver))
                }) => {}
            "-C" | "--codegen" if allowed_codegen_option(arg, target_rustflags) => {}
            // Only native libraries. Do not add Rust crate search paths or linker arguments.
            "-L" if arg.starts_with("native=/") => {}
            "--library-path" if rustdoc && arg.starts_with("native=/") => {}
            "-l" if !rustdoc
                && arg
                    .strip_prefix("static=")
                    .or_else(|| arg.strip_prefix("dylib="))
                    .is_some_and(|name| bare_name(name) && !name.starts_with('-')) => {}
            "-Z" if rustdoc && arg == "unstable-options" => {}
            "--output-format" | "-w" if rustdoc && matches!(arg, "html" | "json") => {}
            "--default-theme" if rustdoc && matches!(arg, "light" | "dark" | "ayu") => {}
            "--merge-doctests" if rustdoc && matches!(arg, "yes" | "no" | "auto") => {}
            "--test-args" if rustdoc && !arg.is_empty() && !arg.starts_with('@') => {}
            "--cfg" => {
                let name = if let Some((name, literal)) = arg.split_once('=') {
                    if !literal.strip_prefix('"').is_some_and(|s| s.ends_with('"')) {
                        return false;
                    }
                    name
                } else {
                    arg
                };
                if !bare_name(name)
                    || name.contains('-')
                    || name.starts_with(|c: char| c.is_ascii_digit())
                {
                    return false;
                }
            }
            "--check-cfg" if arg.starts_with("cfg(") && arg.ends_with(')') => {}
            "--remap-path-prefix" if arg.contains('=') && !arg.starts_with(['-', '@']) => {}
            "--remap-path-scope"
                if arg.split(',').all(|scope| {
                    matches!(
                        scope,
                        "macro"
                            | "diagnostics"
                            | "documentation"
                            | "debuginfo"
                            | "coverage"
                            | "object"
                            | "all"
                    )
                }) => {}
            "--cap-lints" if matches!(arg, "allow" | "warn" | "deny" | "forbid") => {}
            "-A" | "-W" | "-D" | "-F" | "--allow" | "--warn" | "--deny" | "--forbid"
            | "--force-warn"
                if lint_name(arg) => {}
            _ => return false,
        }
    }
    true
}

fn conditional_target(text: &str) -> bool {
    text.starts_with("target.\"cfg(") || text.starts_with("target.'cfg(")
}

pub(crate) const MANIFEST_OPTIONS: &[&str] = &[
    "bindeps",
    "script",
    "profile-rustflags",
    "feature-unification",
    "public-dependency",
    "profile-hint-mostly-unused",
    "hint-min-opt-level",
    "minimal-versions",
    "direct-minimal-versions",
    "avoid-dev-deps",
    // Cargo validates this pair together, including metadata probes.
    "host-config",
    "target-applies-to-host",
    "sbom",
    "codegen-backend",
    "panic-immediate-abort",
];

pub(crate) fn manifest_setting(text: &str) -> bool {
    text.split_once('=').is_some_and(|(key, _)| {
        key.trim_matches([' ', '\t']) == "unstable.allow-features"
            || key.split_once('.').is_some_and(|(table, name)| {
                table.trim_matches([' ', '\t']) == "unstable"
                    && MANIFEST_OPTIONS.contains(&name.trim_matches([' ', '\t']))
            })
    })
}

// Match the target-specific CC and AR names read by cc-rs. A default for
// one target must never select another target's tool or force a replacement.
fn build_tool(name: &str, value: &str) -> bool {
    let Some((kind @ ("CC" | "AR"), suffix)) = name.split_once('_') else {
        return false;
    };
    [crate::X64, crate::ARM64, crate::RV64, crate::S390X]
        .into_iter()
        .any(|target| {
            if target != suffix && target.replace('-', "_") != suffix {
                return false;
            }
            let gcc = crate::cross_linker(target).unwrap_or("gcc");
            if kind == "CC" {
                crate::matches_linker(value, gcc)
            } else {
                crate::matches_linker(value, &format!("{}ar", gcc.trim_end_matches("gcc")))
            }
        })
}

fn doc_url(url: &str) -> bool {
    // Cargo expands the package and version placeholders. Only
    // forward simple web URLs in the inline configuration.
    url.strip_prefix("https://")
        .or_else(|| url.strip_prefix("http://"))
        .is_some_and(|rest| {
            rest.starts_with(|c: char| c.is_ascii_alphanumeric())
                && rest
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"._:/%~-{}".contains(&b))
        })
}

fn allowed(text: &str) -> bool {
    // An equals sign inside the quoted predicate belongs to the key. Let
    // TOML identify the one setting and Cargo evaluate the predicate.
    if text.split_once('.').is_some_and(|(first, rest)| {
        first.trim() == "target" && rest.trim_start().starts_with(['\'', '"'])
    }) {
        if text.contains(['\n', '\r', '#', '{', '}']) {
            return false;
        }
        let Ok(table) = toml::from_str::<toml::Table>(text) else {
            return false;
        };
        let Some(targets) = table.get("target").and_then(toml::Value::as_table) else {
            return false;
        };
        return table.len() == 1
            && targets.len() == 1
            && targets.iter().all(|(key, value)| {
                ((key.starts_with("cfg(") && key.ends_with(')'))
                    || key == crate::TARGET
                    || crate::cross_linker(key).is_some())
                    && !key.contains(char::is_control)
                    && value.as_table().is_some_and(|fields| {
                        fields.len() == 1
                            && fields.iter().all(|(field, args)| match field.as_str() {
                                "rustflags" | "rustdocflags" => allowed_flags(
                                    args,
                                    field == "rustdocflags",
                                    field == "rustflags",
                                    (field == "rustflags").then_some(key.as_str()),
                                ),
                                "runner" => config_args(args).is_some(),
                                // Cargo evaluates the predicate. The compiler wrapper then
                                // checks the selected linker against the actual target.
                                "linker" => args.as_str().is_some_and(|linker| {
                                    if !key.starts_with("cfg(") {
                                        return crate::matches_linker(
                                            linker,
                                            crate::cross_linker(key).unwrap_or("gcc"),
                                        );
                                    }
                                    crate::matches_linker(linker, "gcc")
                                        || [crate::X64, crate::ARM64, crate::RV64, crate::S390X]
                                            .into_iter()
                                            .filter_map(crate::cross_linker)
                                            .any(|allowed| crate::matches_linker(linker, allowed))
                                }),
                                _ => false,
                            })
                    })
            });
    }
    let Some((key, value)) = text.split_once('=') else {
        return false;
    };
    let key = key.trim_matches([' ', '\t']);
    let runner = target_field(key) == Some("runner");
    let name_list = matches!(
        key,
        "unstable.build-std" | "unstable.build-std-features" | "unstable.allow-features"
    );
    let links = links_field(key);
    if runner || name_list || key == "paths" || flag_key(key) || links.is_some() {
        // Unlike build.rustflags, Cargo profile flags require an array.
        return (!key.starts_with("profile.") || value.trim_start().starts_with('['))
            && !value.contains(['\n', '\r', '#'])
            && toml::from_str::<toml::Table>(&format!("args={value}")).is_ok_and(|t| {
                t.len() == 1
                    && t.get("args").is_some_and(|args| {
                        if name_list {
                            // Cargo accepts empty lists for these settings.
                            args.as_array().is_some_and(|items| {
                                items.iter().all(|item| {
                                    item.as_str()
                                        .is_some_and(|s| bare_name(s) && !s.starts_with('-'))
                                })
                            })
                        } else if let Some(field) = links {
                            links_args(field, args)
                        } else if key == "paths" {
                            args.is_array()
                                && config_args(args)
                                    .is_some_and(|paths| paths.iter().all(|path| !path.is_empty()))
                        } else if runner {
                            config_args(args).is_some()
                        } else {
                            // Restrict panic policy and profile inputs to build and target rustflags.
                            let target_rustflags =
                                key == "build.rustflags" || target_field(key) == Some("rustflags");
                            let target = key
                                .strip_prefix("target.")
                                .and_then(|s| s.strip_suffix(".rustflags"));
                            allowed_flags(
                                args,
                                key.ends_with(".rustdocflags"),
                                target_rustflags,
                                target,
                            )
                        }
                    })
            });
    }
    let key: Vec<_> = key.split('.').collect();
    let value = value.trim_matches([' ', '\t']);
    let quoted = unquote(value);
    let boolean = matches!(value, "true" | "false");
    let digits = value.strip_prefix(['+', '-']).unwrap_or(value);
    if digits.starts_with('0') && digits.len() > 1 {
        return false;
    }
    let number = value.parse::<u32>().ok();
    match key.as_slice() {
        ["source", name, "replace-with"] | ["patch", "crates-io", name, "package"]
            if bare_name(name) =>
        {
            quoted.is_some_and(bare_name)
        }
        ["doc", "extern-map", "registries", name] if bare_name(name) => quoted.is_some_and(doc_url),
        ["doc", "extern-map", "std"] => {
            matches!(quoted, Some("local" | "remote")) || quoted.is_some_and(doc_url)
        }
        _ if directory(text)
            || build_assignment(text, "dep-info-basedir")
            || build_assignment(text, "artifact-dir")
            // Relative diagnostic roots use the process cwd even in config files.
            || key == ["unstable", "root-dir"]
            || dependency_path(&key) =>
        {
            quoted.is_some_and(|path| {
                !path.is_empty() && !path.contains(['\n', '\r', '\\', '\'', '"'])
            })
        }
        _ if target_assignment(text) => targets(value).is_some(),
        ["host", "linker"] | ["host", crate::TARGET, "linker"] => {
            quoted.is_some_and(|value| crate::matches_linker(value, "gcc"))
        }
        ["target", target, "linker"] => quoted.is_some_and(|value| {
            if *target == crate::TARGET {
                crate::matches_linker(value, "gcc")
            } else {
                crate::cross_linker(target)
                    .is_some_and(|linker| crate::matches_linker(value, linker))
            }
        }),
        ["build", "fingerprint"] => matches!(quoted, Some("mtime" | "content")),
        ["build", "warnings"] => matches!(quoted, Some("warn" | "allow" | "deny")),
        ["build", "jobs"] => {
            value.parse::<i32>().is_ok_and(|n| n != 0) || quoted == Some("default")
        }
        // Target tools are defaults only. Leave inherited choices in place.
        ["env", name] | ["env", name, "value"]
            if name.starts_with("CC_") || name.starts_with("AR_") =>
        {
            quoted.is_some_and(|value| build_tool(name, value))
        }
        ["env", name, field @ ..] => {
            let valid = match *name {
                "RUST_TEST_THREADS"
                | "RAYON_NUM_THREADS"
                | "QUICKCHECK_TESTS"
                | "QUICKCHECK_MAX_TESTS"
                | "QUICKCHECK_GENERATOR_SIZE"
                | "QUICKCHECK_MIN_TESTS_PASSED" => quoted.is_some_and(|value| {
                    value.bytes().all(|b| b.is_ascii_digit())
                        && value
                            .parse::<u64>()
                            .is_ok_and(|n| n > 0 || *name != "RUST_TEST_THREADS")
                }),
                "TERM" => quoted.is_some_and(|term| {
                    term.starts_with(|c: char| c.is_ascii_alphanumeric())
                        && term.bytes().all(|b| {
                            b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.' | b'+')
                        })
                }),
                "COLORTERM" => matches!(quoted, Some("" | "truecolor" | "24bit")),
                "NO_COLOR" | "CLICOLOR" | "CLICOLOR_FORCE" => {
                    matches!(quoted, Some("" | "0" | "1"))
                }
                "RUST_TEST_NOCAPTURE" => matches!(quoted, Some("0" | "1")),
                "RUST_BACKTRACE" | "RUST_LIB_BACKTRACE" => {
                    matches!(quoted, Some("0" | "1" | "full"))
                }
                _ => return false,
            };
            match field {
                [] | ["value"] => valid,
                ["force"] => boolean,
                _ => false,
            }
        }
        _ if manifest_setting(text) => boolean,
        ["target-applies-to-host"]
        | [
            "unstable",
            "any-build-script-metadata"
            | "dual-proc-macros"
            | "panic-abort-tests"
            | "hint-msrv"
            | "checksum-freshness"
            | "fine-grain-locking"
            | "mtime-on-use"
            | "rustc-unicode"
            | "embed-metadata"
            | "build-dir-new-layout"
            | "build-analysis"
            | "mem-stats"
            | "section-timings",
        ]
        | ["net", "offline"]
        | ["build", "incremental" | "sbom"]
        | ["build", "analysis", "enabled"]
        | [
            "unstable",
            "binary-dep-depinfo"
            | "rustdoc-depinfo"
            | "rustdoc-scrape-examples"
            | "rustdoc-mergeable-info"
            | "rustdoc-map",
        ] => boolean,
        ["resolver", "feature-unification"] => {
            matches!(quoted, Some("package" | "selected" | "workspace"))
        }
        ["resolver", "incompatible-rust-versions"] => matches!(quoted, Some("allow" | "fallback")),
        ["net", "retry"] => number.is_some(),
        ["term", "quiet" | "verbose" | "hyperlinks" | "unicode"]
        | ["term", "progress", "term-integration"] => boolean,
        ["term", "color"] | ["term", "progress", "when"] => {
            matches!(quoted, Some("auto" | "always" | "never"))
        }
        ["term", "progress", "width"] => number.is_some_and(|n| n > 0),
        ["profile", profile, path @ ..] if bare_name(profile) => {
            let field = match path {
                [field] | ["build-override", field] => field,
                ["package", spec @ .., field] if package_key(spec) => field,
                _ => return false,
            };
            match *field {
                "opt-level" => matches!(number, Some(0..=3)) || matches!(quoted, Some("s" | "z")),
                "codegen-units" => number.is_some_and(|n| n > 0),
                "incremental" | "debug-assertions" | "overflow-checks" | "hint-mostly-unused" => {
                    boolean
                }
                "debug" => {
                    boolean
                        || matches!(number, Some(0..=2))
                        || matches!(
                            quoted,
                            Some(
                                "none"
                                    | "line-directives-only"
                                    | "line-tables-only"
                                    | "limited"
                                    | "full"
                            )
                        )
                }
                "strip" => boolean || matches!(quoted, Some("none" | "debuginfo" | "symbols")),
                "split-debuginfo" => matches!(quoted, Some("off" | "packed" | "unpacked")),
                "trim-paths" => matches!(quoted, Some("none" | "object" | "all")),
                "inherits" if path.len() == 1 => quoted.is_some_and(bare_name),
                "rpath" if path.len() == 1 => boolean,
                "panic" if path.len() == 1 => matches!(quoted, Some("unwind" | "abort")),
                "lto" if path.len() == 1 => {
                    boolean || matches!(quoted, Some("off" | "thin" | "fat"))
                }
                _ => false,
            }
        }
        _ => false,
    }
}

// Cargo resolves paths in a --config file from the directory containing
// its parent. Snapshot supported values before target selection so
// discovery and the final build see exactly the same configuration.
fn collect_settings(
    table: &toml::Table,
    prefix: &str,
    base: &std::path::Path,
    flags: &mut Vec<String>,
) -> crate::Result<()> {
    const INVALID: &str = "unsupported inline --config file setting";
    for (key, item) in table {
        let part = if bare_name(key) {
            key.clone()
        } else if (prefix.starts_with("profile.") && prefix.ends_with(".package"))
            || (prefix == "target" && key.starts_with("cfg(") && key.ends_with(')'))
        {
            serde_json::to_string(key)?
        } else {
            return Err(INVALID.into());
        };
        let name = if prefix.is_empty() {
            part
        } else {
            format!("{prefix}.{part}")
        };
        let value = match item {
            toml::Value::Array(_) if name == "paths" => {
                let paths = config_args(item).ok_or(INVALID)?;
                if paths.iter().any(|path| path.is_empty()) {
                    return Err(INVALID.into());
                }
                serde_json::to_string(
                    &paths.iter().map(|path| base.join(path)).collect::<Vec<_>>(),
                )?
            }
            _ if target_field(&name) == Some("runner") => {
                let mut args = config_args(item).ok_or(INVALID)?;
                // Only the runner program has a file-relative base. Arguments
                // and bare program names are interpreted at execution time.
                let program;
                if args[0].contains('/')
                    && !args[0].starts_with('/')
                    && base != std::env::current_dir()?
                {
                    program = base.join(args[0]);
                    args[0] = program.to_str().ok_or(INVALID)?;
                }
                if item.is_str() {
                    if args[0].contains(char::is_whitespace) {
                        return Err("use a Cargo runner array for paths containing spaces".into());
                    }
                    serde_json::to_string(&args.join(" "))?
                } else {
                    serde_json::to_string(&args)?
                }
            }
            toml::Value::Table(children) => {
                collect_settings(children, &name, base, flags)?;
                continue;
            }
            toml::Value::String(path)
                if matches!(
                    name.as_str(),
                    "build.target-dir"
                        | "build.build-dir"
                        | "build.dep-info-basedir"
                        | "build.artifact-dir"
                ) || dependency_path(&name.split('.').collect::<Vec<_>>()) =>
            {
                // Cargo expands absolute roots after selecting the workspace.
                // A hash by itself is relative to the config file's normal base.
                let build_dir = name == "build.build-dir";
                let root = if build_dir {
                    path.strip_prefix("{workspace-root}")
                        .or_else(|| path.strip_prefix("{cargo-cache-home}"))
                } else {
                    None
                };
                let rest = root.unwrap_or(path);
                let valid = if build_dir {
                    !rest
                        .replace("{workspace-path-hash}", "")
                        .contains(['{', '}'])
                } else {
                    !rest.contains(['{', '}'])
                };
                if path.is_empty() || !valid {
                    return Err(INVALID.into());
                }
                if root.is_some() {
                    serde_json::to_string(path)?
                } else {
                    serde_json::to_string(&base.join(path))?
                }
            }
            toml::Value::String(value) => serde_json::to_string(value)?,
            toml::Value::Integer(n) => n.to_string(),
            toml::Value::Boolean(b) => b.to_string(),
            toml::Value::Array(items)
                if matches!(
                    name.as_str(),
                    "build.target"
                        | "unstable.build-std"
                        | "unstable.build-std-features"
                        | "unstable.allow-features"
                ) || flag_key(&name)
                    || links_field(&name).is_some() =>
            {
                let values = items
                    .iter()
                    .map(toml::Value::as_str)
                    .collect::<Option<Vec<_>>>()
                    .ok_or(INVALID)?;
                serde_json::to_string(&values)?
            }
            _ => return Err(INVALID.into()),
        };
        let setting = format!("{name}={value}");
        validate(&[&setting])?;
        flags.push(format!("--config={setting}"));
    }
    Ok(())
}

fn file_settings(
    root: std::path::PathBuf,
    flags: &mut Vec<String>,
    mut files: Option<&mut crate::watch::ConfigFiles>,
) -> crate::Result<()> {
    use std::path::{Path, PathBuf};
    const INVALID: &str = "unsupported inline --config file";
    enum Input {
        Read(PathBuf, bool),
        Apply(PathBuf, toml::Table),
    }

    // Load includes left to right, then the containing table. Cargo rejects
    // a repeated file within one include tree, even in a sibling branch.
    let mut pending = vec![Input::Read(root, false)];
    let mut seen = std::collections::HashSet::new();
    while let Some(input) = pending.pop() {
        let (path, optional) = match input {
            Input::Read(path, optional) => (path, optional),
            Input::Apply(dir, table) => {
                let base = dir.parent().unwrap_or(Path::new("/"));
                collect_settings(&table, "", base, flags)?;
                continue;
            }
        };
        // Include a missing optional file so its creation invalidates the plan.
        if let Some(files) = files.as_deref_mut() {
            files.record(&path);
        }
        match fs::symlink_metadata(&path) {
            Err(e) if optional && e.kind() == io::ErrorKind::NotFound => continue,
            Ok(meta) if meta.is_file() => (),
            _ => return Err(INVALID.into()),
        }
        if !seen.insert(path.canonicalize()?) {
            return Err("cycle in inline --config include".into());
        }
        let mut table: toml::Table = toml::from_str(&fs::read_to_string(&path)?)
            .map_err(|_| "invalid Cargo --config file")?;
        let includes = table.remove("include");
        let dir = path.parent().ok_or(INVALID)?;
        pending.push(Input::Apply(dir.to_owned(), table));
        if let Some(items) = includes {
            for item in items.as_array().ok_or(INVALID)?.iter().rev() {
                let (name, optional) = match item {
                    toml::Value::String(name) => (name.as_str(), false),
                    toml::Value::Table(entry) => {
                        if entry
                            .keys()
                            .any(|k| !matches!(k.as_str(), "path" | "optional"))
                        {
                            return Err(INVALID.into());
                        }
                        let name = entry
                            .get("path")
                            .and_then(toml::Value::as_str)
                            .ok_or(INVALID)?;
                        let optional = match entry.get("optional") {
                            Some(value) => value.as_bool().ok_or(INVALID)?,
                            None => false,
                        };
                        (name, optional)
                    }
                    _ => return Err(INVALID.into()),
                };
                if !name.ends_with(".toml") {
                    return Err(INVALID.into());
                }
                pending.push(Input::Read(dir.join(name), optional));
            }
        }
    }
    Ok(())
}

pub(crate) fn expand_files(
    flags: Vec<String>,
    mut files: Option<&mut crate::watch::ConfigFiles>,
) -> crate::Result<Vec<String>> {
    if !flags
        .iter()
        .any(|s| s == "--config" || s.starts_with("--config="))
    {
        return Ok(flags);
    }
    let mut result = Vec::with_capacity(flags.len());
    let mut args = flags.into_iter();
    while let Some(flag) = args.next() {
        let value = if flag == "--config" {
            args.next().ok_or("missing argument to --config")?
        } else if let Some(value) = flag.strip_prefix("--config=") {
            value.to_owned()
        } else {
            result.push(flag);
            continue;
        };
        // A slash before the first '=' marks an explicit path. A slash in
        // the value of an inline assignment does not.
        if value
            .split_once('=')
            .is_some_and(|(key, _)| !key.contains('/') || allowed(&value))
        {
            result.push(format!("--config={value}"));
            continue;
        }
        if value.starts_with('-') {
            return Err("unsupported inline --config file".into());
        }
        file_settings(
            std::env::current_dir()?.join(value),
            &mut result,
            files.as_deref_mut(),
        )?;
    }
    Ok(result)
}

pub(crate) fn overrides(flags: &[String]) -> crate::Result<Vec<&str>> {
    let mut args = flags.iter();
    let mut values = Vec::new();
    while let Some(arg) = args.next() {
        let value = if arg == "--config" {
            args.next().ok_or("missing argument to --config")?.as_str()
        } else if let Some(value) = arg.strip_prefix("--config=") {
            value
        } else {
            continue;
        };
        values.push(value);
    }
    Ok(values)
}

pub(crate) fn validate(values: &[&str]) -> crate::Result<()> {
    for &value in values {
        // Cargo treats an existing filename as a config file even when its
        // name looks exactly like a valid inline assignment.
        if !allowed(value)
            || !matches!(fs::symlink_metadata(value), Err(e) if e.kind() == io::ErrorKind::NotFound)
        {
            return Err("unsupported inline --config override for Cranelift".into());
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    #[test]
    fn inline_dynamic_musl_driver_is_target_specific() {
        for (target, arch) in [
            (crate::RV64_MUSL, "riscv64"),
            (crate::ARM64_MUSL, "aarch64"),
        ] {
            let driver = format!("-Clinker={arch}-linux-musl-gcc");
            let settings = format!(
                r#"["{driver}","-Ctarget-feature=-crt-static","-Clink-self-contained=no"]"#
            );
            assert!(super::allowed(&format!(
                "target.{target}.rustflags={settings}"
            )));
            assert!(super::allowed(&format!(
                "target.'{target}'.rustflags={settings}"
            )));
            assert!(!super::allowed(&format!(
                "target.{target}.rustflags=['{driver}']"
            )));
            for key in [
                "build.rustflags",
                "host.rustflags",
                "profile.dev.rustflags",
                "target.'cfg(unix)'.rustflags",
                "target.aarch64-unknown-linux-gnu.rustflags",
                "target.aarch64-unknown-linux-musl.rustdocflags",
            ] {
                assert!(!super::allowed(&format!("{key}={settings}")));
            }
        }
    }

    #[test]
    fn file_build_directory_templates() -> crate::Result<()> {
        let tmp = tempfile::tempdir()?;
        let base = tmp.path();
        for (path, anchored) in [
            ("{workspace-root}/cache", true),
            ("{cargo-cache-home}/cache/{workspace-path-hash}", true),
            ("cache/{workspace-path-hash}", false),
        ] {
            let table = toml::from_str(&format!("build.build-dir='{path}'"))?;
            let mut flags = Vec::new();
            super::collect_settings(&table, "", base, &mut flags)?;
            let expected = if anchored {
                std::path::PathBuf::from(path)
            } else {
                base.join(path)
            };
            let value = serde_json::to_string(&expected)?;
            assert_eq!(flags, [format!("--config=build.build-dir={value}")]);
        }
        for invalid in [
            "build.target-dir='{workspace-root}/cache'",
            "build.build-dir='{workspace-root}/{unknown}'",
        ] {
            let table = toml::from_str(invalid)?;
            assert!(super::collect_settings(&table, "", base, &mut Vec::new()).is_err());
        }
        Ok(())
    }

    #[test]
    fn remap_paths() {
        for assignment in [
            r#"build.rustflags="--remap-path-prefix=src=crate --remap-path-scope=diagnostics,macro""#,
            r#"build.rustdocflags=["--remap-path-prefix", "source dir=docs"]"#,
            r#"target.'cfg(unix)'.rustflags=["--remap-path-prefix=src="]"#,
        ] {
            assert!(super::allowed(assignment));
        }
        for bad in [
            r#"["--remap-path-prefix=src"]"#,
            r#"["--remap-path-prefix", "@args=src"]"#,
            r#"["--remap-path-prefix", "-Zcodegen-backend=other"]"#,
            r#"["--remap-path-scope=macro,"]"#,
            r#"["--remap-path-scope", "unknown"]"#,
        ] {
            assert!(!super::allowed(&format!("build.rustflags={bad}")));
        }
    }

    #[test]
    fn lint_flags() {
        for assignment in [
            r#"build.rustflags="-Dwarnings --cap-lints warn""#,
            r#"build.rustdocflags=["--cap-lints=allow"]"#,
            r#"build.rustflags="-Dwarnings -W rust-2018-idioms --cfg ci""#,
            r#"target.'cfg(unix)'.rustdocflags=["--deny=rustdoc::broken_intra_doc_links"]"#,
            r#"profile.dev.rustflags=["--force-warn", "clippy::pedantic", "-Funsafe_code"]"#,
        ] {
            assert!(super::allowed(assignment));
        }
        for bad in [
            r#"["--cap-lints"]"#,
            r#"["--cap-lints=force-warn"]"#,
            r#"["--cap-lints", "-Zcodegen-backend=other"]"#,
            r#"["-Whelp"]"#,
            r#"["-D"]"#,
            r#"["-A", "@file"]"#,
            r#"["--forbid", "-Zcodegen-backend=other"]"#,
            r#"["-W", "clippy::"]"#,
            r#"["--allow=warnings\u001f-Zbad"]"#,
        ] {
            assert!(!super::allowed(&format!("build.rustflags={bad}")));
        }
    }

    #[test]
    fn prebuilt_library_settings() {
        let key = "target.aarch64-unknown-linux-gnu.nativeprobe";
        for item in [
            "rustc-link-lib=['static=probe','m']",
            "rustc-link-search=['native=/opt/lib']",
            "rustc-cfg=['vendored']",
            "root='/opt/native'",
            "include='/opt/native/include'",
            "libdir='/opt/native/lib'",
        ] {
            assert!(super::allowed(&format!("{key}.{item}")));
        }
        for item in [
            "rustc-link-lib='m'",
            "root='relative'",
            "include=['/headers']",
            r#"libdir="/opt/lib\nRUSTC=other""#,
            "rustc-link-lib=['@args']",
            "rustc-link-search=['native=relative']",
            "rustc-cfg=['-Clinker=other']",
            "rustc-flags=['-Cpanic=abort']",
            "rustc-env.RUSTC='other'",
        ] {
            assert!(!super::allowed(&format!("{key}.{item}")));
        }
    }

    #[test]
    fn native_archive_flags() {
        for flag in [
            "-Lnative=/tmp/native libs",
            "--library-path=native=/tmp/native libs",
        ] {
            assert!(super::allowed(&format!("build.rustdocflags=['{flag}']")));
        }
        assert!(!super::allowed(
            "build.rustflags=['--library-path=native=/lib']"
        ));
        assert!(!super::allowed(
            "build.rustdocflags=['--library-path=dependency=/lib']"
        ));
        for flags in [
            "['-Lnative=/tmp/native libs','-ldylib=probe']",
            "['-Lnative=/tmp/native libs','-lstatic=probe']",
            "['-L','native=/tmp/native libs','-l','static=probe']",
        ] {
            assert!(super::allowed(&format!("build.rustflags={flags}")));
            assert!(!super::allowed(&format!("build.rustdocflags={flags}")));
        }
        for flag in [
            "-L",
            "-Lnative=relative",
            "-Ldependency=/tmp",
            "-L@args",
            "-l",
            "-lstatic=",
            "-lstatic=-other",
            "-lstatic=../probe",
            "-ldylib=../probe",
            "-ldylib=@other",
            "-lstatic:+whole-archive=probe",
            "-l@args",
        ] {
            assert!(!super::allowed(&format!("build.rustflags=['{flag}']")));
        }
    }

    #[test]
    fn codegen_units_and_panic_overrides() {
        for key in [
            "build.rustflags",
            "target.aarch64-unknown-linux-gnu.rustflags",
            "target.'cfg(unix)'.rustflags",
        ] {
            for value in [
                "['-Cpanic=abort','-Ccodegen-units=1']",
                "['-C','panic=unwind','--codegen=codegen-units=2']",
            ] {
                assert!(super::allowed(&format!("{key}={value}")));
            }
            for value in [
                "panic=immediate-abort",
                "panic=abort -Clinker=other",
                "codegen-units=0",
                "codegen-units=-1",
            ] {
                assert!(!super::allowed(&format!("{key}=['-C{value}']")));
            }
        }
        for key in [
            "profile.dev.rustflags",
            "host.rustflags",
            "build.rustdocflags",
            "target.aarch64-unknown-linux-gnu.rustdocflags",
        ] {
            assert!(!super::allowed(&format!("{key}=['-Cpanic=abort']")));
        }
    }

    #[test]
    fn profile_input_flags() {
        for key in [
            "build.rustflags",
            "target.aarch64-unknown-linux-gnu.rustflags",
            "target.'cfg(unix)'.rustflags",
        ] {
            for args in [
                r#"["-Cprofile-sample-use=/data/arm sample=1.prof"]"#,
                r#"["--codegen","profile_use=../host.prof"]"#,
                r#"["-C","profile_sample_use=sample.txt"]"#,
            ] {
                assert!(super::allowed(&format!("{key}={args}")));
                assert!(super::uses_profile(&format!("{key}={args}")));
            }
            assert!(!super::uses_profile(&format!("{key}=['-Cdebuginfo=2']")));
            for arg in [
                "profile-use=",
                "profile-sample-use=@args",
                "profile-use=-Clinker=other",
                "profile-generate=logs",
                r"profile-use=data\u001f-Clinker=other",
            ] {
                assert!(!super::allowed(&format!(r#"{key}=["-C{arg}"]"#)));
            }
        }
        for key in [
            "host.rustflags",
            "profile.dev.rustflags",
            "build.rustdocflags",
            "target.aarch64-unknown-linux-gnu.rustdocflags",
        ] {
            assert!(!super::allowed(&format!("{key}=['-Cprofile-use=input']")));
        }
    }

    #[test]
    fn cpu_and_stack_settings() {
        for flag in ["-g", "-O"] {
            assert!(super::allowed(&format!(r#"build.rustflags=["{flag}"]"#)));
            assert!(!super::allowed(&format!(
                r#"build.rustdocflags=["{flag}"]"#
            )));
        }
        for key in ["build.rustflags", "build.rustdocflags"] {
            for args in [
                r#""-Ctarget-cpu=native -C target-feature=+sse4.2,-avx""#,
                r#""-Cforce-frame-pointers --codegen=force-unwind-tables=on""#,
                r#""-Cdebug-assertions -Coverflow-checks=no -Copt-level=s""#,
                r#"["-Cdebug_assertions=no","--codegen","codegen_units=1","-C","relocation_model=pic","--codegen=force_frame_pointers=yes"]"#,
                r#""-Cprefer-dynamic -Crpath=yes""#,
                r#""-Csymbol-mangling-version=v0 -Clink-dead-code=yes""#,
                r#"["--codegen","symbol-mangling-version=v0","-C","link-dead-code=no"]"#,
                r#""-Cembed-bitcode=no -Clto=off -Clinker-flavor=gcc -Clinker-features=-lld""#,
                r#"["-C","link-self-contained=no","--codegen=link-arg=-fuse-ld=bfd"]"#,
                r#""-Cdebuginfo=line-tables-only -Csplit-debuginfo=unpacked""#,
                r#"["--codegen","debuginfo=2","-C","split-debuginfo=packed"]"#,
                r#""-Crelocation-model=pie -Ccode-model=small -Cstrip=symbols""#,
                r#"["--codegen","code-model=large","-C","relocation-model=static","-Cstrip=debuginfo"]"#,
                r#"["--codegen","debug-assertions=on","-C","overflow-checks","-Copt-level=3"]"#,
                r#"["--codegen","force-frame-pointers=no","-C","force-unwind-tables"]"#,
                r#"["--codegen=target-cpu=x86-64-v3","--codegen","target-feature=+aes"]"#,
            ] {
                assert!(super::allowed(&format!("{key}={args}")));
            }
            for arg in [
                "target-cpu=help",
                "target_cpu=help",
                "linker_features=+lld",
                "link_arg=-fuse-ld=lld",
                "codegen_units=0",
                "force-frame-pointers=bogus",
                "opt-level=4",
                "prefer-dynamic=@args",
                "symbol-mangling-version=v0 -Clinker=other",
                "symbol-mangling-version=unknown",
                "link-dead-code=@file",
                "lto",
                "embed-bitcode=yes",
                "linker-flavor=lld",
                "linker-features=+lld,-lld",
                "link-self-contained=yes",
                "link-arg=-fuse-ld=lld",
                "link-args=-fuse-ld=bfd -Wl,other",
                "rpath=-Wl,other",
                "debuginfo=3",
                "split-debuginfo=unpacked -Cstrip=none",
                "code-model=tiny",
                "relocation-model=pic -Clinker=other",
                "strip=all",
                "opt-level=3 -Clinker=other",
                "debug-assertions=",
                "overflow-checks=1",
                "force-unwind-tables=",
                "force-frame-pointers=yes -Clinker=other",
                "target-cpu=@file",
                "target-feature=avx",
                "target-feature=+sse2,",
                "target-feature=+sse2 -Clinker=other",
                "codegen-backend=llvm",
                "linker=other",
            ] {
                assert!(!super::allowed(&format!(r#"{key}=["-C","{arg}"]"#)));
            }
        }
    }

    #[test]
    fn cfg_rustflags_only() {
        for value in [
            r#"build.rustflags="--cfg probe --check-cfg=cfg(probe)""#,
            r#"build.rustflags=["--cfg", 'flavor="some value"', "--check-cfg", 'cfg(flavor, values("some value"))']"#,
        ] {
            assert!(super::allowed(value), "{value}");
        }
        for value in [
            r#"build.rustflags=["--cfg"]"#,
            r#"build.rustflags=["--cfg", "@args"]"#,
            r#"build.rustflags=["--cfg=ok", "-Zcodegen-backend=other"]"#,
            r#"build.rustflags=["--cfg", "ok\u001f-Zcodegen-backend=other"]"#,
            r#"build.rustflags=["--check-cfg", "-Cpanic=abort"]"#,
            r#"build.rustflags=[1]"#,
        ] {
            assert!(!super::allowed(value), "{value}");
        }
    }

    #[test]
    fn quoted_target_flags() -> crate::Result<()> {
        assert!(super::allowed(&format!(
            r#"target."{}".rustflags=["--cfg=probe"]"#,
            crate::TARGET
        )));
        assert!(!super::allowed(
            r#"target."unknown".rustflags=["--cfg=probe"]"#
        ));
        let assignment = r#"target.'cfg(target_os = "linux")'.rustflags=["--cfg=linux_ci"]"#;
        assert!(super::allowed(assignment));
        let mut args = Vec::new();
        super::collect_settings(
            &toml::from_str(assignment)?,
            "",
            std::path::Path::new("."),
            &mut args,
        )?;
        let overrides = super::overrides(&args)?;
        assert_eq!(overrides.len(), 1);
        super::validate(&overrides)?;
        assert!(super::allowed(
            r#"target."cfg(unix)".rustdocflags="--cfg docsrs""#
        ));
        for invalid in [
            r#"target.'cfg(unix)'.rustflags=["--cfg=ok", "-Zcodegen-backend=other"]"#,
            r#"target.'cfg(unix)'.rustdocflags=["@args"]"#,
            r#"target.'cfg(unix)'.runner=[]"#,
            r#"target.'cfg(unix)'.rustflags.extra=["--cfg=ok"]"#,
            r#"target.'cfg(unix)'={rustflags=["--cfg=ok"],runner="program"}"#,
        ] {
            assert!(!super::allowed(invalid));
        }
        Ok(())
    }

    #[test]
    fn target_rustflags_only() {
        for target in [crate::TARGET, crate::ARM64, crate::RV64, crate::S390X] {
            let key = format!("target.{target}.rustflags");
            assert!(super::allowed(&format!(r#"{key}=["--cfg=probe"]"#)));
            assert!(!super::allowed(&format!(
                r#"{key}=["--cfg=probe", "-Zcodegen-backend=other"]"#
            )));
        }
        assert!(!super::allowed(
            r#"target.unknown.rustflags=["--cfg=probe"]"#
        ));
    }

    #[test]
    fn documentation_settings_are_rustdoc_only() {
        for flags in [
            r#"["--document-private-items","--default-theme","ayu"]"#,
            r#"["-Zunstable-options","--output-format=json"]"#,
            r#""-Zunstable-options --output-format html --show-type-layout --generate-link-to-definition --enable-index-page""#,
            r#"["-w","html"]"#,
            r#""--default-theme=dark --document-private-items""#,
            r#""--default-theme=light""#,
            r#"["-Zunstable-options","--document-hidden-items","--sort-modules-by-appearance"]"#,
            r#""-Z unstable-options --display-doctest-warnings""#,
        ] {
            assert!(super::allowed(&format!("build.rustdocflags={flags}")));
            assert!(!super::allowed(&format!("build.rustflags={flags}")));
        }
        for flags in [
            r#"["--document-private-items=1"]"#,
            r#"["-Zunstable-options","--document-hidden-items=1"]"#,
            r#"["-Z","codegen-backend=llvm"]"#,
            r#"["-Zunstable-options","--test-builder=other"]"#,
            r#"["--document-private-items","--test-builder=other"]"#,
            r#"["--default-theme"]"#,
            r#"["--default-theme","@file"]"#,
            r#"["--output-format"]"#,
            r#"["--output-format","@args"]"#,
            r#"["-w","--test-builder=other"]"#,
            r#"["--show-type-layout=1"]"#,
        ] {
            assert!(!super::allowed(&format!("build.rustdocflags={flags}")));
        }
    }

    #[test]
    fn doctest_args_only_for_rustdoc() {
        for flags in [
            r#"["--test-args","--ignored"]"#,
            r#""--test-args=--list""#,
            r#"["-Zunstable-options","--merge-doctests","no","--no-run"]"#,
            r#""-Zunstable-options --merge-doctests=auto --no-capture""#,
            r#""-Zunstable-options --merge-doctests=yes""#,
        ] {
            for key in ["build", "target.'cfg(unix)'"] {
                assert!(super::allowed(&format!("{key}.rustdocflags={flags}")));
                assert!(!super::allowed(&format!("{key}.rustflags={flags}")));
            }
        }
        for flags in [
            r#"["--test-args"]"#,
            r#"["--merge-doctests"]"#,
            r#"["--merge-doctests=always"]"#,
            r#"["--merge-doctests","--test-builder=other"]"#,
            r#"["--no-run=true"]"#,
            r#"["--test-args","@file"]"#,
            r#"["--test-args=@file"]"#,
            r#"["--test-args=--ignored","--test-builder=other"]"#,
        ] {
            assert!(!super::allowed(&format!("build.rustdocflags={flags}")));
        }
    }

    #[test]
    fn docsrs_cfg_only() {
        for key in [
            "build.rustdocflags".to_owned(),
            format!("target.{}.rustdocflags", crate::TARGET),
        ] {
            assert!(super::allowed(&format!(r#"{key}=["--cfg", "docsrs"]"#)));
            assert!(super::allowed(&format!(r#"{key}="--cfg=docsrs""#)));
            for bad in ["-Zcodegen-backend=other", "--test-builder=other", "@file"] {
                assert!(!super::allowed(&format!(
                    r#"{key}=["--cfg=docsrs","{bad}"]"#
                )));
            }
        }
    }

    #[test]
    fn runtime_environment() {
        for setting in [
            r#"env.RUST_TEST_THREADS="2""#,
            "env.RUST_TEST_THREADS.force=true",
            "env.RAYON_NUM_THREADS='0'",
            "env.RAYON_NUM_THREADS.value='2'",
            "env.RAYON_NUM_THREADS.force=true",
            "env.QUICKCHECK_TESTS.value='5'",
            "env.QUICKCHECK_MAX_TESTS='10'",
            "env.QUICKCHECK_MIN_TESTS_PASSED='0'",
            "env.QUICKCHECK_GENERATOR_SIZE.force=true",
            "env.CC_riscv64gc_unknown_linux_gnu='riscv64-linux-gnu-gcc'",
            "env.AR_riscv64gc-unknown-linux-gnu.value='riscv64-linux-gnu-ar'",
            "env.TERM='xterm-256color'",
            "env.COLORTERM='24bit'",
            "env.NO_COLOR='1'",
            "env.CLICOLOR.force=false",
            "env.CLICOLOR_FORCE.value=''",
            "env.RUST_TEST_NOCAPTURE.value='1'",
            "env.RUST_BACKTRACE='full'",
            "env.RUST_LIB_BACKTRACE='0'",
        ] {
            assert!(super::allowed(setting));
        }
        for setting in [
            "env.RUST_TEST_THREADS='0'",
            "env.NO_COLOR='full'",
            "env.RUST_TEST_THREADS=2",
            "env.RAYON_NUM_THREADS=2",
            "env.RAYON_NUM_THREADS=''",
            "env.RAYON_NUM_THREADS='-1'",
            "env.RAYON_NUM_THREADS='18446744073709551616'",
            "env.RAYON_NUM_THREADS.relative=true",
            "env.QUICKCHECK_TESTS='-1'",
            "env.QUICKCHECK_TESTS=5",
            "env.QUICKCHECK_OTHER.force=true",
            "env.CC='gcc'",
            "env.CC_unknown='gcc'",
            "env.AR_riscv64gc_unknown_linux_gnu='aarch64-linux-gnu-ar'",
            "env.CC_riscv64gc_unknown_linux_gnu='gcc'",
            "env.CC_riscv64gc_unknown_linux_gnu.force=true",
            "env.AR_riscv64gc_unknown_linux_gnu.relative=true",
            "env.TERM='../term'",
            "env.COLORTERM='full'",
            "env.RUST_BACKTRACE.relative=true",
            "env.RUST_TEST_NOCAPTURE='full'",
            "env.RUSTC.force=true",
            "env.RUSTFLAGS='1'",
            "env.RUSTLE_BACKEND.value='1'",
            "env.RUST_BACKTRACE='1'\nenv.RUSTC='1'",
        ] {
            assert!(!super::allowed(setting));
        }
    }

    #[test]
    fn scalar_values_only() {
        for value in [
            "build.target-dir='output dir'",
            "build.artifact-dir='exports'",
            "build.warnings='warn'",
            "build.warnings='allow'",
            "build.warnings='deny'",
            "build.dep-info-basedir='.'",
            "'build' . dep-info-basedir='project dir'",
            r#"'build' . "target-dir" = 'output dir'"#,
            r#""build".'build-dir' = "cache dir""#,
            "term.color='never'",
            "unstable.feature-unification=true",
            "unstable.public-dependency=true",
            "unstable.profile-hint-mostly-unused=false",
            "unstable.hint-min-opt-level=true",
            "unstable.minimal-versions=true",
            "unstable.direct-minimal-versions=true",
            "unstable.avoid-dev-deps=true",
            "build.fingerprint='content'",
            "build.fingerprint='mtime'",
            "unstable.rustc-unicode=true",
            "unstable.root-dir='../repo root'",
            "unstable.mtime-on-use=true",
            "unstable.mtime-on-use=false",
            "unstable.fine-grain-locking=true",
            "unstable.fine-grain-locking=false",
            "unstable.checksum-freshness=true",
            "unstable.checksum-freshness=false",
            "unstable.hint-msrv=true",
            "unstable.hint-msrv=false",
            "unstable.panic-abort-tests=true",
            "unstable.panic-abort-tests=false",
            "unstable.host-config=true",
            "unstable.target-applies-to-host=true",
            "target-applies-to-host=false",
            "host.linker='gcc'",
            "unstable.any-build-script-metadata=true",
            "unstable.dual-proc-macros=true",
            "unstable.embed-metadata=true",
            "unstable.build-dir-new-layout=false",
            "unstable.build-analysis=true",
            "unstable.mem-stats=true",
            "unstable.section-timings=false",
            "host.rustflags=['--cfg=build_probe']",
            "resolver.feature-unification='workspace'",
            "resolver.feature-unification='selected'",
            "resolver.feature-unification='package'",
            "resolver.incompatible-rust-versions='allow'",
            "resolver.incompatible-rust-versions='fallback'",
            "source.crates-io.replace-with='vendored-sources'",
            "source.vendored-sources.directory='vendor root'",
            "source.cache.local-registry='archive root'",
            "patch.crates-io.vendor_probe.path='local checkout'",
            "patch.crates-io.first.package='vendor_probe'",
            "target.x86_64-unknown-linux-gnu.runner='./runner --verbose'",
            "target.aarch64-unknown-linux-gnu.runner=['qemu-aarch64','-L','guest root']",
            "build.rustflags='--cfg project_ci --check-cfg=cfg(project_ci)'",
            "target.aarch64-unknown-linux-gnu.rustdocflags=['--cfg=doc_ci']",
            "target.'cfg(unix)'.linker='gcc'",
            "target.'riscv64gc-unknown-linux-gnu'.linker='riscv64-linux-gnu-gcc'",
            "target.'cfg(target_arch=\"riscv64\")'.linker='riscv64-linux-gnu-gcc'",
            "unstable.profile-rustflags=true",
            "unstable.codegen-backend=true",
            "unstable.panic-immediate-abort=true",
            "unstable.bindeps=true",
            "unstable.build-std=[]",
            "unstable.build-std=['core','alloc']",
            "unstable.build-std-features=['compiler-builtins-mem']",
            "unstable.allow-features=['trait_alias','bindeps']",
            "unstable.allow-features=[]",
            "unstable . profile-rustflags = true",
            "paths=['ci/path fork', 'local']",
            "profile.dev.rustflags=['--cfg=project_ci']",
            "profile.dev.build-override.rustflags=['--cfg','build_cfg']",
            "profile.dev.package.'dep@1.0'.rustflags=['--cfg','dep_cfg']",
            r#"target.'cfg(target_arch = "aarch64")'.rustflags=["--cfg=arm_ci"]"#,
            "term.quiet=true",
            "term.verbose=false",
            "term.hyperlinks=false",
            "term.unicode=true",
            "term.progress.term-integration=false",
            "term.progress.when='always'",
            "term.progress.width=80",
            "build.build-dir='cache dir'",
            "build.build-dir = \"{workspace-root}/tmp\"",
            "build.target='x86_64-unknown-linux-gnu'",
            "build.target=['host-tuple']",
            "build.target=['host-tuple','x86_64-unknown-linux-gnu', ]",
            "build.target=['host-tuple','aarch64-unknown-linux-gnu']",
            "build.target='aarch64-unknown-linux-gnu'",
            "build.target=['host-tuple', 'riscv64gc-unknown-linux-gnu', ]",
            r#"build.target = [ "x86_64-unknown-linux-gnu", ]"#,
            r#"'build' . "target" = 'thumbv7em-none-eabihf'"#,
            "build.jobs=-1",
            "build.jobs='default'",
            "net.retry=0",
            "net.offline=true",
            "build.incremental=false",
            "build.analysis.enabled=true",
            "unstable.sbom=true",
            "unstable.binary-dep-depinfo=true",
            "unstable.rustdoc-depinfo=false",
            "unstable.rustdoc-scrape-examples=true",
            "unstable.rustdoc-mergeable-info=false",
            "unstable.rustdoc-map=true",
            "doc.extern-map.std='local'",
            "doc.extern-map.std='remote'",
            "doc.extern-map.std='https://std.invalid/'",
            "doc.extern-map.registries.crates-io='https://docs.invalid/{pkg_name}/{version}/'",
            "build.sbom=true",
            "build.sbom=false",
            "profile.release.opt-level='z'",
            "profile.quick-build.opt-level = 2",
            "profile.bench.codegen-units=16",
            "profile.test.debug=1",
            "profile.dev.debug='line-tables-only'",
            "profile.dev.debug=true",
            "profile.dev.rpath=true",
            "profile.dev.trim-paths='all'",
            "profile.dev.build-override.trim-paths='object'",
            "profile.dev.package.dep.trim-paths='none'",
            "profile.dev.package.'dep'.debug=1",
            "profile.dev.package.'dep@1.2.3'.strip=true",
            "profile.test.package.\"libc:0.2.189\".opt-level=2",
            "target.x86_64-unknown-linux-gnu.linker='gcc'",
            "target.aarch64-unknown-linux-gnu.linker='aarch64-linux-gnu-gcc'",
            "target.riscv64gc-unknown-linux-gnu.linker='riscv64-linux-gnu-gcc'",
            "target.s390x-unknown-linux-gnu.linker='s390x-linux-gnu-gcc'",
            "target.'cfg(target_arch=\"s390x\")'.linker='s390x-linux-gnu-gcc'",
            "profile.fast.inherits='release'",
            "profile.fast.panic='abort'",
            "profile.fast.strip=true",
            "profile.test.package.'*'.strip='debuginfo'",
            "profile.dev.build-override.split-debuginfo='unpacked'",
            "profile.dev.build-override.opt-level=1",
            "profile.dev.package.lib.incremental=true",
            "profile.dev.package.lib.hint-mostly-unused=true",
            "profile.test.package.serde_derive.debug=0",
            "profile.test.package.'*'.overflow-checks=false",
            "profile.test.package.\"*\".debug-assertions=true",
            "profile.dev.incremental=false",
            "profile.test.lto='thin'",
            "profile.test.lto=false",
        ] {
            let native = if crate::ARM_HOST {
                value
                    .replace("x86_64-unknown-linux-gnu", crate::ARM64)
                    .replace("aarch64-linux-gnu-gcc", "gcc")
            } else {
                value.to_owned()
            };
            assert!(super::allowed(&native), "{native}");
        }
        for value in [
            "config.toml",
            "target.'cfg(unix)'.rustflags=['-Clinker=other']",
            "target.'cfg(unix)'.linker='other'",
            "target.'riscv64gc-unknown-linux-gnu'.linker='gcc'",
            "target.'cfg(unix)'.linker=['gcc']",
            "target.'cfg(unix)'.linker='gcc -v'",
            "target.'cfg(unix)'.rustflags=['--cfg=ok']\nbuild.rustc='other'",
            "unstable.codegen-backend='llvm'",
            "unstable.other=true",
            "unstable.build-std=true",
            "unstable.build-std='core'",
            "unstable.build-std=[1]",
            "unstable.build-std-features=['--cfg=bad']",
            "unstable.allow-features=true",
            "unstable.allow-features='trait_alias'",
            "unstable.allow-features=['trait_alias',1]",
            "unstable.allow-features=['-Zbindeps']",
            "unstable.build-std-features=['']",
            "unstable.feature-unification='yes'",
            "unstable.public-dependency='false'",
            "unstable.hint-min-opt-level=1",
            "unstable.minimal-versions='all'",
            "unstable.direct-minimal-versions=1",
            "unstable.avoid-dev-deps='yes'",
            "build.fingerprint=true",
            "build.fingerprint='hash'",
            "unstable.rustc-unicode='true'",
            "unstable.root-dir=''",
            "unstable.root-dir=false",
            "unstable.mtime-on-use=1",
            "unstable.fine-grain-locking=1",
            "unstable.checksum-freshness='true'",
            "unstable.hint-msrv=1",
            "unstable.panic-abort-tests='true'",
            "unstable.host-config='yes'",
            "target-applies-to-host=0",
            "unstable.any-build-script-metadata='true'",
            "unstable.dual-proc-macros=1",
            "unstable.embed-metadata='yes'",
            "unstable.build-dir-new-layout=0",
            "unstable.build-analysis='true'",
            "unstable.mem-stats=1",
            "unstable.section-timings='no'",
            "host.rustflags=['-Cpanic=abort']",
            "host.unknown.rustflags=['--cfg=host']",
            "host.linker='other'",
            "host.unknown.linker='gcc'",
            "host.linker='aarch64-linux-gnu-gcc'",
            "unstable.profile-hint-mostly-unused=[]",
            "profile.dev.hint-mostly-unused=2",
            "resolver.feature-unification='all'",
            "resolver.feature-unification=true",
            "resolver.incompatible-rust-versions='deny'",
            "resolver.incompatible-rust-versions=true",
            "unstable . profile-rustflags = 1",
            "paths='fork'",
            "paths=['fork', '']",
            "paths=['fork', 42]",
            "profile.dev.rustflags='--cfg=project_ci'",
            "profile.dev.rustflags=['-Clto']",
            "profile.dev.package.*.rustflags=['--cfg=dep_cfg']",
            "build.rustflags=['--cfg','@flags']",
            "build.rustflags=['--cfg','-Clinker=other']",
            "build.rustflags=['--cfg=project_ci','-Zcodegen-backend=llvm']",
            "build.rustdocflags='--cfg'",
            "target.aarch64-unknown-linux-gnu.rustflags=['--cfg=ok','--check-cfg']",
            "build.rustflags=['--cfg=ok']\nbuild.rustc='other'",
            "target.bad.runner='wrapper'",
            "target.aarch64-unknown-linux-gnu.runner=[]",
            "target.aarch64-unknown-linux-gnu.runner=['ok',1]",
            "target.aarch64-unknown-linux-gnu.runner='ok'\nbuild.rustc='other'",
            "source.crates-io.replace-with='other.key'",
            "source.local.directory='vendor'\nbuild.rustc='other'",
            "source.local.registry='other'",
            "source.local.local-registry=''",
            "source.local.local-registry=['cache']",
            "patch.crates-io.vendor_probe.git='other'",
            "patch.crates-io.first.package=''",
            "patch.crates-io.first.package='other/name'",
            "patch.crates-io.vendor_probe.path='dir'\nbuild.rustc='other'",
            "source.local.directory=''",
            "build.target='other'",
            "build.target=[]",
            "build.target='foo-bar.json'",
            "build.target=['thumbv7em-none-eabihf','bad/name']",
            "'build.target'='x86_64-unknown-linux-gnu'",
            "build . 'target' = 'x86_64-unknown-linux-gnu' # comment",
            "build.target=['host-tuple',,'host-tuple']",
            "build.target=['host-tuple',,]",
            "build.target='host-tuple','aarch64-unknown-linux-gnu'",
            "build.target=['x86_64-unknown-linux-gnu','other']",
            "build.target=['x86_64-unknown-linux-gnu']\nbuild.rustc='other'",
            "build.build-dir=''",
            "build.artifact-dir=''",
            "build.artifact-dir=['exports']",
            "build.artifact-dir='exports'\nbuild.rustc='other'",
            "build.warnings='error'",
            "build.warnings=true",
            "build.dep-info-basedir=''",
            "build.dep-info-basedir=['.']",
            "build.build-dir='x'\nbuild.rustc='other'",
            "build.build-dir=123",
            "'build.build-dir'='cache'",
            "build.'target-dir'='out' # comment",
            "term.color='true'",
            "term.quiet='false'",
            "term.hyperlinks='false'",
            "term.unicode=0",
            "term.progress.term-integration='auto'",
            "term.progress.width=0",
            "term.progress.when='never'\nbuild.rustc='other'",
            "build.target-dir='out' # comment",
            "build.jobs=0",
            "build.analysis.enabled=1",
            "unstable.sbom=1",
            "unstable.binary-dep-depinfo='true'",
            "unstable.rustdoc-depinfo=1",
            "unstable.rustdoc-scrape-examples='true'",
            "unstable.rustdoc-mergeable-info=1",
            "unstable.rustdoc-map=1",
            "doc.extern-map.std='file:///tmp'",
            "doc.extern-map.std='https://'",
            "doc.extern-map.registries.demo='file:///tmp'",
            "doc.extern-map.registries.demo='https://'",
            "doc.extern-map.registries.demo='https://example.org'\nbuild.jobs=3",
            "build.sbom='true'",
            "build.analysis.enabled=\"true\"",
            "build.analysis.path=\"out\"",
            "build.jobs=01",
            "net.retry=-1",
            "net.retry=2\nnet.offline=false",
            "net.offline=true\r",
            "profile.dev.debug=4",
            "profile.dev.package.'libc@'.debug=1",
            "profile.dev.package.'libc@0.2.189'.extra.debug=1",
            "profile.dev.package.'libc@0.2.189'.rustflags=[]",
            "profile.dev.package.'libc@1\nbuild.rustc'.debug=1",
            "profile.dev.package.libc@0.2.189.debug=1",
            "target.x86_64-unknown-linux-gnu.linker='other'",
            "target.unknown.linker='gcc'",
            if crate::ARM_HOST {
                "target.aarch64-unknown-linux-gnu.linker='aarch64-linux-gnu-gcc'"
            } else {
                "target.aarch64-unknown-linux-gnu.linker='gcc'"
            },
            "target.aarch64-unknown-linux-gnu.linker='riscv64-linux-gnu-gcc'",
            "target.riscv64gc-unknown-linux-gnu.linker='aarch64-linux-gnu-gcc'",
            "profile.dev.package.lib.panic='abort'",
            "profile.dev.build-override.inherits='dev'",
            "profile.fast.inherits='release' # comment",
            "profile.fast.panic=true",
            "profile.dev.strip='full'",
            "profile.dev.split-debuginfo=true",
            "profile.dev.package.lib.incremental=0",
            "profile.dev.package.*.debug=0",
            "profile.dev.package..debug=1",
            "profile.dev.build-override.lto='fat'",
            "profile.dev.package.lib.lto=false",
            "profile.dev.package.lib.rpath=false",
            "profile.dev.build-override.rpath=true",
            "profile.dev.rpath='true'",
            "profile.dev.trim-paths=true",
            "profile.dev.package.dep.trim-paths='diagnostics'",
            "profile.dev.trim-paths=['all']",
            "profile.dev.package.lib.rustflags=[]",
            "profile...lto='fat'",
            "profile.dev.codegen-units=0",
            "profile.dev.opt-level='s' # comment",
            "profile.dev.debug={}",
            "profile.dev.lto='thin'\nbuild.rustc='other'",
        ] {
            assert!(!super::allowed(value), "{value}");
        }
    }
}
