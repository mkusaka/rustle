//! The compiler wrapper sees the exact rustflags Cargo chose, including
//! target cfgs, per-package paths and configuration includes.
use super::{Result, Stamp, stamp};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    env, fs,
    path::{Path, PathBuf},
};

const REGISTRY: &str = "RUSTLE_WATCH_PROFILES";

fn directory(out: &Path, workspace: &Path) -> PathBuf {
    // A copied target may contain records belonging to another workspace.
    let key = Sha256::new()
        .chain_update(workspace.as_os_str().as_encoded_bytes())
        .chain_update([0])
        .chain_update(out.as_os_str().as_encoded_bytes())
        .finalize();
    out.join(".rustle-profiles").join(format!("{key:x}"))
}

pub(crate) fn configure(cmd: &mut std::process::Command, out: &Path, workspace: Option<&Path>) {
    if let Some(root) = workspace
        && env::var_os("CARGO_ENCODED_RUSTFLAGS").is_none()
        && env::var_os("RUSTFLAGS").is_none()
    {
        cmd.env(REGISTRY, directory(out, root));
    } else {
        cmd.env_remove(REGISTRY);
    }
}

pub(crate) fn record(flags: &[String]) -> Result<()> {
    let Some(dir) = env::var_os(REGISTRY) else {
        return Ok(());
    };
    let Some(package) = env::var_os("CARGO_MANIFEST_DIR") else {
        return Ok(());
    };
    register(Path::new(&dir), &package, flags)
}

fn discard(file: &Path) -> std::io::Result<()> {
    match fs::remove_file(file) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
        result => result,
    }
}

fn register(dir: &Path, package: &std::ffi::OsStr, flags: &[String]) -> Result<()> {
    let mut args = flags.iter().map(String::as_str);
    let paths = super::parse_profiles(&mut args);
    if paths.is_empty() && !dir.exists() {
        return Ok(());
    }
    // Cargo can build the same package for several targets concurrently.
    // Retire the old package-wide record only when this package rebuilds.
    let mut key = Sha256::new().chain_update(package.as_encoded_bytes());
    if let Some(target) = super::super::option(flags, "--target")? {
        discard(&dir.join(format!("{:x}.json", key.clone().finalize())))?;
        key.update([0]);
        key.update(target.as_bytes());
    }
    let file = dir.join(format!("{:x}.json", key.finalize()));
    if paths.is_empty() {
        discard(&file)?;
        return Ok(());
    }
    let mut inputs = BTreeMap::new();
    for path in paths {
        let path = std::path::absolute(path)?;
        let state = stamp(&path);
        inputs.insert(path, state);
    }
    let data = serde_json::to_vec(&inputs)?;
    if fs::read(&file).is_ok_and(|old| old == data) {
        return Ok(());
    }
    fs::create_dir_all(dir)?;
    let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
    std::io::Write::write_all(&mut tmp, &data)?;
    tmp.persist(file)?;
    Ok(())
}

pub(super) struct Registry {
    dir: PathBuf,
    seen: BTreeMap<PathBuf, Stamp>,
    inputs: BTreeMap<PathBuf, Stamp>,
}

impl Registry {
    pub(super) fn new(cmd: &std::process::Command) -> Option<Self> {
        let (_, value) = cmd.get_envs().find(|(key, _)| *key == REGISTRY)?;
        let mut registry = Self {
            dir: PathBuf::from(value?),
            seen: BTreeMap::new(),
            inputs: BTreeMap::new(),
        };
        registry.reset();
        Some(registry)
    }

    pub(super) fn reset(&mut self) {
        self.reload();
        for (path, old) in &mut self.inputs {
            *old = stamp(path);
        }
    }

    pub(super) fn active(&self) -> bool {
        !self.inputs.is_empty()
    }

    fn reload(&mut self) {
        // Multiple compiler processes can publish and remove records within
        // one directory timestamp tick. Track each atomically replaced file.
        let mut current = BTreeMap::new();
        if let Ok(entries) = fs::read_dir(&self.dir) {
            for file in entries.flatten() {
                let path = file.path();
                if path.extension().is_some_and(|s| s == "json") {
                    let state = stamp(&path);
                    current.insert(path, state);
                }
            }
        }
        if self.seen == current {
            return;
        }
        self.seen = current;
        let mut next = BTreeMap::new();
        for path in self.seen.keys() {
            if let Ok(data) = fs::read(path)
                && let Ok(inputs) = serde_json::from_slice::<BTreeMap<PathBuf, Stamp>>(&data)
            {
                next.extend(inputs);
            }
        }
        // New paths use the stamp taken before rustc started. Registration
        // itself is not a reason to interrupt a running application.
        for (path, old) in &mut next {
            if let Some(stamp) = self.inputs.get(path) {
                *old = *stamp;
            }
        }
        self.inputs = next;
    }

    pub(super) fn changed(&mut self) -> bool {
        self.reload();
        self.inputs.iter().any(|(path, old)| stamp(path) != *old)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn same_package_tracks_each_target_independently() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let package = tmp.path().as_os_str();
        let dir = tmp.path().join("profiles");
        let mut cmd = std::process::Command::new("cargo");
        cmd.env(REGISTRY, &dir);
        let mut cold = Registry::new(&cmd).unwrap();
        let guest = tmp.path().join("guest");
        let host = tmp.path().join("host");
        fs::write(&guest, "guest")?;
        fs::write(&host, "host")?;
        register(&dir, package, &["-Cprofile-use=legacy".into()])?;
        register(
            &dir,
            package,
            &[
                "--target=guest".into(),
                format!("-Cprofile-use={}", guest.display()),
            ],
        )?;
        register(
            &dir,
            package,
            &[
                "--target".into(),
                "host".into(),
                format!("-Cprofile-use={}", host.display()),
            ],
        )?;
        assert!(!cold.changed());
        assert_eq!(cold.inputs.len(), 2);
        let mut warm = Registry::new(&cmd).unwrap();
        fs::remove_file(&guest)?;
        assert!(cold.changed());
        assert!(warm.changed());
        let directory = fs::File::open(&dir)?;
        let before = directory.metadata()?.modified()?;
        register(&dir, package, &["--target".into(), "guest".into()])?;
        directory.set_modified(before)?;
        assert!(!warm.changed());
        fs::remove_file(host)?;
        assert!(warm.changed());
        Ok(())
    }

    #[test]
    fn track_cold_and_warm_config_inputs() -> Result<()> {
        let tmp = tempfile::tempdir()?;
        let out = tmp.path().join("target");
        let dir = directory(&out, tmp.path());
        assert_ne!(dir, directory(&out, &tmp.path().join("moved")));
        assert_ne!(dir, directory(&tmp.path().join("copied"), tmp.path()));
        let input = tmp.path().join("sample input");
        let mut cmd = std::process::Command::new("cargo");
        cmd.env(REGISTRY, &dir);
        let mut cold = Registry::new(&cmd).unwrap();
        assert!(!cold.active());
        fs::write(&input, "first")?;
        let option = format!("profile-sample-use={}", input.display());
        let flags = ["-C".into(), option];
        let package = tmp.path().as_os_str();
        register(&dir, package, &flags)?;
        assert!(!cold.changed());
        assert!(cold.active());
        let mut warm = Registry::new(&cmd).unwrap();
        let staged = tmp.path().join("tmp");
        fs::write(&staged, "other")?;
        assert!(!warm.changed());
        fs::rename(staged, &input)?;
        assert!(cold.changed());
        assert!(warm.changed());
        cold.reset();
        assert!(!cold.changed());
        register(&dir, package, &[])?;
        fs::remove_file(input)?;
        assert!(!warm.changed());
        Ok(())
    }
}
