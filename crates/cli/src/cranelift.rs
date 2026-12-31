//! The target uses Rustle. Host tools and rustdoc-generated test programs
//! select the same Cranelift dylib directly.
use super::{Result, TARGET, cross_linker, identify, option, var};
use sha2::{Digest, Sha256};
use std::{
    collections::hash_map::DefaultHasher,
    env, fs,
    hash::{Hash, Hasher},
    os::unix::process::CommandExt,
    path::{Path, PathBuf},
    process::Command,
};

const MISSING: &str =
    "install rustc-codegen-cranelift-preview for this compiler or set RUSTLE_CLIF_BACKEND";
fn is_cranelift(path: &Path) -> bool {
    path.file_name().and_then(|s| s.to_str()).is_some_and(|s| {
        s == "librustc_codegen_cranelift.so"
            || (s.starts_with("librustc_codegen_cranelift-") && s.ends_with(".so"))
    })
}

fn dylib(root: &Path) -> Result<PathBuf> {
    let path = if let Some(path) = env::var_os("RUSTLE_CLIF_BACKEND") {
        PathBuf::from(path)
    } else {
        let dir = root
            .join("lib/rustlib")
            .join(TARGET)
            .join("codegen-backends");
        let mut entries = fs::read_dir(dir)
            .map_err(|_| MISSING)?
            .filter_map(|f| f.ok())
            .map(|f| f.path())
            .filter(|p| is_cranelift(p));
        let selected = entries.next().ok_or(MISSING)?;
        if entries.next().is_some() {
            return Err("multiple Cranelift dylibs, set RUSTLE_CLIF_BACKEND".into());
        }
        selected
    };
    if !path.is_file() {
        return Err(MISSING.into());
    }
    Ok(path.canonicalize()?)
}

fn sha256(path: &Path) -> Result<String> {
    let out = Command::new("sha256sum").arg(path).output()?;
    if !out.status.success() {
        return Err("could not hash Cranelift artifact".into());
    }
    Ok(std::str::from_utf8(&out.stdout)?
        .split_whitespace()
        .next()
        .ok_or("missing SHA-256")?
        .to_owned())
}

// The key includes the launcher's identity and the canonical backend's device,
// inode, size, ctime and mtime. Always compare against the live manifest.
fn backend_sha256(path: &Path, key: &DefaultHasher, probes: Option<&Path>) -> Result<String> {
    let stamp = probes.map(|dir| dir.join(format!("{:016x}.sha256", key.finish())));
    if let Some(bytes) = super::read_stamp(stamp.as_deref())
        && let Ok(digest) = String::from_utf8(bytes)
        && digest.len() == 64
        && digest.bytes().all(|b| b.is_ascii_hexdigit())
    {
        return Ok(digest);
    }
    let digest = sha256(path)?;
    super::save_stamp(stamp.as_deref(), digest.as_bytes());
    Ok(digest)
}

fn commit(version: &serde_json::Value) -> Option<&str> {
    version
        .as_str()?
        .lines()
        .find_map(|line| line.strip_prefix("commit-hash: "))
        .filter(|id| id.len() == 40 && id.bytes().all(|b| b.is_ascii_hexdigit()))
}

// A pairing records a separately validated consumer. Keep the producer's
// exact manifest intact and pin both to the same compiler source revision.
fn manifest(root: &Path, key: &mut DefaultHasher, panic: &str) -> Result<serde_json::Value> {
    let stamp = root.join("rustle-sysroot.json");
    let bytes = fs::read(&stamp).map_err(|_| "missing RUSTLE_SYSROOT/rustle-sysroot.json")?;
    let producer: serde_json::Value = serde_json::from_slice(&bytes)?;
    identify(&stamp, key)?;
    let path = root.join("rustle-consumer.json");
    if !path.try_exists()? {
        return Ok(producer);
    }
    identify(&path, key)?;
    let consumer: serde_json::Value = serde_json::from_slice(&fs::read(&path)?)?;
    // Authenticate exactly what we parsed, even if the producer file changes.
    if consumer["producer_manifest_sha256"] != format!("{:x}", Sha256::digest(&bytes))
        || consumer["producer_version"] != producer["version"]
        || consumer["producer_backend_sha256"] != producer["backend_sha256"]
        || !producer["backend_sha256"]
            .as_str()
            .is_some_and(|h| h.len() == 64 && h.bytes().all(|b| b.is_ascii_hexdigit()))
        || !consumer["backend_sha256"].is_string()
        || commit(&producer["version"]).is_none()
        || commit(&producer["version"]) != commit(&consumer["version"])
        || consumer["panic"] != panic
        || !producer["crates"].as_array().is_some_and(|c| !c.is_empty())
        || ["backend", "target", "panic", "crates"]
            .iter()
            .any(|k| producer[*k] != consumer[*k])
    {
        return Err("RUSTLE_SYSROOT consumer pairing mismatch".into());
    }
    Ok(consumer)
}

pub(super) fn version_line(version: &str) -> &str {
    version
        .lines()
        .find(|line| line.starts_with("Cranelift version: "))
        .unwrap_or("")
}

pub fn configure(
    cmd: &mut Command,
    root: &Path,
    compiler_root: &Path,
    rustle: &Path,
    key: &mut DefaultHasher,
    version: &str,
    probes: Option<&Path>,
) -> Result<bool> {
    let backend = dylib(compiler_root)?;
    if backend == rustle || !is_cranelift(&backend) {
        return Err("RUSTLE_CLIF_BACKEND must point to Cranelift, not Rustle".into());
    }
    identify(&backend, key)?;
    // Match portable activation for native dependencies built by cc-rs.
    // Respect explicit choices, including target-specific overrides.
    for (var, default) in [
        ("CC", "gcc"),
        ("CXX", "g++"),
        ("AR", "gcc-ar"),
        ("RANLIB", "gcc-ranlib"),
        ("NM", "gcc-nm"),
    ] {
        if env::var_os(var).is_none() {
            cmd.env(var, default);
        }
    }
    cmd.env("RUSTLE_CLIF_BACKEND", &backend);
    let mut panic = "abort";
    let mut stamp = backend.as_os_str().to_owned();
    stamp.push(".rustc-version");
    let stamp = Path::new(&stamp);
    let dir = compiler_root
        .join("lib/rustlib")
        .join(TARGET)
        .join("codegen-backends");
    if stamp.is_file() || dir.canonicalize().ok().as_deref() != backend.parent() {
        if !fs::read(stamp).is_ok_and(|v| v == version.as_bytes()) {
            return Err("RUSTLE_CLIF_BACKEND needs a matching .rustc-version stamp".into());
        }
        identify(stamp, key)?;
        panic = "unwind";
    }
    let rustdoc = root.join("bin/rustle-rustdoc");
    identify(&rustdoc, key)?;
    identify(&root.join("bin/rustle-cli.py"), key)?;
    // The selected proxy retains its Python fallback for non-native launches.
    cmd.env("RUSTDOC", root.join("bin/selected/rustdoc"))
        .env("RUSTLE_NATIVE_RUSTDOC", env::current_exe()?)
        .env("RUSTLE_REAL_RUSTDOC", compiler_root.join("bin/rustdoc"));
    let sysroot = env::var_os("RUSTLE_SYSROOT")
        .or_else(|| super::installed(root).then(|| root.as_os_str().to_owned()));
    if let Some(path) = sysroot {
        let root = PathBuf::from(path)
            .canonicalize()
            .map_err(|_| "invalid RUSTLE_SYSROOT")?;
        let id = manifest(&root, key, panic)?;
        if id["backend"] != "cranelift"
            || id["target"] != TARGET
            || id["version"] != version.trim_end()
        {
            return Err("RUSTLE_SYSROOT compiler or backend mismatch".into());
        }
        if id["panic"] != panic {
            return Err(
                "RUSTLE_SYSROOT panic strategy missing or incompatible with Cranelift".into(),
            );
        }
        if id["backend_sha256"] != backend_sha256(&backend, key, probes)? {
            return Err("RUSTLE_SYSROOT backend digest mismatch".into());
        }
        for lib in super::sorted_paths(&root.join("lib/rustlib").join(TARGET).join("lib"))? {
            identify(&lib, key)?
        }
        root.hash(key);
        cmd.env("RUSTLE_SYSROOT", root);
        eprintln!("rustle: Cranelift target, host and doctest codegen with custom sysroot");
    } else {
        eprintln!("rustle: Cranelift target, host and doctest codegen with prebuilt sysroot");
    }
    panic.hash(key);
    // A standalone plugin may have different capabilities than the host's
    // default backend. Probe it only after compiler and sysroot validation.
    let capabilities = if stamp.is_file() {
        let probe = probes.map(|dir| dir.join(format!("clif-{:016x}", key.finish())));
        if let Some(bytes) = super::read_stamp(probe.as_deref()) {
            String::from_utf8(bytes)?
        } else {
            let result = Command::new(compiler_root.join("bin/rustc"))
                .arg(format!("-Zcodegen-backend={}", backend.display()))
                .arg("-vV")
                .output()?;
            let line = version_line(&String::from_utf8(result.stdout)?).to_owned();
            if !result.status.success() || line.is_empty() {
                return Err("could not identify the selected Cranelift plugin".into());
            }
            super::save_stamp(probe.as_deref(), line.as_bytes());
            line
        }
    } else {
        version_line(version).to_owned()
    };
    cmd.env("RUSTLE_CLIF_PANIC", panic)
        .env("RUSTLE_CLIF_VERSION", capabilities);
    if panic == "abort" {
        if ["CARGO_PROFILE_DEV_PANIC", "CARGO_PROFILE_RELEASE_PANIC"]
            .iter()
            .any(|name| var(name) == "unwind")
        {
            return Err("Cranelift abort mode conflicts with panic=unwind".into());
        }
        eprintln!(
            "rustle: Cranelift panic=abort, no catch_unwind recovery; tests use process isolation"
        );
    }
    Ok(panic == "abort")
}

// rustc's getopts accepts clustered short options (-OgC...), and also
// accepts a one-character name with long-option syntax (--Z=...).
pub(super) fn codegen_arg(arg: &str) -> Option<&str> {
    if let Some(long) = arg.strip_prefix("--") {
        let (key, value) = long.split_once('=').unwrap_or((long, ""));
        return matches!(key, "codegen" | "C" | "Z").then_some(value);
    }
    arg.strip_prefix('-')?
        .trim_start_matches(['h', 'g', 'O', 'V', 'v'])
        .strip_prefix(['C', 'Z'])
}

// Cargo repeats --crate-type for mixed outputs. rustc also accepts one
// comma-separated list. A producer must consist exclusively of rlibs.
fn crate_types(flags: &[String]) -> Result<Vec<&str>> {
    let mut kinds = Vec::new();
    for (i, arg) in flags.iter().enumerate() {
        let values = if arg == "--crate-type" {
            flags.get(i + 1).ok_or("missing argument to --crate-type")?
        } else if let Some(values) = arg.strip_prefix("--crate-type=") {
            values
        } else {
            continue;
        };
        kinds.extend(values.split(','));
    }
    Ok(kinds)
}

fn rlib(kinds: &[&str]) -> bool {
    !kinds.is_empty() && kinds.iter().all(|k| matches!(*k, "lib" | "rlib"))
}

pub fn check_flags<'a>(
    flags: &'a [String],
    abort: bool,
    version: &str,
) -> Result<(Option<&'a str>, bool)> {
    check_driver_flags(flags, abort, version, Driver::Rustc, None)
}

pub fn check_extra_flags(flags: &[String], version: &str, target: &str) -> Result<()> {
    check_driver_flags(flags, false, version, Driver::Rustc, Some(target))?;
    Ok(())
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Driver {
    Rustc,
    Rustdoc,
    Doctest,
}

fn xray_mode(setting: &str, filters: bool, exits: bool, skip_entry: bool, select: bool) -> bool {
    if matches!(setting, "" | "yes" | "y" | "on" | "true") {
        return select && exits;
    }
    let mut seen = std::collections::HashSet::new();
    for option in setting.split(',') {
        let (key, value) = option.split_once('=').unwrap_or((option, ""));
        if !seen.insert(key) {
            return false;
        }
        match option {
            "always" | "skip-exit" => {}
            "skip-entry" if skip_entry => {}
            "ignore-loops" if filters => {}
            _ if filters && key == "instruction-threshold" => {
                if !value.bytes().all(|b| b.is_ascii_digit()) || value.parse::<usize>().is_err() {
                    return false;
                }
            }
            _ => return false,
        }
    }
    (select || seen.contains("always"))
        && (exits || seen.contains("skip-exit"))
        && !(seen.contains("skip-entry") && seen.contains("skip-exit"))
}

// Cargo asks rustc about all per-package platforms, even for unselected
// members. Permit only its fixed, read-only query for other built-in targets.
// Cargo inserts RUSTFLAGS before --target. Accept cfg, lint and profile switches
// there without admitting output options, response files or extra inputs.
fn cargo_target_info(flags: &[String], target: &str) -> bool {
    let [stdin, name, probe, print, rest @ ..] = flags else {
        return false;
    };
    if stdin != "-" || name != "--crate-name" || probe != "___" || print != "--print=file-names" {
        return false;
    }
    let mut args = rest.iter().map(String::as_str);
    loop {
        let Some(flag) = args.next() else {
            return false;
        };
        if flag == "--target" {
            break;
        }
        if matches!(flag, "-O" | "-g") {
            continue;
        }
        let setting = match flag {
            "-C" | "--codegen" => Some(args.next().unwrap_or_default()),
            _ => flag
                .strip_prefix("-C")
                .or_else(|| flag.strip_prefix("--codegen=")),
        };
        if let Some(setting) = setting {
            let key = setting
                .split('=')
                .next()
                .unwrap_or_default()
                .replace('_', "-");
            if !matches!(
                key.as_str(),
                "opt-level"
                    | "codegen-units"
                    | "debuginfo"
                    | "strip"
                    | "debug-assertions"
                    | "overflow-checks"
                    | "panic"
                    | "force-frame-pointers"
                    | "force-unwind-tables"
                    | "symbol-mangling-version"
                    | "embed-bitcode"
                    | "split-debuginfo"
            ) || (key == "split-debuginfo" && !setting.ends_with("=off"))
                || !crate::inline_config::allowed_codegen_option(setting, true)
            {
                return false;
            }
            continue;
        }
        let value = if ["-A", "-W", "-D", "-F"]
            .iter()
            .any(|short| flag.starts_with(short))
        {
            &flag[2..]
        } else {
            let (option, value) = flag.split_once('=').unwrap_or((flag, ""));
            if !matches!(
                option,
                "--cfg"
                    | "--check-cfg"
                    | "--cap-lints"
                    | "--force-warn"
                    | "--allow"
                    | "--warn"
                    | "--deny"
                    | "--forbid"
            ) {
                return false;
            }
            value
        };
        let value = if value.is_empty() && !flag.ends_with('=') {
            args.next().unwrap_or_default()
        } else {
            value
        };
        if value.is_empty() || value.starts_with(['-', '@']) {
            return false;
        }
    }

    // ARMv8-M encodes its profile in the architecture component.
    // Keep path separators and custom target extensions out of probes.
    let suffix = target
        .strip_prefix("thumbv8m.main-")
        .or_else(|| target.strip_prefix("thumbv8m.base-"))
        .unwrap_or(target);
    !suffix.is_empty()
        && suffix
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        && args.eq([
            target,
            "--crate-type",
            "bin",
            "--crate-type",
            "rlib",
            "--crate-type",
            "dylib",
            "--crate-type",
            "cdylib",
            "--crate-type",
            "staticlib",
            "--crate-type",
            "proc-macro",
            "--print=sysroot",
            "--print=split-debuginfo",
            "--print=crate-name",
            "--print=cfg",
            "-Wwarnings",
        ])
}

fn check_driver_flags<'a>(
    flags: &'a [String],
    abort: bool,
    version: &str,
    driver: Driver,
    inherited_target: Option<&str>,
) -> Result<(Option<&'a str>, bool)> {
    let rustdoc = driver == Driver::Rustdoc;
    let line = version_line(version);
    let has = |marker| line.split_ascii_whitespace().any(|token| token == marker);
    let lto_link = option(flags, "--emit")?.map_or_else(
        || !rustdoc || flags.iter().any(|arg| arg == "--test"),
        |kinds| {
            kinds
                .split(',')
                .any(|k| k == "link" || k.starts_with("link="))
        },
    );
    // rustdoc treats repeated crate types as a set. Keep mixed outputs
    // distinct, and diagnose incomplete declarations even without LTO.
    let doc_kinds = if driver == Driver::Rustc {
        None
    } else {
        let mut kinds = crate_types(flags)?;
        kinds.sort_unstable();
        kinds.dedup();
        Some(kinds)
    };
    // Cargo and rustdoc pass their target separately from extra arguments.
    let validate_target = || -> Result<Option<&'a str>> {
        let value = option(flags, "--target")?;
        if value.is_some_and(|t| {
            inherited_target.is_some_and(|parent| parent != t)
                || t != TARGET
                    && cross_linker(t).is_none()
                    && (driver == Driver::Rustc || !t.is_empty())
                    && !(driver == Driver::Rustc
                        && inherited_target.is_none()
                        && (cargo_target_info(flags, t)
                            || (bare_linker(t).is_some() && has("(rustle-bare-bfd-v1)"))))
        }) {
            return Err("unsupported target".into());
        }
        Ok(value)
    };
    // Match the Python rustdoc driver's diagnostic order for compound errors.
    let rustc_target = if driver == Driver::Rustc {
        validate_target()?
    } else {
        None
    };
    let target = option(flags, "--target")?.or(inherited_target);
    let musl = matches!(target, Some(crate::ARM64_MUSL | crate::RV64_MUSL));
    let arm = matches!(target.unwrap_or(TARGET), crate::ARM64 | crate::ARM64_MUSL);
    let rv64 = matches!(target.unwrap_or(TARGET), crate::RV64 | crate::RV64_MUSL);
    let dwarf = has("(rustle-dwarf-v1)")
        && (!arm || has("(rustle-aarch64-dwarf-v1)"))
        && (!rv64 || has("(rustle-rv64-dwarf-v1)"));
    let dwo = has("(rustle-dwo-v1)")
        && (!arm || has("(rustle-aarch64-dwo-v1)"))
        && (!rv64 || has("(rustle-rv64-dwo-v1)"));
    let ssp = has("(rustle-ssp-v1)")
        && (!arm || has("(rustle-aarch64-ssp-v1)"))
        && (!rv64 || has("(rustle-rv64-ssp-v1)"));
    let sizes = has("(rustle-sizes-v1)")
        && (!arm || has("(rustle-aarch64-sizes-v1)"))
        && (!rv64 || has("(rustle-rv64-sizes-v1)"));
    let patchable = has("(rustle-pfe-v1)")
        && (!arm || has("(rustle-aarch64-pfe-v1)"))
        && (!rv64 || has("(rustle-rv64-pfe-v1)"));
    let mcount = has("(rustle-mcount-v1)")
        && (!arm || has("(rustle-aarch64-mcount-v1)"))
        && (!rv64 || has("(rustle-rv64-mcount-v1)"));
    let dynamic_linker = dynamic_musl_linker(target, flags);
    let dynamic = dynamic_linker.is_some();
    let linker = dynamic_linker.unwrap_or_else(|| target_linker(target));
    let bare = target.and_then(bare_linker).is_some();
    // Host build scripts and older Cranelift plugins can bypass the hosted
    // backend. Apply the last debug setting and keep metadata checks usable.
    let mut debug = false;
    let mut split = false;
    let mut emits_code = None;
    let mut object = false;
    let mut assembly = false;
    let mut producer = false;
    let mut native_lto = false;
    let mut dylib_lto = false;
    let mut local_lto = false;
    let mut relocation = "default";
    let mut address = false;
    let mut thread = false;
    let mut external_runtime = false;
    let mut pre_link = Vec::new();
    let mut code_model = "small";
    let mut tls_model = "global-dynamic";
    let mut offload = false;
    let mut autodiff = Vec::new();
    for (i, arg) in flags.iter().enumerate() {
        if arg == "--g"
            || arg.strip_prefix('-').is_some_and(|s| {
                s.chars()
                    .take_while(|c| "hgOVv".contains(*c))
                    .any(|c| c == 'g')
            })
        {
            debug = true;
        }
        let emit = if i > 0 && flags[i - 1] == "--emit" {
            Some(arg.as_str())
        } else {
            arg.strip_prefix("--emit=")
        };
        if let Some(kinds) = emit {
            let code = emits_code.get_or_insert(false);
            for item in kinds.split(',') {
                let kind = item.split_once('=').map_or(item, |(kind, _)| kind);
                *code |= matches!(kind, "asm" | "obj" | "link");
                object |= kind == "obj";
                assembly |= kind == "asm";
            }
        }
        if let Some(kinds) = emit
            && !(driver == Driver::Rustc && i == 5 && autocfg_probe(flags))
            && kinds.split(',').any(|item| {
                let kind = item.split_once('=').map_or(item, |(name, _)| name);
                matches!(kind, "llvm-ir" | "llvm-bc" | "thin-link-bitcode")
            })
        {
            return Err("Cranelift cannot emit LLVM IR or bitcode".into());
        }
        if arg == "--"
            || arg.starts_with("--sysroot")
            || arg.starts_with('@')
            || (driver != Driver::Rustc && arg.starts_with("--test-builder"))
        {
            if driver != Driver::Rustc {
                return Err(
                    "conflicting sysroot, test builder or response file in Cranelift flags".into(),
                );
            }
            return Err("conflicting sysroot or response file in Cranelift flags".into());
        }
        // Distinguish actual -C/-Z options from package names like "lto".
        let value = match codegen_arg(arg) {
            Some(value) => value,
            None if i > 0 && codegen_arg(&flags[i - 1]) == Some("") => arg.as_str(),
            None => continue,
        };
        // rustc accepts underscores and hyphens in option names.
        let (key, setting) = value.split_once('=').unwrap_or((value, ""));
        let normalized = key.replace('_', "-");
        let key = normalized.as_str();
        match key {
            "sanitizer" => {
                address |= setting == "address";
                thread |= setting == "thread";
            }
            "external-clangrt" => {
                external_runtime = matches!(setting, "" | "yes" | "on" | "true" | "y")
            }
            "pre-link-arg" => pre_link.push(setting),
            "relocation-model" => relocation = setting,
            "code-model" => code_model = setting,
            "tls-model" => tls_model = setting,
            "debuginfo" => debug = !matches!(setting, "0" | "none"),
            "split-debuginfo" => split = matches!(setting, "packed" | "unpacked"),
            _ => {}
        }
        if matches!(
            key,
            "link-arg" | "link-args" | "pre-link-arg" | "pre-link-args"
        ) && setting
            .split(|c: char| c.is_whitespace() || c == ',')
            .any(|a| a.starts_with('@'))
        {
            return Err("linker response files are unsupported in Cranelift flags".into());
        }
        if dynamic
            && key == "target-feature"
            && setting.split(',').any(|f| f.trim() == "+crt-static")
        {
            return Err("conflicting dynamic and static CRT settings".into());
        }
        if musl
            && !dynamic
            && key == "target-feature"
            && setting.split(',').any(|f| f.trim() == "-crt-static")
        {
            return Err(format!("{} requires static CRT", target.unwrap_or(TARGET)).into());
        }
        // Cargo passes a configured target linker as its own -C option.
        // Accept only exact GNU settings and validate every occurrence.
        if (key == "linker" && super::matches_linker(setting, linker))
            || (key == "link-self-contained"
                && !(dynamic && setting == "-linker")
                && matches!(
                    (musl && !dynamic, setting),
                    (true, "y" | "yes" | "on") | (false, "n" | "no" | "off" | "-linker")
                ))
            || matches!((key, setting), ("linker-features", "-lld"))
            || matches!(
                (bare, key, setting),
                (false, "linker-flavor", "gcc" | "gnu-cc")
                    | (false, "link-arg" | "link-args", "-fuse-ld=bfd")
                    | (true, "linker-flavor", "ld" | "gnu")
            )
        {
            continue;
        }
        if matches!(
            key,
            "codegen-backend"
                | "linker"
                | "linker-flavor"
                | "linker-features"
                | "link-self-contained"
                | "llvm-args"
        ) || value.contains("-fuse-ld=")
            || value.contains("--ld-path=")
        {
            return Err("conflicting backend or linker in Cranelift flags".into());
        }
        // Some nightly Cranelift builds accept these options but omit their
        // instrumentation. Do not produce an apparently instrumented artifact.
        // rustc accepts y/n as well as yes/no. Only coverage has a legacy
        // numeric disable spelling. A PGO path named "off" is still a path.
        let disabled = matches!(setting, "n" | "no" | "off" | "false");
        if key == "autodiff"
            && has("(rustle-autodiff-forward-v1)")
            && (!arm || has("(rustle-aarch64-autodiff-v1)"))
            && (!rv64 || has("(rustle-rv64-autodiff-v1)"))
        {
            let prefix = arg.strip_suffix(value).unwrap_or(arg);
            let switch = if prefix.is_empty() {
                flags[i - 1].as_str()
            } else {
                prefix
            };
            if switch.ends_with('Z') || switch == "--Z=" {
                autodiff.extend(setting.split(','));
                continue;
            }
        }
        // rustc accumulates repeated modes. Accept exactly one.
        if key == "offload"
            && !offload
            && (!arm || has("(rustle-aarch64-offload-v1)"))
            && (!rv64 || has("(rustle-rv64-offload-v1)"))
        {
            let test = setting == "Test" && has("(rustle-offload-test-v1)");
            let host = driver != Driver::Rustdoc
                && has("(rustle-offload-elf-v1)")
                && setting.starts_with("Host=/")
                && setting.ends_with(".elf")
                && !setting.contains(',');
            let prefix = arg.strip_suffix(value).unwrap_or(arg);
            let switch = if prefix.is_empty() {
                flags[i - 1].as_str()
            } else {
                prefix
            };
            if (test || host) && (switch.ends_with('Z') || switch == "--Z=") {
                offload = true;
                continue;
            }
        }
        if mcount
            && key == "instrument-mcount"
            && matches!(setting, "fentry" | "fentry-record" | "fentry-nop-record")
        {
            if !arm && !rv64 && setting == "fentry" && has("(rustle-fentry-v1)") {
                continue;
            }
            return Err("Cranelift does not support this fentry mode. Use -Zinstrument-mcount=yes for ordinary mcount.".into());
        }
        if !disabled && matches!(key, "lto" | "dylib-lto" | "thinlto" | "linker-plugin-lto") {
            if arm && !has("(rustle-aarch64-lto-v1)") {
                return Err("Cranelift requires AArch64 LTO support".into());
            }
            if rv64 && !has("(rustle-rv64-lto-v1)") {
                return Err("Cranelift requires RV64 LTO support".into());
            }
        }
        let unsupported = match key {
            "lto" => {
                native_lto = !disabled;
                !disabled
                    && !(has("(rustle-lto-v1)")
                        && matches!(setting, "" | "fat" | "thin" | "yes" | "on" | "true" | "y"))
            }
            "dylib-lto" => {
                dylib_lto = !disabled;
                !disabled
                    && !(has("(rustle-dylib-lto-v1)")
                        && matches!(setting, "" | "yes" | "on" | "true" | "y"))
            }
            "linker-plugin-lto" => {
                producer = !disabled;
                !disabled
                    && !(has("(rustle-lto-v1)")
                        && !rustdoc
                        && lto_link
                        && rlib(&crate_types(flags)?)
                        && setting.is_empty())
            }
            "thinlto" => {
                local_lto = !disabled;
                !disabled
                    && !(has("(rustle-thin-local-v1)")
                        && matches!(setting, "" | "yes" | "on" | "true" | "y"))
            }
            "split-lto-unit" | "embed-bitcode" | "llvm-time-trace" | "print-llvm-passes"
            | "time-llvm-passes" | "lint-llvm-ir" | "verify-llvm-ir" => !disabled,
            "llvm-writable" => !disabled,
            "inline-llvm" => disabled,
            "indirect-branch-cs-prefix" | "retpoline" | "retpoline-external-thunk" => {
                !disabled && !has("(rustle-retpoline-v1)")
            }
            "function-return" => {
                setting != "keep" && (setting != "thunk-extern" || !has("(rustle-return-thunk-v1)"))
            }
            "profile-use" | "profile-generate" => {
                !has("(rustle-pgo-v1)") || (rv64 && !has("(rustle-rv64-pgo-v1)"))
            }
            "profile-sample-use" => {
                !has("(rustle-samples-v1)") || (rv64 && !has("(rustle-rv64-samples-v1)"))
            }
            "remark" => !setting.trim().is_empty() && !has("(rustle-remark-v1)"),
            "sanitizer" => match setting {
                "leak" => !has("(rustle-lsan-v1)"),
                "address" => !has("(rustle-asan-access-v1)"),
                "thread" => {
                    !has("(rustle-tsan-access-v1)")
                        || target.unwrap_or(TARGET) != "x86_64-unknown-linux-gnu"
                }
                _ => true,
            },
            "llvm-plugins"
            | "llvm-module-flag"
            | "llvm-target-feature"
            | "passes"
            | "autodiff"
            | "offload" => key == "autodiff" || !setting.trim().is_empty(),
            "autodiff-post-passes" => true,
            "instrument-mcount" => {
                !disabled && (!mcount || !matches!(setting, "" | "y" | "yes" | "on" | "true"))
            }
            "codegen-emit-retag" => {
                !has("(rustle-retag-v1)")
                    || (arm && !has("(rustle-aarch64-retag-v1)"))
                    || (rv64 && !has("(rustle-rv64-retag-v1)"))
            }
            "jump-tables" => disabled && !has("(rustle-switch-v1)"),
            "instrument-xray" => {
                !disabled
                    && setting != "never"
                    && (!has("(rustle-xray-entry-v1)")
                        || (arm && !has("(rustle-aarch64-xray-v1)"))
                        || !xray_mode(
                            setting,
                            has("(rustle-xray-filter-v1)"),
                            has("(rustle-xray-exit-v1)"),
                            has("(rustle-xray-skip-entry-v1)"),
                            has("(rustle-xray-select-v1)"),
                        ))
            }
            "instrument-coverage" => {
                !disabled
                    && setting != "0"
                    && (!has("(rustle-cov-v1)") || (rv64 && !has("(rustle-rv64-cov-v1)")))
            }
            "debuginfo-compression" => {
                setting != "none" && (!dwarf || !matches!(setting, "zlib" | "zstd"))
            }
            "stack-protector" => {
                setting != "none" && (!ssp || !matches!(setting, "all" | "strong"))
            }
            "emit-stack-sizes" => !disabled && !sizes,
            "branch-protection" => {
                !arm || !has("(rustle-aarch64-branch-v1)")
                    || setting
                        .split(',')
                        .any(|item| !matches!(item, "bti" | "pac-ret" | "leaf"))
            }
            // A bare -Zcf-protection selects None in the pinned rustc.
            "cf-protection" if setting == "return" => !has("(rustle-shstk-v1)"),
            "cf-protection" if setting == "branch" => !has("(rustle-ibt-v1)"),
            "cf-protection" if setting == "full" => {
                !has("(rustle-ibt-v1)") || !has("(rustle-shstk-v1)")
            }
            "cf-protection" => !disabled && !matches!(setting, "" | "none"),
            "patchable-function-entry" if !patchable => setting
                .split(',')
                .next()
                .and_then(|v| v.parse::<u8>().ok())
                .is_some_and(|n| n != 0),
            _ => false,
        };
        if unsupported {
            return Err(format!(
                "Cranelift does not support `{key}`. Remove this flag or select a compatible backend"
            ).into());
        }
        if abort && value == "panic=unwind" {
            return Err("Cranelift abort mode conflicts with panic=unwind".into());
        }
    }
    if !autodiff.is_empty() {
        // rustc accumulates separate options as well as comma lists.
        autodiff.sort_unstable();
        let no_tt = has("(rustle-autodiff-nott-v1)");
        let no_post = has("(rustle-autodiff-nopostopt-v1)");
        let supported = match autodiff.as_slice() {
            ["Enable"] => true,
            ["Enable", "NoTT"] => no_tt,
            ["Enable", "NoPostopt"] => no_post,
            ["Enable", "NoPostopt", "NoTT"] => no_tt && no_post,
            _ => false,
        };
        if !supported {
            return Err("Cranelift does not support this `autodiff` configuration".into());
        }
    }
    if thread
        && (!external_runtime
            || pre_link != ["-Wl,--push-state,--no-as-needed,-l:libtsan.so,--pop-state"])
    {
        return Err(
            "Cranelift does not support thread checks without explicit system libtsan linkage"
                .into(),
        );
    }
    if address
        && (!external_runtime
            || pre_link != ["-Wl,--push-state,--no-as-needed,-l:libasan.so,--pop-state"])
    {
        return Err(
            "Cranelift does not support address checks without explicit system libasan linkage"
                .into(),
        );
    }
    // Cargo can override each target model independently. Validate the
    // effective settings after processing the full compiler command line.
    let (large_marker, static_marker) = if arm {
        (
            "(rustle-aarch64-large-static-v1)",
            "(rustle-aarch64-static-reloc-v1)",
        )
    } else {
        ("(rustle-large-static-v1)", "(rustle-static-reloc-v1)")
    };
    let static_marker = if rv64 {
        "(rustle-rv64-static-reloc-v1)"
    } else {
        static_marker
    };
    if rv64 {
        if !matches!(code_model, "small" | "medium")
            || code_model == "medium" && !has(static_marker)
        {
            return Err("Cranelift requires RV64 small or supported medium code model".into());
        }
    } else if !(code_model == "small"
        || !arm && code_model == "medium" && has("(rustle-medium-v1)")
        || !arm && code_model == "kernel" && has("(rustle-kernel-v1)")
        || code_model == "large" && relocation == "static" && has(large_marker))
    {
        return Err("Cranelift requires -Ccode-model=small or supported kernel, medium or static large mode".into());
    }
    if !matches!(relocation, "default" | "pic" | "pie" | "static") {
        return Err("Cranelift supports -Crelocation-model=default, pic, pie or static".into());
    }
    if relocation == "static" && !has(static_marker) {
        return Err("Static relocation needs a matching backend".into());
    }
    // Older backends advertise the x86 TLS models even for cross targets.
    // Both dynamic models use TLSDESC on AArch64.
    let exec_marker = if arm {
        "(rustle-aarch64-tls-exec-v1)"
    } else {
        "(rustle-tls-exec-v1)"
    };
    match tls_model {
        "global-dynamic" => {}
        "local-dynamic" if has("(rustle-tls-ld-v1)") => {}
        "emulated" if has("(rustle-emutls-v1)") && (!arm || has("(rustle-aarch64-emutls-v1)")) => {}
        "initial-exec" | "local-exec" if has(exec_marker) => {}
        _ => return Err("Unsupported TLS model for this Cranelift backend".into()),
    }
    if assembly && arm && !has("(rustle-aarch64-asm-v1)") {
        return Err("Cranelift does not support AArch64 assembly output".into());
    }
    if assembly && rv64 && !has("(rustle-rv64-asm-v1)") {
        return Err("Cranelift does not support RV64 assembly output".into());
    }
    if (object || assembly) && (local_lto || dylib_lto) && !has("(rustle-z-output-v1)") {
        return Err("Cranelift does not support local or dylib LTO for this output".into());
    }
    if producer && object && !has("(rustle-obj-lto-v1)") {
        return Err("Cranelift does not support linker-plugin LTO object output".into());
    }
    if native_lto {
        let kinds = match doc_kinds {
            Some(kinds) => kinds,
            None => crate_types(flags)?,
        };
        // Cargo asks about all crate types at once. The real invocation
        // is validated separately. rustc defaults to a binary and link
        // output when the user supplies neither option.
        let query = emits_code.is_none()
            && flags
                .iter()
                .any(|s| s == "--print" || s.starts_with("--print="));
        let output = if object || assembly {
            !rustdoc
                && (!object || has("(rustle-obj-lto-v1)"))
                && (!assembly || has("(rustle-asm-lto-v1)"))
                && (!split || has("(rustle-split-output-v1)"))
        } else {
            lto_link
        };
        let supported = output
            && (kinds.is_empty()
                || kinds == ["bin"]
                || flags.iter().any(|s| s == "--test")
                || (has("(rustle-lto-ffi-v1)")
                    && kinds.iter().all(|k| matches!(*k, "cdylib" | "staticlib")))
                || (rlib(&kinds) && (dylib_lto || has("(rustle-rlib-lto-v1)")))
                || (dylib_lto && kinds == ["dylib"])
                || (dylib_lto && has("(rustle-proc-lto-v1)") && kinds == ["proc-macro"]));
        if !(supported || query) {
            return Err("Cranelift does not support `lto` for this output".into());
        }
    }
    if debug && split && emits_code.unwrap_or(true) && !dwo {
        return Err("Cranelift does not support split DWARF. Use -Csplit-debuginfo=off".into());
    }
    let selected = if driver == Driver::Rustc {
        rustc_target
    } else {
        validate_target()?
    };
    Ok((selected, native_lto))
}

// rustc rejects -Cembed-bitcode=no together with LTO before loading any
// backend. The staged CLIF linker always uses native ELF. Only omit a
// redundant negative option after checking the complete argument list.
fn native_lto_args(flags: &[String]) -> Vec<&str> {
    let mut output = Vec::with_capacity(flags.len());
    let mut args = flags.iter().map(String::as_str).peekable();
    while let Some(arg) = args.next() {
        if let Some(value) = codegen_arg(arg) {
            let prefix = &arg[..arg.len() - value.len()];
            let split = value.is_empty();
            let option = if split {
                args.peek().copied().unwrap_or("")
            } else {
                value
            };
            if matches!(
                option.split_once('='),
                Some((
                    "embed-bitcode" | "embed_bitcode",
                    "no" | "off" | "false" | "n"
                ))
            ) && (prefix.ends_with('C')
                || prefix == "--codegen"
                || (!split && matches!(prefix, "--codegen=" | "--C=")))
            {
                if split {
                    args.next();
                }
                // Preserve clustered short options such as -OgC...
                if !prefix.starts_with("--") && prefix.len() > 2 {
                    output.push(&prefix[..prefix.len() - 1]);
                }
                continue;
            }
        }
        output.push(arg);
    }
    output
}

// Cargo passes the profile's link mode to metadata-only units during
// check and doc. There is no link step for these units. Restrict this
// exception to Cargo's exact output list and plain two-argument options.
fn metadata_lto(flags: &[String]) -> Option<usize> {
    let mut emits = flags
        .iter()
        .filter(|arg| *arg == "--emit" || arg.starts_with("--emit="));
    if emits.next()?.as_str() != "--emit=dep-info,metadata" || emits.next().is_some() {
        return None;
    }
    flags.windows(2).position(|pair| {
        pair[0] == "-C"
            && matches!(
                pair[1].as_str(),
                "linker-plugin-lto" | "lto" | "lto=thin" | "lto=fat"
            )
    })
}

// rustdoc appends child flags after inherited options. Never let a split
// argument in one stream consume the next argument in the other.
fn rustdoc_args(flags: &[String], abort: bool, version: &str) -> Result<Vec<String>> {
    let mut outer = Vec::with_capacity(flags.len());
    let mut child = Vec::new();
    let mut args = flags.iter();
    while let Some(arg) = args.next() {
        if arg == "--test-args" {
            // Cargo passes each libtest filter as a separate value, including
            // strings that look like compiler options or the "--" terminator.
            let value = args.next().ok_or("missing argument to --test-args")?;
            if value.starts_with('@') {
                return Err(
                    "conflicting sysroot, test builder or response file in Cranelift flags".into(),
                );
            }
            outer.push(format!("--test-args={value}"));
        } else if arg == "--doctest-build-arg" {
            let value = args
                .next()
                .ok_or("missing argument to --doctest-build-arg")?;
            child.push(value.clone());
        } else if let Some(value) = arg.strip_prefix("--doctest-build-arg=") {
            child.push(value.to_owned());
        } else {
            outer.push(arg.clone());
        }
    }
    let (target, mut lto) = check_driver_flags(&outer, abort, version, Driver::Rustdoc, None)?;
    if !child.is_empty() {
        lto |= check_driver_flags(
            &child,
            abort,
            version,
            Driver::Doctest,
            Some(target.unwrap_or(TARGET)),
        )?
        .1;
    }
    if lto {
        let normalize = |args: &[String]| {
            native_lto_args(args)
                .into_iter()
                .map(str::to_owned)
                .collect::<Vec<_>>()
        };
        outer = normalize(&outer);
        child = normalize(&child);
    }
    outer.extend(child.iter().map(|arg| format!("--doctest-build-arg={arg}")));
    Ok(outer)
}

// Keep direct freestanding compiler jobs separate from Cargo's list
// of targets with an installed standard library and a hosted linker.
fn bare_linker(target: &str) -> Option<&'static str> {
    match target {
        "aarch64-unknown-none"
        | "aarch64-unknown-none-softfloat"
        | "aarch64-unknown-nuttx"
        | "aarch64v8r-unknown-none"
        | "aarch64v8r-unknown-none-softfloat" => Some(if cfg!(target_arch = "aarch64") {
            "ld.bfd"
        } else {
            "aarch64-linux-gnu-ld.bfd"
        }),
        "riscv64gc-unknown-none-elf"
        | "riscv64gc-unknown-nuttx-elf"
        | "riscv64im-unknown-none-elf"
        | "riscv64imac-unknown-none-elf"
        | "riscv64imac-unknown-nuttx-elf" => Some("riscv64-linux-gnu-ld.bfd"),
        _ => None,
    }
}

// Cargo runs target discovery with the merged rustflags before compiling.
// Infer this opt-in from the same three options for every driver invocation.
// check_driver_flags still validates every occurrence, including conflicts.
pub(super) fn dynamic_musl_linker(
    target: Option<&str>,
    flags: &[impl AsRef<str>],
) -> Option<&'static str> {
    let driver = match target? {
        crate::RV64_MUSL => "riscv64-linux-musl-gcc",
        crate::ARM64_MUSL => "aarch64-linux-musl-gcc",
        _ => return None,
    };
    let (mut linker, mut dynamic, mut external) = (false, false, false);
    for (i, arg) in flags.iter().enumerate() {
        let value = match codegen_arg(arg.as_ref()) {
            Some("") => flags.get(i + 1).map(AsRef::as_ref).unwrap_or(""),
            Some(value) => value,
            None => continue,
        };
        let Some((key, setting)) = value.split_once('=') else {
            continue;
        };
        match key {
            "linker" => linker |= super::matches_linker(setting, driver),
            "target-feature" | "target_feature" => {
                dynamic |= setting.split(',').any(|f| f.trim() == "-crt-static")
            }
            "link-self-contained" | "link_self_contained" => {
                external |= matches!(setting, "no" | "off" | "n")
            }
            _ => {}
        }
    }
    (linker && dynamic && external).then_some(driver)
}

fn target_linker(target: Option<&str>) -> &'static str {
    target
        .and_then(|t| cross_linker(t).or_else(|| bare_linker(t)))
        .unwrap_or("gcc")
}

fn configure_linker(cmd: &mut Command, target: Option<&str>, flags: &[String]) {
    if dynamic_musl_linker(target, flags).is_some() {
        // All three validated options are already on the command line.
        return;
    }
    cmd.arg(format!("-Clinker={}", target_linker(target)));
    if target == Some(crate::RV64_MUSL) {
        // This nightly defaults to a dynamic CRT on RV64 musl.
        cmd.args(["-Ctarget-feature=+crt-static", "-Clink-self-contained=yes"]);
    }
    // Only x86-64 GNU defaults to rust-lld.
    if target.unwrap_or(TARGET) == super::X64 {
        cmd.arg("-Clinker-features=-lld");
    }
}

fn rustdoc(flags: &[String]) -> Result<()> {
    let abort = var("RUSTLE_CLIF_PANIC") == "abort";
    let args = rustdoc_args(flags, abort, &var("RUSTLE_CLIF_VERSION"))?;
    if var("RUSTLE_TRACE") == "1" && !is_probe(&args) {
        eprintln!("rustle-clif: rustdoc");
    }
    let mut cmd = Command::new(env::var_os("RUSTLE_REAL_RUSTDOC").ok_or("missing rustdoc")?);
    let backend = env::var("RUSTLE_CLIF_BACKEND")?;
    cmd.arg(format!("-Zcodegen-backend={backend}"));
    if let Some(root) = env::var_os("RUSTLE_SYSROOT") {
        cmd.arg("--sysroot").arg(root);
    }
    let target = option(&args, "--target")?;
    if target.and_then(cross_linker).is_some() && var("RUSTLE_CLIF_ONLY") != "1" {
        return Err("Cross-compilation requires Cranelift-only mode".into());
    }
    cmd.args(&args);
    if abort {
        cmd.args(["-Cpanic=abort", "-Zpanic-abort-tests"]);
    }
    configure_linker(&mut cmd, target, &args);
    cmd.arg("-Clink-arg=-fuse-ld=bfd");
    Err(cmd.exec().into())
}

fn is_probe(flags: &[String]) -> bool {
    flags.iter().any(|f| {
        matches!(f.as_str(), "-V" | "-vV" | "--version" | "--print") || f.starts_with("--print=")
    })
}

pub fn wrapper(compiler: &str, flags: &[String]) -> Result<()> {
    if compiler == "--rustle-rustdoc" {
        return rustdoc(flags);
    }
    let mut metadata;
    let flags = if let Some(i) = metadata_lto(flags) {
        metadata = flags.to_vec();
        metadata.drain(i..i + 2);
        metadata.as_slice()
    } else {
        flags
    };
    let mode = var("RUSTLE_HOSTED");
    let mixed = matches!(mode.as_str(), "mixed-rattle" | "mixed-o3");
    let abort = var("RUSTLE_CLIF_PANIC") == "abort";
    let probe = is_probe(flags);
    // Cargo does not pass --target for binary artifacts built for the
    // host. CARGO_BIN_NAME distinguishes them from ordinary build scripts.
    let strict_bin = mixed
        && (option(flags, "--target")?.is_some() || env::var_os("CARGO_BIN_NAME").is_some())
        && !probe
        && option(flags, "--crate-type")? == Some("bin")
        && super::bare_root(flags);
    // A custom socket names one daemon. Reserve it for the bare Rattle
    // graph. The adapter for hosted units speaks a different protocol.
    let shared_socket = mixed && !strict_bin && env::var_os("RUSTLE_SOCKET").is_some();
    let (target, native_lto) =
        check_flags(flags, abort || strict_bin, &var("RUSTLE_CLIF_VERSION"))?;
    let mut cmd = Command::new(compiler);
    let mut backend = env::var("RUSTLE_CLIF_BACKEND")?;
    let bare = target.and_then(bare_linker).is_some();
    if (target.and_then(cross_linker).is_some()
        || (bare && !target.is_some_and(|t| cargo_target_info(flags, t))))
        && var("RUSTLE_CLIF_ONLY") != "1"
    {
        return Err("Cross-compilation requires Cranelift-only mode".into());
    }
    if (target.is_some() || strict_bin) && !probe {
        super::watch::profiles::record(flags)?;
        cmd.env("RUSTLE_HOSTED", "1");
        backend = env::var("RUSTLE_BACKEND")?;
        if mixed {
            // Native library objects remain linkable. The Rustle executable
            // consumes encoded MIR from the same rlibs.
            cmd.arg("-Zalways-encode-mir");
            if shared_socket && var("RUSTLE_MODE") == "daemon" {
                cmd.env("RUSTLE_MODE", "oneshot");
            }
            if strict_bin {
                cmd.env_remove("RUSTLE_HOSTED").env(
                    "RUSTLE_ENGINE",
                    if mode == "mixed-o3" { "o3" } else { "rattle" },
                );
            }
        }
        if matches!(option(flags, "--crate-type")?, Some("lib" | "rlib")) {
            cmd.env_remove("RUSTLE_MIR_OUT");
        }
    } else if !probe {
        // Keep host libraries on Cranelift, with MIR for bare build tools.
        if mixed
            && crate_types(flags)?
                .iter()
                .any(|kind| matches!(*kind, "lib" | "rlib"))
        {
            cmd.arg("-Zalways-encode-mir");
        }
        if var("RUSTLE_TRACE") == "1" {
            eprintln!("rustle-clif: host");
        }
    }
    // Put the selected backend and sysroot before caller-provided arguments.
    // A trailing option missing its value must not consume these flags.
    let selector = format!("-Zcodegen-backend={backend}");
    cmd.env("RUSTLE_FORWARDED_BACKEND", &selector);
    cmd.arg(selector);
    if let Some(root) = env::var_os("RUSTLE_SYSROOT") {
        cmd.arg("--sysroot").arg(root);
    }
    // autocfg 1.5 checks only rustc's exit status and discards the IR.
    // Compile its stdin probe to an object so codegen errors still surface.
    if autocfg_probe(flags) {
        cmd.args(flags.iter().map(|f| match f.as_str() {
            "--emit=llvm-ir" => "--emit=obj=/dev/null",
            other => other,
        }));
    } else if native_lto {
        cmd.args(native_lto_args(flags));
    } else {
        cmd.args(flags);
    }
    if strict_bin {
        if var("RUSTLE_EXTENDED") == "1" {
            cmd.arg("-Zmir-opt-level=4");
        }
        cmd.arg("-Cpanic=abort");
    } else if abort {
        cmd.arg("-Cpanic=abort").arg("-Zpanic-abort-tests");
    }
    if bare {
        configure_linker(&mut cmd, target, flags);
        cmd.arg("-Clinker-flavor=ld");
    } else if target.is_some()
        && !probe
        && !shared_socket
        && dynamic_musl_linker(target, flags).is_none()
        && var("RUSTLE_MODE") == "daemon"
        && (flags.iter().any(|s| s == "--test") || option(flags, "--crate-type")? == Some("bin"))
    {
        cmd.arg(format!("-Clinker={}", env::current_exe()?.display()))
            .arg("-Clinker-flavor=gcc")
            .env("RUSTLE_MIXED_LINK", "1");
        cmd.arg("-Clinker-features=-lld");
    } else {
        configure_linker(&mut cmd, target, flags);
    }
    if !bare {
        cmd.arg("-Clink-arg=-fuse-ld=bfd");
    }
    if target.is_some() && !probe {
        super::resident::compile(&cmd)?;
    }
    Err(cmd.exec().into())
}

fn autocfg_probe(flags: &[String]) -> bool {
    let [name, id, crate_type, ..] = flags else {
        return false;
    };
    name == "--crate-name"
        && id
            .strip_prefix("autocfg_")
            .and_then(|s| s.split_once('_'))
            .is_some_and(|(hex, seq)| {
                hex.len() == 16
                    && hex.bytes().all(|b| b.is_ascii_hexdigit())
                    && !seq.is_empty()
                    && seq.bytes().all(|b| b.is_ascii_digit())
            })
        && crate_type == "--crate-type=lib"
        && flags.get(3).is_some_and(|s| s == "--out-dir")
        && flags.get(5).is_some_and(|s| s == "--emit=llvm-ir")
        // Inherited rustflags must not turn the disposable probe into a
        // request for an additional artifact or a named output.
        && !flags[6..].iter().any(|arg| {
            matches!(arg.split('=').next(), Some("--emit" | "--o"))
                || arg.strip_prefix('-').is_some_and(|s| {
                    let short = s.trim_start_matches(['h', 'g', 'O', 'V', 'v']);
                    short.starts_with('o')
                })
        })
        && flags.last().is_some_and(|s| s == "-")
}

#[cfg(test)]
mod tests {
    #[test]
    fn bare_compiler_flags() {
        let v = "Cranelift version: X (rustle-bare-bfd-v1)";
        for target in [
            "aarch64-unknown-none-softfloat",
            "riscv64im-unknown-none-elf",
        ] {
            let base = format!("--target={target}");
            let linker = super::bare_linker(target).unwrap();
            let flags = [
                base.clone(),
                format!("-Clinker={linker}"),
                "-Clinker-flavor=ld".into(),
            ];
            assert_eq!(super::check_flags(&flags, true, v).unwrap().0, Some(target));
            assert!(super::check_flags(&flags, true, "").is_err());
            assert!(super::rustdoc_args(&flags, true, v).is_err());
            for bad in [
                "-Clinker=gcc",
                "-Clinker-flavor=gcc",
                "-Clink-arg=-fuse-ld=bfd",
            ] {
                assert!(super::check_flags(&[base.clone(), bad.into()], true, v).is_err());
            }
        }
    }

    #[test]
    fn arm_markers_require_an_exact_match() {
        for (flag, generic, model) in [
            ("-Zcodegen-emit-retag", "retag", "retag"),
            ("-Zoffload=Test", "offload-test", "offload"),
            ("-Zautodiff=Enable", "autodiff-forward", "autodiff"),
            ("-Clto=thin", "lto", "lto"),
            ("-Zthinlto=yes", "thin-local", "lto"),
        ] {
            let flags = [format!("--target={}", crate::ARM64), flag.to_string()];
            let old = format!("Cranelift version: test (rustle-{generic}-v1)");
            let current = format!("{old} (rustle-aarch64-{model}-v1)");
            assert!(super::check_flags(&flags, false, &old).is_err());
            assert!(super::check_flags(&flags, false, &format!("{current}-suffix")).is_err());
            assert!(super::check_flags(&flags, false, &current).is_ok());
        }
    }

    #[test]
    fn autodiff_nott_requires_support_and_enable() {
        let base =
            "Cranelift version: test (rustle-autodiff-forward-v1) (rustle-aarch64-autodiff-v1)";
        let current = format!("{base} (rustle-autodiff-nott-v1)");
        for (options, ok) in [
            ("Enable,NoTT", true),
            ("NoTT,Enable", true),
            ("NoTT", false),
            ("Enable,NoTT,NoTT", false),
            ("Enable,PrintSteps", false),
        ] {
            let flags = [format!("-Zautodiff={options}")];
            assert_eq!(super::check_flags(&flags, false, &current).is_ok(), ok);
            assert!(super::check_flags(&flags, false, base).is_err());
        }
    }

    #[test]
    fn autodiff_postopt_modifier_tracks_all_occurrences() {
        let older = "Cranelift version: test (rustle-autodiff-forward-v1) (rustle-aarch64-autodiff-v1) (rustle-autodiff-nott-v1)";
        let current = format!("{older} (rustle-autodiff-nopostopt-v1)");
        for (opts, ok) in [
            ("Enable,NoPostopt", true),
            ("Enable NoPostopt", true),
            ("NoTT,NoPostopt Enable", true),
            ("NoPostopt", false),
            ("NoPostopt Enable,NoPostopt", false),
            ("Enable,NoTT NoPostopt,Enable", false),
            ("Enable,NoPostopt,PrintSteps", false),
        ] {
            let flags: Vec<_> = opts.split(' ').map(|s| format!("-Zautodiff={s}")).collect();
            assert_eq!(super::check_flags(&flags, false, &current).is_ok(), ok);
            assert!(super::check_flags(&flags, false, older).is_err());
        }
    }

    #[test]
    fn arm_xray_requires_arm_backend_support() {
        let older = "Cranelift version: test (rustle-xray-entry-v1) (rustle-xray-exit-v1)";
        let current = format!("{older} (rustle-aarch64-xray-v1)");
        let flags = [
            format!("--target={}", crate::ARM64),
            "-Zinstrument-xray=always".to_string(),
        ];
        assert!(super::check_flags(&flags, false, older).is_err());
        assert!(super::check_flags(&flags, false, &current).is_ok());
    }

    #[test]
    fn rv64_models_require_matching_markers() {
        let old = "Cranelift version: test (rustle-static-reloc-v1) (rustle-large-static-v1) (rustle-medium-v1) (rustle-kernel-v1)";
        let new = format!("{old} (rustle-rv64-static-reloc-v1)");
        for model in ["small", "medium", "large", "kernel"] {
            let flags = [
                format!("--target={}", crate::RV64),
                "-Crelocation-model=static".to_string(),
                format!("-Ccode-model={model}"),
            ];
            assert!(super::check_flags(&flags, false, old).is_err());
            assert_eq!(
                super::check_flags(&flags, false, &new).is_ok(),
                matches!(model, "small" | "medium")
            );
        }
    }

    #[test]
    fn rv64_output_flags_require_matching_markers() {
        for (base, marker, flag) in [
            ("dwarf", "dwarf", "-Zdebuginfo-compression=zstd"),
            ("dwo", "dwo", "-Csplit-debuginfo=unpacked"),
            ("sizes", "sizes", "-Zemit-stack-sizes"),
            ("pfe", "pfe", "-Zpatchable-function-entry=7,3"),
            ("gnu-as", "asm", "--emit=asm=entry.s,obj"),
            ("lto", "lto", "-Clto=thin"),
            ("lto", "lto", "-Clto=fat"),
            ("thin-local", "lto", "-Zthinlto"),
            ("dylib-lto", "lto", "-Zdylib-lto"),
            ("ssp", "ssp", "-Zstack-protector=strong"),
            ("ssp", "ssp", "-Zstack-protector=all"),
            ("mcount", "mcount", "-Zinstrument-mcount=yes"),
            ("cov", "cov", "-Cinstrument-coverage"),
            ("pgo", "pgo", "-Cprofile-generate"),
            ("pgo", "pgo", "-Cprofile-use=input.prof"),
            ("samples", "samples", "-Cprofile-sample-use=flat.prof"),
            ("retag", "retag", "-Zcodegen-emit-retag"),
            ("autodiff-forward", "autodiff", "-Zautodiff=Enable"),
            ("offload-test", "offload", "-Zoffload=Test"),
            ("offload-elf", "offload", "-Zoffload=Host=/device.elf"),
        ] {
            let args = ["-g".to_string(), flag.to_string()];
            let flags = [
                format!("--target={}", crate::RV64),
                args[0].clone(),
                args[1].clone(),
            ];
            let old =
                format!("Cranelift version: test (rustle-{base}-v1) (rustle-aarch64-{marker}-v1)");
            let current = format!("{old} (rustle-rv64-{marker}-v1)");
            let malformed = format!("{current}-suffix");
            for version in [&old, &malformed] {
                assert!(super::check_flags(&flags, false, version).is_err());
                assert!(super::check_extra_flags(&args, version, crate::RV64).is_err());
            }
            assert!(super::check_flags(&flags, false, &current).is_ok());
            assert!(super::check_extra_flags(&args, &current, crate::RV64).is_ok());
        }
    }

    #[test]
    fn arm_debug_outputs_require_backend_support() {
        let old = "Cranelift version: test (rustle-dwo-v1) (rustle-dwarf-v1)";
        let new = format!("{old} (rustle-aarch64-dwarf-v1) (rustle-aarch64-dwo-v1)");
        for flag in ["-Zdebuginfo-compression=zstd", "-Csplit-debuginfo=packed"] {
            let flags = [
                format!("--target={}", crate::ARM64),
                "-g".to_string(),
                flag.to_string(),
            ];
            assert!(super::check_flags(&flags, false, old).is_err());
            assert!(super::check_flags(&flags, false, &new).is_ok());
        }
    }

    #[test]
    fn arm_assembly_requires_backend_support() {
        let old = "Cranelift version: test (rustle-gnu-as-v1)";
        let new = format!("{old} (rustle-aarch64-asm-v1)");
        let mut flags = [
            format!("--target={}", crate::ARM64),
            "--emit=asm=entry.s,obj".to_string(),
        ];
        assert!(super::check_flags(&flags, false, old).is_err());
        assert!(super::check_flags(&flags, false, &new).is_ok());
        flags[1] = "--emit=obj=asm".to_string();
        assert!(super::check_flags(&flags, false, old).is_ok());
    }

    #[test]
    fn arm_stack_protection_requires_backend_support() {
        let old = "Cranelift version: test (rustle-ssp-v1)";
        let new = format!("{old} (rustle-aarch64-ssp-v1)");
        for mode in ["strong", "all", "none"] {
            let flags = [
                format!("--target={}", crate::ARM64),
                format!("-Zstack-protector={mode}"),
            ];
            assert_eq!(
                super::check_flags(&flags, false, old).is_ok(),
                mode == "none"
            );
            assert!(super::check_flags(&flags, false, &new).is_ok());
        }
    }

    #[test]
    fn arm_stack_sizes_require_backend_support() {
        let old = "Cranelift version: test (rustle-sizes-v1)";
        let new = format!("{old} (rustle-aarch64-sizes-v1)");
        let mut flags = [
            format!("--target={}", crate::ARM64),
            "-Zemit-stack-sizes".to_string(),
        ];
        assert!(super::check_flags(&flags, false, old).is_err());
        assert!(super::check_flags(&flags, false, &new).is_ok());
        flags[1] = "-Zemit-stack-sizes=no".to_string();
        assert!(super::check_flags(&flags, false, old).is_ok());
    }

    #[test]
    fn arm_patchable_entries_require_backend_support() {
        let old = "Cranelift version: test (rustle-pfe-v1)";
        let new = format!("{old} (rustle-aarch64-pfe-v1)");
        let mut flags = [
            format!("--target={}", crate::ARM64),
            "-Zpatchable-function-entry=8,3,custom".to_string(),
        ];
        assert!(super::check_flags(&flags, false, old).is_err());
        assert!(super::check_flags(&flags, false, &new).is_ok());
        flags[1] = "-Zpatchable-function-entry=0".to_string();
        assert!(super::check_flags(&flags, false, old).is_ok());
    }

    #[test]
    fn rv64_mcount_rejects_fentry() {
        let version =
            "Cranelift version: test (rustle-mcount-v1) (rustle-rv64-mcount-v1) (rustle-fentry-v1)";
        let flags = ["-Zinstrument-mcount=fentry".to_string()];
        assert!(super::check_extra_flags(&flags, version, crate::RV64).is_err());
    }

    #[test]
    fn arm_mcount_checks_backend_and_rejects_fentry() {
        let old = "Cranelift version: test (rustle-mcount-v1) (rustle-fentry-v1)";
        let new = format!("{old} (rustle-aarch64-mcount-v1)");
        let mut flags = [
            format!("--target={}", crate::ARM64),
            "-Zinstrument-mcount=yes".to_string(),
        ];
        assert!(super::check_flags(&flags, false, old).is_err());
        assert!(super::check_flags(&flags, false, &new).is_ok());
        flags[1] = "-Zinstrument-mcount=fentry".to_string();
        assert!(super::check_flags(&flags, false, &new).is_err());
    }

    #[test]
    fn arm_static_models_require_arm_backend_support() {
        let old = "Cranelift version: test (rustle-static-reloc-v1) (rustle-large-static-v1) (rustle-medium-v1) (rustle-kernel-v1)";
        let small = format!("{old} (rustle-aarch64-static-reloc-v1)");
        let new = format!("{small} (rustle-aarch64-large-static-v1)");
        for model in ["kernel", "medium", "small", "large"] {
            let mut flags = [
                format!("--target={}", crate::ARM64),
                "-Crelocation-model=static".to_string(),
                format!("-Ccode-model={model}"),
            ];
            assert!(super::check_flags(&flags, false, old).is_err());
            assert_eq!(
                super::check_flags(&flags, false, &small).is_ok(),
                model == "small"
            );
            assert_eq!(
                super::check_flags(&flags, false, &new).is_ok(),
                matches!(model, "small" | "large")
            );
            flags[1] = "-Crelocation-model=pie".to_string();
            assert_eq!(
                super::check_flags(&flags, false, &new).is_ok(),
                model == "small"
            );
        }
    }

    #[test]
    fn arm_exec_tls_requires_arm_backend_support() {
        let older = "Cranelift version: test (rustle-tls-exec-v1) (rustle-emutls-v1)";
        let current = format!("{older} (rustle-aarch64-tls-exec-v1)");
        let dynamic = [
            format!("--target={}", crate::ARM64),
            "-Ztls-model=local-dynamic".to_string(),
        ];
        assert!(super::check_flags(&dynamic, false, &current).is_err());
        let ld = format!("{older} (rustle-tls-ld-v1)");
        assert!(super::check_flags(&dynamic, false, &ld).is_ok());
        for model in ["initial-exec", "local-exec", "emulated"] {
            let flags = [
                format!("--target={}", crate::ARM64),
                format!("-Ztls-model={model}"),
            ];
            assert!(super::check_flags(&flags, false, older).is_err());
            let supported = super::check_flags(&flags, false, &current).is_ok();
            assert_eq!(supported, model != "emulated");
            let emulated = format!("{older} (rustle-aarch64-emutls-v1)");
            assert_eq!(
                super::check_flags(&flags, false, &emulated).is_ok(),
                model == "emulated"
            );
        }
    }

    #[test]
    fn cargo_target_info_never_permits_codegen() {
        let mut flags: Vec<_> = "- --crate-name ___ --print=file-names --target wasm32-unknown-unknown \
            --crate-type bin --crate-type rlib --crate-type dylib --crate-type cdylib --crate-type staticlib \
            --crate-type proc-macro --print=sysroot --print=split-debuginfo --print=crate-name --print=cfg -Wwarnings"
            .split_whitespace().map(str::to_owned).collect();
        assert!(super::check_flags(&flags, false, "").is_ok());
        assert!(super::check_extra_flags(&flags, "", crate::TARGET).is_err());
        for extra in ["--emit=obj", "--print=link-args", "@args"] {
            flags.push(extra.into());
            assert!(super::check_flags(&flags, false, "").is_err());
            flags.pop();
        }
        for (extra, ok) in [
            ("-Dwarnings --cfg foo --cfg=feature=\"arm\"", true),
            ("--check-cfg=cfg(foo) -A dead_code --cap-lints warn", true),
            (
                "--deny=warnings -Funsafe_code --force-warn missing_docs",
                true,
            ),
            ("-Copt-level=2 -C debuginfo=0 -Cdebug-assertions=no", true),
            (
                "--codegen=overflow_checks=yes --codegen codegen-units=1",
                true,
            ),
            ("-Cpanic=abort -Cstrip=symbols -O", true),
            ("-Cforce-frame-pointers=yes -C force_unwind_tables=on", true),
            (
                "-Csplit-debuginfo=off -Csymbol-mangling-version=v0 -Cembed-bitcode=no",
                true,
            ),
            ("-Cforce-frame-pointers=bogus", false),
            ("-Cforce-unwind-tables=@args", false),
            ("-Csplit-debuginfo=packed", false),
            ("-Csymbol-mangling-version=legacy", false),
            ("-Cembed-bitcode=yes", false),
            ("-Copt-level=4", false),
            ("-C", false),
            ("-C @args", false),
            ("-Clink-arg=-fuse-ld=bfd", false),
            ("-Ctarget-feature=+neon", false),
            ("--codegen=profile-use=data", false),
            ("-Zcodegen-backend=other", false),
            ("--cfg", false),
            ("--cfg=", false),
            ("-W", false),
            ("--cfg @args", false),
            ("--cfg --emit=obj", false),
            ("--cfg foo --print=link-args", false),
            ("--target fake", false),
            ("--emit=obj", false),
            ("input.rs", false),
            ("@args", false),
        ] {
            let mut query = flags.clone();
            query.splice(4..4, extra.split_whitespace().map(str::to_owned));
            assert_eq!(super::check_flags(&query, false, "").is_ok(), ok, "{extra}");
        }
        for profile in ["base", "main"] {
            for system in ["none", "nuttx"] {
                for abi in ["eabi", "eabihf"] {
                    if profile == "base" && abi == "eabihf" {
                        continue;
                    }
                    flags[5] = format!("thumbv8m.{profile}-{system}-{abi}");
                    assert!(super::check_flags(&flags, false, "").is_ok());
                }
            }
        }
        for target in [
            "custom.json",
            "thumbv8m.main-custom.json",
            "thumbv8m.base-../x",
            "arm.fake-none",
        ] {
            flags[5] = target.to_owned();
            assert!(super::check_flags(&flags, false, "").is_err());
        }
    }

    #[test]
    fn linker_must_match_target() {
        use crate::{ARM64, ARM64_LINKER, RV64, RV64_LINKER};
        for (target, linker, valid) in [
            (crate::X64, crate::X64_LINKER, crate::ARM_HOST),
            (crate::X64, "gcc", !crate::ARM_HOST),
            (ARM64, ARM64_LINKER, !crate::ARM_HOST),
            (ARM64, "gcc", crate::ARM_HOST),
            (super::TARGET, ARM64_LINKER, false),
            (RV64, RV64_LINKER, true),
            (crate::S390X, crate::S390X_LINKER, true),
            (crate::S390X, RV64_LINKER, false),
            (RV64, crate::S390X_LINKER, false),
            (RV64, "gcc", false),
            (ARM64, RV64_LINKER, false),
            (RV64, ARM64_LINKER, false),
            (super::TARGET, RV64_LINKER, false),
            (super::TARGET, "gcc", true),
        ] {
            let flags = [format!("--target={target}"), format!("-Clinker={linker}")];
            assert_eq!(super::check_flags(&flags, false, "").is_ok(), valid);
        }
    }

    #[test]
    fn rv64_dynamic_musl_needs_all_three_options() {
        let target = crate::RV64_MUSL;
        let flags = [
            "-Clinker=riscv64-linux-musl-gcc",
            "-Clink-self-contained=no",
            "--codegen=target_feature=+zbb,-crt-static",
        ]
        .map(String::from);
        let check = |args: &[String]| super::check_extra_flags(args, "", target);
        assert!(check(&flags).is_ok());
        assert!(super::check_extra_flags(&flags, "", crate::RV64).is_err());
        assert!(super::check_extra_flags(&flags, "", crate::ARM64_MUSL).is_err());
        let mut cmd = std::process::Command::new("rustc");
        super::configure_linker(&mut cmd, Some(target), &flags);
        assert_eq!(cmd.get_args().count(), 0);
        for i in 0..flags.len() {
            let mut incomplete = flags.to_vec();
            incomplete.remove(i);
            assert!(check(&incomplete).is_err());
        }
        for bad in [
            "-Clinker=riscv64-linux-gnu-gcc",
            "-Clink-self-contained=yes",
            "-Clink-self-contained=-linker",
            "-Ctarget-feature=+crt-static",
        ] {
            let mut conflict = flags.to_vec();
            conflict.push(bad.into());
            assert!(check(&conflict).is_err());
        }
    }

    #[test]
    fn rv64_musl_requires_self_contained_static_crt() {
        let mut cmd = std::process::Command::new("rustc");
        super::configure_linker(&mut cmd, Some(crate::RV64_MUSL), &[]);
        let flags = cmd
            .get_args()
            .map(|f| f.to_str().unwrap().to_string())
            .collect::<Vec<_>>();
        for expected in [
            "-Clinker=riscv64-linux-gnu-gcc",
            "-Clink-self-contained=yes",
            "-Ctarget-feature=+crt-static",
        ] {
            assert!(flags.iter().any(|flag| flag == expected));
        }
        assert!(super::check_extra_flags(&flags, "", crate::RV64_MUSL).is_ok());
        for bad in [
            "-Clinker=gcc",
            "-Clink-self-contained=no",
            "-Clink-self-contained=-linker",
            "-Ctarget-feature=-crt-static",
            "--codegen=target_feature=+zbb,-crt-static",
        ] {
            assert!(super::check_extra_flags(&[bad.into()], "", crate::RV64_MUSL).is_err());
        }
    }

    #[test]
    fn arm_musl_dynamic_cross_driver() {
        let flags = [
            "-C",
            "linker=aarch64-linux-musl-gcc",
            "-Clink-self-contained=no",
            "-Ctarget-feature=-crt-static",
        ]
        .map(String::from);
        assert!(super::check_extra_flags(&flags, "", crate::ARM64_MUSL).is_ok());
        assert!(super::check_extra_flags(&flags, "", crate::ARM64).is_err());
        assert!(super::check_extra_flags(&flags, "", crate::RV64_MUSL).is_err());
        let mut cmd = std::process::Command::new("rustc");
        super::configure_linker(&mut cmd, Some(crate::ARM64_MUSL), &flags);
        assert_eq!(cmd.get_args().count(), 0);
    }

    #[test]
    fn arm_musl_requires_self_contained_static_crt() {
        let check = |arg: &str| super::check_extra_flags(&[arg.into()], "", crate::ARM64_MUSL);
        for ok in [
            "-Clinker=aarch64-linux-gnu-gcc",
            "-Clink-self-contained=yes",
            "-Ctarget-feature=+crt-static",
        ] {
            assert!(check(ok).is_ok(), "{ok}");
        }
        for bad in [
            "-Clinker=gcc",
            "-Clink-self-contained=no",
            "-Clink-self-contained=-linker",
            "-Ctarget-feature=-crt-static",
            "--codegen=target_feature=+neon,-crt-static",
        ] {
            assert!(check(bad).is_err(), "{bad}");
        }
        let tls = ["-Ztls-model=initial-exec".into()];
        assert!(
            super::check_extra_flags(
                &tls,
                "Cranelift version: X (rustle-tls-exec-v1)",
                crate::ARM64_MUSL
            )
            .is_err()
        );
    }

    #[test]
    fn extra_rustc_flags_use_cargo_target() {
        let flags = [format!("-Clinker={}", crate::RV64_LINKER)];
        assert!(super::check_extra_flags(&flags, "", crate::RV64).is_ok());
        assert!(super::check_extra_flags(&flags, "", crate::ARM64).is_err());
        assert!(super::check_extra_flags(&["-Clinker=gcc".into()], "", crate::RV64).is_err());
    }

    #[test]
    fn doctest_inherits_target_for_linker_and_tls() {
        let linker = super::target_linker(Some(crate::ARM64));
        let check = |arg: &str| {
            super::rustdoc_args(
                &[
                    format!("--target={}", crate::ARM64),
                    format!("--doctest-build-arg={arg}"),
                ],
                false,
                "Cranelift version: X (rustle-tls-exec-v1)",
            )
        };
        assert_eq!(check(&format!("-Clinker={linker}")).unwrap().len(), 2);
        assert!(check("-Clinker=riscv64-linux-gnu-gcc").is_err());
        assert!(check("-Ztls-model=initial-exec").is_err());
        assert!(check("--target=riscv64gc-unknown-linux-gnu").is_err());
    }

    #[test]
    fn rustdoc_test_filters_are_not_compiler_options() {
        let mut args = vec!["--test".to_string()];
        for value in [
            "--skip",
            "--",
            "--skip",
            "--doctest-build-arg=-Copt-level=2",
        ] {
            args.extend(["--test-args".to_string(), value.to_string()]);
        }
        let normalized = super::rustdoc_args(&args, false, "").unwrap();
        assert_eq!(
            normalized,
            [
                "--test",
                "--test-args=--skip",
                "--test-args=--",
                "--test-args=--skip",
                "--test-args=--doctest-build-arg=-Copt-level=2"
            ]
        );
        for flag in [
            "--test-args",
            "--sysroot=other",
            "--doctest-build-arg=-Clinker=other",
        ] {
            args.push(flag.to_string());
            assert!(super::rustdoc_args(&args, false, "").is_err());
            args.pop();
        }
    }

    #[test]
    fn reject_llvm_outputs_even_when_mixed_with_supported_kinds() {
        for flag in [
            "--emit=llvm-ir",
            "--emit=link,llvm-bc=out.bc",
            "--emit=metadata,thin-link-bitcode",
            "--emit llvm-ir=x.ll,obj",
        ] {
            let args = flag
                .split_whitespace()
                .map(str::to_owned)
                .collect::<Vec<_>>();
            assert!(super::check_flags(&args, false, "").is_err());
        }
        let args = ["--emit=obj=llvm-ir,metadata".to_owned()];
        assert!(super::check_flags(&args, false, "").is_ok());
    }

    #[test]
    fn only_autocfg_stdin_probes_discard_ir() {
        let mut args = "--crate-name autocfg_0123456789abcdef_19 --crate-type=lib --out-dir target --emit=llvm-ir --edition 2021 -"
            .split_whitespace().map(str::to_owned).collect::<Vec<_>>();
        assert!(super::autocfg_probe(&args));
        assert!(super::check_flags(&args, false, "").is_ok());
        for output in ["--emit=llvm-ir", "--emit=metadata", "-ofoo", "-gofoo"] {
            let mut extra = args.clone();
            extra.insert(extra.len() - 1, output.into());
            assert!(super::check_flags(&extra, false, "").is_err());
        }
        args[1] = "autocfg_example".into();
        assert!(!super::autocfg_probe(&args));
        args[1] = "autocfg_0123456789abcdef_19".into();
        *args.last_mut().unwrap() = "file.rs".into();
        assert!(!super::autocfg_probe(&args));
    }
}
