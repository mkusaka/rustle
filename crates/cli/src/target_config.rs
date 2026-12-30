//! Read just the target selection before choosing the engine and cache.
//! Start at Cargo's invocation directory, even for --manifest-path. Cargo
//! itself diagnoses malformed includes, incompatible types and cycles.
use std::{collections::HashSet, fs, path::Path};

pub(super) fn defaults(
    cwd: &Path,
    home: &Path,
    env_target: Option<String>,
    mut files: Option<&mut super::watch::ConfigFiles>,
) -> super::Result<Vec<String>> {
    let tracking = files.is_some();
    let mut record = |path: &Path| {
        if let Some(files) = files.as_deref_mut() {
            files.record(path);
        }
    };
    let mut paths = Vec::new();
    let dirs = std::iter::once(home.to_owned()).chain(
        cwd.ancestors()
            .map(|p| p.join(".cargo"))
            .collect::<Vec<_>>()
            .into_iter()
            .rev(),
    );
    for dir in dirs {
        let legacy = dir.join("config");
        record(&legacy);
        if legacy.is_file() {
            paths.push(legacy);
        } else {
            let modern = dir.join("config.toml");
            record(&modern);
            if modern.is_file() {
                paths.push(modern);
            }
        }
    }

    // Visit higher precedence files first. Scalars replace lower settings;
    // lists combine. Only membership matters to the cache, not list order.
    let mut targets: Vec<String> = env_target.into_iter().collect();
    let mut seen = HashSet::new();
    let mut selected = false;
    while let Some(path) = paths.pop() {
        if !path.is_file() {
            continue;
        }
        let resolved = path.canonicalize()?;
        if resolved != path {
            record(&resolved);
        }
        if !seen.insert(resolved) {
            continue;
        }
        let text = fs::read_to_string(&path)?;
        let table: toml::Table = toml::from_str(&text)
            .map_err(|_| format!("invalid Cargo configuration in {}", path.display()))?;
        if !selected && let Some(value) = table.get("build").and_then(|b| b.get("target")) {
            if let Some(name) = value.as_str() {
                if targets.is_empty() {
                    targets.push(name.to_owned());
                }
                if !tracking {
                    break;
                }
                // A scalar settles target selection, but lower precedence
                // files can still change build directories or runners.
                selected = true;
            }
            if let Some(list) = value.as_array() {
                for name in list {
                    targets.push(name.as_str().ok_or("invalid build.target")?.to_owned());
                }
            }
        }
        if let Some(includes) = table.get("include").and_then(|v| v.as_array()) {
            for item in includes {
                if let Some(name) = item.as_str().or_else(|| item.get("path")?.as_str()) {
                    let include = path.parent().unwrap().join(name);
                    record(&include);
                    paths.push(include);
                }
            }
        }
    }
    Ok(targets)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn config_precedence() -> super::super::Result<()> {
        let root = tempfile::tempdir()?;
        let home = root.path().join("home");
        let cwd = root.path().join("app");
        let local = cwd.join(".cargo");
        fs::create_dir_all(&home)?;
        fs::create_dir_all(&local)?;
        fs::write(home.join("config.toml"), "build.target='host-tuple'")?;
        fs::write(local.join("config.toml"), "build.target='other'")?;
        fs::write(local.join("config"), "include=['cross.toml']")?;
        fs::write(
            local.join("cross.toml"),
            "build.target='aarch64-unknown-linux-gnu'",
        )?;
        assert_eq!(defaults(&cwd, &home, None, None)?, [crate::ARM64]);
        let mut files = crate::watch::ConfigFiles::default();
        assert_eq!(
            defaults(&cwd, &home, None, Some(&mut files))?,
            [crate::ARM64]
        );
        assert_eq!(
            defaults(&cwd, &home, Some(crate::TARGET.into()), None)?,
            [crate::TARGET]
        );
        fs::write(home.join("config.toml"), "build.target=['host-tuple']")?;
        fs::write(
            local.join("cross.toml"),
            "build.target=['aarch64-unknown-linux-gnu']",
        )?;
        assert_eq!(
            defaults(&cwd, &home, Some(crate::RV64.into()), None)?,
            [crate::RV64, crate::ARM64, "host-tuple"]
        );
        Ok(())
    }
}
