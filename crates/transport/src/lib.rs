//! Rustle's native connection from compiler frontends to the Rattle worker.
mod channel;
mod elf;
pub mod mixed;

pub use channel::{Channel, Pipe};
use rustix::process::getuid;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::env;
use std::fs::{self, File};
use std::io;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Instant;

/// Compile a Rustle scalar graph without a temporary MIR file or a Python
/// interpreter per edit. Reference engines use the separate reference driver.
pub fn compile(program: &str, output: &Path) -> Result<(), String> {
    compile_measured(program, output, 0)
}

/// Single-shot or text-MIR frontend. All JSON from external frontends must be checked.
pub fn compile_measured(program: &str, output: &Path, mir_ns: u128) -> Result<(), String> {
    match env::var("RUSTLE_MODE").as_deref().unwrap_or("oneshot") {
        "daemon" => {
            let graph: Value = serde_json::from_str(program).map_err(|e| e.to_string())?;
            rustle_codegen::validate_calls(&graph)?;
            if graph["entry"] != "entry" {
                return Err("expected entry function".into());
            }
            let functions = graph["functions"]
                .as_object()
                .ok_or("missing functions")?
                .iter()
                .map(|(k, v)| (k.clone(), v.to_string()))
                .collect();
            compile_incremental(&functions, output, mir_ns)
        }
        "oneshot" => run(output, mir_ns, |binary, out, trace| {
            oneshot(program, binary, out, trace)
        }),
        _ => Err("expected RUSTLE_MODE=daemon or oneshot".into()),
    }
}

/// The rustc plugin has already checked the graph. Keep its split bodies
/// intact and transmit only requested ones without parsing the entire crate.
pub fn compile_incremental(
    functions: &BTreeMap<String, String>,
    output: &Path,
    mir_ns: u128,
) -> Result<(), String> {
    if o3() {
        return Err("Rattle O3 requires RUSTLE_MODE=oneshot".into());
    }
    run(output, mir_ns, |binary, out, _| {
        incremental(functions, binary, out)
    })
}

fn run(
    output: &Path,
    mir_ns: u128,
    task: impl FnOnce(&Path, &Path, bool) -> io::Result<Value>,
) -> Result<(), String> {
    let binary = compiler().map_err(|e| format!("Rattle executable: {e}"))?;
    let output = std::path::absolute(output).map_err(|e| e.to_string())?;
    let trace = env::var_os("RUSTLE_TRACE").is_some_and(|v| v == "1");
    let mut stats = task(&binary, &output, trace).map_err(|e| e.to_string())?;
    if trace {
        stats["mir_ns"] = json!(mir_ns);
        eprintln!("rustle: {stats}");
    }
    Ok(())
}

fn compiler() -> io::Result<PathBuf> {
    let (key, default) = if direct() {
        ("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter")
    } else {
        ("RUSTLE_RATTLE", "rattle")
    };
    let path = PathBuf::from(env::var_os(key).unwrap_or_else(|| default.into()));
    if path.components().count() > 1 {
        return path.canonicalize();
    }
    env::split_paths(&env::var_os("PATH").unwrap_or_default())
        .map(|dir| dir.join(&path))
        .find(|candidate| candidate.is_file())
        .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, format!("set {key}")))?
        .canonicalize()
}

fn direct() -> bool {
    env::var_os("RUSTLE_ENGINE").is_some_and(|v| v == "direct" || v == "o3" || v == "cranelift")
}

fn o3() -> bool {
    env::var_os("RUSTLE_ENGINE").is_some_and(|v| v == "o3")
}

// O3 can retry with fewer passes, or use the baseline generator for individual
// functions. Parse the actual build report, even when tracing is disabled.
fn o3_report(stderr: &[u8]) -> io::Result<Value> {
    let invalid = || io::Error::other("missing or malformed Rattle O3 report");
    let text = std::str::from_utf8(stderr).map_err(|_| invalid())?;
    let mut fields = text.split_whitespace();
    if fields.next() != Some("rustle-o3") {
        return Err(invalid());
    }
    let mut report = json!({});
    for key in ["offered", "optimized", "rewrites", "fallbacks", "retries"] {
        let count = fields
            .next()
            .ok_or_else(invalid)?
            .parse::<u64>()
            .map_err(|_| invalid())?;
        report[key] = json!(count);
    }
    if fields.next().is_some() {
        return Err(invalid());
    }
    Ok(report)
}

// The adapter reads RSU1 to EOF and gives the resulting Unit directly to
// Rattle's backend. stdout goes to a private file on the target filesystem.
fn compile_direct(payload: &[u8], binary: &Path, output: &Path) -> io::Result<Value> {
    use std::io::Write;
    let optimize = o3();
    let mut child = Command::new(binary)
        .arg(if optimize { "--o3" } else { "--compile" })
        .stderr(if optimize {
            Stdio::piped()
        } else {
            Stdio::inherit()
        })
        .stdin(Stdio::piped())
        .stdout(File::create_new(output)?)
        .spawn()?;
    let write = child.stdin.take().unwrap().write_all(payload);
    let result = child.wait_with_output()?;
    if !result.status.success() {
        return Err(io::Error::other(format!(
            "direct MIR compilation failed ({}): {}",
            result.status,
            String::from_utf8_lossy(&result.stderr)
        )));
    }
    write?;
    if optimize {
        o3_report(&result.stderr)
    } else {
        Ok(Value::Null)
    }
}

fn oneshot(program: &str, binary: &Path, output: &Path, trace: bool) -> io::Result<Value> {
    let start = Instant::now();
    let is_direct = direct();
    let source = if is_direct {
        rustle_codegen::direct::encode(program)
    } else {
        rustle_codegen::source(program).map(String::into_bytes)
    }
    .map_err(io::Error::other)?;
    let compile_ns = start.elapsed().as_nanos();
    let link = Instant::now();
    // Generate the ELF on the output filesystem so publication costs a rename.
    let parent = output
        .parent()
        .ok_or_else(|| io::Error::other("missing output directory"))?;
    let tmp = tempfile::Builder::new()
        .prefix(".rustle-")
        .permissions(fs::Permissions::from_mode(0o700))
        .tempdir_in(parent)?;
    let mut report = Value::Null;
    if is_direct {
        report = compile_direct(&source, binary, &tmp.path().join("program"))?;
    } else {
        fs::write(tmp.path().join("app.rt"), source)?;
        let result = Command::new(binary)
            .current_dir(tmp.path())
            .args([
                "build",
                "--unproved",
                "--threads",
                "1",
                "--library-crates",
                "app",
                "--crate-name",
                "app",
                "--output",
                "program",
                "app=app.rt",
            ])
            .output()?;
        if !result.status.success() {
            return Err(io::Error::other(format!(
                "Rattle build failed: {}",
                String::from_utf8_lossy(&result.stderr)
            )));
        }
    }
    let link_ns = link.elapsed().as_nanos();
    let publish = Instant::now();
    let image = tmp.path().join("program");
    if !image.symlink_metadata()?.is_file() {
        return Err(io::Error::other("Rattle did not produce a regular file"));
    }
    let file = File::open(&image)?;
    elf::validate(&file)?;
    if output.symlink_metadata().is_ok_and(|m| !m.is_file()) {
        return Err(io::Error::other("refusing to replace non-regular output"));
    }
    file.set_permissions(fs::Permissions::from_mode(0o755))?;
    if sync_policy()? == "1" {
        file.sync_all()?;
    }
    fs::rename(image, output)?;
    if !trace {
        return Ok(Value::Null);
    }
    let publish_ns = publish.elapsed().as_nanos();
    let data: Value = serde_json::from_str(program)?;
    let n = data["functions"].as_object().map_or(0, |f| f.len());
    let mut stats = json!({"direct_mir":is_direct, "generation":1, "compiled":n, "reused":0, "sent":0, "body_bytes":0,
              "removed":0,"link":"full","reason":"cold","publish":"full",
              "patch_bytes":0, "copied_bytes":0,"cloned_bytes":0, "compile_ns":compile_ns,
              "link_ns":link_ns, "publish_ns":publish_ns});
    if !report.is_null() {
        stats["o3"] = report;
    }
    Ok(stats)
}

fn sync_policy() -> io::Result<&'static str> {
    match env::var_os("RUSTLE_SYNC") {
        None => Ok("1"),
        Some(v) if v == "1" => Ok("1"),
        Some(v) if v == "0" => Ok("0"),
        _ => Err(io::Error::other("expected RUSTLE_SYNC=0 or 1")),
    }
}

// Match bin/rustle-driver's build identity so a daemon started under another
// compiler or another checkout fails closed instead of returning stale code.
fn identity_prefix(binary: &Path, is_direct: bool) -> io::Result<Sha256> {
    let stat = binary.metadata()?;
    let mut sha = Sha256::new();
    sha.update(b"rustle-driver-v2\0");
    sha.update(binary.as_os_str().as_encoded_bytes());
    sha.update([0]);
    sha.update(format!(
        "{}:{}:{}:{}:{}",
        stat.dev(),
        stat.ino(),
        stat.size(),
        stat.mtime() as i128 * 1_000_000_000 + stat.mtime_nsec() as i128,
        stat.ctime() as i128 * 1_000_000_000 + stat.ctime_nsec() as i128
    ));
    sha.update(sync_policy()?.as_bytes());
    match env::var_os("RUSTLE_PREWRITE") {
        None => {}
        Some(v) if v == "0" => {}
        Some(v) if v == "1" => sha.update(b"prewrite\0"),
        _ => return Err(io::Error::other("expected RUSTLE_PREWRITE=0 or 1")),
    }
    sha.update(if is_direct { b"direct" } else { b"rattle" });
    Ok(sha)
}

const WATCH_ID: &str = "RUSTLE_WATCH_DRIVER_ID";

fn driver_root(driver: &Path) -> io::Result<&Path> {
    driver
        .parent()
        .and_then(Path::parent)
        .ok_or_else(|| io::Error::other("invalid RUSTLE_DRIVER"))
}

fn sources(driver: &Path) -> io::Result<Vec<PathBuf>> {
    let mut files = fs::read_dir(driver_root(driver)?.join("rustle"))?
        .map(|item| item.map(|e| e.path()))
        .collect::<io::Result<Vec<_>>>()?;
    files.retain(|file| file.as_os_str().as_encoded_bytes().ends_with(b".py"));
    files.sort_unstable_by(|a, b| a.as_os_str().cmp(b.as_os_str()));
    files.insert(0, driver.to_owned());
    Ok(files)
}

// Every compiler and linker runs in a different process. Share the watcher's
// content digest only while its complete input list and file stamps match.
fn source_key(prefix: &Sha256, files: &[PathBuf]) -> io::Result<String> {
    let mut hash = prefix.clone();
    for path in files {
        let info = path.metadata()?;
        if !info.is_file() {
            return Err(io::Error::other("expected a regular driver file"));
        }
        hash.update(path.as_os_str().as_encoded_bytes());
        hash.update([0]);
        hash.update(info.dev().to_le_bytes());
        hash.update(info.ino().to_le_bytes());
        hash.update(info.len().to_le_bytes());
        hash.update(info.ctime().to_le_bytes());
        hash.update(info.ctime_nsec().to_le_bytes());
        hash.update(info.mtime().to_le_bytes());
        hash.update(info.mtime_nsec().to_le_bytes());
    }
    Ok(format!("{:x}", hash.finalize()))
}

fn source_digest(mut prefix: Sha256, files: &[PathBuf]) -> io::Result<String> {
    // Include module names and frame both fields so a rename or moving
    // bytes between adjacent files cannot preserve the old daemon identity.
    let root = driver_root(
        files
            .first()
            .ok_or_else(|| io::Error::other("missing driver"))?,
    )?;
    for file in files {
        let relative = file.strip_prefix(root).map_err(io::Error::other)?;
        let name = relative.as_os_str().as_encoded_bytes();
        let contents = fs::read(file)?;
        prefix.update((name.len() as u64).to_le_bytes());
        prefix.update(name);
        prefix.update((contents.len() as u64).to_le_bytes());
        prefix.update(contents);
    }
    Ok(format!("{:x}", prefix.finalize()))
}

pub fn prepare_watch(cmd: &mut Command) {
    cmd.env_remove(WATCH_ID);
    let lookup = |key: &str| cmd.get_envs().find(|(k, _)| *k == key).and_then(|(_, v)| v);
    if lookup("RUSTLE_MODE") != Some("daemon".as_ref()) {
        return;
    }
    let prepare = || -> io::Result<String> {
        let get = |name| {
            lookup(name)
                .map(Path::new)
                .ok_or_else(|| io::Error::other("missing tool"))
        };
        let files = sources(get("RUSTLE_DRIVER")?)?;
        let prefix = identity_prefix(get("RUSTLE_MIR_ADAPTER")?, true)?;
        let key = source_key(&prefix, &files)?;
        let digest = source_digest(prefix.clone(), &files)?;
        if source_key(&prefix, &files)? != key {
            return Err(io::Error::other("driver changed during startup"));
        }
        Ok(format!("{key}:{digest}"))
    };
    if let Ok(record) = prepare() {
        cmd.env(WATCH_ID, record);
    }
}

fn identity(binary: &Path, driver: &Path) -> io::Result<String> {
    let prefix = identity_prefix(binary, direct())?;
    let files = sources(driver)?;
    if let Ok(record) = env::var(WATCH_ID)
        && let Some((key, digest)) = record.split_once(':')
        && digest.len() == 64
        && digest.bytes().all(|b| b.is_ascii_hexdigit())
        && key == source_key(&prefix, &files)?
    {
        return Ok(digest.to_owned());
    }
    source_digest(prefix, &files)
}

fn connect(driver: &Path) -> io::Result<Channel> {
    let path = env::var_os("RUSTLE_SOCKET")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            env::var_os("XDG_RUNTIME_DIR")
                .map(PathBuf::from)
                .unwrap_or_else(env::temp_dir)
                .join(format!("rustle-{}", getuid().as_raw()))
                .join(if direct() {
                    "rustled-direct.sock"
                } else {
                    "rustled.sock"
                })
        });
    let socket = std::path::absolute(path)?;
    match Channel::connect(&socket) {
        Err(e)
            if matches!(
                e.kind(),
                io::ErrorKind::ConnectionRefused | io::ErrorKind::NotFound
            ) || e.raw_os_error() == Some(rustix::io::Errno::NXIO.raw_os_error()) =>
        {
            let result = Command::new(driver).args(["daemon", "start"]).output()?;
            if !result.status.success() {
                return Err(io::Error::other(format!(
                    "cannot start rustled: {}",
                    String::from_utf8_lossy(&result.stderr)
                )));
            }
            Channel::connect(&socket)
        }
        other => other,
    }
}

fn incremental(
    functions: &BTreeMap<String, String>,
    binary: &Path,
    output: &Path,
) -> io::Result<Value> {
    let start = Instant::now();
    let driver = PathBuf::from(
        env::var_os("RUSTLE_DRIVER").ok_or_else(|| io::Error::other("set RUSTLE_DRIVER"))?,
    )
    .canonicalize()?;
    let id = identity(binary, &driver)?;
    let mut hashes = BTreeMap::new();
    for (name, body) in functions {
        hashes.insert(name, format!("{:x}", Sha256::digest(body.as_bytes())));
    }
    let output = output
        .to_str()
        .ok_or_else(|| io::Error::other("non-UTF8 daemon output path"))?;
    let manifest_ns = start.elapsed().as_nanos();
    let connect_start = Instant::now();
    let mut channel = connect(&driver)?;
    let connect_ns = connect_start.elapsed().as_nanos();
    let begin = Instant::now();
    let reply = channel.exchange(json!({"v":1, "op":"begin","hashes":hashes, "session":id,
             "identity":id, "deps":{}, "output":output,"entry":"entry"}))?;
    let mut delta = BTreeMap::new();
    for key in reply["need"]
        .as_array()
        .ok_or_else(|| io::Error::other("missing daemon request"))?
    {
        let name = key
            .as_str()
            .ok_or_else(|| io::Error::other("invalid daemon request"))?;
        delta.insert(
            name,
            functions
                .get(name)
                .ok_or_else(|| io::Error::other("unexpected daemon request"))?,
        );
    }
    let mut result = channel.exchange(json!({"v":1,"op":"finish","bodies":delta}))?;
    if !result["result"].is_object() {
        return Err(io::Error::other("missing daemon result"));
    }
    let mut stats = result["result"].take();
    let roundtrip_ns = begin.elapsed().as_nanos();
    let accounted = ["compile_ns", "link_ns", "publish_ns"]
        .iter()
        .map(|key| stats[*key].as_u64().unwrap_or(0) as u128)
        .sum();
    stats["direct_mir"] = json!(direct());
    stats["manifest_ns"] = json!(manifest_ns);
    stats["connect_ns"] = json!(connect_ns);
    stats["roundtrip_ns"] = json!(roundtrip_ns);
    // Includes the daemon's decoding and scheduling overhead.
    stats["transport_ns"] = json!(roundtrip_ns.saturating_sub(accounted));
    Ok(stats)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn watch_digest_tracks_resolved_driver_sources() -> io::Result<()> {
        let root = tempfile::tempdir()?;
        let binary = root.path().join("adapter");
        let driver = root.path().join("bin/rustle-driver");
        let modules = root.path().join("rustle");
        fs::create_dir(driver.parent().unwrap())?;
        fs::create_dir(&modules)?;
        fs::write(&driver, "driver")?;
        fs::write(&binary, "adapter")?;
        fs::write(modules.join("b.py"), "beta")?;
        fs::write(modules.join("a.py"), "alpha")?;
        fs::write(modules.join("ignored.txt"), "other")?;
        let mut cmd = Command::new("cargo");
        cmd.env("RUSTLE_MIR_ADAPTER", &binary)
            .env("RUSTLE_DRIVER", &driver)
            .env("RUSTLE_MODE", "daemon");
        prepare_watch(&mut cmd);
        let record = cmd
            .get_envs()
            .find(|(k, _)| *k == WATCH_ID)
            .unwrap()
            .1
            .unwrap()
            .to_str()
            .unwrap();
        let (key, digest) = record.split_once(':').unwrap();
        let prefix = identity_prefix(&binary, true)?;
        let live = || source_key(&prefix, &sources(&driver)?);
        assert_eq!(key, live()?);
        let current = || source_digest(prefix.clone(), &sources(&driver)?);
        assert_eq!(digest, current()?);
        fs::write(modules.join("extra.py"), "new")?;
        assert_ne!(key, live()?);
        fs::remove_file(modules.join("extra.py"))?;
        assert_eq!(key, live()?);
        fs::rename(modules.join("b.py"), modules.join("c.py"))?;
        assert_ne!(digest, current()?);
        fs::rename(modules.join("c.py"), modules.join("b.py"))?;
        assert_eq!(digest, current()?);
        fs::write(modules.join("a.py"), "alphab")?;
        fs::write(modules.join("b.py"), "eta")?;
        assert_ne!(digest, current()?);
        fs::write(modules.join("a.py"), "alpha")?;
        fs::write(modules.join("b.py"), "beta")?;
        fs::write(modules.join(".py"), "")?;
        assert_ne!(digest, current()?);
        fs::remove_file(modules.join(".py"))?;
        assert_eq!(digest, current()?);
        let before_replace = live()?;
        fs::write(modules.join("temp"), "same")?;
        fs::rename(modules.join("temp"), modules.join("b.py"))?;
        assert_ne!(before_replace, live()?);
        assert_ne!(
            live()?,
            source_key(&identity_prefix(&binary, false)?, &sources(&driver)?)?
        );
        cmd.env("RUSTLE_MODE", "oneshot");
        prepare_watch(&mut cmd);
        assert!(
            cmd.get_envs()
                .any(|(key, value)| key == WATCH_ID && value.is_none())
        );
        Ok(())
    }

    #[test]
    fn preserves_optimization_fallback_counts() {
        let stats = o3_report(b"rustle-o3 7 6 1 2 3\n").unwrap();
        assert_eq!(
            stats,
            json!({"offered":7, "optimized":6, "rewrites":1, "fallbacks":2, "retries":3})
        );
        for bad in [
            "",
            "rustle-o3 7 6 1 2",
            "rustle-o3 7 -1 1 2 0",
            "stale 7 6 1 2 0",
            "rustle-o3 7 6 1 2 3 4",
        ] {
            assert!(o3_report(bad.as_bytes()).is_err());
        }
    }
}
