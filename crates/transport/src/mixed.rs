//! Hosted builds use the direct daemon for Quick bodies and final ELF snapshots.
//! The real linker always runs locally on a cache miss.
use super::{Channel, Digest, Sha256, connect, identity};
use serde_json::{Value, json};
use std::{env, fs, io, os::unix::process::CommandExt, path::PathBuf, process::Command};

fn channel() -> io::Result<(Channel, String)> {
    let path = |var| {
        env::var_os(var)
            .map(PathBuf::from)
            .ok_or_else(|| io::Error::other("missing Rustle tool"))?
            .canonicalize()
    };
    let driver = path("RUSTLE_DRIVER")?;
    let id = identity(&path("RUSTLE_MIR_ADAPTER")?, &driver)?;
    Ok((connect(&driver)?, id))
}

pub fn leaves(words: &[&[u32]]) -> io::Result<Vec<Vec<u8>>> {
    let (mut c, id) = channel()?;
    let hashes: Vec<_> = words
        .iter()
        .map(|body| {
            let mut sha = Sha256::new();
            for x in *body {
                sha.update(x.to_le_bytes());
            }
            format!("{:x}", sha.finalize())
        })
        .collect();
    let reply = c.exchange(json!({"v":1,"op":"leaves","identity":id,"hashes":hashes}))?;
    let need: Vec<usize> = serde_json::from_value(reply["need"].clone())?;
    let mut delta = Vec::new();
    for &i in &need {
        delta.push(
            *words
                .get(i)
                .ok_or_else(|| io::Error::other("unknown leaf"))?,
        );
    }
    let result = c.exchange(json!({"v":1,"op":"finish","bodies":delta}))?;
    let bytes: Vec<Vec<u8>> = serde_json::from_value(result["code"].clone())?;
    if bytes.len() != words.len() {
        return Err(io::Error::other("wrong leaf count"));
    }
    if env::var("RUSTLE_TRACE").as_deref() == Ok("1") {
        eprintln!(
            "rustle-leaves: {}",
            json!({"sent":delta.len(),"reused":words.len()-delta.len()})
        );
    }
    Ok(bytes)
}

fn trace(event: &Value) {
    use std::io::Write;
    if let Some(path) = env::var_os("RUSTLE_LINK_TRACE")
        && let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(path)
    {
        let _ = writeln!(f, "{event}");
    }
}

fn link() -> io::Result<()> {
    let started = (env::var("RUSTLE_TIMINGS").as_deref() == Ok("1")).then(std::time::Instant::now);
    let compiler = if env::var("RUSTLE_ENGINE").as_deref() == Ok("cranelift") {
        "gcc"
    } else {
        "cc"
    };
    let mut cc = Command::new(compiler);
    cc.args(env::args_os().skip(1))
        .env_remove("RUSTLE_MIXED_LINK");
    let args: Result<Vec<_>, _> = env::args_os().skip(1).map(|s| s.into_string()).collect();
    let Ok(args) = args else {
        return Err(cc.exec());
    };
    if !args
        .iter()
        .any(|x| x.contains(".rustle_quick.") || (x.ends_with(".rlib") && !x.contains("/rustlib/")))
        || !super::direct()
    {
        return Err(cc.exec());
    }
    let cwd = env::current_dir()?;
    let Some(cwd) = cwd.to_str() else {
        return Err(cc.exec());
    };
    let Ok((mut c, id)) = channel() else {
        return Err(cc.exec());
    };
    let tracked = [
        "PATH",
        "LIBRARY_PATH",
        "LD_LIBRARY_PATH",
        "GCC_EXEC_PREFIX",
        "COMPILER_PATH",
        "LD_RUN_PATH",
        "SOURCE_DATE_EPOCH",
    ];
    let mut unsafe_env = [
        "LD_PRELOAD",
        "LD_AUDIT",
        "LDEMULATION",
        "GNUTARGET",
        "COLLECT_GCC_OPTIONS",
        "GCC_COMPARE_DEBUG",
        "GCC_SPECS",
        "LD_RUN_PATH",
    ]
    .iter()
    .any(|k| env::var_os(k).is_some());
    let values = tracked.map(|key| match env::var(key) {
        Ok(value) => Some(value),
        Err(env::VarError::NotPresent) => None,
        Err(env::VarError::NotUnicode(_)) => {
            unsafe_env = true;
            None
        }
    });
    let request = json!({"v":1,"op":"mixed","unsafe_env":unsafe_env,"compiler":compiler,"identity":id,"args":args,"cwd":cwd,
        "env":values});
    let prepared = started.map(|start| start.elapsed());
    let mut result = match c.exchange(request) {
        Ok(value) => value,
        Err(_) => {
            drop(c);
            return Err(cc.exec());
        }
    };
    if result["hit"] == true {
        if let (Some(start), Some(setup)) = (started, prepared) {
            // rustc captures a successful linker's stderr. Send these nested
            // intervals via the existing link trace without exposing paths.
            let exchange = start.elapsed() - setup;
            result["link_setup_ns"] = json!(setup.as_nanos());
            result["link_exchange_ns"] = json!(exchange.as_nanos());
        }
        trace(&result);
        return Ok(());
    }
    if result["record"] != true {
        drop(c);
        trace(&result);
        return Err(cc.exec());
    }
    // The cached executable is patched later. Avoid a stale build ID.
    let depfile = tempfile::NamedTempFile::new()?;
    if !cc
        .arg("-Wl,--build-id=none")
        .arg("-Xlinker")
        .arg("--dependency-file")
        .arg("-Xlinker")
        .arg(depfile.path())
        .status()?
        .success()
    {
        if compiler == "gcc" {
            // Older versions of GNU ld may lack --dependency-file.
            drop(c);
            return Err(Command::new(compiler)
                .args(env::args_os().skip(1))
                .env_remove("RUSTLE_MIXED_LINK")
                .exec());
        }
        return Err(io::Error::other("cc failed"));
    }
    if let Ok(event) = c.exchange(
        json!({"v":1,"op":"linked","deps":fs::read_to_string(depfile.path()).unwrap_or_default()}),
    ) {
        trace(&event);
    }
    Ok(())
}

pub fn dispatch() -> Option<io::Result<()>> {
    (env::var("RUSTLE_MIXED_LINK").as_deref() == Ok("1")).then(link)
}
