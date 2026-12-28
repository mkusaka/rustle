//! Preload the pinned compiler once. Never run compiler code in the listener.
#![feature(rustc_private)]
extern crate rustc_driver;

use rustix::fs::OFlags;
use rustle_transport::Pipe;
use serde_json::{Value, json};
use std::{
    env,
    fs::{File, OpenOptions},
    io::{self, BufRead, BufReader, Read, Seek, Write},
    os::unix::{io::AsRawFd, process::ExitStatusExt},
    path::Path,
    process::{ExitCode, ExitStatus},
};

// A separate address space for every compilation, including the environment,
// working directory, proc macros, rustc globals and panic/exit paths.
fn compile(mut request: Value, out: File, err: File) -> io::Result<ExitCode> {
    let args: Vec<String> = serde_json::from_value(request["args"].take())?;
    let vars: Vec<(String, String)> = serde_json::from_value(request["env"].take())?;
    env::set_current_dir(
        request["cwd"]
            .as_str()
            .ok_or_else(|| io::Error::other("missing cwd"))?,
    )?;
    // SAFETY: Only this thread exists. The descriptors stay open through dup2.
    unsafe {
        if libc::dup2(out.as_raw_fd(), 1) < 0 || libc::dup2(err.as_raw_fd(), 2) < 0 {
            return Err(io::Error::last_os_error());
        }
        for (k, _) in env::vars_os() {
            env::remove_var(k);
        }
        for (k, v) in vars {
            env::set_var(k, v);
        }
    }
    rustc_driver::install_ice_hook(rustc_driver::DEFAULT_BUG_REPORT_URL, |_| ());
    Ok(rustc_driver::catch_with_exit_code(|| {
        rustc_driver::compiler_entrypoint(&args, &mut rustc_driver::TimePassesCallbacks::default())
    }))
}

fn respond(dir: &Path) -> io::Result<Option<ExitCode>> {
    let mut reply = Pipe::open(&dir.join("out"), OFlags::WRONLY)?;
    let mut source = Pipe::open(&dir.join("in"), OFlags::RDONLY)?;
    let mut size = [0; 4];
    source.read_exact(&mut size)?;
    let n = u32::from_be_bytes(size) as usize;
    if n > 64 << 20 {
        return Err(io::Error::other("oversized compiler request"));
    }
    let mut packet = vec![0; n];
    source.read_exact(&mut packet)?;
    let request: Value = serde_json::from_slice(&packet)?;
    let text_output = request["text_output"] == true;
    let mut out = tempfile::tempfile_in(dir)?;
    let mut err = tempfile::tempfile_in(dir)?;
    let listener = std::process::id();
    // SAFETY: The listener is single threaded, before any compiler or user
    // initialization. Only the child enters rustc and always exits afterwards.
    let pid = unsafe { libc::fork() };
    if pid < 0 {
        return Err(io::Error::last_os_error());
    }
    if pid == 0 {
        // Linux clears the parent-death signal across fork. Re-arm it and
        // close the race where the listener exits before prctl succeeds.
        if rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))
            .is_err()
            || rustix::process::getppid()
                .is_none_or(|p| p.as_raw_nonzero().get() as u32 != listener)
        {
            return Ok(Some(ExitCode::FAILURE));
        }
        drop(reply);
        drop(source);
        return Ok(Some(compile(request, out, err).unwrap_or_else(|_| {
            eprintln!("rustle: cannot initialize compiler child");
            ExitCode::FAILURE
        })));
    }
    let mut status = 0;
    // SAFETY: Wait for exactly our child and write its status into a valid i32.
    while unsafe { libc::waitpid(pid, &mut status, 0) } < 0 {
        let error = io::Error::last_os_error();
        if error.kind() != io::ErrorKind::Interrupted {
            return Err(error);
        }
    }
    let status = ExitStatus::from_raw(status);
    // Preserve arbitrary diagnostic bytes. Bound the combined JSON frame
    // including worst-case expansion of byte arrays and its status fields.
    let bytes = if out.metadata()?.len().saturating_add(err.metadata()?.len()) >= 16 << 20 {
        serde_json::to_vec(&json!({"v":1,"error":"resident compiler output exceeds 16 MiB"}))?
    } else {
        let read = |f: &mut File| -> io::Result<Vec<u8>> {
            f.rewind()?;
            let mut data = Vec::new();
            f.take(16 << 20).read_to_end(&mut data)?;
            Ok(data)
        };
        // Serialize directly into the frame. A JSON Value per output byte
        // would allocate hundreds of MiB for large diagnostics.
        let mut frame = format!(r#"{{"v":1,"code":{}"#, status.code().unwrap_or(101)).into_bytes();
        for (name, file) in [("stdout", &mut out), ("stderr", &mut err)] {
            write!(frame, r#","{name}":"#)?;
            let data = read(file)?;
            if text_output
                && let Ok(text) = std::str::from_utf8(&data)
                && !text
                    .bytes()
                    .any(|b| b < 0x20 && !matches!(b, b'\n' | b'\r' | b'\t'))
            {
                serde_json::to_writer(&mut frame, text)?;
            } else {
                serde_json::to_writer(&mut frame, &data)?;
            }
        }
        frame.push(b'}');
        frame
    };
    if bytes.len() > 64 << 20 {
        return Err(io::Error::other("oversized compiler response"));
    }
    reply.write_all(&(bytes.len() as u32).to_be_bytes())?;
    reply.write_all(&bytes)?;
    Ok(None)
}

fn main() -> io::Result<ExitCode> {
    let root = env::current_dir()?;
    let input = OpenOptions::new().read(true).write(true).open("requests")?;
    println!("ready");
    io::stdout().flush()?;
    for line in BufReader::new(input).lines() {
        let name = line?;
        if name.starts_with("rustle-")
            && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
        {
            match respond(&root.join(name)) {
                Ok(Some(code)) => return Ok(code),
                Ok(None) => {}
                Err(e) => eprintln!("rustle: resident request failed: {e}"),
            }
        }
    }
    Ok(ExitCode::SUCCESS)
}
