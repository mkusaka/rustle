//! Listen for workspace changes. Cargo still decides which units need rebuilding.
use super::Result;
use rustix::{
    event::{PollFd, PollFlags, poll},
    fd::OwnedFd,
    fs::inotify::{self, CreateFlags, ReadFlags, WatchFlags},
    process::{Pid, PidfdFlags, pidfd_open},
};
use std::{
    fs, io,
    mem::MaybeUninit,
    os::unix::process::CommandExt,
    path::{Path, PathBuf},
    process::Command,
    thread,
    time::Duration,
};

fn subscribe(root: &Path, exclude: &[PathBuf]) -> io::Result<OwnedFd> {
    let fd = inotify::init(CreateFlags::CLOEXEC | CreateFlags::NONBLOCK)?;
    let mut pending = vec![root.to_owned()];
    while let Some(dir) = pending.pop() {
        let flags = WatchFlags::CLOSE_WRITE
            | WatchFlags::MOVE
            | WatchFlags::CREATE
            | WatchFlags::DELETE
            | WatchFlags::DELETE_SELF
            | WatchFlags::MOVE_SELF
            | WatchFlags::ONLYDIR
            | WatchFlags::DONT_FOLLOW;
        if let Err(e) = inotify::add_watch(&fd, &dir, flags) {
            if e == rustix::io::Errno::NOENT && dir != root {
                continue;
            }
            return Err(e.into());
        }
        for item in fs::read_dir(dir)? {
            let item = item?;
            if item.file_type()?.is_dir()
                && item.file_name() != ".git"
                && item.file_name() != "target"
                && !exclude.contains(&item.path())
            {
                pending.push(item.path());
            }
        }
    }
    Ok(fd)
}

#[derive(Debug, PartialEq, Eq)]
enum Changes {
    Empty,
    SingleWrite,
    Files,
    Rescan,
}

// Directory watches survive file replacement, including editor rename saves.
// Bound the drain so a continuous stream of writes cannot starve Cargo.
fn drain(fd: &OwnedFd) -> io::Result<Changes> {
    let mut buf = [MaybeUninit::uninit(); 4096];
    let mut reader = inotify::Reader::new(fd, &mut buf);
    let mut batch = Changes::Empty;
    for _ in 0..1024 {
        let flags = match reader.next() {
            Ok(event) => event.events(),
            Err(rustix::io::Errno::AGAIN) => return Ok(batch),
            Err(rustix::io::Errno::INTR) => continue,
            Err(e) => return Err(e.into()),
        };
        // ISDIR, self events, a lost watch or queue overflow invalidate
        // our directory set. Rebuild it before the next Cargo invocation.
        let files = ReadFlags::CLOSE_WRITE
            | ReadFlags::CREATE
            | ReadFlags::DELETE
            | ReadFlags::MOVED_FROM
            | ReadFlags::MOVED_TO;
        if !files.contains(flags) {
            return Ok(Changes::Rescan);
        }
        batch = if batch == Changes::Empty && flags == ReadFlags::CLOSE_WRITE {
            Changes::SingleWrite
        } else {
            Changes::Files
        };
    }
    Ok(Changes::Rescan)
}

fn needs_rescan(fd: &OwnedFd, interactive: bool) -> io::Result<bool> {
    let mut events = [PollFd::new(fd, PollFlags::IN)];
    loop {
        match poll(&mut events, None) {
            Ok(_) => (),
            Err(rustix::io::Errno::INTR) => continue,
            Err(e) => return Err(e.into()),
        }
        let batch = drain(fd)?;
        if batch == Changes::Empty {
            continue;
        }
        // One completed write is ready immediately. Leave later edits
        // queued on this same descriptor throughout the next build.
        if interactive && batch == Changes::SingleWrite {
            return Ok(false);
        }
        thread::sleep(Duration::from_millis(if interactive { 2 } else { 15 }));
        return Ok(batch == Changes::Rescan || drain(fd)? == Changes::Rescan);
    }
}

// Cargo run execs the selected binary on Linux. Keep Cargo in charge of
// selecting a fresh target and forwarding arguments, stdio and runner config.
// Never interrupt a compiler mid-build. If an edit arrives, only stop a child
// once Cargo has replaced itself with the application under our target dir.
fn run(cmd: &mut Command, fd: &OwnedFd, target: &Path) -> Result<()> {
    let mut child = cmd.spawn()?;
    // Poll child completion and source events together. Older kernels or
    // sandbox policies may lack pidfds, so keep a timed fallback for them.
    let pidfd = pidfd_open(Pid::from_child(&child), PidfdFlags::empty()).ok();
    let executable = format!("/proc/{}/exe", child.id());
    let interval = Duration::from_millis(10);
    let timeout = interval.try_into()?;
    let mut changed = false;
    loop {
        if let Some(status) = child.try_wait()? {
            eprintln!("rustle: cargo run {status}, waiting for edits");
            return Ok(());
        }
        if changed {
            if fs::read_link(&executable).is_ok_and(|path| path.starts_with(target)) {
                child.kill()?;
                child.wait()?;
                eprintln!("rustle: stopped previous program");
                return Ok(());
            }
            thread::sleep(interval);
        } else {
            let mut events = vec![PollFd::new(fd, PollFlags::IN)];
            if let Some(handle) = &pidfd {
                events.push(PollFd::new(handle, PollFlags::IN));
            }
            changed = match poll(&mut events, pidfd.is_none().then_some(&timeout)) {
                Ok(_) => events[0].revents().contains(PollFlags::IN),
                Err(rustix::io::Errno::INTR) => false,
                Err(err) => return Err(err.into()),
            };
        }
    }
}

pub fn build(
    cmd: &mut Command,
    root: &Path,
    exclude: &[PathBuf],
    configs: &[&str],
    rerun: Option<&Path>,
    retest: bool,
) -> Result<()> {
    if rerun.is_some() || retest {
        // SAFETY: Only the Linux prctl syscall runs between fork and exec.
        // Terminal Ctrl-C already reaches the child via the process group.
        // Also stop it if a supervisor terminates just the watcher.
        unsafe {
            cmd.pre_exec(|| {
                rustix::process::set_parent_process_death_signal(Some(
                    rustix::process::Signal::TERM,
                ))?;
                Ok(())
            });
        }
    }
    loop {
        // Subscribe before building so writes during a build stay queued.
        let fd = match subscribe(root, exclude) {
            Ok(fd) => fd,
            Err(err) => {
                eprintln!("rustle: workspace events unavailable ({err}), falling back to polling");
                return Ok(());
            }
        };
        loop {
            // A config filename may have appeared since the last build.
            crate::inline_config::validate(configs)?;
            if let Some(target) = rerun {
                run(
                    cmd,
                    &fd,
                    &target.canonicalize().unwrap_or_else(|_| target.to_owned()),
                )?;
            } else if retest {
                let status = cmd.status()?;
                eprintln!("rustle: cargo test {status}, waiting for edits");
            } else if !cmd.status()?.success() {
                eprintln!("rustle: build failed, waiting for edits");
            }
            if needs_rescan(&fd, rerun.is_some() || retest)? {
                break;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn file_saves_keep_the_watch_and_consume_the_batch() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("main.rs");
        let temp = dir.path().join("edit.tmp");
        fs::write(&path, "first")?;
        let fd = subscribe(dir.path(), &[])?;
        fs::write(&path, "second")?;
        assert_eq!(drain(&fd)?, Changes::SingleWrite);
        fs::write(&temp, "third")?;
        fs::rename(&temp, &path)?;
        assert_eq!(drain(&fd)?, Changes::Files);
        assert_eq!(drain(&fd)?, Changes::Empty);
        fs::write(&path, "fourth")?;
        assert_eq!(drain(&fd)?, Changes::SingleWrite);
        Ok(())
    }

    #[test]
    fn directory_changes_force_a_rescan_even_after_a_write() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("main.rs");
        fs::write(&path, "first")?;
        let fd = subscribe(dir.path(), &[])?;
        fs::write(&path, "second")?;
        fs::create_dir(dir.path().join("src"))?;
        assert_eq!(drain(&fd)?, Changes::Rescan);
        Ok(())
    }
}
