//! The target uses Rustle. Host tools and rustdoc-generated test programs
//! select the same Cranelift dylib directly.
use super::{Result, TARGET, identify, option, var};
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
    cmd.env("RUSTDOC", rustdoc)
        .env("RUSTLE_REAL_RUSTDOC", compiler_root.join("bin/rustdoc"));
    if let Some(path) = env::var_os("RUSTLE_SYSROOT") {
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
        let mut libs = fs::read_dir(root.join("lib/rustlib").join(TARGET).join("lib"))?
            .map(|e| e.map(|x| x.path()))
            .collect::<std::io::Result<Vec<_>>>()?;
        libs.sort();
        for lib in libs {
            identify(&lib, key)?
        }
        root.hash(key);
        cmd.env("RUSTLE_SYSROOT", root);
        eprintln!("rustle: Cranelift target, host and doctest codegen with custom sysroot");
    } else {
        eprintln!("rustle: Cranelift target, host and doctest codegen with prebuilt sysroot");
    }
    panic.hash(key);
    cmd.env("RUSTLE_CLIF_PANIC", panic);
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

pub fn wrapper(compiler: &str, flags: &[String]) -> Result<()> {
    let target = option(flags, "--target")?;
    if target.is_some_and(|t| t != TARGET) {
        return Err("unsupported target".into());
    }
    let abort = var("RUSTLE_CLIF_PANIC") == "abort";
    for (i, arg) in flags.iter().enumerate() {
        if arg.starts_with("--sysroot") || arg.starts_with('@') {
            return Err("conflicting sysroot or response file in Cranelift flags".into());
        }
        // Distinguish actual -C/-Z options from package names like "lto".
        let value = if let Some(option) = arg.strip_prefix("-C").or_else(|| arg.strip_prefix("-Z"))
        {
            option
        } else if i > 0 && matches!(flags[i - 1].as_str(), "-C" | "-Z") {
            arg
        } else {
            continue;
        };
        let key = value.split('=').next().unwrap_or_default();
        if matches!(
            key,
            "codegen-backend"
                | "linker"
                | "linker-flavor"
                | "linker-features"
                | "linker-plugin-lto"
                | "link-self-contained"
                | "llvm-args"
        ) || value.contains("-fuse-ld=")
            || value.contains("--ld-path=")
        {
            return Err("conflicting backend or linker in Cranelift flags".into());
        }
        // Some nightly Cranelift builds accept these options but omit their
        // instrumentation. Do not produce an apparently instrumented artifact.
        if matches!(
            value,
            "lto" | "lto=thin" | "lto=fat" | "lto=yes" | "lto=on" | "lto=true" | "lto=1"
        ) || matches!(
            key,
            "profile-use" | "profile-generate" | "instrument-xray" | "sanitizer" | "llvm-plugins"
        ) || (key == "instrument-coverage"
            && !matches!(
                value,
                "instrument-coverage=no"
                    | "instrument-coverage=off"
                    | "instrument-coverage=false"
                    | "instrument-coverage=0"
            ))
        {
            return Err(
                "Cranelift does not support explicit LTO, LLVM instrumentation or sanitizers"
                    .into(),
            );
        }
        if abort && value == "panic=unwind" {
            return Err("Cranelift abort mode conflicts with panic=unwind".into());
        }
    }
    let probe = flags.iter().any(|f| {
        matches!(f.as_str(), "-V" | "-vV" | "--version" | "--print") || f.starts_with("--print=")
    });
    let mut cmd = Command::new(compiler);
    // autocfg 1.5 checks only rustc's exit status and discards the IR.
    // Compile its stdin probe to an object so codegen errors still surface.
    if autocfg_probe(flags) {
        cmd.args(flags.iter().map(|f| match f.as_str() {
            "--emit=llvm-ir" => "--emit=obj=/dev/null",
            other => other,
        }));
    } else {
        cmd.args(flags);
    }
    let mut backend = env::var("RUSTLE_CLIF_BACKEND")?;
    if target.is_some() && !probe {
        cmd.env("RUSTLE_HOSTED", "1");
        backend = env::var("RUSTLE_BACKEND")?;
        if matches!(option(flags, "--crate-type")?, Some("lib" | "rlib")) {
            cmd.env_remove("RUSTLE_MIR_OUT");
        }
    } else if !probe && var("RUSTLE_TRACE") == "1" {
        eprintln!("rustle-clif: host");
    }
    if abort {
        cmd.arg("-Cpanic=abort").arg("-Zpanic-abort-tests");
    }
    if let Some(root) = env::var_os("RUSTLE_SYSROOT") {
        cmd.arg("--sysroot").arg(root);
    }
    cmd.arg(format!("-Zcodegen-backend={backend}"));
    if target.is_some()
        && !probe
        && var("RUSTLE_MODE") == "daemon"
        && (flags.iter().any(|s| s == "--test") || option(flags, "--crate-type")? == Some("bin"))
    {
        cmd.arg(format!("-Clinker={}", env::current_exe()?.display()))
            .arg("-Clinker-flavor=gcc")
            .env("RUSTLE_MIXED_LINK", "1");
    } else {
        cmd.arg("-Clinker=gcc");
    }
    cmd.args(["-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd"]);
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
        && flags.last().is_some_and(|s| s == "-")
}

#[cfg(test)]
mod tests {
    #[test]
    fn only_autocfg_stdin_probes_discard_ir() {
        let mut args = "--crate-name autocfg_0123456789abcdef_19 --crate-type=lib --out-dir target --emit=llvm-ir --edition 2021 -"
            .split_whitespace().map(str::to_owned).collect::<Vec<_>>();
        assert!(super::autocfg_probe(&args));
        args[1] = "autocfg_example".into();
        assert!(!super::autocfg_probe(&args));
        args[1] = "autocfg_0123456789abcdef_19".into();
        *args.last_mut().unwrap() = "file.rs".into();
        assert!(!super::autocfg_probe(&args));
    }
}
