//! A watcher owns one preloaded rustc_driver process. Cargo still chooses
//! which units are stale, and ordinary rustc handles dependencies and probes.
use super::{Result, var};
use rustix::fs::{CWD, Mode, mkfifoat};
use std::{
    collections::BTreeMap,
    env, fs,
    io::{self, BufRead, Write},
    os::unix::{fs::PermissionsExt, process::CommandExt},
    path::Path,
    process::{Child, Command, Stdio},
};
const ENDPOINT: &str = "RUSTLE_RESIDENT_ENDPOINT";
pub struct Worker {
    child: Child,
    _dir: tempfile::TempDir,
}

impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

pub fn start(cmd: &mut Command, libs: &std::ffi::OsStr, out: &Path) -> Result<Worker> {
    let exe = env::current_exe()?.with_file_name("rustle-rustc");
    if !exe.is_file() {
        return Err("build crates/cli with --features resident first".into());
    }
    let dir = tempfile::Builder::new()
        .prefix("rustle-watch-")
        .permissions(fs::Permissions::from_mode(0o700))
        .tempdir_in(out)?;
    let endpoint = dir.path().canonicalize()?.join("requests");
    mkfifoat(CWD, &endpoint, Mode::RUSR | Mode::WUSR)?;
    let mut helper = Command::new(exe);
    helper
        .current_dir(dir.path())
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .env("LD_LIBRARY_PATH", libs);
    // SAFETY: Only prctl runs in this callback.
    unsafe {
        helper.pre_exec(|| {
            rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::TERM))?;
            Ok(())
        });
    }
    let mut worker = Worker {
        child: helper.spawn()?,
        _dir: dir,
    };
    let mut ready = String::new();
    io::BufReader::new(worker.child.stdout.take().unwrap()).read_line(&mut ready)?;
    if ready != "ready\n" {
        return Err("rustc worker startup failed".into());
    }
    rustle_transport::prepare_watch(cmd);
    cmd.env(ENDPOINT, endpoint);
    Ok(worker)
}

fn request(cmd: &Command) -> Option<serde_json::Value> {
    let mut vars: BTreeMap<_, _> = env::vars_os().collect();
    for (key, value) in cmd.get_envs() {
        if let Some(v) = value {
            vars.insert(key.to_owned(), v.to_owned());
        } else {
            vars.remove(key);
        }
    }
    // File descriptors from Cargo's jobserver only exist in the wrapper.
    // Do not pass their numbers to a different process.
    vars.remove(std::ffi::OsStr::new(ENDPOINT));
    let mut strings = Vec::new();
    for (key, value) in vars {
        let (k, v) = (key.into_string().ok()?, value.into_string().ok()?);
        if matches!(k.as_str(), "CARGO_MAKEFLAGS" | "MAKEFLAGS" | "MFLAGS")
            && v.contains("--jobserver")
        {
            continue;
        }
        strings.push((k, v));
    }
    let compiler = Path::new(cmd.get_program());
    let mut args = vec![compiler.to_str()?.to_owned()];
    for arg in cmd.get_args() {
        let value = arg.to_str()?;
        if value == "-" || (value.starts_with("--sysroot") && var("RUSTLE_ENGINE") != "cranelift") {
            return None;
        }
        args.push(value.to_owned());
    }
    // The Cranelift wrapper has already validated the producer manifest and
    // appended the paired sysroot. A second --sysroot would shadow it.
    if !args.iter().any(|arg| arg == "--sysroot") {
        args.push(format!(
            "--sysroot={}",
            compiler.parent()?.parent()?.to_str()?
        ));
    }
    Some(
        serde_json::json!({"text_output":true,"args":args,"env":strings,"cwd":env::current_dir().ok()?.to_str()?}),
    )
}

fn output(bytes: serde_json::Value) -> serde_json::Result<Vec<u8>> {
    match bytes {
        serde_json::Value::String(text) => Ok(text.into_bytes()),
        legacy => serde_json::from_value(legacy),
    }
}

pub fn compile(cmd: &Command) -> Result<()> {
    let Some(path) = env::var_os(ENDPOINT) else {
        return Ok(());
    };
    if env::var_os("CARGO_PRIMARY_PACKAGE").is_none() {
        return Ok(());
    }
    let Some(req) = request(cmd) else {
        return Ok(());
    };
    let Ok(mut channel) = rustle_transport::Channel::connect(Path::new(&path)) else {
        // No compiler request was sent. Never retry after an ambiguous reply.
        eprintln!("rustle: resident compiler unavailable, launching rustc");
        return Ok(());
    };
    let mut reply = channel.exchange(req)?;
    let stdout = output(reply["stdout"].take())?;
    let stderr = output(reply["stderr"].take())?;
    io::stdout().write_all(&stdout)?;
    io::stdout().flush()?;
    io::stderr().write_all(&stderr)?;
    let status = reply["code"]
        .as_u64()
        .filter(|&code| code <= 255)
        .ok_or("invalid rustc status")? as i32;
    if var("RUSTLE_TRACE") == "1" {
        eprintln!("rustle: resident compiler status {status}");
    }
    drop(channel);
    std::process::exit(status)
}

#[cfg(test)]
mod tests {
    #[test]
    fn preserves_text_and_binary_diagnostics() {
        use serde_json::json;
        assert_eq!(super::output(json!("修正\n")).unwrap(), "修正\n".as_bytes());
        assert_eq!(super::output(json!([0, 255, 10])).unwrap(), [0, 255, 10]);
        assert!(super::output(json!([256])).is_err());
    }
}
