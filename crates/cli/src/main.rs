//! Cargo external command and rustc wrapper. Keep the common build to one
//! Cargo invocation, with a cold compiler compatibility check per installation.
mod cranelift;
mod inline_config;
mod ohm;
mod resident;
mod target_config;
mod watch;

use std::{
    collections::hash_map::DefaultHasher,
    env,
    ffi::{OsStr, OsString},
    fs,
    hash::{Hash, Hasher},
    io,
    os::unix::{fs::MetadataExt, process::CommandExt},
    path::{Path, PathBuf},
    process::{Command, ExitCode},
};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const ARM_HOST: bool = cfg!(all(
    target_arch = "aarch64",
    target_os = "linux",
    target_env = "gnu"
));
const X64: &str = "x86_64-unknown-linux-gnu";
const X64_LINKER: &str = "x86_64-linux-gnu-gcc";
const TARGET: &str = if ARM_HOST { ARM64 } else { X64 };
const CARGO_HOST_TARGETS: [&str; 2] = [TARGET, "host-tuple"];
const ARM64: &str = "aarch64-unknown-linux-gnu";
const ARM64_MUSL: &str = "aarch64-unknown-linux-musl";
const ARM64_LINKER: &str = "aarch64-linux-gnu-gcc";
const S390X: &str = "s390x-unknown-linux-gnu";
const S390X_LINKER: &str = "s390x-linux-gnu-gcc";
const RV64: &str = "riscv64gc-unknown-linux-gnu";
const RV64_MUSL: &str = "riscv64gc-unknown-linux-musl";
const RV64_LINKER: &str = "riscv64-linux-gnu-gcc";
const NIGHTLY: &str = "nightly-2026-11-13";
const INSTALLED_BACKEND: &str = "lib/rustle/librustc_codegen_rustle.so";

fn cross_linker(target: &str) -> Option<&'static str> {
    match target {
        X64 if ARM_HOST => Some(X64_LINKER),
        ARM64 if !ARM_HOST => Some(ARM64_LINKER),
        ARM64_MUSL => Some(ARM64_LINKER),
        RV64 | RV64_MUSL => Some(RV64_LINKER),
        S390X => Some(S390X_LINKER),
        _ => None,
    }
}

fn installed(root: &Path) -> bool {
    // Either marker is enough. A broken installation must still fail the
    // normal compiler and manifest checks instead of searching a checkout.
    root.join("rustle-sysroot.json").is_file() || root.join(INSTALLED_BACKEND).is_file()
}

fn var(k: &str) -> String {
    env::var(k).unwrap_or_default()
}

fn option<'a>(args: &'a [String], key: &str) -> Result<Option<&'a str>> {
    for (i, arg) in args.iter().enumerate() {
        if arg == key {
            return Ok(Some(
                args.get(i + 1)
                    .ok_or_else(|| format!("missing argument to {key}"))?,
            ));
        }
        if let Some(value) = arg.strip_prefix(key).and_then(|s| s.strip_prefix('=')) {
            return Ok(Some(value));
        }
    }
    Ok(None)
}

// A no_main crate must select abort before rustc type checking. Only inspect
// explicit crate attributes at the beginning of the file. Projects using
// cfg_attr, generated crate roots, or custom startup can force the engine.
fn bare_root(flags: &[String]) -> bool {
    let manifest = env::var("CARGO_MANIFEST_PATH").ok();
    let Some(source) = flags
        .iter()
        .find(|s| s.ends_with(".rs") && !s.starts_with('-'))
        .or_else(|| {
            manifest
                .as_ref()
                .filter(|path| !Path::new(path).ends_with("Cargo.toml"))
        })
    else {
        return false;
    };
    // Cargo exposes OUT_DIR when this package has a custom build script.
    bare_file(Path::new(source), env::var_os("OUT_DIR").is_some())
}

// Keep only string contents relevant to an ABI or exported main name.
// Example code in documentation and other strings must not select C startup.
fn entry_literal(value: &str) -> &'static str {
    match value {
        "main" => r#""main""#,
        "C" => r#""C""#,
        "C-unwind" => r#""C-unwind""#,
        "system" => r#""system""#,
        "system-unwind" => r#""system-unwind""#,
        _ => r#""""#,
    }
}

fn source_token<'a>(text: &mut &'a str) -> Option<&'a str> {
    let mut rest = *text;
    while !rest.is_empty() {
        let source = rest.trim_start();
        if let Some(line) = source.strip_prefix("//") {
            rest = line.split_once('\n')?.1;
            continue;
        }
        if source.starts_with("/*") {
            let mut nested = 1;
            let mut i = 2;
            while nested > 0 {
                match source.as_bytes().get(i..i + 2)? {
                    b"/*" => nested += 1,
                    b"*/" => nested -= 1,
                    _ => {
                        i += 1;
                        continue;
                    }
                }
                i += 2;
            }
            rest = &source[i..];
            continue;
        }
        if let Some(tail) = source.strip_prefix('\'').and_then(|s| {
            // Character literals in macros such as doc = concat!(']').
            // Don't treat lifetime tokens as quoted text.
            let mut chars = s.strip_prefix('\\').unwrap_or(s).chars();
            chars.next()?;
            chars.as_str().strip_prefix('\'')
        }) {
            rest = tail;
        } else if let Some(s) = source
            .strip_prefix(['b', 'c'])
            .unwrap_or(source)
            .strip_prefix('r')
            && let Some(body) = s.trim_start_matches('#').strip_prefix('"')
        {
            let hashes = &s[..s.len() - body.len() - 1];
            let (value, tail) = body.split_once(&format!("\"{hashes}"))?;
            *text = tail;
            return Some(entry_literal(value));
        } else if let Some(mut body) = source.strip_prefix('"') {
            loop {
                let i = body.find(['"', '\\'])?;
                if body.as_bytes()[i] == b'"' {
                    *text = &body[i + 1..];
                    return Some(entry_literal(&source[1..source.len() - text.len() - 1]));
                }
                let mut chars = body[i + 1..].chars();
                chars.next()?;
                body = chars.as_str();
            }
        } else {
            let word = source.strip_prefix("r#").unwrap_or(source);
            let tail = word.trim_start_matches(|c: char| c.is_alphanumeric() || c == '_');
            rest = if tail.len() == word.len() {
                &source[source.chars().next()?.len_utf8()..]
            } else {
                tail
            };
        }
        *text = rest;
        return Some(&source[..source.len() - rest.len()]);
    }
    None
}

// Scan crate attributes up to the first item. Only unquoted, top-level
// #![no_main] selects a Rustle entry point. The attribute can span lines,
// share a line with other attributes, or contain comments between tokens.
fn entry_body(text: &str) -> Option<&str> {
    let mut rest = text.trim_start_matches('\u{feff}');
    loop {
        // Cargo scripts can embed a TOML manifest after the shebang.
        let source = rest.trim_start();
        if source.starts_with("---") {
            let fence = &source[..source.len() - source.trim_start_matches('-').len()];
            rest = source.split_once(&format!("\n{fence}"))?.1;
        }
        if source_token(&mut rest)? != "#" || source_token(&mut rest)? != "!" {
            return None;
        }
        if source_token(&mut rest)? != "[" {
            // Script shebang.
            rest = rest.split_once('\n')?.1;
            continue;
        }
        let mut depth = 1;
        let mut first = true;
        let mut entry = false;
        while depth > 0 {
            let item = source_token(&mut rest)?;
            match item {
                "[" => depth += 1,
                "]" => {
                    depth -= 1;
                    continue;
                }
                _ => {}
            }
            entry = first && matches!(item, "no_main" | "r#no_main");
            first = false;
        }
        if entry {
            return Some(rest);
        }
    }
}

fn bare_file(source: &Path, build_script: bool) -> bool {
    let Ok(text) = fs::read_to_string(source) else {
        return false;
    };
    let Some(mut source) = entry_body(&text) else {
        return false;
    };
    // A C startup symbol can use a Rust name other than main.
    // Declarations and attributes can both span lines.
    // Preserve token boundaries: a helper named externfnmain is not a
    // foreign entry point. An omitted ABI defaults to C.
    let tokens = std::iter::from_fn(|| source_token(&mut source)).collect::<Vec<_>>();
    let (mut entry, mut foreign, mut exported) = (false, false, false);
    for i in 0..tokens.len() {
        match &tokens[i..] {
            ["extern", "fn", name, "(", ..]
            | [
                "extern",
                r#""C""# | r#""C-unwind""# | r#""system""# | r#""system-unwind""#,
                "fn",
                name,
                "(",
                ..,
            ] => {
                if matches!(*name, "main" | "r#main") {
                    return false;
                }
                foreign = true;
            }
            ["fn", "entry" | "r#entry", "(", ..] => entry = true,
            ["#", "[", "unsafe", "(", attr @ ..] | ["#", "[", attr @ ..] => match attr {
                ["export_name", "=", r#""main""#, ..] => return false,
                ["export_name", "=", ..] | ["no_mangle", ..] => exported = true,
                _ => {}
            },
            _ => {}
        }
    }
    // A build script can link a C startup object that calls Rust helpers.
    !(build_script && !entry && foreign && exported)
}

// Keep TOML bare keys intact so a dependency like rustc-std-workspace-core
// stays on the fast path. Ambiguous matches can still use Cargo metadata.
fn mentions_workspace(text: &str) -> bool {
    text.split(|c: char| !c.is_ascii_alphanumeric() && !matches!(c, '-' | '_'))
        .any(|token| token == "workspace")
}

// Match Cargo when invoked from a source directory inside a member.
// Keep the member manifest, since the workspace root can select other defaults.
fn nearest_manifest(dir: &Path) -> Option<PathBuf> {
    dir.ancestors()
        .map(|parent| parent.join("Cargo.toml"))
        .find(|path| path.is_file())
}

fn project_manifest(flags: &[String]) -> Result<PathBuf> {
    if let Some(path) = option(flags, "--manifest-path")? {
        return Ok(path.into());
    }
    // Cargo accepts -m PATH, -mPATH, -m=PATH and short-option clusters.
    // Stop at a value-taking option so -pmember never selects a manifest.
    for (i, arg) in flags.iter().enumerate() {
        if let Some(suffix) = short_value(arg, 'm') {
            let path = if suffix.is_empty() {
                flags.get(i + 1).ok_or("missing argument to -m")?.as_str()
            } else {
                suffix.strip_prefix('=').unwrap_or(suffix)
            };
            return Ok(path.into());
        }
    }
    Ok(nearest_manifest(&env::current_dir()?).unwrap_or_else(|| "Cargo.toml".into()))
}

// Cargo metadata omits per-package-target. Never apply one member's
// setting to a workspace-wide build or an explicitly selected package.
fn selecting_members(flags: &[String]) -> bool {
    flags.iter().any(|arg| {
        matches!(arg.as_str(), "--workspace" | "--all" | "--package")
            || arg.starts_with("--package=")
            || short_value(arg, 'p').is_some()
    })
}

fn target_manifest(manifest: &Path, workspace: bool) -> Option<toml::Table> {
    if !manifest.ends_with("Cargo.toml") || !manifest.is_file() {
        return None;
    }
    let text = fs::read_to_string(manifest).ok()?;
    if !(text.contains("per-package-target") || workspace && text.contains("workspace")) {
        return None;
    }
    toml::from_str(&text).ok()
}

fn package_target(data: &toml::Table, configured: bool) -> Option<String> {
    if !data
        .get("cargo-features")?
        .as_array()?
        .iter()
        .any(|v| v.as_str() == Some("per-package-target"))
    {
        return None;
    }
    let package = data.get("package")?;
    let target = package.get("forced-target").or_else(|| {
        if configured {
            None
        } else {
            package.get("default-target")
        }
    })?;
    target.as_str().filter(|s| !s.is_empty()).map(str::to_owned)
}

// Only the same manifest and unmodified Cargo configuration may reuse
// the target-selection probe. Keep it scoped to one launcher invocation.
type WorkspaceProbe = (PathBuf, serde_json::Value);

// Bare applications consume MIR from dependency rlibs. Give their entire
// graph the correct policy, including workspace members compiled before
// the final rustc wrapper sees the binary. Preserve the single-Cargo fast
// path for a conventional package with one default binary.
fn bare_project(
    config_bindeps: bool,
    flags: &[String],
    configs: &[&str],
    probe: &mut Option<WorkspaceProbe>,
    mixed: &mut bool,
) -> Result<bool> {
    let manifest = project_manifest(flags)?;
    let Some(dir) = manifest.parent() else {
        return Ok(false);
    };
    let Some(text) = fs::read_to_string(&manifest).ok() else {
        return Ok(false);
    };
    let bindeps = manifest_opt_in(flags, "bindeps")
        || configs
            .iter()
            .rev()
            .find_map(|s| {
                let (name, value) = s.split_once('=')?;
                (name.split_whitespace().collect::<String>() == "unstable.bindeps")
                    .then(|| value.trim() == "true")
            })
            .or_else(|| env::var("CARGO_UNSTABLE_BINDEPS").ok().map(|v| v == "true"))
            .unwrap_or(config_bindeps);
    // A single-file package may sit beside an unrelated src/main.rs.
    // Let Cargo identify its entry point before choosing the engine.
    if manifest.ends_with("Cargo.toml")
        && !mentions_workspace(&text)
        && !text.contains("artifact")
        && !bindeps
        && harness_action(flags).is_none()
        && !text.contains("[[bin]]")
        && !text.contains("[lib]")
        && !dir.join("src/lib.rs").exists()
        && !dir.join("src/bin").exists()
        && !flags.iter().any(|f| {
            matches!(f.as_str(), "--workspace" | "--all" | "--lib")
                || f.starts_with("--example")
                || f.starts_with("--package")
                || short_value(f, 'p').is_some()
        })
    {
        if !bare_file(&dir.join("src/main.rs"), false) {
            return Ok(false);
        }
        // Cargo resolves build = false and custom build script paths.
        if !dir.join("build.rs").is_file()
            && !text.contains("build")
            && !text.contains("dependencies")
        {
            return Ok(true);
        }
    }
    classify_bare(
        flags,
        selection_metadata(&manifest, flags, configs, probe)?,
        bindeps,
        mixed,
    )
}

fn selection_metadata<'a>(
    manifest: &Path,
    flags: &[String],
    configs: &[&str],
    probe: &'a mut Option<WorkspaceProbe>,
) -> Result<&'a serde_json::Value> {
    if let Some((_, data)) = probe {
        return Ok(data);
    }
    // Cargo parses all workspace profiles even during target selection.
    // Validate parser opt-ins before exposing them to the first probe.
    let permissions: Vec<_> = configs
        .iter()
        .copied()
        .filter(|value| inline_config::manifest_setting(value))
        .collect();
    inline_config::validate(&permissions)?;
    let data = metadata(manifest, &permissions, flags)?;
    Ok(&probe.insert((std::path::absolute(manifest)?, data)).1)
}

fn query_cargo() -> Result<Command> {
    // A direct installed command can reach metadata before run() selects
    // its compiler. Keep workspace and relative profile probes on the same
    // packaged Cargo even when PATH points to a different toolchain.
    let cargo = if let Some(path) = env::var_os("CARGO").filter(|p| !p.is_empty()) {
        PathBuf::from(path)
    } else {
        let root = launcher_root()?;
        if installed(&root)
            && var("RUSTUP_TOOLCHAIN").is_empty()
            && var("RUSTLE_TOOLCHAIN").is_empty()
            && var("RUSTLE_OHM_MIR") != "1"
        {
            root.join("bin/cargo")
        } else {
            PathBuf::from("cargo")
        }
    };
    Ok(Command::new(cargo))
}

// Cargo parses manifests even for metadata --no-deps. Pass only the
// opt-ins needed for that parser, leaving other -Z options on the build.
fn manifest_opt_in(flags: &[String], name: &str) -> bool {
    flags.iter().enumerate().any(|(i, arg)| {
        let Some(value) = short_value(arg, 'Z') else {
            return false;
        };
        match value {
            "" => flags.get(i + 1).is_some_and(|s| s == name),
            _ => value.strip_prefix('=').unwrap_or(value) == name,
        }
    })
}

// Metadata and unit graph queries can fail before the final Cargo invocation.
// Keep Cargo's exit status and diagnostic together until main.
#[derive(Debug)]
struct CargoProbeFailure(std::process::Output);

impl std::fmt::Display for CargoProbeFailure {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&String::from_utf8_lossy(&self.0.stderr))
    }
}

impl std::error::Error for CargoProbeFailure {}

fn metadata(manifest: &Path, configs: &[&str], flags: &[String]) -> Result<serde_json::Value> {
    let mut cmd = query_cargo()?;
    cmd.arg("metadata");
    // Cargo parses every profile, including profiles unused by this command.
    for &name in inline_config::MANIFEST_OPTIONS {
        if manifest_opt_in(flags, name) {
            cmd.arg(format!("-Z{name}"));
        }
    }
    // Metadata does not accept --target-dir. Mirror its precedence so Cargo
    // can distinguish a default build directory from an explicit equal path.
    if let Some(dir) = target_directory(flags)? {
        cmd.env("CARGO_TARGET_DIR", dir);
    }
    let result = cmd
        .args(["--no-deps", "--format-version=1", "--manifest-path"])
        .arg(manifest)
        .args(configs.iter().map(|value| format!("--config={value}")))
        .output()?;
    if !result.status.success() {
        return Err(CargoProbeFailure(result).into());
    }
    Ok(serde_json::from_slice(&result.stdout)?)
}

// Cargo accepts -F NAME, -FNAME and clusters such as -vFNAME.
// Stop at the first option taking a value, so -pFoo is a package.
fn short_value(arg: &str, key: char) -> Option<&str> {
    arg.strip_prefix('-')?
        .trim_start_matches(['q', 'v', 'r'])
        .strip_prefix(key)
}

// Only isolate packages with no incoming or outgoing dependency edges.
// An external dependency may introduce unobserved edges in --no-deps metadata.
fn independent_members(members: &[serde_json::Value]) -> std::collections::HashSet<&str> {
    let mut names = members
        .iter()
        .filter_map(|p| p["name"].as_str())
        .collect::<std::collections::HashSet<_>>();
    let paths = members
        .iter()
        .filter_map(|p| {
            Some((
                Path::new(p["manifest_path"].as_str()?).parent()?,
                p["name"].as_str()?,
            ))
        })
        .collect::<std::collections::HashMap<_, _>>();
    for member in members {
        let Some(deps) = member["dependencies"].as_array() else {
            return Default::default();
        };
        for dep in deps {
            let Some(name) = dep["path"].as_str().and_then(|s| paths.get(Path::new(s))) else {
                return Default::default();
            };
            names.remove(*name);
            names.remove(member["name"].as_str().unwrap_or_default());
        }
    }
    names
}

// Metadata without dependency resolution still lists disabled binaries.
// Only count a gated binary as evidence of a bare default build if its
// requirements are known to be active. Cargo still resolves the graph.
fn enabled_bin(flags: &[String], package: &serde_json::Value, target: &serde_json::Value) -> bool {
    let Some(required) = target["required-features"]
        .as_array()
        .filter(|r| !r.is_empty())
    else {
        return true;
    };
    let mut enabled = Vec::new();
    let mut args = flags.iter();
    while let Some(arg) = args.next() {
        let value = if let Some(feature) = short_value(arg, 'F') {
            if feature.is_empty() {
                args.next().map(String::as_str)
            } else {
                Some(feature.strip_prefix('=').unwrap_or(feature))
            }
        } else if arg == "--features" {
            args.next().map(String::as_str)
        } else {
            arg.strip_prefix("--features=")
        };
        if let Some(list) = value {
            enabled.extend(list.split([',', ' ']));
        }
    }
    let mut active = std::collections::HashSet::new();
    if !flags.iter().any(|a| a == "--no-default-features") {
        enabled.push("default");
    }
    if flags.iter().any(|a| a == "--all-features")
        && let Some(features) = package["features"].as_object()
    {
        enabled.extend(features.keys().map(String::as_str));
    }
    // Follow local feature edges, including optional dependencies renamed
    // in this package. A weak dep?/feature edge never enables the dep.
    let mut dependencies = std::collections::HashSet::new();
    let mut weak = std::collections::HashSet::new();
    while let Some(item) = enabled.pop() {
        let name = match item.split_once('/') {
            Some((pkg, name)) if package["name"] == pkg => name,
            _ => item,
        };
        if !active.insert(name) {
            continue;
        }
        if let Some(dep) = name.strip_prefix("dep:") {
            dependencies.insert(dep);
        } else if let Some((dep, feature)) = name.split_once('/') {
            if let Some(dep) = dep.strip_suffix('?') {
                weak.insert((dep, feature));
            } else {
                dependencies.insert(dep);
                if package["features"].get(dep).is_some()
                    && package["dependencies"].as_array().is_some_and(|deps| {
                        deps.iter().any(|d| {
                            d["optional"] == true
                                && d["rename"].as_str().or_else(|| d["name"].as_str()) == Some(dep)
                        })
                    })
                {
                    enabled.push(dep);
                }
            }
        }
        if let Some(edges) = package["features"][name].as_array() {
            enabled.extend(edges.iter().filter_map(serde_json::Value::as_str));
        }
    }
    required.iter().all(|req| {
        req.as_str().is_some_and(|name| {
            active.contains(name)
                || name
                    .split_once('/')
                    .is_some_and(|edge| dependencies.contains(edge.0) && weak.contains(&edge))
        })
    })
}

#[cfg(test)]
fn bare_target(flags: &[String], data: &serde_json::Value) -> Result<bool> {
    classify_bare(flags, data, false, &mut false)
}

fn harness_flag(f: &str) -> bool {
    matches!(
        f.split('=').next(),
        Some("--all-targets" | "--test" | "--tests" | "--bench" | "--benches")
    )
}

fn harness_action(flags: &[String]) -> Option<&'static str> {
    match flags.first()?.as_str() {
        "test" | "t" => Some("test"),
        "bench" => Some("bench"),
        "watch" if flags.iter().any(|arg| arg == "--run-tests") => Some("test"),
        _ => flags.iter().any(|f| harness_flag(f)).then_some("build"),
    }
}

// Metadata --no-deps cannot tell which dependency features are active:
// target cfg, dependency kinds, renames and workspace unification all matter.
// Ask the same Cargo for build roots without running a compiler or build script.
fn unit_graph(action: &str, flags: &[String]) -> Result<serde_json::Value> {
    let output = query_cargo()?
        .args([action, "-Zunstable-options", "--unit-graph"])
        .args(
            flags
                .iter()
                .skip(1)
                .filter(|f| !matches!(f.as_str(), "--unit-graph" | "--run" | "--run-tests")),
        )
        .output()?;
    if !output.status.success() {
        return Err(CargoProbeFailure(output).into());
    }
    let graph: serde_json::Value = serde_json::from_slice(&output.stdout)?;
    if graph["version"] != 1 {
        return Err("unsupported Cargo unit graph version".into());
    }
    Ok(graph)
}

// Keep nextest profiles, test filters and fix permissions out of probes.
// Only Cargo's package, target and dependency options affect selection.
fn selection_graph_flags(action: &str, flags: &[String]) -> Result<Vec<String>> {
    let mut result = vec![action.to_owned()];
    let mut args = flags.iter().skip(1);
    while let Some(arg) = args.next() {
        let key = arg.split('=').next().unwrap_or_default();
        let value = matches!(
            key,
            "--package"
                | "--exclude"
                | "--manifest-path"
                | "--target"
                | "--features"
                | "--config"
                | "--bin"
                | "--example"
                | "--test"
                | "--bench"
        );
        let short = ['p', 'Z', 'F']
            .into_iter()
            .find_map(|c| short_value(arg, c));
        if value
            || short.is_some()
            || matches!(
                key,
                "--offline"
                    | "--frozen"
                    | "--locked"
                    | "--workspace"
                    | "--all"
                    | "--all-features"
                    | "--no-default-features"
                    | "--lib"
                    | "--bins"
                    | "--examples"
                    | "--tests"
                    | "--benches"
                    | "--all-targets"
            )
        {
            result.push(arg.clone());
            if (value && !arg.contains('=')) || short == Some("") {
                result.push(
                    args.next()
                        .ok_or_else(|| format!("missing argument to {arg}"))?
                        .clone(),
                );
            }
        }
    }
    Ok(result)
}

fn package_list(arg: &str) -> bool {
    arg == "--list"
        || arg.strip_prefix('-').is_some_and(|cluster| {
            cluster.contains('l') && cluster.bytes().all(|b| matches!(b, b'v' | b'q' | b'l'))
        })
}

// Cargo permits omitting build metadata but requires an exact pre-release tag.
fn member_version(actual: &str, spec: &str) -> bool {
    let release = actual
        .split_once('+')
        .map_or(actual, |(version, _)| version);
    actual == spec
        || release == spec
        || (!release.contains('-')
            && release
                .strip_prefix(spec)
                .is_some_and(|suffix| suffix.starts_with('.')))
}

// Cargo uses the final URL segment as the implicit package name.
// Match only a source already present in metadata, without decoding paths.
fn path_member<'a>(spec: &str, members: &'a [serde_json::Value]) -> Option<(&'a str, bool)> {
    let spec = spec.strip_prefix("path+").unwrap_or(spec);
    if !spec.starts_with("file://") {
        return None;
    }
    let (source, fragment) = spec.split_once('#').unwrap_or((spec, ""));
    let package = members.iter().find(|p| {
        p["id"]
            .as_str()
            .and_then(|id| id.strip_prefix("path+"))
            .and_then(|id| id.split_once('#'))
            .is_some_and(|(url, _)| url == source)
    })?;
    let name = package["name"].as_str()?;
    let implicit = source.rsplit('/').next()? == name;
    let matched = if fragment == name {
        true
    } else if fragment.is_empty() {
        implicit
    } else {
        let (named, version) = fragment
            .split_once(['@', ':'])
            .map_or((implicit, fragment), |(key, version)| {
                (key == name, version)
            });
        named && member_version(package["version"].as_str()?, version)
    };
    Some((name, matched))
}

fn selector_needs_graph(spec: &str, members: &[serde_json::Value]) -> bool {
    if path_member(spec, members).is_some() {
        return false;
    }
    spec.contains(['#', '/', '*', '?', '['])
        || spec.split_once(['@', ':']).is_some_and(|(name, _)| {
            !members
                .iter()
                .any(|p| p["name"] == name && p["version"].is_string())
        })
}

fn member_options<'a>(
    flags: &'a [String],
    members: &'a [serde_json::Value],
) -> Result<SelectionOptions<'a>> {
    let mut options = selection_options(flags)?;
    // Cargo metadata gives exact package IDs, names and versions. A unit
    // graph would also require permission for unstable-options.
    if options.complex {
        for spec in options.packages.iter_mut().chain(&mut options.exclusions) {
            if let Some(package) = members.iter().find(|p| p["id"] == *spec) {
                *spec = package["name"]
                    .as_str()
                    .ok_or("missing Cargo package name")?;
            } else if let Some((name, true)) = path_member(spec, members) {
                *spec = name;
            } else if let Some((name, version)) = spec.split_once(['@', ':'])
                && members.iter().any(|p| {
                    p["name"] == name
                        && p["version"]
                            .as_str()
                            .is_some_and(|actual| member_version(actual, version))
                })
            {
                *spec = name;
            }
        }
        // An unmatched name@version or name:version selects no member.
        // Keep the original arguments for Cargo's package diagnostics.
        options.complex = options
            .packages
            .iter()
            .chain(&options.exclusions)
            .chain(&options.bins)
            .chain(&options.examples)
            .any(|s| selector_needs_graph(s, members));
    }
    Ok(options)
}

// Resolve exact Cargo roots, including package specs, exclusions, workspace
// default members and forced targets. An ordinary workspace needs no graph.
// Cargo metadata exposes test and doctest, but omits bench. Match
// manifest overrides by name, keeping unknown manifests conservative.
fn bench_manifest(package: &serde_json::Value) -> Option<toml::Table> {
    let text = fs::read_to_string(package["manifest_path"].as_str()?).ok()?;
    toml::from_str(&text).ok()
}

fn bench_enabled(target: &serde_json::Value, data: Option<&toml::Table>) -> bool {
    let Some(data) = data else { return true };
    let kind = target["kind"][0].as_str().unwrap_or_default();
    let entry = match kind {
        "custom-build" => return false,
        "bin" | "example" | "test" | "bench" => {
            data.get(kind).and_then(|v| v.as_array()).and_then(|items| {
                items.iter().find(|item| {
                    item.get("name").and_then(|v| v.as_str()) == target["name"].as_str()
                })
            })
        }
        _ => data.get("lib"),
    };
    entry
        .and_then(|v| v.get("bench"))
        .and_then(|v| v.as_bool())
        .unwrap_or(!matches!(kind, "test" | "example"))
}

fn workspace_platforms(
    action: &str,
    flags: &[String],
    configs: &[&str],
    probe: &mut Option<WorkspaceProbe>,
    host_target: bool,
    cross_targets: &std::collections::BTreeSet<String>,
) -> Result<std::collections::BTreeSet<String>> {
    let mut platforms = std::collections::BTreeSet::new();
    // Only package verification compiles artifacts. File lists and
    // unverified archives must never trigger a dependency graph probe.
    let verifying = action == "package"
        && !flags.iter().enumerate().any(|(i, arg)| {
            arg == "--no-verify"
                || package_list(arg)
                || ((arg == "--package" || short_value(arg, 'p') == Some(""))
                    && flags.get(i + 1).is_none_or(|value| value.starts_with('-')))
        });
    if !verifying
        && !matches!(
            action,
            "build"
                | "run"
                | "check"
                | "rustc"
                | "rustdoc"
                | "doc"
                | "test"
                | "bench"
                | "nextest"
                | "fix"
                | "report"
                | "watch"
        )
    {
        return Ok(platforms);
    }
    let manifest = project_manifest(flags)?;
    let selection = selection_metadata(&manifest, flags, configs, probe)?;
    let configured = host_target || !cross_targets.is_empty();
    let members = selection["packages"]
        .as_array()
        .ok_or("missing Cargo packages")?;
    let mut overrides = std::collections::BTreeMap::new();
    for package in members {
        if let Some(path) = package["manifest_path"].as_str()
            && let Some(data) = target_manifest(Path::new(path), false)
            && let Some(target) = package_target(&data, configured)
        {
            overrides.insert(
                package["id"].as_str().ok_or("missing Cargo package id")?,
                target,
            );
        }
    }
    if overrides.is_empty() {
        return Ok(platforms);
    }
    // A report's -p filters diagnostics without selecting build roots.
    let options = member_options(if action == "report" { &[] } else { flags }, members)?;
    // A target pattern cannot change the platform when all matched
    // members share it. Keep ambiguous package selectors for Cargo.
    let known = options
        .packages
        .iter()
        .chain(&options.exclusions)
        .all(|spec| {
            !selector_needs_graph(spec, members)
                || members
                    .iter()
                    .filter_map(|p| p["name"].as_str())
                    .any(|name| name_match(spec, name) == Some(true))
        });
    // Target selectors form a union, including aggregate selectors.
    let benches = flags.iter().any(|f| f == "--benches");
    let tests = flags.iter().any(|f| f == "--tests");
    let doctests = flags.iter().any(|f| f == "--doc");
    let lib = flags.iter().any(|f| f == "--lib");
    let all_examples = flags.iter().any(|f| f == "--examples");
    let explicit = lib
        || benches
        || tests
        || doctests
        || all_examples
        || options.all_bins
        || !options.bins.is_empty()
        || !options.examples.is_empty()
        || !options.tests.is_empty()
        || !options.benches.is_empty();
    let all_targets = flags.iter().any(|f| f == "--all-targets");
    let default_test = !explicit && !all_targets && action == "test";
    let default_bench = !explicit && !all_targets && action == "bench";
    let restrict = !all_targets && (explicit || default_test || default_bench);
    let tests = tests || default_test;
    let benches = benches || default_bench;
    let all_examples = all_examples || default_test;
    let isolated = independent_members(members);
    let filter_features = matches!(
        action,
        "build" | "check" | "test" | "bench" | "doc" | "fix" | "nextest"
    );
    let mut count = 0;
    for package in members {
        let name = package["name"]
            .as_str()
            .ok_or("missing Cargo package name")?;
        let matches = |specs: &[&str]| {
            specs
                .iter()
                .any(|spec| name_match(spec, name) == Some(true))
        };
        let selected = if options.all {
            !matches(&options.exclusions)
        } else if !options.packages.is_empty() {
            matches(&options.packages)
        } else {
            selection["workspace_default_members"]
                .as_array()
                .is_some_and(|ids| ids.contains(&package["id"]))
        };
        if !selected {
            continue;
        }
        let data = if benches {
            bench_manifest(package)
        } else {
            None
        };
        let local_features = filter_features && isolated.contains(name);
        if (restrict || local_features)
            && let Some(targets) = package["targets"].as_array()
            && !targets.iter().any(|t| {
                if t["kind"][0] == "custom-build"
                    || (local_features && !enabled_bin(flags, package, t)) {
                    return false;
                }
                if !restrict || (tests && t["test"] != false)
                    || (default_test && t["doctest"] != false)
                    // Explicit --doc also includes doctest=false libraries.
                    || (doctests && t["kind"].as_array().is_none_or(|kinds|
                        kinds.iter().any(|k| matches!(k.as_str(), Some("lib" | "rlib" | "proc-macro")))))
                    || (benches && bench_enabled(t, data.as_ref()))
                {
                    return true;
                }
                let names = match t["kind"][0].as_str() {
                    Some("bin") if options.all_bins => return true,
                    Some("example") if all_examples => return true,
                    Some("bin") => &options.bins,
                    Some("example") => &options.examples,
                    Some("test") if tests => return false,
                    Some("bench") if benches => return false,
                    Some("test") => &options.tests,
                    Some("bench") => &options.benches,
                    _ => return lib,
                };
                names.iter().any(|spec| {
                    name_match(spec, t["name"].as_str().unwrap_or_default()) != Some(false)
                })
            })
        {
            continue;
        }
        count += 1;
        let id = package["id"].as_str().ok_or("missing Cargo package id")?;
        if let Some(target) = overrides.get(id) {
            platforms.insert(target.clone());
        } else {
            if host_target || !configured {
                platforms.insert(TARGET.to_owned());
            }
            platforms.extend(cross_targets.iter().cloned());
        }
    }
    if !options.complex || (known && (count == 1 || platforms.len() == 1)) {
        return Ok(platforms);
    }
    platforms.clear();
    // Use Cargo's package spec and glob resolution. Cargo run on the
    // pinned nightly panics with --unit-graph, so use build for selection.
    inline_config::validate(configs)?;
    let action = match action {
        "watch" if flags.iter().any(|s| s == "--run-tests") => "test",
        "watch" | "run" => "build",
        other => other,
    };
    let graph = match action {
        "nextest" => unit_graph("test", &selection_graph_flags("test", flags)?)?,
        "fix" => unit_graph("check", &selection_graph_flags("check", flags)?)?,
        "package" => unit_graph("build", &selection_graph_flags("build", flags)?)?,
        _ => unit_graph(action, flags)?,
    };
    for root in graph["roots"]
        .as_array()
        .ok_or("missing Cargo unit graph roots")?
    {
        let unit = root
            .as_u64()
            .and_then(|n| graph["units"].get(n as usize))
            .ok_or("invalid Cargo unit graph root")?;
        let target = match &unit["platform"] {
            serde_json::Value::Null => TARGET,
            value => value.as_str().ok_or("invalid Cargo unit graph platform")?,
        };
        platforms.insert(target.to_owned());
    }
    Ok(platforms)
}

#[derive(Default)]
struct DependencyRoles {
    hosted: bool,
    bare: bool,
}

fn build_roots(
    flags: &[String],
    dependencies: &mut Option<DependencyRoles>,
) -> Result<Vec<serde_json::Value>> {
    let harness = harness_action(flags);
    if harness.is_some() {
        inline_config::validate(&inline_config::overrides(flags)?)?;
    }
    let graph = unit_graph(harness.unwrap_or("build"), flags)?;
    let units = graph["units"].as_array().ok_or("missing Cargo units")?;
    let roots = graph["roots"]
        .as_array()
        .ok_or("missing Cargo unit graph roots")?;
    // A bare root can depend on a hosted artifact and vice versa.
    // Use Cargo's active units, including transitive build dependencies.
    let mut roles = DependencyRoles::default();
    for (index, unit) in units.iter().enumerate() {
        let target = &unit["target"];
        match target["kind"][0].as_str() {
            Some("custom-build" | "proc-macro") => roles.hosted = true,
            Some("staticlib" | "cdylib" | "bin")
                if !roots.contains(&serde_json::Value::from(index)) =>
            {
                if target["kind"][0] == "bin" && bare_executable(target, false) {
                    roles.bare |= unit["mode"] == "build";
                } else {
                    roles.hosted = true;
                }
            }
            _ => {}
        }
    }
    *dependencies = Some(roles);
    // Cargo builds package binaries for CARGO_BIN_EXE_* even when only
    // the integration test or benchmark appears in the graph roots.
    if harness.is_some() {
        return Ok(units
            .iter()
            .filter(|unit| {
                unit["mode"] == "build"
                    && matches!(unit["target"]["kind"][0].as_str(), Some("bin" | "example"))
            })
            .cloned()
            .collect());
    }
    roots
        .iter()
        .map(|root| {
            root.as_u64()
                .and_then(|n| units.get(n as usize))
                .cloned()
                .ok_or_else(|| "invalid Cargo unit graph root".into())
        })
        .collect()
}

struct SelectionOptions<'a> {
    packages: Vec<&'a str>,
    exclusions: Vec<&'a str>,
    bins: Vec<&'a str>,
    examples: Vec<&'a str>,
    tests: Vec<&'a str>,
    benches: Vec<&'a str>,
    all: bool,
    all_bins: bool,
    complex: bool,
    glob: bool,
}

fn selection_options(flags: &[String]) -> Result<SelectionOptions<'_>> {
    let mut packages = Vec::new();
    let mut exclusions = Vec::new();
    let mut bins = Vec::new();
    let mut examples = Vec::new();
    let mut tests = Vec::new();
    let mut benches = Vec::new();
    let mut all = false;
    let mut all_bins = false;
    let mut complex = false;
    let mut glob = false;
    let mut args = flags.iter();
    while let Some(arg) = args.next() {
        let (key, value) = if let Some(package) = short_value(arg, 'p') {
            (
                "--package",
                (!package.is_empty()).then(|| package.strip_prefix('=').unwrap_or(package)),
            )
        } else {
            arg.split_once('=')
                .map_or((arg.as_str(), None), |(k, v)| (k, Some(v)))
        };
        let names = match key {
            "--workspace" | "--all" => {
                all = true;
                continue;
            }
            "--bins" => {
                all_bins = true;
                continue;
            }
            "--package" => &mut packages,
            "--exclude" => &mut exclusions,
            "--bin" => &mut bins,
            "--example" => &mut examples,
            "--test" => &mut tests,
            "--bench" => &mut benches,
            _ => continue,
        };
        let value = match value {
            Some(value) => value,
            None => args
                .next()
                .ok_or_else(|| format!("missing argument to {key}"))?
                .as_str(),
        };
        glob |= value.contains(['*', '?', '[']);
        complex |= glob || value.contains(['@', ':', '#', '/']);
        names.push(value);
    }
    Ok(SelectionOptions {
        packages,
        exclusions,
        bins,
        examples,
        tests,
        benches,
        all,
        all_bins,
        complex,
        glob,
    })
}

// A harness can pull in a non-root binary through -Zbindeps. Follow
// workspace paths, retaining Cargo resolution for external dependencies
// whose transitive edges are absent from metadata --no-deps.
fn may_build_artifact(
    members: &[serde_json::Value],
    selected: impl Fn(&serde_json::Value) -> bool,
    external: bool,
) -> bool {
    let packages = members
        .iter()
        .filter_map(|p| Some((Path::new(p["manifest_path"].as_str()?).parent()?, p)))
        .collect::<std::collections::HashMap<_, _>>();
    let mut pending = members.iter().filter(|p| selected(p)).collect::<Vec<_>>();
    let mut seen = std::collections::HashSet::new();
    while let Some(package) = pending.pop() {
        if !seen.insert(package["name"].as_str().unwrap_or_default()) {
            continue;
        }
        for dep in package["dependencies"].as_array().into_iter().flatten() {
            if !dep["artifact"].is_null() {
                return true;
            }
            let Some(package) = dep["path"]
                .as_str()
                .and_then(|path| packages.get(Path::new(path)))
            else {
                if external {
                    return true;
                }
                continue;
            };
            pending.push(package);
        }
    }
    false
}

// Cargo's name globs accept character sets, ranges and [!...] negation.
// The first ']' after the opener or '!' is a literal, as in []a].
fn name_class(class: &str, c: char) -> Option<(&str, bool)> {
    let negated = class.starts_with('!');
    let class = class.strip_prefix('!').unwrap_or(class);
    let first = class.chars().next()?.len_utf8();
    let end = first + class[first..].find(']')?;
    let mut chars = class[..end].chars();
    let mut matched = false;
    while let Some(lo) = chars.next() {
        let rest = chars.as_str();
        if rest.starts_with('-') && rest.len() > 1 {
            chars.next();
            matched |= (lo..=chars.next()?).contains(&c);
        } else {
            matched |= lo == c;
        }
    }
    Some((&class[end + 1..], matched != negated))
}

// Leave recursive wildcards and package URLs to Cargo.
fn name_match(mut spec: &str, mut name: &str) -> Option<bool> {
    if spec.contains(['/', '#', ':', '@', '\\']) || spec.contains("**") {
        return None;
    }
    if !spec.contains(['*', '?', '[']) {
        return Some(spec == name);
    }
    // Match '?' by Unicode scalar and initially let '*' consume nothing.
    // On a mismatch extend the most recent '*' by one character.
    let mut retry = None;
    while let Some(c) = name.chars().next() {
        if let Some(rest) = spec.strip_prefix('*') {
            spec = rest;
            retry = Some((spec, name));
            continue;
        }
        let matched = if let Some(class) = spec.strip_prefix('[') {
            let (rest, matches) = name_class(class, c)?;
            matches.then_some(rest)
        } else {
            spec.strip_prefix('?').or_else(|| spec.strip_prefix(c))
        };
        if let Some(rest) = matched {
            spec = rest;
            name = &name[c.len_utf8()..];
        } else if let Some((pattern, tail)) = retry {
            spec = pattern;
            name = &tail[tail.chars().next()?.len_utf8()..];
            retry = Some((pattern, name));
        } else {
            return Some(false);
        }
    }
    Some(spec.is_empty() || spec == "*")
}

// Library examples can have #![no_main] without an executable entry.
fn bare_executable(target: &serde_json::Value, build_script: bool) -> bool {
    target["crate_types"]
        .as_array()
        .is_none_or(|types| types.iter().any(|kind| kind == "bin"))
        && target["src_path"]
            .as_str()
            .is_some_and(|s| bare_file(Path::new(s), build_script))
}

fn classify_bare(
    flags: &[String],
    data: &serde_json::Value,
    bindeps: bool,
    mixed: &mut bool,
) -> Result<bool> {
    let members = data["packages"]
        .as_array()
        .ok_or("missing Cargo packages")?;
    let SelectionOptions {
        packages,
        exclusions,
        bins,
        examples,
        all,
        all_bins,
        complex,
        glob,
        tests,
        benches,
    } = member_options(flags, members)?;
    let running = matches!(flags.first().map(String::as_str), Some("run" | "r"))
        || flags.iter().any(|arg| arg == "--run");
    // A build can select multiple package and target patterns. Compare the
    // exact roots, including their package IDs, to avoid a Cartesian product.
    // When a run needs the graph, use it only for package membership.
    // Cargo run rejects globs and applies its own default-run rules.
    let selected = |p: &serde_json::Value| {
        let name = p["name"].as_str().unwrap_or_default();
        if all {
            !exclusions
                .iter()
                .any(|spec| name_match(spec, name) == Some(true))
        } else if !packages.is_empty() {
            packages.iter().any(|spec| {
                name_match(spec, name).unwrap_or_else(|| selector_needs_graph(spec, members))
            })
        } else {
            data["workspace_default_members"]
                .as_array()
                .is_some_and(|ids| ids.contains(&p["id"]))
        }
    };
    let mut dependency_roles = None;
    let harness = harness_action(flags);
    let harnesses = harness.is_some();
    let all_examples = flags.iter().any(|flag| flag == "--examples");
    let include_dev = all_examples || !examples.is_empty();
    let mut hosted = harnesses || flags.iter().any(|flag| flag == "--lib");
    let defaults = bins.is_empty() && examples.is_empty() && !all_bins && !all_examples && !hosted;
    // Even a hosted build can require binary dependencies through a
    // package outside --no-deps metadata when bindeps is enabled.
    let declared = bindeps
        || members.iter().any(|p| {
            p["dependencies"]
                .as_array()
                .is_some_and(|deps| deps.iter().any(|dep| !dep["artifact"].is_null()))
        });
    let scan_all = declared && may_build_artifact(members, selected, bindeps);
    // Explicit unit tests and doctests have no CARGO_BIN_EXE_* dependencies.
    // Integration tests, benches and binary artifact edges still need Cargo.
    let direct = !bins.is_empty()
        || !examples.is_empty()
        || all_bins
        || all_examples
        || flags
            .iter()
            .any(|f| matches!(f.as_str(), "--lib" | "--doc"));
    let filtered = flags.iter().any(|f| harness_flag(f));
    if harnesses && direct && !scan_all && !filtered {
        return Ok(false);
    }
    // test and bench compile binary unit tests in test mode. Only
    // integration tests, benchmarks and artifacts pull in regular binaries.
    // Each aggregate selector supersedes names for its own kind, but
    // --tests --bench=name and --benches --test=name still form unions.
    let all_targets = flags.iter().any(|f| f == "--all-targets");
    let test_defaults = all_targets
        || flags.iter().any(|f| f == "--tests")
        || harness == Some("test") && !direct && !filtered;
    let bench_defaults = all_targets
        || flags.iter().any(|f| f == "--benches")
        || harness == Some("bench") && !direct && !filtered;
    let ordinary = !harnesses || harness == Some("build");
    let matches = |target: &serde_json::Value, specs: &[&str]| {
        let name = target["name"].as_str().unwrap_or_default();
        specs
            .iter()
            .any(|spec| name_match(spec, name) != Some(false))
    };
    // Keep disabled candidates for run's ambiguity check. They cannot
    // supply CARGO_BIN_EXE_* in an independent workspace build.
    let isolated = independent_members(members);
    let local_features = |p: &serde_json::Value| {
        !running
            && !scan_all
            && p["name"]
                .as_str()
                .is_some_and(|name| isolated.contains(name))
    };
    let possible = || {
        members.iter().filter(|p| scan_all || selected(p)).any(|p| {
            let targets = p["targets"]
                .as_array()
                .map(Vec::as_slice)
                .unwrap_or_default();
            // CARGO_BIN_EXE_* is local to the integration test's package.
            // Binary artifacts can still cross that boundary via bindeps.
            let data = if bench_defaults && !scan_all {
                bench_manifest(p)
            } else {
                None
            };
            let active = |t: &serde_json::Value| !local_features(p) || enabled_bin(flags, p, t);
            let needs_bins = scan_all
                || harnesses
                    && targets.iter().any(|t| {
                        let named = match t["kind"][0].as_str() {
                            Some("test") => !test_defaults && matches(t, &tests),
                            Some("bench") => !bench_defaults && matches(t, &benches),
                            _ => return false,
                        };
                        active(t)
                            && (named
                                || (test_defaults && t["test"] != false)
                                || (bench_defaults && bench_enabled(t, data.as_ref())))
                    });
            targets.iter().any(|target| {
                let candidate = match target["kind"][0].as_str() {
                    Some("bin") => {
                        needs_bins
                            || ordinary
                                && (defaults || all_bins || all_targets || matches(target, &bins))
                    }
                    // Only unfiltered cargo test implicitly builds ordinary
                    // examples. Explicit test/bench examples are harnesses.
                    Some("example") => match harness {
                        Some("test") => !direct && !filtered,
                        Some("bench") => false,
                        _ => all_targets || all_examples || matches(target, &examples),
                    },
                    _ => false,
                };
                candidate && active(target) && bare_executable(target, false)
            })
        })
    };
    let resolved = if complex || harnesses || scan_all {
        if (running && glob)
            || !matches!(
                flags.first().map(String::as_str),
                Some("build" | "b" | "run" | "r" | "watch" | "test" | "t" | "bench")
            )
        {
            return Ok(false);
        }
        // An artifact package outside the workspace is absent from
        // metadata --no-deps, including its entry source.
        if !(scan_all || possible()) {
            return Ok(false);
        }
        Some(build_roots(flags, &mut dependency_roles)?)
    } else {
        None
    };
    let members = members.iter().filter(|p| {
        if let Some(units) = &resolved {
            return units.iter().any(|unit| unit["pkg_id"] == p["id"]);
        }
        selected(p)
    });
    // Cargo chooses a single default-run across all selected packages.
    // Leave ambiguous runs to Cargo for the normal selection diagnostic.
    let default_run = if running && defaults {
        let mut choices = members.clone().filter_map(|p| p["default_run"].as_str());
        let first = choices.next();
        if choices.next().is_some() {
            return Ok(false);
        }
        first
    } else {
        None
    };
    // Workspace-wide unification can include an unselected member's
    // dependency features even when Cargo builds just one package.
    let multiple = data["packages"].as_array().is_some_and(|p| p.len() > 1);
    let mut roots = None;
    let mut found = false;
    let mut run_seen = false;
    let mut has_dependencies = false;
    for p in members {
        let build_script = p["targets"].as_array().is_some_and(|targets| {
            targets
                .iter()
                .any(|target| target["kind"][0] == "custom-build")
        });
        let mut member_selected = false;
        // Build scripts and procedural macros are host units. A bare
        // executable still needs the hosted compiler for those units.
        let mut needs_hosted = build_script;
        for target in p["targets"].as_array().into_iter().flatten() {
            let name = target["name"].as_str().unwrap_or_default();
            let (named, aggregate) = match target["kind"][0].as_str() {
                Some("proc-macro") => {
                    needs_hosted = true;
                    continue;
                }
                Some("lib" | "rlib" | "dylib" | "cdylib" | "staticlib") => {
                    // Cargo builds FFI-only libraries by default, but skips them
                    // for an explicit binary. A linkable crate type may come last.
                    needs_hosted |= (defaults && !running)
                        || target["kind"].as_array().is_some_and(|kinds| {
                            kinds
                                .iter()
                                .any(|kind| matches!(kind.as_str(), Some("lib" | "rlib" | "dylib")))
                        });
                    continue;
                }
                Some("bin") if default_run.is_some_and(|chosen| chosen != name) => continue,
                Some("bin") => (bins.contains(&name), defaults || all_bins),
                Some("example") => (examples.contains(&name), all_examples),
                _ => continue,
            };
            if (running || resolved.is_none()) && !named && !aggregate {
                continue;
            }
            if !running && (resolved.is_some() || !named) {
                // Another workspace member can activate even an unqualified
                // feature via a dependency on this package.
                let need_graph = target["required-features"]
                    .as_array()
                    .is_some_and(|features| {
                        (multiple && !local_features(p) && !features.is_empty())
                            || features
                                .iter()
                                .any(|f| f.as_str().is_some_and(|s| s.contains('/')))
                    });
                if resolved.is_none() && need_graph && roots.is_none() {
                    if !possible() {
                        return Ok(false);
                    }
                    roots = Some(build_roots(flags, &mut dependency_roles)?);
                }
                let selected = match resolved.as_ref().or(roots.as_ref().filter(|_| need_graph)) {
                    Some(units) => units.iter().any(|unit| {
                        unit["pkg_id"] == p["id"]
                            && unit["target"]["kind"] == target["kind"]
                            && unit["target"]["name"] == target["name"]
                            && unit["target"]["src_path"] == target["src_path"]
                    }),
                    None => enabled_bin(flags, p, target),
                };
                if !selected {
                    continue;
                }
            }
            // A run must name a unique target across the selected packages,
            // even if one matching binary has inactive required features.
            if running {
                if run_seen {
                    return Ok(false);
                }
                run_seen = true;
            }
            if !bare_executable(target, build_script) {
                hosted = true;
                continue;
            }
            member_selected = true;
        }
        // A default build includes library-only members. A run or explicit
        // target selection can legitimately skip every target in a member.
        hosted |= defaults && !running && !member_selected;
        has_dependencies |= member_selected
            && p["dependencies"]
                .as_array()
                .is_some_and(|deps| deps.iter().any(|dep| include_dev || dep["kind"] != "dev"));
        *mixed |= needs_hosted && member_selected;
        found |= member_selected;
    }
    *mixed |= hosted && found;
    if has_dependencies && !*mixed {
        if dependency_roles.is_none() {
            inline_config::validate(&inline_config::overrides(flags)?)?;
            build_roots(flags, &mut dependency_roles)?;
        }
        *mixed = dependency_roles.as_ref().is_some_and(|roles| roles.hosted);
    }
    *mixed |= !found && dependency_roles.is_some_and(|roles| roles.bare);
    Ok(found && !hosted)
}

fn clif_only(clif: bool) -> Result<bool> {
    if ARM_HOST && (!clif || var("RUSTLE_MODE") == "daemon" || var("RUSTLE_CLIF_ONLY") == "0") {
        return Err("Linux ARM64 hosts require oneshot Cranelift-only mode".into());
    }
    let Some(value) = env::var_os("RUSTLE_CLIF_ONLY").or_else(|| ARM_HOST.then(|| "1".into()))
    else {
        return Ok(false);
    };
    if value == "0" {
        return Ok(false);
    }
    if value != "1" {
        return Err("expected RUSTLE_CLIF_ONLY=0 or 1".into());
    }
    if !clif || var("RUSTLE_OHM_MIR") == "1" {
        return Err("RUSTLE_CLIF_ONLY=1 requires the Cranelift engine".into());
    }
    if env::var_os("RUSTLE_MIR_ADAPTER").is_some() {
        return Err("RUSTLE_CLIF_ONLY=1 conflicts with RUSTLE_MIR_ADAPTER".into());
    }
    Ok(true)
}

fn wrapper(compiler: &str, flags: &[String]) -> Result<()> {
    let clif = var("RUSTLE_ENGINE") == "cranelift";
    // Cargo configuration may introduce an adapter after launch.
    clif_only(clif)?;
    if clif {
        // Cargo nests a configured rustc-workspace-wrapper between our
        // wrapper and RUSTC. Do not pass it compiler-specific options.
        if let Some(first) = flags.first()
            && env::var("RUSTC").as_ref() == Ok(first)
        {
            return Err("remove conflicting rustc wrapper".into());
        }
        // Cargo wraps the public proxy. Dispatch compiler jobs directly
        // so resident requests see the real compiler's installation.
        if env::var("RUSTLE_RUSTC_PROXY").as_deref() == Ok(compiler) {
            return cranelift::wrapper(&env::var("RUSTLE_REAL_RUSTC")?, flags);
        }
        return cranelift::wrapper(compiler, flags);
    }
    let mut cmd = Command::new(compiler);
    cmd.args(flags);
    let query = flags.iter().any(|f| {
        matches!(f.as_str(), "-vV" | "-V" | "--version" | "--print") || f.starts_with("--print=")
    });
    let bridge = var("RUSTLE_OHM_MIR") == "1";
    let emits = bridge
        && flags.iter().any(|arg| {
            matches!(arg.as_str(), "--emit" | "--print=link-args" | "link-args")
                || arg.starts_with("--emit=")
        });
    let query = query && !emits;
    if !query && bridge && option(flags, "--target")?.is_none() {
        let error = "Ohm host units require RUSTLE_OHM_HOST_TOOLCHAIN=rustle for build scripts";
        let host = env::var_os("RUSTLE_OHM_HOST_WRAPPER").ok_or(error)?;
        return Err(Command::new(host).args(flags).exec().into());
    }
    if !query
        && option(flags, "--crate-name")?.is_some()
        && let Some(target) = option(flags, "--target")?
    {
        if target != TARGET {
            return Err("unsupported target".into());
        }
        if flags.iter().any(|f| f.contains("codegen-backend")) {
            return Err("conflicting backend in rustflags".into());
        }
        let kind = option(flags, "--crate-type")?;
        let harness = flags.iter().any(|f| f == "--test");
        let library = matches!(kind, Some("lib" | "rlib"));
        let hosted = match var("RUSTLE_HOSTED").as_str() {
            "1" => true,
            "auto" => harness || !matches!(kind, None | Some("bin")) || !bare_root(flags),
            _ => false,
        };
        if hosted {
            let daemon = var("RUSTLE_MODE") == "daemon";
            let engine = if daemon && env::var_os("RUSTLE_MIR_ADAPTER").is_some() {
                "direct"
            } else {
                "rattle"
            };
            cmd.env("RUSTLE_HOSTED", "1").env("RUSTLE_ENGINE", engine);
            if daemon && !library && !flags.iter().any(|f| f.contains("linker=")) {
                cmd.arg(format!("-Clinker={}", env::current_exe()?.display()))
                    .arg("-Clinker-flavor=gcc")
                    .env("RUSTLE_MIXED_LINK", "1");
            }
        } else {
            cmd.env_remove("RUSTLE_HOSTED");
            if flags
                .iter()
                .any(|f| f.trim_start_matches("-C").starts_with("panic=") && !f.ends_with("=abort"))
            {
                return Err("Rustle requires panic=abort".into());
            }
            if harness {
                return Err("libtest is unsupported for strict engines; use the default engine or a harness=false target".into());
            }
        }
        if bridge {
            if kind != Some("bin")
                && !(kind.is_none() && flags.windows(2).any(|pair| pair == ["--cfg", "test"]))
            {
                return Err("Ohm MIR mode requires a single binary".into());
            }
            return ohm::build(compiler, flags);
        }
        if !hosted && var("RUSTLE_EXTENDED") == "1" {
            cmd.arg("-Zmir-opt-level=4");
        }
        if library {
            cmd.env_remove("RUSTLE_MIR_OUT");
        }
        cmd.arg(format!("-Zcodegen-backend={}", env::var("RUSTLE_BACKEND")?));
        if !hosted || library {
            cmd.arg("-Zalways-encode-mir");
        }
        if !hosted {
            cmd.arg("-Cpanic=abort");
        } else {
            resident::compile(&cmd)?;
        }
    }
    Err(cmd.exec().into())
}

// Entries share a parent. Sort and hash the exact OS strings so we don't
// repeatedly parse path components while fingerprinting the sysroot.
fn sorted_paths(dir: &Path) -> io::Result<Vec<PathBuf>> {
    let mut paths = fs::read_dir(dir)?
        .map(|e| e.map(|entry| entry.path()))
        .collect::<io::Result<Vec<_>>>()?;
    paths.sort_unstable_by(|a, b| a.as_os_str().cmp(b.as_os_str()));
    Ok(paths)
}

fn identify(path: &Path, key: &mut DefaultHasher) -> Result<()> {
    let info = fs::metadata(path).map_err(|err| format!("{}: {err}", path.display()))?;
    (
        path.as_os_str(),
        info.dev(),
        info.ino(),
        info.len(),
        info.ctime(),
        info.ctime_nsec(),
        info.mtime(),
        info.mtime_nsec(),
    )
        .hash(key);
    Ok(())
}

// Keep the exact GNU driver that the wrapper would select by name. Do
// not accept other paths based on a basename or a symlink destination.
fn matches_linker(setting: &str, driver: &str) -> bool {
    setting == driver
        || (Path::new(setting).is_absolute()
            && !setting.contains(['\n', '\r', '\\', '\'', '"'])
            && executable(driver).is_ok_and(|path| path.as_os_str() == setting))
}

fn executable(name: &str) -> Result<PathBuf> {
    let path = Path::new(name);
    if path.components().count() > 1 {
        return Ok(path.canonicalize()?);
    }
    env::split_paths(&env::var_os("PATH").unwrap_or_default())
        .map(|dir| dir.join(name))
        .find(|p| p.is_file() && p.metadata().is_ok_and(|m| m.mode() & 0o111 != 0))
        .ok_or_else(|| format!("missing executable {name}").into())
}

fn home(key: &str, default: &str) -> Result<PathBuf> {
    // Cargo treats an empty CARGO_HOME as unset, including during alias
    // resolution. Keep its fallback even if HOME contains non-UTF-8 bytes.
    if let Some(value) = env::var_os(key)
        && (key != "CARGO_HOME" || !value.is_empty())
    {
        Ok(value.into())
    } else {
        Ok(env::home_dir()
            .ok_or("missing home directory")?
            .join(default))
    }
}

fn toolchain(name: &str) -> Result<PathBuf> {
    let path = home("RUSTUP_HOME", ".rustup")?.join("toolchains");
    if !name.contains('/') && !matches!(name, "." | "..") {
        for candidate in [path.join(name), path.join(format!("{name}-{TARGET}"))] {
            if candidate.join("bin/rustc").is_file() {
                // Keep the rustup link name for custom toolchains such as Ohm.
                return Ok(std::path::absolute(candidate)?);
            }
        }
    }
    Err(format!("rustup toolchain {name} not installed").into())
}

// Only the invoking user should be able to populate the probe cache. Shared
// installations can skip caching without losing any compatibility checks.
fn private(meta: &fs::Metadata) -> bool {
    meta.uid() == rustix::process::geteuid().as_raw() && meta.mode() & 0o022 == 0
}

fn probe_directory(home: &Path) -> Option<PathBuf> {
    use std::os::unix::fs::DirBuilderExt;
    if !home.is_absolute() || !private(&fs::metadata(home).ok()?) {
        return None;
    }
    let mut dir = home.to_path_buf();
    for part in ["rustle", "versions"] {
        dir.push(part);
        if !dir.try_exists().ok()? {
            let _ = fs::DirBuilder::new().mode(0o700).create(&dir);
        }
        let meta = fs::symlink_metadata(&dir).ok()?;
        if !meta.is_dir() || !private(&meta) {
            return None;
        }
    }
    Some(dir)
}

fn read_stamp(path: Option<&Path>) -> Option<Vec<u8>> {
    use rustix::fs::{Mode, OFlags, open};
    use std::io::Read;
    let flags = OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NOFOLLOW | OFlags::NONBLOCK;
    let mut file = fs::File::from(open(path?, flags, Mode::empty()).ok()?);
    let meta = file.metadata().ok()?;
    if !meta.is_file() || !private(&meta) || meta.nlink() != 1 || meta.len() > 8192 {
        return None;
    }
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    file.read_to_end(&mut bytes).ok()?;
    Some(bytes)
}

// Publish complete probes atomically, even when several builds start together.
fn save_stamp(path: Option<&Path>, bytes: &[u8]) {
    use std::io::Write;
    if let Some(path) = path
        && let Ok(mut tmp) = tempfile::NamedTempFile::new_in(path.parent().unwrap())
        && tmp.write_all(bytes).is_ok()
    {
        let _ = tmp.persist(path);
    }
}

// The compatibility strings normally precede most code and debug data.
// On a probe miss, read only through the last required marker. Keep an
// overlap so even a short read can split either marker at any byte.
fn check_markers(mut input: impl io::Read, marker: &[u8], clif: bool) -> Result<()> {
    let capability = b"RUSTLE_CLIF_V1\0\0";
    let overlap = marker.len().max(capability.len()) - 1;
    let mut buf = vec![0; 128 * 1024 + overlap];
    let mut kept = 0;
    let mut version_ok = false;
    let mut backend_ok = !clif;
    loop {
        let n = match input.read(&mut buf[kept..]) {
            Ok(0) => break,
            Ok(n) => n,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e.into()),
        };
        let data = &buf[..kept + n];
        version_ok = version_ok || memchr::memmem::find(data, marker).is_some();
        backend_ok = backend_ok || memchr::memmem::find(data, capability).is_some();
        if version_ok && backend_ok {
            return Ok(());
        }
        let end = data.len();
        kept = end.min(overlap);
        buf.copy_within(end - kept..end, 0);
    }
    if !backend_ok {
        return Err("rebuild Rustle backend with Cranelift support".into());
    }
    Err(format!("backend/compiler mismatch; select RUSTLE_TOOLCHAIN={NIGHTLY} or rebuild the backend with matching rustc-dev").into())
}

fn check_compiler(
    cargo: Option<&Path>,
    compiler: &Path,
    libs: &std::ffi::OsStr,
    backend: &Path,
    bridge: bool,
    clif: bool,
    stamp: Option<&Path>,
) -> Result<(bool, String)> {
    // Never trust a stamp inside a package's target directory.
    if let Some(bytes) = read_stamp(stamp)
        && let Ok(probe) = serde_json::from_slice(&bytes)
    {
        return Ok(probe);
    }
    let output = Command::new(compiler)
        .arg("-vV")
        .env("LD_LIBRARY_PATH", libs)
        .output()?;
    let version = String::from_utf8(output.stdout)?;
    if !output.status.success()
        || !version
            .lines()
            .any(|line| line.strip_prefix("host: ") == Some(TARGET))
    {
        return Err("unsupported compiler or host".into());
    }
    let ohm = version.contains("(ohm-");
    if bridge {
        if !ohm {
            return Err("RUSTLE_OHM_MIR requires an Ohm compiler".into());
        }
    } else {
        let marker = format!("RUSTLE_RUSTC_V1\0{}\n\0", version.trim_end());
        check_markers(fs::File::open(backend)?, marker.as_bytes(), clif)?;
    }
    let ohm = if let Some(cargo) = cargo {
        let version = Command::new(cargo).arg("-V").output()?;
        if !version.status.success() {
            return Err("failed to identify Cargo".into());
        }
        version.stdout.windows(5).any(|s| s == b"(ohm-")
    } else {
        bridge
    };
    let probe = (ohm, version);
    save_stamp(stamp, &serde_json::to_vec(&probe)?);
    Ok(probe)
}

fn config(dir: &Path) -> bool {
    dir.join("config.toml").is_file() || dir.join("config").is_file()
}

// Cargo expands host-tuple before invoking rustc. Keep compiler-level
// checks restricted to the concrete target, including repeated flags.
fn cargo_targets(flags: &[String]) -> Result<(bool, std::collections::BTreeSet<String>)> {
    let mut targets = Vec::new();
    let mut omitted = false;
    for (index, arg) in flags.iter().enumerate() {
        let target = if arg == "--target" {
            // Cargo warns about a valueless occurrence if another target
            // is present. Leave the original flags intact for that warning.
            let Some(value) = flags.get(index + 1).filter(|v| !v.starts_with('-')) else {
                omitted = true;
                continue;
            };
            value.as_str()
        } else if let Some(value) = arg.strip_prefix("--target=") {
            value
        } else {
            continue;
        };
        if target.is_empty() {
            return Err(CargoUsageError("target was empty").into());
        }
        targets.push(target);
    }
    if omitted && (targets.is_empty() || flags.first().is_some_and(|s| s == "report")) {
        return Err(CargoUsageError("missing argument to --target").into());
    }
    target_set(targets)
}

fn target_set<'a>(
    targets: impl IntoIterator<Item = &'a str>,
) -> Result<(bool, std::collections::BTreeSet<String>)> {
    let mut host = false;
    let mut cross = std::collections::BTreeSet::new();
    for target in targets {
        if cross_linker(target).is_some() {
            cross.insert(target.to_owned());
        } else if CARGO_HOST_TARGETS.contains(&target) {
            host = true;
        } else {
            return Err(CargoUsageError("unsupported target for Rustle code generation").into());
        }
    }
    Ok((host, cross))
}

// An explicit --target wins over build.target. Scalar overrides replace
// the environment, while Cargo combines lists. Leave configured targets
// to Cargo so its host/target split and output paths remain unchanged.
fn configured_targets<'a>(
    configs: &[&'a str],
    default: impl IntoIterator<Item = &'a str>,
) -> Result<(bool, std::collections::BTreeSet<String>)> {
    let mut targets: Vec<&str> = default.into_iter().collect();
    for config in configs {
        if let Some((_, value)) = config.split_once('=')
            && inline_config::target_assignment(config)
        {
            let values = inline_config::targets(value)
                .ok_or("unsupported inline --config override for Cranelift")?;
            if !value.trim_start().starts_with('[') {
                targets.clear();
            }
            targets.extend(values);
        }
    }
    target_set(targets)
}

// Rustle consumes this option to isolate artifacts, so Cargo cannot catch
// duplicates or a missing directory before another option such as --no-run.
fn target_directory(flags: &[String]) -> Result<Option<&str>> {
    let mut directory = None;
    let mut args = flags.iter();
    while let Some(arg) = args.next() {
        let value = if arg == "--target-dir" {
            args.next()
                .map(String::as_str)
                .filter(|s| !s.starts_with('-') || *s == "-")
                .ok_or("missing argument to --target-dir")?
        } else if let Some(value) = arg.strip_prefix("--target-dir=") {
            value
        } else {
            continue;
        };
        if directory.is_some() {
            return Err("--target-dir cannot be used multiple times".into());
        }
        directory = Some(if value.is_empty() { "." } else { value });
    }
    Ok(directory)
}

// Resolve a nested member once per invocation. Reuse Cargo's package and
// target selection for bare detection without caching it across edits.
fn base_dir(
    flags: &[String],
    watching: bool,
    cargo_home: &Path,
    clif: bool,
    configs: &[&str],
    probe: Option<WorkspaceProbe>,
    workspace: &mut Option<serde_json::Value>,
) -> Result<Option<PathBuf>> {
    let configured = config(cargo_home)
        || env::current_dir()?
            .ancestors()
            .any(|d| config(&d.join(".cargo")));
    // The strict fast path can replace Cargo's rustflags. Cranelift always
    // uses the compiler wrapper and validates the final arguments instead.
    if configured && !clif {
        return Ok(None);
    }
    let target_dir = target_directory(flags)?;
    let manifest = project_manifest(flags)?;
    // Single-file packages use Cargo's per-script cache. Cargo also
    // accepts the script opt-in from the environment or configuration.
    // Watch needs Cargo's resolved paths even for a standalone package.
    let metadata_required = watching
        || !manifest.ends_with("Cargo.toml")
        || env::var_os("CARGO_BUILD_BUILD_DIR").is_some()
        || configs.iter().any(|value| inline_config::directory(value))
        // A non-watch build must populate the workspace-scoped registry
        // before a warm watch reuses its artifacts without running rustc.
        || clif && configs.iter().any(|value| inline_config::uses_profile(value))
        || clif && (configured || env::var_os("CARGO_BUILD_TARGET_DIR").is_some());
    if !metadata_required {
        if let Some(dir) = target_dir {
            return Ok(Some(std::path::absolute(dir)?));
        }
        if let Some(dir) = env::var_os("CARGO_TARGET_DIR") {
            return Ok(Some(std::path::absolute(dir)?));
        }
        if env::var_os("CARGO_BUILD_TARGET_DIR").is_some() {
            return Ok(None);
        }
    }
    if !manifest.is_file() {
        return Ok(None);
    }
    // Cargo discovers workspace ancestors from the supplied manifest
    // path. Resolving a symlink here can select a different workspace.
    let manifest = std::path::absolute(manifest)?;
    let dir = manifest.parent().unwrap();
    let nested = dir
        .ancestors()
        .skip(1)
        .any(|p| p.join("Cargo.toml").is_file());
    if !metadata_required && !nested {
        let text = fs::read_to_string(&manifest)?;
        if !mentions_workspace(&text) || text.lines().any(|line| line.trim() == "[workspace]") {
            return Ok(Some(dir.join("target")));
        }
    }
    let data = match probe {
        Some((path, data)) if configs.is_empty() && path == manifest => data,
        _ => metadata(&manifest, configs, flags)?,
    };
    let base = PathBuf::from(
        data["target_directory"]
            .as_str()
            .ok_or("missing Cargo target directory")?,
    );
    *workspace = Some(data);
    Ok(Some(base))
}

// Cargo reports option syntax errors with 1 and failures applying parsed options with 101.
#[derive(Debug)]
struct CargoUsageError(&'static str);

impl std::fmt::Display for CargoUsageError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.0)
    }
}

impl std::error::Error for CargoUsageError {}

fn short_alias(name: &str) -> bool {
    matches!(name, "b" | "c" | "d" | "r" | "t" | "rm")
}

// Avoid a Cargo subprocess for the default shortcuts when there is no
// configuration to override them. Cargo resolves includes and precedence.
fn has_cargo_config(directory: Option<&OsStr>) -> bool {
    let Ok(cwd) = directory.map_or_else(env::current_dir, fs::canonicalize) else {
        return false;
    };
    let Ok(home) = home("CARGO_HOME", ".cargo") else {
        // An unknown config location cannot establish an alias is absent.
        return true;
    };
    config(&cwd.join(home)) || cwd.ancestors().any(|parent| config(&parent.join(".cargo")))
}

// Query only Cargo's built-in config command. Never invoke an alias or an
// external subcommand through Cargo. Explicit --config overrides are applied
// after alias discovery and still pass through the normal build checks.
fn build_alias(name: &str, directory: Option<&OsStr>) -> Result<Vec<OsString>> {
    resolve_alias(name, |name| {
        let short = short_alias(name);
        // Whole-table queries omit environment overrides. In that case
        // request the exact key to get Cargo's merged string or array.
        let from_env =
            short && env::var_os(format!("CARGO_ALIAS_{}", name.to_ascii_uppercase())).is_some();
        if short && !from_env && !has_cargo_config(directory) {
            return Ok(None);
        }
        let mut cmd = query_cargo()?;
        if let Some(dir) = directory {
            if !Path::new(dir).is_dir() {
                return Err(CargoUsageError("could not change to requested directory").into());
            }
            cmd.current_dir(dir);
        }
        // Ensure Cargo returns an alias table even in an empty project.
        // The empty name cannot match a command and is only used by this
        // read-only query. Any actual config error must stop dispatch.
        let marker = name.ends_with(".rs") || (short && !from_env);
        if marker {
            cmd.arg(r#"--config=alias.""="""#);
        }
        let result = cmd
            .args([
                "config",
                "get",
                "-Zunstable-options",
                "--offline",
                "--format=json",
            ])
            // Config get splits dotted keys at every period, even inside
            // quotes. Select a literal dotted alias from the alias table.
            .arg(if marker || name.contains('.') {
                "alias".to_owned()
            } else {
                format!("alias.{name}")
            })
            .output()?;
        if !result.status.success() {
            // Never turn a failed lookup into an unintended run or removal.
            if short {
                return Err("could not determine Cargo alias override".into());
            }
            return Err("unsupported Rustle command or alias".into());
        }
        let data: serde_json::Value = serde_json::from_slice(&result.stdout)?;
        let aliases = data
            .get("alias")
            .and_then(serde_json::Value::as_object)
            .ok_or("invalid Cargo alias table")?;
        if from_env && !aliases.contains_key(name) {
            return Err("could not determine Cargo alias override".into());
        }
        Ok(aliases.get(name).cloned())
    })
}

fn alias_command(words: &[&str]) -> Result<usize> {
    let mut args = words.iter().copied().enumerate();
    while let Some((index, word)) = args.next() {
        // Only inspect the option prefix. Preserve the original cluster
        // and any separate -Z value when routing to the final command.
        let unstable = word.strip_prefix('-').and_then(|s| {
            s.strip_prefix('q')
                .unwrap_or_else(|| s.trim_start_matches('v'))
                .strip_prefix('Z')
        });
        let color = match word {
            "--locked" | "--offline" | "--frozen" | "--quiet" | "-q" | "--verbose" => continue,
            _ if word.starts_with("-v") && word[1..].bytes().all(|b| b == b'v') => continue,
            _ if matches!(word, "--color" | "--config") || unstable == Some("") => {
                let (_, value) = args
                    .next()
                    .filter(|(_, s)| !s.starts_with('-'))
                    .ok_or("missing Cargo alias option value")?;
                if word != "--color" {
                    continue;
                }
                value
            }
            _ if word.starts_with("--config=") || unstable.is_some() => continue,
            _ => match word.strip_prefix("--color=") {
                Some(color) => color,
                None => return Ok(index),
            },
        };
        if !matches!(color, "always" | "never" | "auto") {
            return Err("invalid --color in Cargo alias".into());
        }
    }
    Err("missing Cargo alias command".into())
}

fn alias_name(name: &str) -> bool {
    name.split('.').all(|part| {
        !part.is_empty()
            && !part.starts_with('-')
            && part
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    })
}

fn resolve_alias(
    name: &str,
    mut lookup: impl FnMut(&str) -> Result<Option<serde_json::Value>>,
) -> Result<Vec<OsString>> {
    let mut next = name.to_owned();
    let mut seen = std::collections::BTreeSet::new();
    let mut flags: Vec<OsString> = Vec::new();
    loop {
        if seen.len() >= 8 || !seen.insert(next.clone()) {
            return Err(CargoUsageError("recursive or excessive Cargo alias expansion").into());
        }
        if !alias_name(&next)
            || matches!(
                next.as_str(),
                "add"
                    | "remove"
                    | "new"
                    | "init"
                    | "update"
                    | "clean"
                    | "install"
                    | "uninstall"
                    | "fix"
                    | "publish"
                    | "package"
                    | "rustc"
                    | "rustdoc"
                    | "clippy"
                    | "nextest"
                    | "rustle"
                    | "config"
                    | "metadata"
                    | "tree"
                    | "vendor"
                    | "fetch"
                    | "report"
                    | "watch"
            )
        {
            return Err("unsupported Rustle command or alias".into());
        }
        let Some(value) = lookup(&next)? else {
            if short_alias(&next) && (next != "rm" || seen.len() == 1) {
                flags.insert(0, next.into());
                return Ok(flags);
            }
            // A bare .rs command can also be a literal Cargo alias. Only
            // the original command may fall back to an embedded manifest.
            if seen.len() == 1 && next.ends_with(".rs") {
                return Ok(vec![
                    "run".into(),
                    format!("--manifest-path={next}").into(),
                    "--".into(),
                ]);
            }
            return Err("unsupported Rustle command or alias".into());
        };
        let words: Vec<&str> = match &value {
            serde_json::Value::String(s) => s.split_whitespace().collect(),
            serde_json::Value::Array(items) => items
                .iter()
                .map(serde_json::Value::as_str)
                .collect::<Option<_>>()
                .ok_or("invalid Cargo alias")?,
            _ => return Err("invalid Cargo alias".into()),
        };
        let index = alias_command(&words)?;
        // Cargo replaces the current alias command at each expansion. Only
        // the final built-in's prefix survives. Never append a previous
        // prefix behind a nested alias's application argument delimiter.
        let mut expanded = words[index + 1..]
            .iter()
            .map(OsString::from)
            .collect::<Vec<_>>();
        expanded.extend(flags);
        flags = expanded;
        match words[index] {
            action @ ("build" | "check" | "doc" | "test" | "run" | "bench" | "rustc"
            | "rustdoc" | "clippy") => {
                flags.splice(..0, words[..index].iter().map(OsString::from));
                flags.insert(0, action.into());
                return Ok(flags);
            }
            nested => next = nested.to_owned(),
        }
    }
}

// Cargo resolves each built-in's --config and -Z groups independently.
// Aliases are expanded first. Application and compiler args never count.
fn inner_groups(command: &str, args: &[OsString]) -> (bool, bool) {
    if matches!(command, "clippy" | "watch") {
        return (false, false);
    }
    let end = args
        .iter()
        .position(|arg| arg == "--")
        .unwrap_or(args.len());
    let flags = &args[..end];
    let end = match command {
        "run" => run_argument_start(flags, false),
        "rustc" | "rustdoc" => run_argument_start(flags, true),
        _ => flags.len(),
    };
    let flags = &flags[..end];
    let config = flags
        .iter()
        .any(|arg| arg == "--config" || arg.as_encoded_bytes().starts_with(b"--config="));
    let unstable = flags
        .iter()
        .any(|arg| arg.to_str().and_then(|s| short_value(s, 'Z')).is_some());
    (config, unstable)
}

// Move the action first without changing the order of the remaining options.
fn cargo_globals(args: &mut Vec<OsString>) -> Result<Option<OsString>> {
    let mut directory = None;
    let offset = usize::from(args.first().is_some_and(|a| a == "rustle"));
    let mut index = offset;
    while let Some(arg) = args.get(index).and_then(|arg| arg.to_str()) {
        // Split only the outer verbosity flag. The rest is a -C path
        // or -Z value, and may contain arbitrary additional letters.
        if let Some(suffix) = arg
            .strip_prefix("-q")
            .or_else(|| arg.strip_prefix("-v").map(|s| s.trim_start_matches('v')))
            && suffix.starts_with(['C', 'Z'])
        {
            let prefix = &arg[..arg.len() - suffix.len()];
            let expanded = [OsString::from(prefix), OsString::from(format!("-{suffix}"))];
            args.splice(index..=index, expanded);
            index += 1;
            continue;
        }
        match arg {
            "--quiet" | "-q" | "--verbose" | "--offline" | "--frozen" | "--locked" => {}
            _ if arg.starts_with("-C") => {
                if directory.is_some() {
                    return Err("duplicate -C option".into());
                }
                let (value, count) = if arg == "-C" {
                    let value = args
                        .get(index + 1)
                        .filter(|v| !v.as_encoded_bytes().starts_with(b"-") || *v == "-")
                        .ok_or("missing value for -C")?;
                    (value.clone(), 2)
                } else {
                    let raw = &arg[2..];
                    (OsString::from(raw.strip_prefix('=').unwrap_or(raw)), 1)
                };
                if value.is_empty() {
                    return Err("missing value for -C".into());
                }
                directory = Some(value);
                args.drain(index..index + count);
                continue;
            }
            "--color" | "--config" | "-Z" => {
                index += 1;
                if args
                    .get(index)
                    .is_none_or(|value| value.as_encoded_bytes().starts_with(b"-"))
                {
                    if directory.is_some() && arg == "-Z" {
                        return Err("missing value for -Z".into());
                    }
                    return Ok(directory);
                }
            }
            _ if arg.starts_with("--config=")
                || arg.starts_with("--color=")
                || arg.starts_with("-Z")
                || arg
                    .strip_prefix("-v")
                    .is_some_and(|v| v.bytes().all(|c| c == b'v')) => {}
            "build" | "check" | "clippy" | "doc" | "run" | "test" | "bench" | "rustc"
            | "rustdoc" | "fix" | "install" | "package" | "report" | "watch" | "metadata"
            | "locate-project" | "tree" | "pkgid" | "vendor" | "fetch" | "generate-lockfile"
            | "info" | "config" | "read-manifest" | "verify-project" | "new" | "init" | "add"
            | "remove" | "update" | "uninstall" => {
                if index > offset {
                    let (config, unstable) = inner_groups(arg, &args[index + 1..]);
                    // Only complete option pairs can reach this point.
                    let outer_end = index;
                    for i in (offset..outer_end).rev() {
                        let flag = args[i].as_encoded_bytes();
                        if (config && flag == b"--config") || (unstable && flag == b"-Z") {
                            args.drain(i..i + 2);
                            index -= 2;
                        } else if (config && flag.starts_with(b"--config="))
                            || (unstable && flag.starts_with(b"-Z"))
                        {
                            args.remove(i);
                            index -= 1;
                        }
                    }
                }
                args[offset..=index].rotate_right(1);
                return Ok(directory);
            }
            "nextest" if index > offset => {
                // Cargo options belong after nextest's action. Only translate
                // verbosity from the outer Cargo invocation, never the runner.
                let Some(pos) = nextest_position(&args[index + 1..]) else {
                    return Ok(directory);
                };
                let end = index + 1 + pos;
                let mut routed = args[index..=end].to_vec();
                for flag in &args[offset..index] {
                    match flag.to_str() {
                        Some("-q" | "--quiet") => routed.push("--cargo-quiet".into()),
                        Some("--verbose") => routed.push("--cargo-verbose".into()),
                        Some(short) if short.starts_with("-v") => routed.extend(
                            std::iter::repeat_n(OsString::from("--cargo-verbose"), short.len() - 1),
                        ),
                        _ => routed.push(flag.clone()),
                    }
                }
                args.splice(offset..=end, routed);
                return Ok(directory);
            }
            "doctor" | "daemon" | "nextest" | "help" => return Ok(directory),
            _ if !arg.starts_with('-') => {
                if directory.is_some()
                    && !manifest_opt_in(&utf8_args(&args[offset..index])?, "unstable-options")
                {
                    return Err(CargoUsageError(
                        "Cargo -C requires -Zunstable-options before an alias",
                    )
                    .into());
                }
                // Use Cargo's embedded manifest gate, including opt-ins from
                // configuration. Everything after the file is a program argument.
                if (arg.ends_with(".rs") && !alias_name(arg))
                    || arg
                        .rsplit_once('/')
                        .is_some_and(|(_, name)| !name.is_empty() && !name.contains('.'))
                {
                    args[index] = format!("--manifest-path={arg}").into();
                    args.insert(index + 1, "--".into());
                    args.insert(offset, "run".into());
                    return Ok(directory);
                }
                let expanded = build_alias(arg, directory.as_deref())?;
                args.splice(index..=index, expanded);
                args[offset..=index].rotate_right(1);
                // Mutating commands need the direct shim's pre-activation
                // wrapper guard. Check alias and caller arguments together.
                if args[offset] == "clippy"
                    && args[offset + 1..]
                        .iter()
                        .take_while(|arg| *arg != "--")
                        .any(|arg| arg == "--fix")
                {
                    return Err("use clippy --fix directly, outside a Cargo alias".into());
                }
                return Ok(directory);
            }
            _ => return Ok(directory),
        }
        index += 1;
    }
    Ok(directory)
}

// Global nextest options can precede the subcommand. A path or a
// profile named "run" must not enable an unsupported subcommand.
fn nextest_position(flags: &[impl AsRef<OsStr>]) -> Option<usize> {
    let mut args = flags.iter().enumerate();
    while let Some((index, arg)) = args.next() {
        let arg = arg.as_ref().to_str()?;
        if arg == "--" {
            return None;
        }
        if !arg.starts_with('-') || matches!(arg, "--help" | "-h" | "--version" | "-V") {
            return Some(index);
        }
        if matches!(
            arg,
            "--color"
                | "--manifest-path"
                | "--config-file"
                | "--user-config-file"
                | "--tool-config-file"
                | "--profile"
        ) || arg
            .strip_prefix('-')
            .is_some_and(|s| s.trim_start_matches('v') == "P")
        {
            // A missing value must not consume the filter delimiter.
            let value = args.next()?.1.as_ref().as_encoded_bytes();
            if value != b"-" && value.starts_with(b"-") {
                return None;
            }
        }
    }
    None
}

// Cargo run, rustc and rustdoc forward everything from the first positional
// onward. Skip values of Cargo options, including short clusters.
fn run_argument_start(args: &[OsString], compiler: bool) -> usize {
    let mut iter = args.iter().enumerate();
    while let Some((index, arg)) = iter.next() {
        if arg == "-" || !arg.as_encoded_bytes().starts_with(b"-") {
            return index;
        }
        let Some(arg) = arg.to_str() else { continue };
        if arg == "--target"
            && args
                .get(index + 1)
                .is_some_and(|v| v.as_encoded_bytes().starts_with(b"-"))
        {
            continue;
        }
        if compiler
            && matches!(
                arg,
                "--test" | "--bench" | "--print" | "--crate-type" | "--output-format"
            )
        {
            iter.next();
            continue;
        }
        if matches!(
            arg,
            "--bin"
                | "--example"
                | "--package"
                | "--features"
                | "--jobs"
                | "--profile"
                | "--manifest-path"
                | "--target"
                | "--target-dir"
                | "--config"
                | "--color"
                | "--message-format"
        ) || arg.strip_prefix('-').is_some_and(|short| {
            matches!(
                short.trim_start_matches(['q', 'v', 'r']),
                "m" | "p" | "F" | "j" | "Z"
            )
        }) {
            iter.next();
        }
    }
    args.len()
}

// Validate only arguments Rustle interprets. Cargo run accepts arbitrary
// Unix bytes in arguments passed through to the executable.
fn utf8_args(args: &[OsString]) -> Result<Vec<String>> {
    args.iter()
        .map(|arg| {
            arg.to_str()
                .map(str::to_owned)
                .ok_or_else(|| "invalid UTF-8 in command arguments".into())
        })
        .collect()
}

fn run(root: &Path, args: &[OsString]) -> Result<watch::Replan> {
    let fallback = || {
        Command::new(root.join("bin/rustle-cli.py"))
            .args(args)
            .exec()
    };
    let external = args.first().is_some_and(|a| a == "rustle");
    let command = &args[usize::from(external)..];
    // Resolve Cargo's built-in aliases before applying command-specific checks.
    let action = match command.first().and_then(|arg| arg.to_str()) {
        // Workspace queries and project edits use Cargo's unmodified view of the project.
        // Keep this list limited to built-ins that do not compile targets.
        Some(
            "metadata" | "locate-project" | "tree" | "pkgid" | "vendor" | "fetch"
            | "generate-lockfile" | "info" | "config" | "read-manifest" | "verify-project" | "new"
            | "init" | "add" | "remove" | "update",
        ) => {
            return Err(query_cargo()?.args(command).exec().into());
        }
        // Only an unconfigured direct rm may take this path.
        Some("rm") => {
            return Err(query_cargo()?
                .arg("remove")
                .args(&command[1..])
                .exec()
                .into());
        }
        Some("b") => "build",
        Some("c") => "check",
        Some("d") => "doc",
        Some("r") => "run",
        Some("t") => "test",
        Some(
            name @ ("build" | "check" | "fix" | "doc" | "rustc" | "rustdoc" | "run" | "watch"
            | "test" | "bench" | "nextest" | "package" | "report"),
        ) => name,
        _ => return Err(fallback().into()),
    };
    let delimiter = command
        .iter()
        .position(|a| a == "--")
        .unwrap_or(command.len());
    let watching = action == "watch";
    let mut split = delimiter;
    let compiler = matches!(action, "rustc" | "rustdoc");
    if compiler || action == "run" || watching {
        let start = 1 + run_argument_start(&command[1..delimiter], compiler);
        if !watching || command[1..start].iter().any(|s| s == "--run") {
            split = start;
        }
    }
    let (flags, tail) = command.split_at(split);
    let flags = utf8_args(flags)?;
    // Put list mode before any option that could consume the token as a
    // value. A verified package must always go through the compiler wrapper.
    if action == "package"
        && let Some(index) = flags.iter().position(|arg| package_list(arg))
    {
        return Err(query_cargo()?
            .arg("package")
            .arg(&command[index])
            .args(&command[1..index])
            .args(&command[index + 1..])
            .exec()
            .into());
    }
    // Consult only Cargo options. The executable may have its own --help.
    if (action == "nextest" && matches!(flags.get(1).map(String::as_str), Some("-V" | "--version")))
        || flags.iter().any(|arg| {
            arg == "--help"
                || arg
                    .strip_prefix('-')
                    .is_some_and(|s| s.trim_start_matches(['q', 'v']) == "h")
        })
    {
        return Err(fallback().into());
    }
    if !var("RUSTC").is_empty()
        || env::var_os("RUSTLE_DRIVER")
            .is_some_and(|path| Path::new(&path) != root.join("bin/rustle-driver"))
        || !matches!(
            var("RUSTLE_ENGINE").as_str(),
            "" | "auto" | "hosted" | "cranelift" | "rattle" | "direct" | "o3"
        )
    {
        return Err(fallback().into());
    }
    // A Cargo wrapper without a sibling compiler already uses the Python
    // launcher. Decide before querying workspace metadata or a unit graph.
    // Explicit toolchain selections can still supply the compiler below.
    if external
        && selecting_members(&flags)
        && selection_options(&flags).is_ok_and(|options| options.complex)
        && var("RUSTLE_TOOLCHAIN").is_empty()
        && var("RUSTUP_TOOLCHAIN_SOURCE") != "default"
        && let Some(path) = env::var_os("CARGO").filter(|p| !p.is_empty())
        && Path::new(&path)
            .canonicalize()
            .is_ok_and(|cargo| !cargo.with_file_name("rustc").is_file())
    {
        return Err(fallback().into());
    }
    // The explicit legacy hosted engine delegates --config to Cargo via
    // the Python launcher, including files with build.rustflags.
    let mut config_files = watch::ConfigFiles::default();
    let flags = if var("RUSTLE_ENGINE") == "hosted" {
        flags
    } else {
        inline_config::expand_files(flags, watching.then_some(&mut config_files))?
    };
    let flags = flags.as_slice();
    let rerun = watching && flags.iter().any(|s| s == "--run");
    let retest = watching && flags.iter().any(|s| s == "--run-tests");
    if rerun && retest {
        return Err("choose either --run or --run-tests".into());
    }
    if [
        "RUSTC_WRAPPER",
        "RUSTC_WORKSPACE_WRAPPER",
        "CARGO_BUILD_RUSTC_WRAPPER",
        "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER",
    ]
    .iter()
    .any(|name| !var(name).is_empty())
    {
        return Err("remove conflicting rustc wrapper".into());
    }
    let nextest = action == "nextest";
    let testing = matches!(action, "test" | "bench") || nextest || retest;
    let bridge = var("RUSTLE_OHM_MIR") == "1";
    let staged = installed(root);
    let requested = if !bridge
        && ((staged && env::var_os("RUSTLE_ENGINE").is_none())
            || (ARM_HOST && matches!(var("RUSTLE_ENGINE").as_str(), "" | "auto")))
    {
        "cranelift".to_owned()
    } else {
        var("RUSTLE_ENGINE")
    };
    // Only bare entry points bypass the hosted backend in automatic mode.
    let automatic = !bridge && matches!(requested.as_str(), "" | "auto");
    if nextest {
        let sub = nextest_position(&flags[1..]).map(|i| flags[1 + i].as_str());
        if !(automatic || requested == "cranelift") || !matches!(sub, Some("run" | "r" | "list")) {
            return Err("use RUSTLE_ENGINE=cranelift with cargo rustle nextest run or list".into());
        }
        // Reuse options can supply test executables built outside Rustle.
        if flags.iter().any(|arg| {
            matches!(
                arg.split('=').next(),
                Some(
                    "--archive-file"
                        | "--binaries-metadata"
                        | "--cargo-metadata"
                        | "--workspace-remap"
                        | "--target-dir-remap"
                        | "--build-dir-remap"
                )
            )
        }) {
            return Err("nextest reuse options cannot verify Rustle codegen".into());
        }
    }
    let cargo_home = home("CARGO_HOME", ".cargo")?;
    let configs = inline_config::overrides(flags)?;
    let explicit = cargo_targets(flags)?;
    let use_defaults = !explicit.0 && explicit.1.is_empty();
    // Even with --target, a changed Cargo config can move the build cache.
    let defaults = if use_defaults || watching || automatic {
        target_config::defaults(
            &env::current_dir()?,
            &cargo_home,
            env::var("CARGO_BUILD_TARGET").ok(),
            watching.then_some(&mut config_files),
        )?
    } else {
        target_config::Defaults::default()
    };
    let (host_target, cross_targets) = if use_defaults {
        configured_targets(&configs, defaults.targets.iter().map(String::as_str))?
    } else {
        explicit
    };
    let explicit_target = host_target || !cross_targets.is_empty();
    let mut probe = None;
    let manifest = project_manifest(flags)?;
    // Cargo's rustc --print queries requested targets without selecting
    // packages. A compiler argument after -- still uses the package target.
    let print_query = action == "rustc"
        && flags
            .iter()
            .any(|arg| arg == "--print" || arg.starts_with("--print="));
    // An explicit report target names an existing cache, including one
    // produced by building a different set of workspace members.
    let data = if print_query || (action == "report" && !use_defaults) {
        toml::Table::new()
    } else {
        target_manifest(&manifest, true).unwrap_or_default()
    };
    let mut platforms = std::collections::BTreeSet::new();
    if (!print_query && action != "report" && selecting_members(flags))
        || data
            .get("workspace")
            .is_some_and(|w| !data.contains_key("package") || w.get("default-members").is_some())
    {
        platforms = workspace_platforms(
            action,
            flags,
            &configs,
            &mut probe,
            host_target,
            &cross_targets,
        )?;
    } else if let Some(target) = package_target(&data, explicit_target) {
        platforms.insert(target);
    }
    // Stock Cargo indexes runners by requested target. A forced-target
    // can change the only selected platform even with an explicit target.
    let forced_runner = platforms.first().map(String::as_str).filter(|&target| {
        (matches!(action, "run" | "test" | "bench") || nextest || rerun || retest)
            && usize::from(host_target) + cross_targets.len() == 1
            && platforms.len() == 1
            && !(cross_targets.contains(target)
                || host_target && CARGO_HOST_TARGETS.contains(&target))
    });
    let (host_target, cross_targets) = if platforms.is_empty() {
        (host_target, cross_targets)
    } else {
        target_set(platforms.iter().map(String::as_str))?
    };
    let cross = !cross_targets.is_empty();
    if cross
        && (!(automatic || requested == "cranelift")
            || !matches!(
                action,
                "build"
                    | "check"
                    | "rustc"
                    | "run"
                    | "test"
                    | "doc"
                    | "rustdoc"
                    | "report"
                    | "bench"
                    | "fix"
                    | "package"
                    | "nextest"
                    | "watch"
            )
            || var("RUSTLE_MODE") == "daemon"
            || (watching && var("RUSTLE_RESIDENT") == "1")
            || var("RUSTLE_CLIF_ONLY") == "0")
    {
        return Err(
                "Cross-compilation requires a oneshot Cranelift-only build, check, run, test, bench, fix, package, clippy, nextest run/list, non-resident watch, doc, rustdoc, report or rustc".into(),
            );
    }
    let mut mixed = false;
    let bare = automatic
        && !cross
        && matches!(action, "build" | "run" | "watch" | "test" | "bench")
        && bare_project(defaults.bindeps, flags, &configs, &mut probe, &mut mixed)?;
    let clif = requested == "cranelift" || (automatic && (!bare || mixed));
    let only = clif_only(clif)?
        || cross
        || (staged
            && !mixed
            && clif
            && env::var_os("RUSTLE_CLIF_ONLY").is_none()
            && env::var_os("RUSTLE_MIR_ADAPTER").is_none());
    if mixed && only {
        return Err("Cranelift-only mode cannot produce a Rustle entry binary".into());
    }
    if clif {
        inline_config::validate(&configs)?;
    } else if !configs.is_empty() {
        return Err(fallback().into());
    }
    let mut workspace = None;
    let base = base_dir(
        flags,
        watching,
        &cargo_home,
        clif,
        &configs,
        probe,
        &mut workspace,
    )?;
    let Some(base) = base else {
        return Err(fallback().into());
    };
    if matches!(
        action,
        "bench" | "check" | "fix" | "doc" | "package" | "rustc" | "rustdoc"
    ) && !clif
    {
        return Err(format!("use RUSTLE_ENGINE=cranelift with cargo rustle {action}").into());
    }
    let mode_hosted = match requested.as_str() {
        "hosted" | "cranelift" if bridge => {
            return Err("hosted builds require a native rustc plugin".into());
        }
        "hosted" | "cranelift" => "1",
        "" | "auto" if clif => "1",
        _ => "0",
    };
    let hosted = mode_hosted != "0";
    // Cargo build, check, fix, rustc and rustdoc select libtest harnesses via
    // --all-targets, --tests and --benches.
    let clif_build = clif
        && (matches!(action, "build" | "check" | "fix" | "rustc" | "rustdoc")
            || (watching && !rerun));
    if !(testing && hosted || clif_build)
        && flags.iter().any(|a| {
            matches!(
                a.as_str(),
                "--bench" | "--benches" | "--all-targets" | "--doc"
            ) || (!testing && (a == "--test" || a == "--tests" || a.starts_with("--test=")))
        })
    {
        return Err("use cargo rustle test for harness=false test targets".into());
    }
    let profile = option(
        flags,
        if nextest {
            "--cargo-profile"
        } else {
            "--profile"
        },
    )?;
    if !clif && !matches!(profile, None | Some("dev" | "release")) {
        return Err("expected --profile dev or release".into());
    }
    // Cargo clusters short options. Stop at value-taking options so a
    // package name such as -prouter does not enable release.
    let release = profile == Some("release")
        || flags.iter().any(|a| {
            a == "--release"
                || a.strip_prefix('-')
                    .is_some_and(|short| short.trim_start_matches(['q', 'v']).starts_with('r'))
        });
    let mode_hosted = if mixed {
        if release { "mixed-o3" } else { "mixed-rattle" }
    } else {
        mode_hosted
    };
    let engine = if clif {
        "cranelift".to_owned()
    } else if hosted {
        "rattle".to_owned()
    } else if release {
        "o3".to_owned()
    } else if matches!(requested.as_str(), "" | "auto") {
        "rattle".to_owned()
    } else {
        requested
    };
    if (!clif || mixed)
        && (engine == "o3" || release)
        && (watching || var("RUSTLE_MODE") == "daemon")
    {
        return Err("O3 only supports oneshot builds".into());
    }
    let extended = match var("RUSTLE_EXTENDED").as_str() {
        "" | "0" => false,
        "1" => true,
        _ => return Err("expected RUSTLE_EXTENDED=0 or 1".into()),
    };
    if !matches!(var("RUSTLE_MODE").as_str(), "" | "oneshot" | "daemon") {
        return Err("unknown RUSTLE_MODE".into());
    }
    for name in ["RUSTLE_SYNC", "RUSTLE_PREWRITE"] {
        if env::var_os(name).is_some_and(|value| value != "0" && value != "1") {
            return Err(format!("expected {name}=0 or 1").into());
        }
    }
    let mut selected = var("RUSTLE_TOOLCHAIN");
    // rustup identifies how the invoking Cargo was selected. An explicit
    // +toolchain, environment override or rust-toolchain file always wins.
    if hosted
        && !staged
        && external
        && selected.is_empty()
        && var("RUSTUP_TOOLCHAIN_SOURCE") == "default"
        && var("RUSTUP_TOOLCHAIN") != NIGHTLY
        && var("RUSTUP_TOOLCHAIN") != format!("{NIGHTLY}-{TARGET}")
    {
        selected = NIGHTLY.to_owned();
        eprintln!("rustle: using default Cargo with {NIGHTLY} rustc");
    }
    if bridge && extended {
        return Err("RUSTLE_EXTENDED requires the native rustc plugin".into());
    }
    if bridge && !selected.is_empty() {
        return Err("choose either RUSTLE_OHM_MIR or RUSTLE_TOOLCHAIN".into());
    }

    // Portable activation supplies the paired Cargo even for direct
    // cargo-rustle commands, without a registered rustup toolchain.
    let portable = clif
        && selected.is_empty()
        && var("RUSTUP_TOOLCHAIN").is_empty()
        && (staged || (!var("RUSTLE_ROOT").is_empty() && !var("RUSTLE_SYSROOT").is_empty()));
    let from_cargo = (external || portable) && !var("CARGO").is_empty();
    let local_cargo = staged && portable;
    let cargo = if from_cargo {
        PathBuf::from(var("CARGO")).canonicalize()?
    } else if local_cargo {
        root.join("bin/cargo").canonicalize()?
    } else {
        let name = var("RUSTUP_TOOLCHAIN");
        toolchain(if !name.is_empty() {
            &name
        } else if bridge {
            "ohm"
        } else {
            NIGHTLY
        })?
        .join("bin/cargo")
    };
    let sysroot = if selected.is_empty() {
        cargo.parent().unwrap().parent().unwrap().to_owned()
    } else {
        toolchain(&selected)?
    };
    let compiler = sysroot.join("bin/rustc");
    if !compiler.is_file() {
        return Err(fallback().into());
    }
    let lib = sysroot.join("lib");
    let mut search = vec![lib.clone()];
    if let Some(paths) = env::var_os("LD_LIBRARY_PATH") {
        search.extend(env::split_paths(&paths).filter(|p| p != &lib));
    }
    let libs = env::join_paths(search)?;
    let backend = if bridge {
        env::current_exe()?
    } else {
        env::var_os("RUSTLE_BACKEND")
            .map(PathBuf::from)
            .unwrap_or_else(|| {
                if staged {
                    root.join(INSTALLED_BACKEND)
                } else {
                    root.join("crates/backend/target/debug/librustc_codegen_rustle.so")
                }
            })
    }
    .canonicalize()
    .map_err(|_| "build crates/backend first or set RUSTLE_BACKEND")?;
    let driver = env::var_os("RUSTLE_DRIVER")
        .map(PathBuf::from)
        .unwrap_or_else(|| root.join("bin/rustle-driver"))
        .canonicalize()?;
    let direct = matches!(engine.as_str(), "direct" | "o3");
    let engines: &[(&str, &str)] = if only {
        &[]
    } else if mixed && !release {
        &[
            ("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter"),
            ("RUSTLE_RATTLE", "rattle"),
        ]
    } else if clif {
        &[("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter")]
    } else if hosted {
        &[
            ("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter"),
            ("RUSTLE_RATTLE", "rattle"),
        ]
    } else if direct {
        &[("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter")]
    } else {
        &[("RUSTLE_RATTLE", "rattle")]
    };
    let exe = env::current_exe()?;
    let mut key = DefaultHasher::new();
    for file in [&exe, &cargo, &compiler, &backend] {
        identify(file, &mut key)?;
    }
    for path in sorted_paths(&lib)? {
        let name = path.file_name().unwrap().as_encoded_bytes();
        if name == b"librustc_driver.so" || name.starts_with(b"librustc_driver-") {
            identify(&path, &mut key)?;
        }
    }
    bridge.hash(&mut key);
    clif.hash(&mut key);
    selected.hash(&mut key);
    let probes = probe_directory(&cargo_home);
    let stamp = probes
        .as_ref()
        .map(|dir| dir.join(format!("{:016x}", key.finish())));
    let (ohm_cargo, version) = check_compiler(
        (!selected.is_empty()).then_some(cargo.as_path()),
        &compiler,
        &libs,
        &backend,
        bridge,
        clif,
        stamp.as_deref(),
    )?;
    identify(&driver, &mut key)?;
    // Invoke the runner directly so a workspace Cargo alias cannot replace
    // the subcommand. nextest launches the selected Cargo with our wrapper.
    let mut cmd = if nextest {
        let mut runner = Command::new(executable("cargo-nextest")?);
        runner.env("CARGO", &cargo);
        runner
    } else {
        Command::new(&cargo)
    };
    if bridge {
        cmd.env_remove("RUSTLE_OHM_HOST_WRAPPER")
            .env_remove("RUSTLE_OHM_HOST_SPEC");
        if !var("RUSTLE_OHM_HOST_TOOLCHAIN").is_empty() {
            let helper = root.join("bin/rustle-ohm-host");
            let probe = Command::new(&helper)
                .arg("--probe")
                .stderr(std::process::Stdio::inherit())
                .output()?;
            if !probe.status.success() {
                return Err("Ohm host toolchain validation failed".into());
            }
            for (name, default) in [
                ("CC", "gcc"),
                ("CXX", "g++"),
                ("AR", "gcc-ar"),
                ("RANLIB", "gcc-ranlib"),
                ("NM", "gcc-nm"),
            ] {
                if env::var_os(name).is_none() {
                    cmd.env(name, default);
                }
            }
            let spec = String::from_utf8(probe.stdout)?;
            spec.hash(&mut key);
            cmd.env("RUSTLE_OHM_HOST_WRAPPER", helper)
                .env("RUSTLE_OHM_HOST_SPEC", spec.trim_end());
        }
    }
    let clif_abort = if clif {
        // Bare compiler calls in build scripts should match Cargo's selected
        // compiler without redirecting the user's cargo or rustup proxies.
        let tools = root.join("bin/selected");
        for name in ["rustc", "rustdoc"] {
            let path = tools.join(name);
            identify(&path, &mut key)?;
            if fs::metadata(&path)?.mode() & 0o111 == 0 {
                return Err(format!("expected executable selected {name} proxy").into());
            }
        }
        let path = env::var_os("PATH").unwrap_or_default();
        cmd.env("RUSTLE_REAL_RUSTC", &compiler).env(
            "PATH",
            env::join_paths(std::iter::once(tools).chain(env::split_paths(&path)))?,
        );
        cranelift::configure(
            &mut cmd,
            root,
            &sysroot,
            &backend,
            &mut key,
            &version,
            probes.as_deref(),
        )?
    } else {
        cmd.env("RUSTDOC", sysroot.join("bin/rustdoc"));
        false
    };
    if action == "rustc" && !tail.is_empty() {
        let extra = if split < delimiter { tail } else { &tail[1..] };
        // Reject conflicts before Cargo starts host builds. The wrapper
        // validates the final arguments again, including merged rustflags.
        let selected = cmd
            .get_envs()
            .find(|(key, _)| *key == "RUSTLE_CLIF_VERSION")
            .and_then(|(_, value)| value?.to_str())
            .unwrap_or(&version);
        let extra = utf8_args(extra)?;
        if host_target || !cross {
            cranelift::check_flags(&extra, false, selected)?;
        }
        for target in &cross_targets {
            cranelift::check_extra_flags(&extra, selected, target)?;
        }
    }
    // Cargo keeps workspace-level reports outside the target triple
    // directories. Isolate each target combination from host reports.
    if cross {
        cross_targets.hash(&mut key);
        host_target.hash(&mut key);
    }
    if only {
        "rustle-clif-only-v1".hash(&mut key);
        cmd.env("RUSTLE_CLIF_ONLY", "1");
        cmd.env_remove("RUSTLE_MIR_ADAPTER");
        eprintln!("rustle: Cranelift only, Quick disabled");
    }
    for &(variable, default) in engines {
        let name = env::var(variable).unwrap_or_else(|_| default.to_owned());
        if hosted && !clif {
            name.hash(&mut key);
            if executable(&name).is_err() {
                cmd.env_remove(variable);
                if variable == "RUSTLE_MIR_ADAPTER" {
                    eprintln!("rustle: no direct adapter installed, hosted code uses LLVM only");
                }
                continue;
            }
        }
        // The launcher alone may be on PATH after a checkout bootstrap.
        // Never replace a broken explicit adapter with the bundled one.
        let binary = match executable(&name) {
            Err(_) if clif && env::var_os(variable).is_none() => {
                root.join("target/tools").join(default)
            }
            found => found?,
        }
        .canonicalize()?;
        if !binary.is_file() || binary.metadata()?.mode() & 0o111 == 0 {
            return Err(format!("expected an executable for {variable}").into());
        }
        identify(&binary, &mut key)?;
        cmd.env(variable, binary);
    }
    if hosted && !clif {
        eprintln!(
            "rustle: hosted compatibility uses LLVM for the Rust runtime and unsupported code"
        );
    }
    for p in sorted_paths(&root.join("rustle"))? {
        if p.as_os_str().as_encoded_bytes().ends_with(b".py") {
            identify(&p, &mut key)?;
        }
    }
    mode_hosted.hash(&mut key);
    engine.hash(&mut key);
    extended.hash(&mut key);
    // Cargo already fingerprints the profile, cfg(test), features and
    // harness. Hosted tests can reuse normal dependency and binary artifacts.
    // Bare tests additionally use -Zpanic-abort-tests and stay isolated.
    (testing && !hosted).hash(&mut key);
    for name in [
        "RUSTLE_SHARE_GENERICS",
        "RUSTLE_SOCKET",
        "RUSTLE_SYNC",
        "RUSTLE_PREWRITE",
    ] {
        var(name).hash(&mut key);
    }
    let mode = if watching && !clif {
        "daemon".to_owned()
    } else {
        env::var("RUSTLE_MODE").unwrap_or_else(|_| "oneshot".into())
    };
    mode.hash(&mut key);
    let preload = watching && hosted && var("RUSTLE_RESIDENT") == "1";
    if preload {
        identify(&exe.with_file_name("rustle-rustc"), &mut key)
            .map_err(|_| "build crates/cli with --features resident first")?;
    }
    // With --target explicit, Cargo keeps rustflags off build scripts and
    // proc macros. Skip the wrapper only when there are no flags to merge or
    // MIR dumps to filter, and only for an unmodified rustup Cargo.
    let native_flags = !hosted
        && !testing
        && !bridge
        && selected.is_empty()
        && env::var_os("RUSTLE_MIR_OUT").is_none()
        && !env::vars_os().any(|(name, _)| {
            let name = name.as_encoded_bytes();
            name == b"RUSTFLAGS" || (name.starts_with(b"CARGO_") && name.ends_with(b"_RUSTFLAGS"))
        });
    native_flags.hash(&mut key);
    let dump = env::var_os("RUSTLE_MIR_OUT")
        .map(std::path::absolute)
        .transpose()?;
    dump.hash(&mut key);
    if let Some(path) = dump {
        cmd.env("RUSTLE_MIR_OUT", path);
    }
    // Resolve Cargo's build-dir templates in the workspace that selected the
    // targets. Isolate both halves of a split cache when either root changes.
    let build_base = workspace
        .as_ref()
        .and_then(|data| data["build_directory"].as_str())
        .map(Path::new)
        .unwrap_or(&base);
    if build_base != base {
        base.hash(&mut key);
        build_base.hash(&mut key);
    }
    let cache = format!("{:016x}", key.finish());
    let out = base.join("rustle").join(&cache);
    let build_out = build_base.join("rustle").join(&cache);
    if clif && !watching {
        let root = workspace
            .as_ref()
            .and_then(|data| data["workspace_root"].as_str())
            .map(Path::new);
        watch::profiles::configure(&mut cmd, &out, root);
    }
    if !from_cargo && !local_cargo {
        // Cargo fingerprints rustup's proxy by joining this name to the
        // toolchains directory. Short aliases force repeated compiler probes.
        let name = cargo
            .ancestors()
            .nth(2)
            .and_then(Path::file_name)
            .ok_or("invalid Cargo path")?;
        cmd.env("RUSTUP_TOOLCHAIN", name);
    }
    // Build scripts may invoke $RUSTC without honoring RUSTC_WRAPPER.
    // A portable Cranelift host already has the correct default backend.
    cmd.env("RUSTC", &compiler);
    if clif {
        cmd.env("RUSTLE_NATIVE_RUSTC", &exe);
        cmd.env_remove("RUSTLE_CARGO_RUSTC");
        cmd.env_remove("RUSTLE_FORWARDED_BACKEND");
        cmd.env_remove("RUSTLE_RUSTC_PROXY");
        // Cargo fix installs its own rustc wrapper. Keep Rustle's checks
        // and target sysroot selection on the inner compiler invocation.
        if action == "fix" || cranelift::version_line(&version).is_empty() {
            let proxy = root.join("bin/selected/rustc");
            cmd.env("RUSTC", &proxy);
            cmd.env("RUSTLE_RUSTC_PROXY", proxy);
        }
    }
    cmd.env("LD_LIBRARY_PATH", &libs)
        .env_remove("RUSTLE_RESIDENT_ENDPOINT")
        .env("RUSTLE_DRIVER", driver)
        .env("RUSTLE_ENGINE", engine)
        .env("RUSTLE_MODE", mode)
        .env("RUSTLE_BUILTIN_DRIVER", "1")
        .env("RUSTLE_BACKEND", &backend)
        .env("RUSTLE_HOSTED", mode_hosted);
    if !hosted {
        cmd.env("CARGO_PROFILE_RELEASE_PANIC", "abort")
            .env("CARGO_PROFILE_DEV_PANIC", "abort");
    }
    if native_flags {
        let extra = if extended {
            "\x1f-Zmir-opt-level=4"
        } else {
            ""
        };
        cmd.env(
            "CARGO_ENCODED_RUSTFLAGS",
            format!(
                "-Zcodegen-backend={}\x1f-Zalways-encode-mir\x1f-Cpanic=abort{extra}",
                backend.display()
            ),
        );
    } else {
        cmd.env("RUSTC_WRAPPER", exe).env("RUSTLE_WRAPPING", "1");
    }
    let mut it = flags[1..].iter().peekable();
    cmd.arg(if rerun {
        "run"
    } else if retest {
        "test"
    } else if watching {
        "build"
    } else {
        action
    });
    let mut supplied_runner_target = false;
    while let Some(arg) = it.next() {
        if let Some(target) = forced_runner
            && (arg.starts_with("--target=")
                || (arg == "--target" && it.peek().is_some_and(|v| !v.starts_with('-'))))
        {
            if arg == "--target" {
                it.next();
            }
            cmd.args(["--target", target]);
            supplied_runner_target = true;
            continue;
        }
        if (rerun && arg == "--run") || (retest && arg == "--run-tests") {
            continue;
        }
        // Metadata already resolved directory precedence. Only forward
        // the isolated directories to the build.
        if arg == "--target-dir"
            || (action == "report" && arg == "--target")
            || (arg == "--config"
                && it
                    .peek()
                    .is_some_and(|value| inline_config::directory(value)))
        {
            it.next();
        } else if !arg.starts_with("--target-dir=")
            && !(action == "report" && arg.starts_with("--target="))
            && !arg
                .strip_prefix("--config=")
                .is_some_and(inline_config::directory)
        {
            cmd.arg(arg);
        }
    }
    // Build scripts can invoke Cargo for another manifest. Inheriting
    // our build directory deadlocks even a child with its own --target-dir.
    if clif && action != "report" {
        cmd.arg("--target-dir").arg(&out);
        cmd.arg(format!(
            "--config=build.build-dir={}",
            serde_json::to_string(&build_out)?
        ));
    } else {
        cmd.env("CARGO_TARGET_DIR", &out)
            .env("CARGO_BUILD_BUILD_DIR", &build_out);
    }
    // Reports read the same isolated Cargo directories as the build.
    // Cargo report does not accept a compiler target argument.
    // A single synthetic target would override a mixed workspace's defaults.
    if (!explicit_target && platforms.len() <= 1 && action != "report")
        || (forced_runner.is_some() && !supplied_runner_target)
    {
        cmd.args(["--target", platforms.first().map_or(TARGET, String::as_str)]);
    }
    if clif_abort {
        if let Some(name) = profile.or((action == "bench").then_some("bench")) {
            let name = name.replace('-', "_").to_ascii_uppercase();
            if var(&format!("CARGO_PROFILE_{name}_PANIC")) == "unwind" {
                return Err("Cranelift abort mode conflicts with panic=unwind".into());
            }
        }
        // Cargo's unstable switch is only needed for harnesses. A normal
        // build may intentionally deny all unstable Cargo features.
        if testing || (clif_build && harness_action(flags).is_some()) {
            cmd.arg("-Zpanic-abort-tests");
        }
    }
    if testing && !hosted {
        // Cargo normally overrides panic=abort for test targets. Keep harness
        // selection in Cargo and reject a libtest invocation in the wrapper.
        cmd.arg("-Zpanic-abort-tests");
        if option(flags, "--test")?.is_none() && !flags.iter().any(|a| a == "--tests") {
            cmd.arg("--tests");
        }
    }
    if ohm_cargo {
        // Nextest's metadata probe does not forward the Cargo -Z flag.
        cmd.env("CARGO_UNSTABLE_OHM_DEFAULTS", "false");
        cmd.arg("-Zohm-defaults=no");
    }
    if split < delimiter {
        // Preserve a later literal -- and keep app arguments out of watch probes.
        cmd.arg("--");
    }
    cmd.args(tail);
    if watching {
        let data = workspace.as_ref().ok_or("missing watch metadata")?;
        let workspace = Path::new(
            data["workspace_root"]
                .as_str()
                .ok_or("missing workspace root")?,
        );
        let mut inputs = if clif {
            let targets = (host_target || !cross)
                .then_some(TARGET)
                .into_iter()
                .chain(cross_targets.iter().map(String::as_str));
            watch::profile_inputs(data, targets)?
        } else {
            Vec::new()
        };
        let sources = watch::dependency_sources(
            data,
            workspace,
            &configs,
            &mut inputs,
            &mut config_files,
            |manifest| metadata(manifest, &configs, flags).ok(),
        );
        // Include the virtual root, which Cargo omits from packages. Ordinary
        // source edits should never trigger an extra metadata query.
        let mut manifests = watch::ConfigFiles::default();
        let mut paths = std::collections::BTreeSet::from([workspace.join("Cargo.toml")]);
        for package in data["packages"].as_array().into_iter().flatten() {
            if let Some(path) = package["manifest_path"].as_str().map(Path::new)
                && path.ends_with("Cargo.toml")
            {
                paths.insert(path.to_owned());
            }
        }
        for path in paths {
            manifests.record(&path);
            if path.is_symlink() {
                inputs.push(path.clone());
                if let Ok(real) = path.canonicalize() {
                    manifests.record(&real);
                }
            }
        }
        let refresh = || {
            if !manifests.changed() {
                return Ok(false);
            }
            metadata(&project_manifest(flags)?, &configs, flags)?;
            Ok(true)
        };
        if clif {
            // A first .cargo/config.toml can appear while watch is running.
            watch::profiles::configure(&mut cmd, &out, Some(workspace));
        }
        // An initial target-directory creation would itself wake inotify
        // and could stop the first application before any source edit.
        fs::create_dir_all(&out)?;
        // Cargo metadata can contain .. or symlinks. inotify walks from
        // the real workspace root, so compare the actual directories.
        let mut exclude = vec![base.join("rustle").canonicalize()?, out.canonicalize()?];
        if build_out != out {
            fs::create_dir_all(&build_out)?;
            exclude.push(build_base.join("rustle").canonicalize()?);
            exclude.push(build_out.canonicalize()?);
        }
        if let Some(socket) = env::var_os("RUSTLE_SOCKET") {
            let path = std::path::absolute(socket)?;
            if let Some(socket_dir) = path.parent()
                && socket_dir.starts_with(workspace)
                && socket_dir != workspace
            {
                exclude.push(socket_dir.to_owned());
            }
        }
        let _worker = preload
            .then(|| resident::start(&mut cmd, &libs, &out))
            .transpose()?;
        if let Some(replan) = watch::build(
            &mut cmd,
            workspace,
            &exclude,
            &configs,
            watch::Inputs {
                paths: &inputs,
                files: &config_files,
                sources: &sources,
                refresh: &refresh,
            },
            rerun.then_some(out.as_path()),
            retest,
        )? {
            return Ok(replan);
        }
        return Err(fallback().into());
    }
    Err(cmd.exec().into())
}

fn launch() -> Result<()> {
    if let Some(result) = rustle_transport::mixed::dispatch() {
        return result.map_err(Into::into);
    }
    let mut args = env::args_os().skip(1).collect::<Vec<_>>();
    if var("RUSTLE_WRAPPING") == "1" && args.first().is_some_and(|a| a != "rustle") {
        let args = utf8_args(&args)?;
        return wrapper(&args[0], &args[1..]);
    }
    let root = launcher_root()?;
    if let Some(directory) = cargo_globals(&mut args)? {
        // A compiler flag or application argument cannot enable Cargo -C.
        let offset = usize::from(args.first().is_some_and(|a| a == "rustle"));
        let action = args
            .get(offset)
            .ok_or(CargoUsageError("Cargo -C requires -Zunstable-options"))?;
        let rest = &args[offset + 1..];
        let mut end = rest.iter().position(|a| a == "--").unwrap_or(rest.len());
        let compiler = action == "rustc" || action == "rustdoc";
        if compiler || action == "r" || action == "run" || action == "watch" {
            let start = run_argument_start(&rest[..end], compiler);
            if action != "watch" || rest[..start].iter().any(|a| a == "--run") {
                end = start;
            }
        }
        if !manifest_opt_in(&utf8_args(&rest[..end])?, "unstable-options") {
            return Err(CargoUsageError("Cargo -C requires -Zunstable-options").into());
        }
        env::set_current_dir(directory)
            .map_err(|_| CargoUsageError("could not change to requested directory"))?;
    }
    // Release any resident worker and recompute target selection, cache roots
    // and exclusions from the original arguments. Apply -C only once.
    loop {
        let watch::Replan = run(&root, &args)?;
    }
}

fn launcher_root() -> Result<PathBuf> {
    let exe = env::current_exe()?;
    let root = if let Some(path) = env::var_os("RUSTLE_ROOT") {
        PathBuf::from(path).canonicalize()?
    } else if let Some(prefix) = exe.ancestors().nth(2)
        && installed(prefix)
        && prefix.join("bin/rustle-cli.py").is_file()
    {
        // Installed Ohm keeps the launcher and its helpers together.
        prefix.to_owned()
    } else {
        // Standard layout is crates/cli/target/release/cargo-rustle.
        exe.ancestors()
            .nth(5)
            .ok_or("set RUSTLE_ROOT to the Rustle checkout")?
            .to_owned()
    };
    if !root.join("bin/rustle-cli.py").is_file() {
        return Err("set RUSTLE_ROOT to the Rustle checkout".into());
    }
    Ok(root)
}

fn main() -> ExitCode {
    match launch() {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            if let Some(failure) = err.downcast_ref::<CargoProbeFailure>() {
                eprint!("{failure}");
                return ExitCode::from(failure.0.status.code().unwrap_or(1) as u8);
            }
            eprintln!("rustle: {err}");
            if err.is::<CargoUsageError>() {
                ExitCode::from(101)
            } else {
                ExitCode::FAILURE
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::mentions_workspace;

    #[test]
    fn backend_probe_handles_split_markers_and_skips_tail() {
        let version = b"RUSTLE_RUSTC_V1\0rustc version\n\0";
        let capability = b"RUSTLE_CLIF_V1\0\0";
        let chunk = 128 * 1024 + version.len() - 1;
        for split in [version.as_slice(), capability.as_slice()] {
            let other = if split == version {
                capability.as_slice()
            } else {
                version.as_slice()
            };
            let mut bytes = vec![0; chunk * 4];
            bytes[..other.len()].copy_from_slice(other);
            let start = chunk - split.len() / 2;
            bytes[start..start + split.len()].copy_from_slice(split);
            let mut input = bytes.as_slice();
            super::check_markers(&mut input, version, true).unwrap();
            assert!(input.len() >= chunk);
        }
        assert!(super::check_markers(version.as_slice(), version, false).is_ok());
        assert!(super::check_markers(version.as_slice(), version, true).is_err());
        assert!(super::check_markers(capability.as_slice(), version, true).is_err());
    }

    #[test]
    fn fingerprint_paths_preserve_non_utf8_names() {
        use std::os::unix::ffi::OsStrExt;
        let dir = tempfile::tempdir().unwrap();
        let paths = [b"liba".as_slice(), b"liba.o", b"lib\xfe", b"lib\xff"]
            .map(|name| dir.path().join(std::ffi::OsStr::from_bytes(name)));
        for path in paths.iter().rev() {
            std::fs::write(path, []).unwrap();
        }
        assert_eq!(super::sorted_paths(dir.path()).unwrap(), paths);
    }

    #[test]
    fn per_package_target_precedence() -> super::Result<()> {
        let dir = tempfile::tempdir()?;
        let manifest = dir.path().join("Cargo.toml");
        let path = format!("-m{}", manifest.display());
        let probe = |flags: &[String], configured| {
            if super::selecting_members(flags) {
                return None;
            }
            let manifest = super::project_manifest(flags).ok()?;
            let data = super::target_manifest(&manifest, true)?;
            super::package_target(&data, configured)
        };
        for (key, forced) in [("default-target", false), ("forced-target", true)] {
            std::fs::write(
                &manifest,
                format!(
                    "cargo-features=['per-package-target']\n[package]\nname='app'\n{key}='{}'\n",
                    super::ARM64
                ),
            )?;
            assert_eq!(
                probe(std::slice::from_ref(&path), false).as_deref(),
                Some(super::ARM64)
            );
            assert_eq!(probe(std::slice::from_ref(&path), true).is_some(), forced);
            for arg in ["--workspace", "--all", "-vpother", "--package=other"] {
                assert!(probe(&[path.clone(), arg.into()], false).is_none());
            }
        }
        Ok(())
    }

    #[test]
    fn cargo_target_selection() {
        use super::{ARM64, RV64, cargo_targets};
        if super::ARM_HOST {
            assert_eq!(
                cargo_targets(&["--target".into(), ARM64.into()]).unwrap(),
                (true, std::collections::BTreeSet::new())
            );
            assert_eq!(super::cross_linker(ARM64), None);
            assert_eq!(
                cargo_targets(&["--target".into(), super::X64.into()]).unwrap(),
                (
                    false,
                    std::collections::BTreeSet::from([super::X64.to_owned()])
                )
            );
            return;
        }
        let parse =
            |args: &[&str]| cargo_targets(&args.iter().map(|s| s.to_string()).collect::<Vec<_>>());
        let arm = std::collections::BTreeSet::from([ARM64.to_owned()]);
        let both = std::collections::BTreeSet::from([ARM64.to_owned(), RV64.to_owned()]);
        assert_eq!(parse(&[]).unwrap(), (false, Default::default()));
        assert_eq!(
            parse(&["--target=host-tuple"]).unwrap(),
            (true, Default::default())
        );
        assert_eq!(parse(&["--target", ARM64]).unwrap(), (false, arm.clone()));
        assert_eq!(
            parse(&["--target", ARM64, "--target", ARM64]).unwrap(),
            (false, arm.clone())
        );
        assert_eq!(
            parse(&["--target", ARM64, "--target=host-tuple"]).unwrap(),
            (true, arm)
        );
        assert_eq!(
            parse(&["--target", RV64, "--target", ARM64]).unwrap(),
            (false, both.clone())
        );
        assert_eq!(
            parse(&["--target", ARM64, "--target", RV64]).unwrap(),
            (false, both)
        );
        assert!(parse(&["--target", RV64, "--target=other"]).is_err());
        assert!(parse(&["--target", ARM64, "--target=other"]).is_err());
        assert!(parse(&["--target"]).is_err());
        assert!(parse(&["--target="]).is_err());
        assert!(parse(&["--target", "--target=other"]).is_err());
        assert!(parse(&["report", "--target", "--target=host-tuple"]).is_err());
        assert_eq!(
            parse(&["--target", "--target=host-tuple", "--target"]).unwrap(),
            (true, Default::default())
        );
    }

    #[test]
    fn configured_cargo_targets() {
        use super::{ARM64, configured_targets};
        if super::ARM_HOST {
            assert_eq!(
                configured_targets(&[], Some(ARM64)).unwrap(),
                (true, std::collections::BTreeSet::new())
            );
            return;
        }
        let host = "build.target='host-tuple'";
        let arm = "build.target='aarch64-unknown-linux-gnu'";
        let list = "build.target=['host-tuple']";
        let cross = std::collections::BTreeSet::from([ARM64.to_owned()]);
        assert_eq!(
            configured_targets(&[], None).unwrap(),
            (false, Default::default())
        );
        assert_eq!(
            configured_targets(&[], Some(ARM64)).unwrap(),
            (false, cross.clone())
        );
        assert_eq!(
            configured_targets(&[host], Some(ARM64)).unwrap(),
            (true, Default::default())
        );
        assert_eq!(
            configured_targets(&[arm, host], None).unwrap(),
            (true, Default::default())
        );
        assert_eq!(
            configured_targets(&[list], Some(ARM64)).unwrap(),
            (true, cross)
        );
        assert!(configured_targets(&[], Some("other")).is_err());
        let foreign = "build.target='thumbv7em-none-eabihf'";
        let quoted_host = r#"'build' . "target" = 'host-tuple'"#;
        assert!(configured_targets(&[host, foreign], None).is_err());
        assert_eq!(
            configured_targets(&[foreign, quoted_host], None).unwrap(),
            (true, Default::default())
        );
    }

    #[test]
    fn member_version_components() {
        for spec in ["1", "1.23", "1.23.4"] {
            assert!(super::member_version("1.23.4", spec));
        }
        for spec in ["1.2", "1.23.", "1.23.5", "1.23.4.*"] {
            assert!(!super::member_version("1.23.4", spec));
        }
        assert!(!super::member_version("1.23.4-beta", "1.23"));
        for spec in ["1", "1.23", "1.23.4", "1.23.4+build"] {
            assert!(super::member_version("1.23.4+build", spec));
        }
        assert!(!super::member_version("1.23.4+build", "1.23.4+other"));
        assert!(super::member_version(
            "1.23.4-beta.5+build",
            "1.23.4-beta.5"
        ));
        assert!(!super::member_version("1.23.4-beta.5+build", "1.23.4-beta"));
        assert!(super::member_version("1.23.4-beta", "1.23.4-beta"));
    }

    #[test]
    fn local_package_urls() {
        let members = [
            serde_json::json!({
                "id": "path+file:///example/guest#0.1.0", "name": "guest", "version": "0.1.0"
            }),
            serde_json::json!({
                "id": "path+file:///example/tool#host@0.1.0", "name": "host", "version": "0.1.0"
            }),
        ];
        for spec in [
            "file:///example/guest",
            "path+file:///example/guest#0.1",
            "file:///example/guest#guest:0",
        ] {
            assert_eq!(super::path_member(spec, &members), Some(("guest", true)));
        }
        assert_eq!(
            super::path_member("file:///example/tool#host@0.1", &members),
            Some(("host", true))
        );
        for spec in [
            "file:///example/tool",
            "file:///example/tool#0.1",
            "file:///example/tool#host@0.10",
        ] {
            assert_eq!(super::path_member(spec, &members), Some(("host", false)));
        }
        assert!(super::selector_needs_graph("file:///other/tool", &members));
    }

    #[test]
    fn artifact_manifest_opt_in() {
        let enabled = |args: &[&str]| {
            super::manifest_opt_in(
                &args.iter().map(|s| s.to_string()).collect::<Vec<_>>(),
                "bindeps",
            )
        };
        for args in [&["-Z", "bindeps"][..], &["-Z=bindeps"], &["-vZbindeps"]] {
            assert!(enabled(args));
        }
        for args in [
            &["-Z", "other", "bindeps"][..],
            &["-pZbindeps"],
            &["-Zbindeps=no"],
            &["-Zscript"],
        ] {
            assert!(!enabled(args));
        }
    }

    #[test]
    fn script_program_arguments() {
        use std::ffi::OsString;
        use std::os::unix::ffi::OsStringExt;
        for file in ["my script.rs", "./tool", "dir.with.dot/file"] {
            let mut args = [
                "rustle", "-Z", "script", file, "--help", "--", "--config", "child",
            ]
            .map(OsString::from)
            .to_vec();
            let bytes = OsString::from_vec(vec![0xff]);
            args.push(bytes.clone());
            super::cargo_globals(&mut args).unwrap();
            assert_eq!(args.pop(), Some(bytes));
            assert_eq!(
                args,
                [
                    "rustle",
                    "run",
                    "-Z",
                    "script",
                    &format!("--manifest-path={file}"),
                    "--",
                    "--help",
                    "--",
                    "--config",
                    "child"
                ]
                .map(OsString::from)
            );
        }
    }

    #[test]
    fn config_groups_respect_action_and_argument_boundaries() {
        use std::ffi::OsString;
        for (command, inner, drop_outer) in [
            ("run", &["--config=build.jobs=1"][..], true),
            ("metadata", &["--config", "build.jobs=1"][..], true),
            ("run", &["input", "--config=child"][..], false),
            (
                "rustc",
                &["--bin", "demo", "input", "--config=child"][..],
                false,
            ),
            ("test", &["--", "--config=child"][..], false),
            ("watch", &["--config=build.jobs=1"][..], false),
        ] {
            let prefix = ["--config", "first.toml", "-v", "--config=second.toml"];
            let mut args = [prefix.as_slice(), &[command], inner]
                .concat()
                .into_iter()
                .map(OsString::from)
                .collect::<Vec<_>>();
            super::cargo_globals(&mut args).unwrap();
            let expected = if drop_outer { &["-v"][..] } else { &prefix[..] };
            assert_eq!(args, [&[command][..], expected, inner].concat());
        }
    }

    #[test]
    fn unstable_groups_use_only_the_inner_cargo_options() {
        for (inner, replace) in [
            (&["-Z", "fine-grain-locking"][..], true),
            (&["-vZfine-grain-locking"][..], true),
            (&["--", "-Zfine-grain-locking"][..], false),
            (&["input", "-Zfine-grain-locking"][..], false),
        ] {
            let prefix = [
                "-Z",
                "unstable-options",
                "--config=build.jobs=1",
                "-Zhint-msrv",
            ];
            let mut args = [prefix.as_slice(), &["run"], inner]
                .concat()
                .into_iter()
                .map(std::ffi::OsString::from)
                .collect::<Vec<_>>();
            super::cargo_globals(&mut args).unwrap();
            let expected = if replace { &prefix[2..3] } else { &prefix[..] };
            assert_eq!(args, [&["run"][..], expected, inner].concat());
        }
    }

    #[test]
    fn globals_before_supported_commands() {
        for command in [
            "d", "fetch", "package", "metadata", "fix", "install", "rm", "watch", "report",
        ] {
            let mut args = [
                "rustle",
                "--config",
                "build.jobs=2",
                "--offline",
                command,
                "--",
                "-q",
            ]
            .map(std::ffi::OsString::from)
            .to_vec();
            super::cargo_globals(&mut args).unwrap();
            assert_eq!(
                args,
                [
                    "rustle",
                    command,
                    "--config",
                    "build.jobs=2",
                    "--offline",
                    "--",
                    "-q"
                ]
                .map(std::ffi::OsString::from)
            );
        }
    }

    #[test]
    fn clustered_directory_and_unstable_options() {
        let mut args = [
            "rustle",
            "-vvC=app",
            "-vZunstable-options",
            "r",
            "--",
            "-qCx",
        ]
        .map(std::ffi::OsString::from)
        .to_vec();
        let directory = super::cargo_globals(&mut args).unwrap().unwrap();
        assert_eq!(directory, "app");
        assert_eq!(
            args,
            [
                "rustle",
                "r",
                "-vv",
                "-v",
                "-Zunstable-options",
                "--",
                "-qCx"
            ]
            .map(std::ffi::OsString::from)
        );
    }

    #[test]
    fn build_alias_arguments() {
        let aliases = serde_json::json!({
            "ci": "unit --locked",
            "b": "check --lib",
            "quick": "b --offline",
            "c": "fix",
            "child.rs": "child",
            "missing-script": "unknown.rs",
            "ci.fast": "ci",
            "demo.rs": "ci",
            "nested.rs": "missing.rs",
            "bad.rs": "metadata",
            "ci..fast": "run",
            "ci.-fast": "run",
            "unit": ["t", "--manifest-path", "some app/Cargo.toml"],
            "child": ["run", "--", "--frozen", "two words"],
            "outer": ["--offline", "child", "last"],
            "lint": "clippy --all-targets -- -D warnings",
            "show": "rustc --print cfg",
            "api": ["rustdoc", "--lib"],
            "configured": ["--config", "profile.dev.debug=true", "--color=never", "-Z", "script", "run"],
            "short": "--offline r -- fixed",
            "compact": "-qZunstable-options test --lib",
            "split": ["-vvZ", "unstable-options", "test", "--lib"],
            "chained": "--config build.jobs=1 split",
            "malformed": "-qZ -- test",
            "nested": "nested --more",
            "danger": "fix --allow-no-vcs",
            "indirect": "rm dependency",
            "plus": "+nightly test"
        });
        let parse = |name| super::resolve_alias(name, |key| Ok(aliases.get(key).cloned()));
        assert_eq!(
            parse("quick").unwrap(),
            ["check", "--lib", "--offline"].map(std::ffi::OsString::from)
        );
        assert!(parse("c").is_err());
        assert!(parse("indirect").is_err());
        assert_eq!(parse("rm").unwrap(), [std::ffi::OsString::from("rm")]);
        assert_eq!(parse("child.rs").unwrap(), parse("child").unwrap());
        assert_eq!(
            parse("standalone.rs").unwrap(),
            ["run", "--manifest-path=standalone.rs", "--"].map(std::ffi::OsString::from)
        );
        assert!(parse("missing-script").is_err());
        assert_eq!(
            parse("compact").unwrap(),
            ["test", "-qZunstable-options", "--lib"].map(std::ffi::OsString::from)
        );
        assert_eq!(
            parse("chained").unwrap(),
            ["test", "-vvZ", "unstable-options", "--lib"].map(std::ffi::OsString::from)
        );
        assert!(parse("malformed").is_err());
        assert_eq!(parse("demo.rs").unwrap(), parse("ci").unwrap());
        assert_eq!(
            parse("plain.rs").unwrap(),
            ["run", "--manifest-path=plain.rs", "--"].map(std::ffi::OsString::from)
        );
        assert!(parse("nested.rs").is_err());
        assert!(parse("bad.rs").is_err());
        assert_eq!(
            parse("ci").unwrap(),
            ["t", "--manifest-path", "some app/Cargo.toml", "--locked"]
                .map(std::ffi::OsString::from)
        );
        assert_eq!(
            parse("child").unwrap(),
            ["run", "--", "--frozen", "two words"].map(std::ffi::OsString::from)
        );
        assert_eq!(
            parse("outer").unwrap(),
            ["run", "--", "--frozen", "two words", "last"].map(std::ffi::OsString::from)
        );
        assert_eq!(
            parse("configured").unwrap(),
            [
                "run",
                "--config",
                "profile.dev.debug=true",
                "--color=never",
                "-Z",
                "script"
            ]
            .map(std::ffi::OsString::from)
        );
        assert_eq!(
            parse("short").unwrap(),
            ["r", "--", "fixed"].map(std::ffi::OsString::from)
        );
        for (name, command) in [("lint", "clippy"), ("show", "rustc"), ("api", "rustdoc")] {
            assert_eq!(parse(name).unwrap()[0], command);
        }
        assert_eq!(parse("ci.fast").unwrap(), parse("ci").unwrap());
        for name in [
            "missing", "nested", "danger", "plus", "ci..fast", "ci.-fast",
        ] {
            assert!(parse(name).is_err());
        }
    }

    #[test]
    fn fix_graph_options() {
        let flags: Vec<_> = "fix --allow-no-vcs -p guest@1 --features a --offline --broken-code --config net.offline=true"
            .split_whitespace().map(String::from).collect();
        assert_eq!(
            super::selection_graph_flags("check", &flags)
                .unwrap()
                .join(" "),
            "check -p guest@1 --features a --offline --config net.offline=true"
        );
    }

    #[test]
    fn nextest_graph_options() {
        let flags: Vec<_> = "nextest -P ci run --locked -p guest@1 --features a -Zbindeps --offline --target=host-tuple -E all() --config net.offline=true"
            .split_whitespace().map(String::from).collect();
        assert_eq!(
            super::selection_graph_flags("test", &flags)
                .unwrap()
                .join(" "),
            "test --locked -p guest@1 --features a -Zbindeps --offline --target=host-tuple --config net.offline=true"
        );
    }

    #[test]
    fn nextest_cargo_globals() {
        for (input, expected) in [
            (
                "rustle --offline -q nextest list --lib -- -q",
                "rustle nextest list --offline --cargo-quiet --lib -- -q",
            ),
            (
                "--locked -vv nextest -P run --manifest-path list r --verbose",
                "nextest -P run --manifest-path list r --locked --cargo-verbose --cargo-verbose --verbose",
            ),
            (
                "--config build.jobs=2 nextest run --config=build.jobs=1",
                "nextest run --config build.jobs=2 --config=build.jobs=1",
            ),
            ("nextest -v run -- -q", "nextest -v run -- -q"),
            ("--config -v nextest list", "--config -v nextest list"),
            ("--color -q nextest run", "--color -q nextest run"),
            (
                "--config=-v -q nextest list",
                "nextest list --config=-v --cargo-quiet",
            ),
            (
                "--color=-q -v nextest r",
                "nextest r --color=-q --cargo-verbose",
            ),
            (
                "--offline nextest --manifest-path -- list",
                "--offline nextest --manifest-path -- list",
            ),
            ("--offline nextest -P -v run", "--offline nextest -P -v run"),
            (
                "--locked nextest --manifest-path - list",
                "nextest --manifest-path - list --locked",
            ),
            (
                "--offline nextest -P=-q list",
                "nextest -P=-q list --offline",
            ),
            ("--offline nextest -- run", "--offline nextest -- run"),
        ] {
            let parse = |s: &str| {
                s.split_whitespace()
                    .map(std::ffi::OsString::from)
                    .collect::<Vec<_>>()
            };
            let mut args = parse(input);
            super::cargo_globals(&mut args).unwrap();
            assert_eq!(args, parse(expected));
        }
    }

    #[test]
    fn run_arguments_after_cargo_options() {
        for prefix in [
            &[][..],
            &["-vqF", "feat", "-j", "-1", "--profile=dev", "-mCargo.toml"],
            &["--color", "never", "-rZ", "bindeps", "--example=demo"],
            &["-vp", "member", "--config", "build.jobs=1", "--bin", "app"],
            &[
                "--manifest-path",
                "Cargo.toml",
                "--target-dir",
                "-",
                "--target",
                "host-tuple",
            ],
        ] {
            let mut args = prefix
                .iter()
                .map(std::ffi::OsString::from)
                .collect::<Vec<_>>();
            assert_eq!(super::run_argument_start(&args, false), prefix.len());
            args.extend(["-", "--target", "app"].map(std::ffi::OsString::from));
            assert_eq!(super::run_argument_start(&args, false), prefix.len());
        }
    }

    #[test]
    fn compiler_argument_boundary() {
        for (option, value) in [
            ("--test", "unit"),
            ("--bench", "timing"),
            ("--print", "cfg"),
            ("--crate-type", "lib"),
            ("--output-format", "html"),
        ] {
            let args = [option, value, "input", "--help"].map(std::ffi::OsString::from);
            assert_eq!(super::run_argument_start(&args, true), 2);
        }
    }

    #[test]
    fn short_manifest_selection() {
        let parse = |args: &[&str]| {
            super::project_manifest(&args.iter().map(|s| s.to_string()).collect::<Vec<_>>())
        };
        for flags in [
            &["-m", "member/Cargo.toml"][..],
            &["-vm=member/Cargo.toml"],
            &["-rm", "member/Cargo.toml"],
            &["-pmember", "-mmember/Cargo.toml"],
        ] {
            assert_eq!(
                parse(flags).unwrap(),
                std::path::Path::new("member/Cargo.toml")
            );
        }
        assert!(parse(&["-m"]).is_err());
    }

    #[test]
    fn target_directory_argument_boundaries() {
        let parse = |args: &[&str]| {
            let flags = args.iter().map(|s| s.to_string()).collect::<Vec<_>>();
            super::target_directory(&flags).map(|path| path.map(str::to_owned))
        };
        for args in [
            &["--target-dir"][..],
            &["--target-dir", "--no-run"],
            &["--target-dir", "--exclude", "bad"],
            &["--target-dir=a", "--target-dir", "b"],
        ] {
            assert!(parse(args).is_err(), "{args:?}");
        }
        assert_eq!(parse(&["--target-dir="]).unwrap().as_deref(), Some("."));
        assert_eq!(parse(&["--target-dir", "-"]).unwrap().as_deref(), Some("-"));
        assert_eq!(
            parse(&["--target-dir=--no-run"]).unwrap().as_deref(),
            Some("--no-run")
        );
    }

    #[test]
    fn only_enabled_binaries_select_bare_builds() -> super::Result<()> {
        let root = tempfile::tempdir()?;
        let source = root.path().join("main.rs");
        std::fs::write(&source, "#![no_main]")?;
        let data = serde_json::json!({
            "workspace_default_members": ["app"],
            "packages": [{
                "name": "app", "id": "app",
                "features": {"boot": [], "extra": [], "default": ["boot"],
                    "full": ["alias"], "alias": ["full", "boot", "extra"]},
                "targets": [
                    {"kind": ["lib"], "name": "app"},
                    {"kind": ["bin"], "name": "boot", "required-features": ["boot", "extra"], "src_path": source}
                ]
            }]
        });
        for (flags, expected) in [
            (&["build"][..], false),
            (&["build", "--features", "boot"], false),
            (&["build", "--features", "extra"], true),
            (&["build", "--no-default-features", "-Fextra"], false),
            (
                &["build", "--no-default-features", "--features=boot,extra"],
                true,
            ),
            (&["build", "-F", "app/extra"], true),
            (&["build", "--no-default-features", "-Ffull"], true),
            (&["build", "-qFextra"], true),
            (&["build", "-vF=extra"], true),
            (&["build", "-rF", "app/extra"], true),
            (&["build", "-mFextra"], false),
            (&["build", "--all-features"], true),
        ] {
            let flags = flags.iter().map(|s| s.to_string()).collect::<Vec<_>>();
            assert_eq!(super::bare_target(&flags, &data)?, expected, "{flags:?}");
        }
        Ok(())
    }

    #[test]
    fn optional_dependency_feature_selection() {
        let mut package = serde_json::json!({
            "name": "app",
            "dependencies": [{"name": "wire", "rename": "codec", "optional": true}],
            "features": {
                "codec": ["dep:codec"], "full": ["codec/json"], "weak": ["codec?/json"],
                "activate": ["dep:codec"]
            }
        });
        let enabled = |pkg: &serde_json::Value, features: &str, required: &str| {
            super::enabled_bin(
                &["--features".into(), features.into()],
                pkg,
                &serde_json::json!({"required-features": [required]}),
            )
        };
        for flags in ["codec/json", "full", "app/full"] {
            assert!(enabled(&package, flags, "codec"));
            assert!(enabled(&package, flags, "codec/json"));
        }
        assert!(!enabled(&package, "weak", "codec"));
        assert!(!enabled(&package, "weak", "codec/json"));
        assert!(enabled(&package, "weak,codec", "codec/json"));
        assert!(enabled(&package, "activate,weak", "codec/json"));
        assert!(!enabled(&package, "activate", "codec"));
        package["dependencies"][0]["optional"] = false.into();
        assert!(!enabled(&package, "codec/json", "codec"));
    }

    #[test]
    fn nested_member_workspace_exclusions() -> super::Result<()> {
        let root = tempfile::tempdir()?;
        std::fs::write(
            root.path().join("Cargo.toml"),
            "[workspace]\nmembers=['bare','host','other']\nresolver='2'\n",
        )?;
        for name in ["bare", "host", "other"] {
            let member = root.path().join(name);
            std::fs::create_dir_all(member.join("src/nested"))?;
            std::fs::write(
                member.join("Cargo.toml"),
                format!("[package]\nname='{name}'\nversion='0.1.0'\nedition='2021'\n"),
            )?;
            std::fs::write(
                member.join("src/main.rs"),
                if name == "bare" {
                    "#![no_main]"
                } else {
                    "fn main() {}"
                },
            )?;
        }
        let manifest = super::nearest_manifest(&root.path().join("bare/src/nested")).unwrap();
        assert_eq!(manifest, root.path().join("bare/Cargo.toml"));
        let data = super::metadata(&manifest, &[], &[])?;
        let mut flags = vec![
            "build".to_owned(),
            "--workspace".into(),
            "--exclude=host".into(),
        ];
        assert!(!super::bare_target(&flags, &data)?);
        flags.extend(["--exclude".into(), "other".into()]);
        assert!(super::bare_target(&flags, &data)?);
        flags.push("--exclude=bare".into());
        assert!(!super::bare_target(&flags, &data)?);
        let mut data = data;
        data["packages"]
            .as_array_mut()
            .unwrap()
            .push(serde_json::json!({
                "id": "lib", "name": "lib", "targets": [{"kind": ["lib"], "name": "lib"}]
            }));
        data["workspace_default_members"]
            .as_array_mut()
            .unwrap()
            .push("lib".into());
        let selection = |args: &[&str]| {
            let args = args.iter().map(|s| s.to_string()).collect::<Vec<_>>();
            super::bare_target(&args, &data)
        };
        for args in [
            &["-p", "bare", "-p", "host"][..],
            &["--package=bare", "-phost"],
            &["-vpbare", "--package", "host"],
            &["-pbare", "-ph*"],
            &["-pbare", "--package=host@0.1.0"],
        ] {
            assert!(!selection(args)?, "{args:?}");
        }
        assert!(!selection(&["build"])?);
        assert!(selection(&["run"])?);
        assert!(selection(&["watch", "--run"])?);
        assert!(!selection(&["build", "-pbare", "-plib"])?);
        assert!(selection(&["build", "--bins", "-pbare", "-plib"])?);
        assert!(!selection(&[
            "build",
            "--workspace",
            "--exclude",
            "host",
            "--exclude=other"
        ])?);
        assert!(!selection(&["build", "-p", "host@0.1.0"])?);
        assert!(!selection(&["build", "-phost@0.1", "--bin=h*"])?);
        assert!(!selection(&["build", "-pbare@0.10"])?);
        assert!(!selection(&["build", "-pb*", "--lib"])?);
        assert!(!selection(&["build", "-ph*t"])?);
        assert!(!selection(&["build", "--workspace", "--exclude=b*"])?);
        assert!(!selection(&["build", "--bin=h*"])?);
        assert_eq!(super::name_match("ab*bc", "abc"), Some(false));
        assert_eq!(super::name_match("h?st", "host"), Some(true));
        assert_eq!(super::name_match("h?st", "h値st"), Some(true));
        assert_eq!(super::name_match("h?st", "hst"), Some(false));
        assert_eq!(super::name_match("a*b*bc", "abbc"), Some(true));
        assert_eq!(super::name_match("a*b*bc", "abc"), Some(false));
        assert_eq!(super::name_match("ho**st", "host"), None);
        assert_eq!(super::name_match("h[ao]st", "host"), Some(true));
        assert_eq!(super::name_match("h[a-n]st", "host"), Some(false));
        assert_eq!(super::name_match("h[!a-n]st", "host"), Some(true));
        assert_eq!(super::name_match("h[]o]st", "host"), Some(true));
        assert_eq!(super::name_match("h[*o]st", "host"), Some(true));
        assert_eq!(super::name_match("*[ao]?t", "host"), Some(true));
        assert_eq!(super::name_match("[a-z", "host"), None);
        assert!(!selection(&["build", "--example", "demo-*"])?);
        assert!(!selection(&["test", "-p", "host"])?);
        assert!(!selection(&["test", "--workspace", "--exclude=bare:0.1"])?);
        assert!(selection(&["run", "-p", "bare:0.1"])?);
        assert!(selection(&["-vpbare"])?);
        let bare = data["packages"]
            .as_array_mut()
            .unwrap()
            .iter_mut()
            .find(|p| p["name"] == "bare")
            .unwrap();
        for (kind, name, member) in [
            ("bin", "hosted", "host"),
            ("example", "normal", "host"),
            ("example", "minimal", "bare"),
        ] {
            bare["targets"].as_array_mut().unwrap().push(serde_json::json!({
                "kind": [kind], "name": name, "src_path": root.path().join(member).join("src/main.rs")
            }));
        }
        bare["default_run"] = "bare".into();
        for (args, expected) in [
            (&["run", "-pbare"][..], true),
            (&["run", "-pbare", "-phost"], true),
            (&["r", "-pbare"], true),
            (&["watch", "--run", "-pbare"], true),
            (&["build", "-pbare"], false),
            (&["run", "-pbare", "--bin=hosted"], false),
            (&["run", "-pbare", "--example=normal"], false),
            (&["-pbare", "--bin=bare", "--bin", "hosted"], false),
            (&["-pbare", "--bin=bare", "--example", "normal"], false),
            (&["-pbare", "--example=minimal", "--example=normal"], false),
            (&["-pbare", "--bin", "bare", "--example=minimal"], true),
            (&["-pbare", "--bins", "--example=minimal"], false),
        ] {
            let args = args.iter().map(|s| s.to_string()).collect::<Vec<_>>();
            assert_eq!(super::bare_target(&args, &data)?, expected, "{args:?}");
        }
        Ok(())
    }

    #[test]
    fn hosted_entry_spellings() -> super::Result<()> {
        let dir = tempfile::tempdir()?;
        let src = dir.path().join("main.rs");
        std::fs::write(
            &src,
            "/* 説明 /* extern fn main() */ */\n#![no_std]\n/* multi\nline */ #![no_main]\nfn entry() {}",
        )?;
        assert!(super::bare_file(&src, false));
        for header in [
            "#![doc = concat!(']', '[', '\"')] #![no_main]",
            "#![doc = concat!('\\'', ']', '\"')] #![no_main]",
            "# ! [no_main]",
            "#! /* c */ [no_main]",
            "#![r#no_main]",
            "#![no_std] #![no_main] fn entry() {}",
            "#![\n /* attr */ no_main // entry\n] fn entry() {}",
            "#![doc = \"多行\n] #![no_main]\"] #![no_main]",
            "#![doc = r##\"a\"] // #![no_main]\"##] #![no_main]",
            "#![allow(\n dead_code,\n)]\n#![no_main]",
        ] {
            assert!(super::entry_body(header).is_some(), "{header}");
        }
        for header in [
            "#![doc = \"多行\n] #![no_main]\"] fn main() {}",
            "#![doc = r##\"a\"] // #![no_main]\"##] fn main() {}",
            "#![cfg_attr(any(), no_main)] fn main() {}",
            "#![no_std] /* #![no_main] */ fn main() {}",
            "#![no_main_extra] fn main() {}",
        ] {
            assert!(super::entry_body(header).is_none(), "{header}");
        }
        for header in ["/* #![no_main] */ fn main() {}", "/* open\n#![no_main]"] {
            std::fs::write(&src, header)?;
            assert!(!super::bare_file(&src, false));
        }
        for (source, expected) in [
            ("#![no_main]\nfn externfnmain() {} fn entry() {}", true),
            (
                "#![no_main]\nconst B: &[u8] = br#\"text \"extern fn main()\"#; fn entry() {}",
                true,
            ),
            ("#![no_main]\n/* extern fn main() {} */ fn entry() {}", true),
            (
                "#![no_main]\n#[doc = \"extern fn main()\"] fn entry() {}",
                true,
            ),
            (
                "#![no_main]\nconst TEXT: &str = r#\"#[unsafe(export_name=\"main\")]\"#; fn entry() {}",
                true,
            ),
            (
                "#![no_main]\n/* outer /* #[export_name=\"main\"] */ */ fn entry() {}",
                true,
            ),
            (
                "#![no_main]\nextern /* comment */ \"C\" fn main() {}",
                false,
            ),
            (
                "#![no_main]\n#[unsafe(export_name /* ... */ = r#\"main\"#)] extern fn start() {}",
                false,
            ),
        ] {
            std::fs::write(&src, source)?;
            assert_eq!(super::bare_file(&src, false), expected, "{source}");
        }
        for signature in [
            "extern fn main",
            "extern \"C\" fn r#main",
            "extern \"C-unwind\" fn main",
            "extern \"system\" fn main",
            "extern \"system-unwind\" fn r#main",
        ] {
            std::fs::write(
                &src,
                format!("#![no_main]\n#[no_mangle] pub {signature}() {{}}"),
            )?;
            assert!(!super::bare_file(&src, false), "{signature}");
        }
        std::fs::write(
            &src,
            "#![no_main]\nextern fn main_loop() {}\nfn entry() -> u8 { 0 }",
        )?;
        assert!(super::bare_file(&src, false));
        for literal in [r#""main""#, r#"r"main""#, r###"r##"main"##"###] {
            std::fs::write(
                &src,
                format!(
                    "#![no_main]\n#[unsafe(export_name={literal})] pub extern \"C\" fn start() {{}}"
                ),
            )?;
            assert!(!super::bare_file(&src, false));
        }
        let callback = "#![no_main]\n#[no_mangle] pub extern \"C\" fn helper() {}";
        std::fs::write(&src, callback)?;
        assert!(super::bare_file(&src, false));
        assert!(!super::bare_file(&src, true));
        std::fs::write(&src, format!("{callback}\npub fn entry() -> u8 {{ 42 }}"))?;
        assert!(super::bare_file(&src, true));
        Ok(())
    }

    #[test]
    fn dependency_names_are_not_workspace_keys() {
        for text in [
            r#"package = "rustc-std-workspace-core""#,
            "[dependencies.rustc-std-workspace-core]",
            "local_workspace = '1'",
            "workspace2 = '1'",
            "workspace_workspace = 'workspace-tools'",
        ] {
            assert!(!mentions_workspace(text), "{text}");
        }
    }

    #[test]
    fn workspace_tables_and_inheritance() {
        for text in [
            "[workspace]",
            "[workspace.dependencies]",
            r#"["workspace".package]"#,
            "['workspace']",
            "workspace = '..'",
            "edition.workspace = true",
            r#"version."workspace" = true"#,
            "dep = { 'workspace' = true }",
            "rustc-std-workspace-core.workspace = true",
            "# 日本語\n[workspace]",
        ] {
            assert!(mentions_workspace(text), "{text}");
        }
    }
}
