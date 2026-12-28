//! The target uses Rustle. Host tools and rustdoc-generated test programs
//! select the same Cranelift dylib directly.
use super::{Result, TARGET, identify, option, var};
use std::{
    collections::hash_map::DefaultHasher,
    env, fs,
    hash::Hash,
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

pub fn configure(
    cmd: &mut Command,
    root: &Path,
    compiler_root: &Path,
    rustle: &Path,
    key: &mut DefaultHasher,
) -> Result<bool> {
    let backend = dylib(compiler_root)?;
    if backend == rustle || !is_cranelift(&backend) {
        return Err("RUSTLE_CLIF_BACKEND must point to Cranelift, not Rustle".into());
    }
    let marker = b"RUSTLE_CLIF_V1\0\0";
    if !fs::read(rustle)?.windows(marker.len()).any(|w| w == marker) {
        return Err("rebuild Rustle backend with Cranelift support".into());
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
        let vv = Command::new(compiler_root.join("bin/rustc"))
            .arg("-vV")
            .output()?;
        if !vv.status.success() || !fs::read(stamp).is_ok_and(|v| v == vv.stdout) {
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
        let stamp = root.join("rustle-sysroot.json");
        let id: serde_json::Value = serde_json::from_slice(
            &fs::read(&stamp).map_err(|_| "missing RUSTLE_SYSROOT/rustle-sysroot.json")?,
        )?;
        let vv = Command::new(compiler_root.join("bin/rustc"))
            .arg("-vV")
            .output()?;
        if !vv.status.success()
            || id["backend"] != "cranelift"
            || id["target"] != TARGET
            || id["version"] != std::str::from_utf8(&vv.stdout)?.trim_end()
        {
            return Err("RUSTLE_SYSROOT compiler or backend mismatch".into());
        }
        if let Some(expected) = id["backend_sha256"].as_str() {
            let output = Command::new("sha256sum").arg(&backend).output()?;
            if !output.status.success()
                || std::str::from_utf8(&output.stdout)?
                    .split_whitespace()
                    .next()
                    != Some(expected)
            {
                return Err("RUSTLE_SYSROOT backend digest mismatch".into());
            }
        }
        match id["panic"].as_str() {
            None => (),
            Some("abort") => panic = "abort",
            Some("unwind") => panic = "unwind",
            _ => return Err("unsupported RUSTLE_SYSROOT panic strategy".into()),
        }
        identify(&stamp, key)?;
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
    cmd.args(flags);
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
    cmd.arg(format!("-Zcodegen-backend={backend}")).args([
        "-Clinker=gcc",
        "-Clinker-features=-lld",
        "-Clink-arg=-fuse-ld=bfd",
    ]);
    Err(cmd.exec().into())
}
