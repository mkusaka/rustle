//! Scalar overrides. The launcher consumes directory overrides before the actual build.
use std::{fs, io};

pub(crate) fn directory(text: &str) -> bool {
    text.split_once('=').is_some_and(|(key, _)| {
        matches!(
            key.trim_matches([' ', '\t']),
            "build.build-dir" | "build.target-dir"
        )
    })
}

fn allowed(text: &str) -> bool {
    let Some((key, value)) = text.split_once('=') else {
        return false;
    };
    let key: Vec<_> = key.trim_matches([' ', '\t']).split('.').collect();
    let value = value.trim_matches([' ', '\t']);
    let quoted = value
        .strip_prefix('"')
        .and_then(|s| s.strip_suffix('"'))
        .or_else(|| value.strip_prefix('\'').and_then(|s| s.strip_suffix('\'')));
    let boolean = matches!(value, "true" | "false");
    let digits = value.strip_prefix(['+', '-']).unwrap_or(value);
    if digits.starts_with('0') && digits.len() > 1 {
        return false;
    }
    let number = value.parse::<u32>().ok();
    match key.as_slice() {
        ["build", "build-dir" | "target-dir"] => quoted
            .is_some_and(|path| !path.is_empty() && !path.contains(['\n', '\r', '\\', '\'', '"'])),
        ["build", "jobs"] => {
            value.parse::<i32>().is_ok_and(|n| n != 0) || quoted == Some("default")
        }
        ["net", "offline"] | ["build", "incremental"] => boolean,
        ["net", "retry"] => number.is_some(),
        ["profile", profile, field]
            if !profile.is_empty()
                && profile
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_')) =>
        {
            match *field {
                "opt-level" => matches!(number, Some(0..=3)) || matches!(quoted, Some("s" | "z")),
                "codegen-units" => number.is_some_and(|n| n > 0),
                "incremental" => boolean,
                "debug" => {
                    boolean
                        || matches!(number, Some(0..=2))
                        || matches!(
                            quoted,
                            Some(
                                "none"
                                    | "line-directives-only"
                                    | "line-tables-only"
                                    | "limited"
                                    | "full"
                            )
                        )
                }
                "lto" => boolean || matches!(quoted, Some("off" | "thin" | "fat")),
                _ => false,
            }
        }
        _ => false,
    }
}

pub(crate) fn overrides(flags: &[String]) -> crate::Result<Vec<&str>> {
    let mut args = flags.iter();
    let mut values = Vec::new();
    while let Some(arg) = args.next() {
        let value = if arg == "--config" {
            args.next().ok_or("missing argument to --config")?.as_str()
        } else if let Some(value) = arg.strip_prefix("--config=") {
            value
        } else {
            continue;
        };
        values.push(value);
    }
    validate(&values)?;
    Ok(values)
}

pub(crate) fn validate(values: &[&str]) -> crate::Result<()> {
    for &value in values {
        // Cargo treats an existing filename as a config file even when its
        // name looks exactly like a valid inline assignment.
        if !allowed(value)
            || !matches!(fs::symlink_metadata(value), Err(e) if e.kind() == io::ErrorKind::NotFound)
        {
            return Err("unsupported inline --config override for Cranelift".into());
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    #[test]
    fn scalar_values_only() {
        for value in [
            "build.target-dir='output dir'",
            "build.build-dir='cache dir'",
            "build.build-dir = \"{workspace-root}/tmp\"",
            "build.jobs=-1",
            "build.jobs='default'",
            "net.retry=0",
            "net.offline=true",
            "build.incremental=false",
            "profile.release.opt-level='z'",
            "profile.quick-build.opt-level = 2",
            "profile.bench.codegen-units=16",
            "profile.test.debug=1",
            "profile.dev.debug='line-tables-only'",
            "profile.dev.debug=true",
            "profile.dev.incremental=false",
            "profile.test.lto='thin'",
            "profile.test.lto=false",
        ] {
            assert!(super::allowed(value), "{value}");
        }
        for value in [
            "config.toml",
            "build.build-dir=''",
            "build.build-dir='x'\nbuild.rustc='other'",
            "build.build-dir=123",
            "build.target-dir='out' # comment",
            "build.jobs=0",
            "build.jobs=01",
            "net.retry=-1",
            "net.retry=2\nnet.offline=false",
            "net.offline=true\r",
            "profile.dev.debug=4",
            "profile.dev.package.lib.incremental=true",
            "profile...lto='fat'",
            "profile.dev.codegen-units=0",
            "profile.dev.opt-level='s' # comment",
            "profile.dev.debug={}",
            "profile.dev.lto='thin'\nbuild.rustc='other'",
        ] {
            assert!(!super::allowed(value), "{value}");
        }
    }
}
