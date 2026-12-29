//! Listen for workspace changes. Cargo still decides which units need rebuilding.
pub(crate) mod profiles;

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

// Cargo tracks these as rustc dep-info inputs, but it must first be
// woken up. They often live under target/ or outside the workspace.
fn profile_flags(flags: &str, separator: char) -> Vec<PathBuf> {
    parse_profiles(&mut flags.split(separator).filter(|arg| !arg.is_empty()))
}

fn parse_profiles<'a>(args: &mut impl Iterator<Item = &'a str>) -> Vec<PathBuf> {
    let mut paths = Vec::new();
    while let Some(arg) = args.next() {
        let value = match super::cranelift::codegen_arg(arg) {
            Some("") => args.next().unwrap_or_default(),
            Some(value) => value,
            None => continue,
        };
        let Some((key, path)) = value.split_once('=') else {
            continue;
        };
        let key = key.replace('_', "-");
        if !path.is_empty() && matches!(key.as_str(), "profile-use" | "profile-sample-use") {
            paths.push(PathBuf::from(path));
        }
    }
    paths
}

pub fn profile_inputs(
    manifest: &Path,
    configs: &[&str],
    workspace: Option<&serde_json::Value>,
) -> Result<Vec<PathBuf>> {
    let variables = [
        ("CARGO_ENCODED_RUSTFLAGS", '\x1f'),
        ("RUSTFLAGS", ' '),
        ("CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS", ' '),
        ("CARGO_BUILD_RUSTFLAGS", ' '),
    ];
    let mut paths = Vec::new();
    for (name, sep) in variables {
        if let Ok(flags) = std::env::var(name) {
            paths = profile_flags(&flags, sep);
            break;
        }
    }
    if paths.iter().any(|p| p.is_relative()) {
        let data;
        let workspace = match workspace {
            Some(value) => value,
            None => {
                data = super::metadata(manifest, configs)?;
                &data
            }
        };
        // Cargo starts rustc in each package, even with --workspace.
        let packages = workspace["packages"].as_array().ok_or("missing packages")?;
        let relative: Vec<_> = paths.iter().filter(|p| p.is_relative()).cloned().collect();
        paths.retain(|p| p.is_absolute());
        for package in packages {
            let file = package["manifest_path"]
                .as_str()
                .ok_or("missing manifest")?;
            let dir = Path::new(file)
                .parent()
                .ok_or("missing package directory")?;
            paths.extend(relative.iter().map(|p| dir.join(p)));
        }
    }
    paths.sort();
    paths.dedup();
    Ok(paths)
}

// Poll only the named inputs. Watching an entire output directory would
// retrigger Cargo on its own writes. Follow symlinks and atomic replacements.
type Stamp = Option<(u64, u64, i64, i64)>;

fn stamp(path: &Path) -> Stamp {
    use std::os::unix::fs::MetadataExt;
    let m = fs::metadata(path).ok()?;
    Some((m.dev(), m.ino(), m.mtime(), m.mtime_nsec()))
}

struct Profiles<'a> {
    paths: &'a [PathBuf],
    stamps: Vec<Stamp>,
    registry: Option<profiles::Registry>,
}

impl<'a> Profiles<'a> {
    fn new(paths: &'a [PathBuf]) -> Self {
        let stamps = paths.iter().map(|p| stamp(p)).collect();
        Self {
            paths,
            stamps,
            registry: None,
        }
    }

    fn reset(&mut self) {
        for (path, old) in self.paths.iter().zip(&mut self.stamps) {
            *old = stamp(path);
        }
        if let Some(registry) = &mut self.registry {
            registry.reset();
        }
    }

    fn tracked(&self) -> bool {
        !self.paths.is_empty()
            || self
                .registry
                .as_ref()
                .is_some_and(profiles::Registry::active)
    }

    fn changed(&mut self) -> bool {
        if let Some(registry) = &mut self.registry
            && registry.changed()
        {
            return true;
        }
        self.paths
            .iter()
            .map(|p| stamp(p))
            .ne(self.stamps.iter().copied())
    }
}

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

fn needs_rescan(fd: &OwnedFd, interactive: bool, profiles: &mut Profiles<'_>) -> Result<bool> {
    // Cargo may have registered the first profile while the build ran.
    if profiles.changed() {
        return Ok(false);
    }
    let timeout = Duration::from_millis(150).try_into()?;
    let mut events = [PollFd::new(fd, PollFlags::IN)];
    loop {
        let wait = profiles.tracked().then_some(&timeout);
        match poll(&mut events, wait) {
            Ok(_) => (),
            Err(rustix::io::Errno::INTR) => continue,
            Err(e) => return Err(e.into()),
        }
        let batch = drain(fd)?;
        if batch == Changes::Empty {
            if profiles.changed() {
                return Ok(false);
            }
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
fn run(cmd: &mut Command, fd: &OwnedFd, target: &Path, profiles: &mut Profiles<'_>) -> Result<()> {
    let mut child = cmd.spawn()?;
    // Poll child completion and source events together. Older kernels or
    // sandbox policies may lack pidfds, so keep a timed fallback for them.
    let pidfd = pidfd_open(Pid::from_child(&child), PidfdFlags::empty()).ok();
    let executable = format!("/proc/{}/exe", child.id());
    let interval = Duration::from_millis(10);
    let timeout = interval.try_into()?;
    let profile_timeout = Duration::from_millis(150).try_into()?;
    let mut wait = if pidfd.is_none() {
        Some(&timeout)
    } else {
        (profiles.tracked() || profiles.registry.is_some()).then_some(&profile_timeout)
    };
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
            changed = match poll(&mut events, wait) {
                Ok(0) => {
                    // Check for exec before reading the final compiler records.
                    // Sleep on the fds when the application has no profile inputs.
                    let idle = pidfd.is_some()
                        && !profiles.tracked()
                        && fs::read_link(&executable).is_ok_and(|p| p.starts_with(target));
                    let changed = profiles.changed();
                    if idle && !profiles.tracked() {
                        wait = None;
                    }
                    changed
                }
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
    inputs: &[PathBuf],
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
    let mut profiles = Profiles::new(inputs);
    profiles.registry = profiles::Registry::new(cmd);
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
            profiles.reset();
            if let Some(target) = rerun {
                run(
                    cmd,
                    &fd,
                    &target.canonicalize().unwrap_or_else(|_| target.to_owned()),
                    &mut profiles,
                )?;
            } else if retest {
                let status = cmd.status()?;
                eprintln!("rustle: cargo test {status}, waiting for edits");
            } else if !cmd.status()?.success() {
                eprintln!("rustle: build failed, waiting for edits");
            }
            if needs_rescan(&fd, rerun.is_some() || retest, &mut profiles)? {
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
    fn profile_changes_wake_an_excluded_target() -> io::Result<()> {
        let flags = "-C\x1fprofile_sample_use=target/sample input\x1f-Cprofile-use=flat";
        let paths = profile_flags(flags, '\x1f');
        assert_eq!(paths[0], Path::new("target/sample input"));
        assert_eq!(paths[1], Path::new("flat"));

        let dir = tempfile::tempdir()?;
        let target = dir.path().join("target");
        fs::create_dir(&target)?;
        let tracked = [dir.path().join(&paths[0])];
        let profile = &tracked[0];
        let fd = subscribe(dir.path(), &[])?;
        let mut absent = Profiles::new(&tracked);
        fs::write(profile, "first")?;
        assert!(absent.changed());
        let mut present = Profiles::new(&tracked);
        let temp = target.join("output");
        fs::write(&temp, "other")?;
        assert!(!present.changed());
        fs::rename(&temp, profile)?;
        assert!(present.changed());
        let mut updated = Profiles::new(&tracked);
        fs::remove_file(profile)?;
        assert!(updated.changed());
        assert_eq!(drain(&fd)?, Changes::Empty);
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
