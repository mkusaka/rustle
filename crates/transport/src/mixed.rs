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
    let mut reply = c.exchange(json!({"v":1,"op":"leaves","identity":id,"hashes":hashes}))?;
    let need: Vec<usize> = serde_json::from_value(reply["need"].take())?;
    let mut delta = Vec::new();
    for &i in &need {
        delta.push(
            *words
                .get(i)
                .ok_or_else(|| io::Error::other("unknown leaf"))?,
        );
    }
    let result = c.exchange(json!({"v":1,"op":"finish","bodies":delta,"hex":true}))?;
    let bytes = decode_leaves(result)?;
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
        // Older daemons publish entirely during the link request.
        if result.get("prepared_bytes").is_none() {
            result["prepared_bytes"] = json!(0);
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

// Avoid a JSON number and a serde_json::Value allocation for each byte.
// An older daemon ignores the request flag and returns integer arrays.
fn decode_leaves(mut reply: Value) -> io::Result<Vec<Vec<u8>>> {
    let Some(encoded) = reply.get("code_hex") else {
        return Ok(serde_json::from_value(reply["code"].take())?);
    };
    let invalid = || io::Error::other("invalid Quick code");
    encoded
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .map(|leaf| {
            let text = leaf.as_str().ok_or_else(invalid)?;
            let (pairs, tail) = text.as_bytes().as_chunks::<2>();
            if !tail.is_empty() {
                return Err(invalid());
            }
            pairs
                .iter()
                .map(|&[a, b]| {
                    let digit = |byte: u8| (byte as char).to_digit(16).ok_or_else(invalid);
                    Ok((digit(a)? * 16 + digit(b)?) as u8)
                })
                .collect()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compact_and_legacy_quick_code() {
        let expected = vec![vec![0, 16, 255], vec![]];
        assert_eq!(
            decode_leaves(json!({"code_hex":["0010ff", ""]})).unwrap(),
            expected
        );
        assert_eq!(
            decode_leaves(json!({"code":[[0,16,255], []]})).unwrap(),
            expected
        );
        for bad in [
            json!(0),
            json!(["f"]),
            json!(["gg"]),
            json!([3]),
            json!(["é"]),
        ] {
            assert!(decode_leaves(json!({"code_hex":bad})).is_err());
        }
    }
}
