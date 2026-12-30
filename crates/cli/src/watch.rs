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

pub(super) fn parse_profiles<'a>(args: &mut impl Iterator<Item = &'a str>) -> Vec<PathBuf> {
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

fn profile_env<'a>(
    targets: impl IntoIterator<Item = &'a str>,
    get: impl Fn(&str) -> Option<String>,
) -> Vec<PathBuf> {
    for (name, sep) in [("CARGO_ENCODED_RUSTFLAGS", '\x1f'), ("RUSTFLAGS", ' ')] {
        if let Some(flags) = get(name) {
            return profile_flags(&flags, sep);
        }
    }
    let mut paths = Vec::new();
    for target in targets {
        let key = target.replace('-', "_").to_ascii_uppercase();
        if let Some(flags) =
            get(&format!("CARGO_TARGET_{key}_RUSTFLAGS")).or_else(|| get("CARGO_BUILD_RUSTFLAGS"))
        {
            paths.extend(profile_flags(&flags, ' '));
        }
    }
    paths
}

pub fn profile_inputs<'a>(
    workspace: &serde_json::Value,
    targets: impl IntoIterator<Item = &'a str>,
) -> Result<Vec<PathBuf>> {
    let mut paths = profile_env(targets, |name| std::env::var(name).ok());
    if paths.iter().any(|p| p.is_relative()) {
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

// Cargo metadata --no-deps gives us the workspace's direct path dependencies.
// Follow explicit local paths in their manifests without resolving registries
// or running another Cargo command for every package.
fn local_paths(table: &toml::Table, dir: &Path, pending: &mut Vec<PathBuf>) -> bool {
    let mut inherited = false;
    for key in ["dependencies", "build-dependencies", "build_dependencies"] {
        if let Some(deps) = table.get(key).and_then(toml::Value::as_table) {
            for dep in deps.values() {
                if let Some(path) = dep.get("path").and_then(toml::Value::as_str) {
                    pending.push(dir.join(path));
                } else if dep.get("workspace").and_then(toml::Value::as_bool) == Some(true) {
                    inherited = true;
                }
            }
        }
    }
    inherited
}

fn record_manifest(files: &mut ConfigFiles, manifest: &Path) {
    files.record(manifest);
    if manifest.is_symlink()
        && let Ok(target) = manifest.canonicalize()
    {
        files.record(&target);
    }
}

// metadata --no-deps reports the declared dependency, not its replacement.
// Parse only explicit paths. Cargo remains responsible for selecting versions.
fn local_overrides(root: &Path, configs: &[&str], files: &ConfigFiles) -> Vec<PathBuf> {
    fn read(path: &Path) -> Option<toml::Table> {
        if !path.is_file() {
            return None;
        }
        toml::from_str(&fs::read_to_string(path).ok()?).ok()
    }
    fn add(table: &toml::Table, base: &Path, manifest: bool, paths: &mut Vec<PathBuf>) {
        let mut replacements = |section: &toml::Table| {
            for dep in section.values() {
                if let Some(path) = dep.get("path").and_then(toml::Value::as_str)
                    && !path.is_empty()
                {
                    paths.push(base.join(path));
                }
            }
        };
        if let Some(patches) = table.get("patch").and_then(toml::Value::as_table) {
            for section in patches.values().filter_map(toml::Value::as_table) {
                replacements(section);
            }
        }
        if manifest {
            if let Some(section) = table.get("replace").and_then(toml::Value::as_table) {
                replacements(section);
            }
        } else if let Some(items) = table.get("paths").and_then(toml::Value::as_array) {
            for path in items.iter().filter_map(toml::Value::as_str) {
                if !path.is_empty() {
                    paths.push(base.join(path));
                }
            }
        }
    }

    let mut paths = Vec::new();
    if let Some(table) = read(&root.join("Cargo.toml")) {
        add(&table, root, true, &mut paths);
    }
    for (file, _) in &files.0 {
        if let Some(base) = file.parent().and_then(Path::parent)
            && let Some(table) = read(file)
        {
            add(&table, base, false, &mut paths);
        }
    }
    for text in configs {
        if let Ok(table) = toml::from_str::<toml::Table>(text) {
            add(&table, Path::new("."), false, &mut paths);
        }
    }
    paths
}

pub fn dependency_sources(
    data: &serde_json::Value,
    root: &Path,
    configs: &[&str],
    inputs: &mut Vec<PathBuf>,
    files: &mut ConfigFiles,
    mut resolve: impl FnMut(&Path) -> Option<serde_json::Value>,
) -> Vec<PathBuf> {
    let mut inherited_paths = std::collections::BTreeMap::new();
    let mut sources = std::collections::BTreeSet::new();
    let mut pending = local_overrides(root, configs, files);
    for package in data["packages"].as_array().into_iter().flatten() {
        for dep in package["dependencies"].as_array().into_iter().flatten() {
            if let Some(path) = dep["path"].as_str() {
                pending.push(PathBuf::from(path));
            }
        }
    }
    while let Some(path) = pending.pop() {
        let Ok(dir) = fs::canonicalize(path) else {
            continue;
        };
        if dir.starts_with(root) || root.starts_with(&dir) || !dir.join("Cargo.toml").is_file() {
            continue;
        }
        let src = dir.join("src");
        // Canonical package directories bound traversal even with cycles,
        // aliases and shared transitive dependencies.
        if !sources.insert(src.clone()) {
            continue;
        }
        // Refresh the plan when Cargo.toml changes the source locations.
        let manifest = dir.join("Cargo.toml");
        record_manifest(files, &manifest);
        inputs.extend([dir.join("build.rs"), src]);
        let Some(table) = fs::read_to_string(&manifest)
            .ok()
            .and_then(|text| toml::from_str::<toml::Table>(&text).ok())
        else {
            continue;
        };
        let mut inherited = local_paths(&table, &dir, &mut pending);
        if let Some(targets) = table.get("target").and_then(toml::Value::as_table) {
            for section in targets.values().filter_map(toml::Value::as_table) {
                inherited |= local_paths(section, &dir, &mut pending);
            }
        }
        if inherited {
            // Cargo resolves workspace=true and package renames. Cache sibling
            // paths from the same --no-deps query, but subscribe to a package
            // only when an actual path dependency leads to it.
            if !inherited_paths.contains_key(&manifest)
                && let Some(workspace) = resolve(&manifest)
            {
                if let Some(root) = workspace["workspace_root"].as_str() {
                    record_manifest(files, &Path::new(root).join("Cargo.toml"));
                }
                for package in workspace["packages"].as_array().into_iter().flatten() {
                    let Some(path) = package["manifest_path"].as_str() else {
                        continue;
                    };
                    let paths: Vec<_> = package["dependencies"]
                        .as_array()
                        .into_iter()
                        .flatten()
                        .filter(|dep| dep["kind"] != "dev")
                        .filter_map(|dep| dep["path"].as_str().map(PathBuf::from))
                        .collect();
                    inherited_paths.insert(PathBuf::from(path), paths);
                }
            }
            if let Some(paths) = inherited_paths.get(&manifest) {
                pending.extend(paths.iter().cloned());
            }
        }
        // Poll explicit entry files without scanning their parent, which
        // can contain unrelated packages or the build directory.
        let mut entry = |section: &toml::Value, key: &str| {
            if let Some(name) = section.get(key).and_then(toml::Value::as_str)
                && !name.is_empty()
                && Path::new(name).components().all(|c| {
                    matches!(
                        c,
                        std::path::Component::Normal(_) | std::path::Component::CurDir
                    )
                })
            {
                inputs.push(dir.join(name));
            }
        };
        if let Some(lib) = table.get("lib") {
            entry(lib, "path");
        }
        if let Some(package) = table.get("package") {
            entry(package, "build");
        }
        // -Zbindeps can consume executables from outside the workspace.
        if let Some(bins) = table.get("bin").and_then(toml::Value::as_array) {
            for bin in bins {
                entry(bin, "path");
            }
        }
    }
    sources.into_iter().collect()
}

// Poll only the named inputs. Watching an entire output directory would
// retrigger Cargo on its own writes. Follow symlinks and atomic replacements.
type Stamp = Option<(u64, u64, i64, i64)>;

fn stamp(path: &Path) -> Stamp {
    use std::os::unix::fs::MetadataExt;
    let m = fs::metadata(path).ok()?;
    Some((m.dev(), m.ino(), m.mtime(), m.mtime_nsec()))
}

// Keep the stamps from before the files were parsed. An edit during
// discovery must invalidate the plan before we start Cargo.
#[derive(Default)]
pub struct ConfigFiles(Vec<(PathBuf, InputStamp)>);

impl ConfigFiles {
    pub fn record(&mut self, path: &Path) {
        self.0
            .push((path.to_owned(), metadata_stamp(fs::symlink_metadata(path))));
    }

    pub fn changed(&self) -> bool {
        self.0
            .iter()
            .any(|(path, old)| metadata_stamp(fs::symlink_metadata(path)) != *old)
    }
}

pub struct Replan;

// External sources, manifests and configuration can be rewritten with their old mtime.
// Wake Cargo to check content freshness without changing the on-disk registry.
type InputStamp = Option<(u64, u64, i64, i64, i64, i64, u64)>;

fn input_stamp(path: &Path) -> InputStamp {
    metadata_stamp(fs::metadata(path))
}

fn metadata_stamp(meta: io::Result<fs::Metadata>) -> InputStamp {
    use std::os::unix::fs::MetadataExt;
    let m = meta.ok()?;
    Some((
        m.dev(),
        m.ino(),
        m.ctime(),
        m.ctime_nsec(),
        m.mtime(),
        m.mtime_nsec(),
        m.size(),
    ))
}

struct Profiles<'a> {
    paths: &'a [PathBuf],
    stamps: Vec<InputStamp>,
    files: Option<&'a ConfigFiles>,
    registry: Option<profiles::Registry>,
}

impl<'a> Profiles<'a> {
    fn new(paths: &'a [PathBuf]) -> Self {
        let stamps = paths.iter().map(|p| input_stamp(p)).collect();
        Self {
            paths,
            stamps,
            registry: None,
            files: None,
        }
    }

    fn reset(&mut self) {
        for (path, old) in self.paths.iter().zip(&mut self.stamps) {
            *old = input_stamp(path);
        }
        if let Some(registry) = &mut self.registry {
            registry.reset();
        }
    }

    fn tracked(&self) -> bool {
        !self.paths.is_empty()
            // Keep the idle watcher asleep with no config files. The first
            // workspace config will arrive through directory events.
            || self.files.is_some_and(|files| files.0.iter().any(|(_, state)| state.is_some()))
            || self
                .registry
                .as_ref()
                .is_some_and(profiles::Registry::active)
    }

    fn changed(&mut self) -> bool {
        if self.files.is_some_and(ConfigFiles::changed) {
            return true;
        }
        if let Some(registry) = &mut self.registry
            && registry.changed()
        {
            return true;
        }
        self.paths
            .iter()
            .map(|p| input_stamp(p))
            .ne(self.stamps.iter().copied())
    }
}

fn subscribe(root: &Path, exclude: &[PathBuf], sources: &[PathBuf]) -> io::Result<OwnedFd> {
    let fd = inotify::init(CreateFlags::CLOEXEC | CreateFlags::NONBLOCK)?;
    let mut pending = vec![root.to_owned()];
    for src in sources {
        if !exclude.iter().any(|dir| src.starts_with(dir))
            && src.symlink_metadata().is_ok_and(|m| m.is_dir())
        {
            pending.push(src.clone());
        }
    }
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

// QEMU stops parsing at the guest program. Neither an option value nor
// a guest argument is evidence that the watched executable is running.
fn qemu_guest(cmdline: &[u8]) -> Option<&Path> {
    use std::{ffi::OsStr, os::unix::ffi::OsStrExt};
    let mut args = cmdline.strip_suffix(b"\0")?.split(|&b| b == 0).skip(1);
    let guest = loop {
        let arg = args.next()?;
        if arg == b"--" {
            break args.next()?;
        }
        let Some(option) = arg.strip_prefix(b"-") else {
            break arg;
        };
        match option.strip_prefix(b"-").unwrap_or(option) {
            b"strace" | b"one-insn-per-tb" | b"singlestep" | b"perfmap" | b"jitdump" => {}
            b"g" | b"L" | b"s" | b"cpu" | b"E" | b"U" | b"0" | b"r" | b"B" | b"R" | b"t" | b"d"
            | b"dfilter" | b"D" | b"p" | b"tb-size" | b"seed" | b"trace" => {
                args.next()?;
            }
            _ => return None,
        }
    };
    (!guest.is_empty()).then(|| Path::new(OsStr::from_bytes(guest)))
}

fn running_application(proc: &Path, target: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    let Ok(exe) = fs::read_link(proc.join("exe")) else {
        return false;
    };
    if exe.starts_with(target) {
        return true;
    }
    if !matches!(
        exe.file_name().and_then(|name| name.to_str()),
        Some(
            "qemu-x86_64"
                | "qemu-x86_64-static"
                | "qemu-s390x"
                | "qemu-s390x-static"
                | "qemu-aarch64"
                | "qemu-aarch64-static"
                | "qemu-riscv64"
                | "qemu-riscv64-static"
        )
    ) {
        return false;
    }
    let Ok(args) = fs::read(proc.join("cmdline")) else {
        return false;
    };
    let Some(guest) = qemu_guest(&args) else {
        return false;
    };
    let Ok(guest) = proc.join("cwd").join(guest).canonicalize() else {
        return false;
    };
    guest.starts_with(target)
        && guest
            .metadata()
            .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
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
    let proc = PathBuf::from(format!("/proc/{}", child.id()));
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
            if running_application(&proc, target) {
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
                        && running_application(&proc, target);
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

pub struct Inputs<'a> {
    pub paths: &'a [PathBuf],
    pub files: &'a ConfigFiles,
    pub sources: &'a [PathBuf],
    pub refresh: &'a dyn Fn() -> Result<bool>,
}

pub fn build(
    cmd: &mut Command,
    root: &Path,
    exclude: &[PathBuf],
    configs: &[&str],
    inputs: Inputs<'_>,
    rerun: Option<&Path>,
    retest: bool,
) -> Result<Option<Replan>> {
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
    let Inputs {
        paths,
        files,
        sources,
        refresh,
    } = inputs;
    let mut profiles = Profiles::new(paths);
    profiles.files = Some(files);
    profiles.registry = profiles::Registry::new(cmd);
    loop {
        // Subscribe before building so writes during a build stay queued.
        let fd = match subscribe(root, exclude, sources) {
            Ok(fd) => fd,
            Err(err) => {
                eprintln!("rustle: workspace events unavailable ({err}), falling back to polling");
                return Ok(None);
            }
        };
        loop {
            profiles.reset();
            if files.changed() {
                eprintln!("rustle: Cargo configuration changed, refreshing build plan");
                return Ok(Some(Replan));
            }
            // A config filename may have appeared since the last build.
            crate::inline_config::validate(configs)?;
            match refresh() {
                Ok(true) => {
                    eprintln!("rustle: workspace manifest changed, refreshing build plan");
                    return Ok(Some(Replan));
                }
                // An editor can temporarily leave an invalid Cargo.toml. Keep
                // the old subscriptions until Cargo can read the workspace.
                Err(err) => {
                    eprintln!("{err}rustle: invalid workspace, waiting for edits");
                    if needs_rescan(&fd, rerun.is_some() || retest, &mut profiles)? {
                        break;
                    }
                    continue;
                }
                Ok(false) => {}
            }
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
            if needs_rescan(&fd, rerun.is_some() || retest, &mut profiles)?
                || (!sources.is_empty() && profiles.changed())
            {
                break;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn profile_inputs_respect_each_target_and_precedence() {
        let targets = [crate::ARM64, crate::RV64];
        let local = |name: &str| match name {
            "CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS" => Some("-Cprofile-use=arm".into()),
            "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS" => Some("-Cprofile-use=x86".into()),
            "CARGO_BUILD_RUSTFLAGS" => Some("-Cprofile-sample-use=fallback".into()),
            _ => None,
        };
        assert_eq!(
            profile_env(targets, local),
            [PathBuf::from("arm"), PathBuf::from("fallback")]
        );
        let global = |name: &str| match name {
            "CARGO_ENCODED_RUSTFLAGS" => Some("-C\x1fprofile-use=all".into()),
            "RUSTFLAGS" => Some("-Cprofile-use=ignored".into()),
            _ => local(name),
        };
        assert_eq!(profile_env(targets, global), [PathBuf::from("all")]);
    }

    #[test]
    fn qemu_must_be_running_a_guest_from_this_build() -> io::Result<()> {
        use std::os::unix::fs::symlink;
        let root = tempfile::tempdir()?;
        let proc = root.path().join("proc");
        let target = root.path().join("target dir");
        fs::create_dir(&proc)?;
        fs::create_dir(&target)?;
        let guest = target.join("app");
        use std::os::unix::fs::PermissionsExt;
        fs::write(&guest, [])?;
        fs::set_permissions(&guest, fs::Permissions::from_mode(0o755))?;
        symlink(root.path(), proc.join("cwd"))?;
        let exe = proc.join("exe");
        let cmdline = proc.join("cmdline");
        fs::write(&cmdline, format!("cargo\0run\0{}\0", guest.display()))?;
        symlink("/usr/bin/cargo", &exe)?;
        assert!(!running_application(&proc, &target));
        fs::remove_file(&exe)?;
        symlink("/usr/bin/qemu-riscv64", &exe)?;
        for args in [
            "qemu\0/bin/true\0target dir/app\0",
            "qemu\0-L\0target dir/app\0/bin/true\0",
            "qemu\0-unknown\0target dir/app\0",
            "qemu\0-cpu\0target dir/app\0",
            "qemu\0--\0/bin/true\0target dir/app\0",
        ] {
            fs::write(&cmdline, args)?;
            assert!(!running_application(&proc, &target), "{args:?}");
        }
        fs::write(
            &cmdline,
            "qemu\0-strace\0--cpu\0max\0-L\0/usr\0--\0target dir/app\0arg\0",
        )?;
        assert!(running_application(&proc, &target));
        fs::write(&cmdline, format!("qemu\0-L\0/usr\0{}\0", guest.display()))?;
        assert!(running_application(&proc, &target));
        for name in [
            "qemu-x86_64",
            "qemu-x86_64-static",
            "qemu-s390x",
            "qemu-s390x-static",
        ] {
            fs::remove_file(&exe)?;
            symlink(root.path().join(name), &exe)?;
            assert!(running_application(&proc, &target));
        }
        fs::set_permissions(&guest, fs::Permissions::from_mode(0o644))?;
        assert!(!running_application(&proc, &target));
        Ok(())
    }

    #[test]
    fn follows_nested_local_sources_once() -> io::Result<()> {
        let tmp = tempfile::tempdir()?;
        let base = tmp.path();
        for name in ["app", "middle", "leaf", "helper", "dev"] {
            fs::create_dir_all(base.join(name).join("src"))?;
            fs::write(base.join(name).join("Cargo.toml"), "")?;
        }
        fs::write(
            base.join("middle/Cargo.toml"),
            r#"
[target.'cfg(unix)'.dependencies]
leaf = { path = "../leaf" }
[build-dependencies]
helper = { path = "../helper" }
[dev-dependencies]
dev = { path = "../dev" }
"#,
        )?;
        fs::write(
            base.join("leaf/Cargo.toml"),
            "[dependencies]\nmiddle.path='../middle'",
        )?;
        let data =
            serde_json::json!({"packages":[{"dependencies":[{"path":base.join("middle")}]}]});
        let sources = dependency_sources(
            &data,
            &base.join("app"),
            &[],
            &mut Vec::new(),
            &mut ConfigFiles::default(),
            |_| panic!("explicit paths need no metadata"),
        );
        assert_eq!(
            sources,
            ["helper/src", "leaf/src", "middle/src"].map(|p| base.join(p))
        );
        Ok(())
    }

    #[test]
    fn cached_inherited_paths_only_watch_reachable_packages() -> io::Result<()> {
        let tmp = tempfile::tempdir()?;
        let root = tmp.path();
        let middle = root.join("middle");
        let leaf = root.join("leaf");
        let other = root.join("unrelated");
        for dir in [&middle, &leaf, &other] {
            fs::create_dir_all(dir.join("src"))?;
            fs::write(
                dir.join("Cargo.toml"),
                "[dependencies]\nshared.workspace=true",
            )?;
        }
        let manifest = root.join("Cargo.toml");
        fs::write(&manifest, "[workspace]")?;
        let direct = serde_json::json!({"packages":[{"dependencies":[{"path":middle}]}]});
        let mut files = ConfigFiles::default();
        let sources = dependency_sources(
            &direct,
            &root.join("app"),
            &[],
            &mut Vec::new(),
            &mut files,
            |path| {
                assert_eq!(path, middle.join("Cargo.toml"));
                Some(serde_json::json!({"workspace_root":root, "packages":[
                    {"manifest_path":middle.join("Cargo.toml"), "dependencies":[{"path":leaf},{"path":other,"kind":"dev"}]},
                    {"manifest_path":leaf.join("Cargo.toml"), "dependencies":[{"name":"registry_dep"}]},
                    {"manifest_path":other.join("Cargo.toml"), "dependencies":[]}
                ]}))
            },
        );
        assert_eq!(sources, [leaf.join("src"), middle.join("src")]);
        fs::write(&manifest, "[workspace]\nresolver='2'")?;
        assert!(files.changed());
        Ok(())
    }

    #[test]
    fn local_replacements_outside_the_workspace() -> io::Result<()> {
        let tmp = tempfile::tempdir()?;
        let base = tmp.path().canonicalize()?;
        let root = base.join("app");
        fs::create_dir_all(root.join(".cargo"))?;
        fs::write(
            root.join("Cargo.toml"),
            "[patch.crates-io]\nfoo.path='../foo'",
        )?;
        let config = root.join(".cargo/config.toml");
        fs::write(&config, "paths=['../bar']")?;
        let mut files = ConfigFiles::default();
        files.record(&config);
        for name in ["foo", "bar", "baz"] {
            fs::create_dir(base.join(name))?;
            fs::write(base.join(name).join("Cargo.toml"), "")?;
        }
        let setting = format!("patch.crates-io.baz.path='{}'", base.join("baz").display());
        let sources = dependency_sources(
            &serde_json::json!({"packages":[]}),
            &root,
            &[&setting],
            &mut Vec::new(),
            &mut files,
            |_| panic!("explicit replacements need no metadata"),
        );
        assert_eq!(
            sources,
            [
                base.join("bar/src"),
                base.join("baz/src"),
                base.join("foo/src")
            ]
        );
        Ok(())
    }

    #[test]
    fn sibling_source_edits_wake_watch() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let root = dir.path().join("app");
        let lib = dir.path().join("lib");
        fs::create_dir(&root)?;
        fs::create_dir_all(lib.join("src/module"))?;
        fs::write(lib.join("metadata.toml"), "")?;
        std::os::unix::fs::symlink("metadata.toml", lib.join("Cargo.toml"))?;
        let data = serde_json::json!({"packages":[{"dependencies":[
            {"path": lib}, {"path": lib}, {"path": root}, {"name":"registry_dep"}
        ]}]});
        let mut inputs = Vec::new();
        let mut files = ConfigFiles::default();
        let sources = dependency_sources(&data, &root, &[], &mut inputs, &mut files, |_| None);
        assert_eq!(sources, [lib.join("src")]);
        let mut profiles = Profiles::new(&inputs);
        let fd = subscribe(&root, &[], &sources)?;
        fs::write(lib.join("notes"), "ignored")?;
        assert_eq!(drain(&fd)?, Changes::Empty);
        fs::write(lib.join("src/module/file.rs"), "changed")?;
        assert_ne!(drain(&fd)?, Changes::Empty);
        fs::write(lib.join("build.rs"), "fn main() {}")?;
        assert!(profiles.changed());
        fs::write(
            lib.join("Cargo.toml"),
            "[package]\nbuild='generate.rs'\n[lib]\npath='entry.rs'\n[[bin]]\npath='tool.rs'\n[[bin]]\npath='../other.rs'",
        )?;
        assert!(files.changed());
        inputs.clear();
        dependency_sources(
            &data,
            &root,
            &[],
            &mut inputs,
            &mut ConfigFiles::default(),
            |_| None,
        );
        let mut profiles = Profiles::new(&inputs);
        assert!(!inputs.contains(&lib.join("../other.rs")));
        for file in ["generate.rs", "entry.rs", "tool.rs"] {
            let path = lib.join(file);
            fs::write(&path, "changed")?;
            assert!(profiles.changed());
            profiles.reset();
            let entry = fs::File::open(&path)?;
            let before = entry.metadata()?.modified()?;
            fs::write(&path, "edited in place")?;
            entry.set_modified(before)?;
            assert!(profiles.changed());
            profiles.reset();
        }
        Ok(())
    }

    #[test]
    fn file_saves_keep_the_watch_and_consume_the_batch() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("main.rs");
        let temp = dir.path().join("edit.tmp");
        fs::write(&path, "first")?;
        let fd = subscribe(dir.path(), &[], &[])?;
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
    fn config_changes_survive_a_profile_reset() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let config = dir.path().join("ci.toml");
        let mut absent = ConfigFiles::default();
        absent.record(&config);
        assert!(!absent.changed());
        fs::write(&config, "build.jobs=1")?;
        assert!(absent.changed());

        let mut initial = ConfigFiles::default();
        initial.record(&config);
        let file = fs::File::open(&config)?;
        let before = file.metadata()?.modified()?;
        fs::write(&config, "build.jobs=12")?;
        file.set_modified(before)?;
        assert!(initial.changed());

        let mut present = ConfigFiles::default();
        present.record(&config);
        let mut inputs = Profiles::new(&[]);
        inputs.files = Some(&present);
        assert!(inputs.tracked());
        assert!(!inputs.changed());
        // Replacing a regular file with a symlink to the same inode must
        // trigger validation again even outside the watched workspace.
        let other = config.with_extension("old");
        fs::rename(&config, &other)?;
        std::os::unix::fs::symlink(&other, &config)?;
        inputs.reset();
        assert!(inputs.changed());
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
        let fd = subscribe(dir.path(), &[], &[])?;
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
        let fd = subscribe(dir.path(), &[], &[])?;
        fs::write(&path, "second")?;
        fs::create_dir(dir.path().join("src"))?;
        assert_eq!(drain(&fd)?, Changes::Rescan);
        Ok(())
    }
}
