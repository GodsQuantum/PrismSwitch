// SPDX-License-Identifier: GPL-2.0-only
//! Narrow, revision-checked settings IPC. No root graphical process.
use crate::{
    config::{self, Config},
    instant_boot, os,
};
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use std::{
    collections::BTreeMap,
    fs,
    io::{self, Read},
    path::Path,
};

type Shortcuts = BTreeMap<String, String>;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    expected: Shortcuts,
    shortcuts: Shortcuts,
}

fn parse(input: impl Read) -> Result<Edit> {
    let mut bytes = Vec::new();
    input.take(65537).read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= 65536, "oversized settings request");
    Ok(serde_json::from_slice(&bytes)?)
}

fn updated(mut c: Config, edit: Edit) -> Result<Config> {
    ensure!(
        c.shortcuts == edit.expected,
        "shortcuts changed since loading; reload settings"
    );
    c.shortcuts = edit.shortcuts;
    c.validate()?;
    Ok(c)
}

// The private runtime directory is intentionally root-only. A regular
// desktop user may be unable to distinguish an absent journal from an
// existing one. Report uncertainty, and recheck under the root lock.
fn idle_from_states(states: impl IntoIterator<Item = io::Result<fs::Metadata>>) -> Option<bool> {
    let mut unknown = false;
    for state in states {
        match state {
            Ok(_) => return Some(false),
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(_) => unknown = true,
        }
    }
    if unknown {
        None
    } else {
        Some(true)
    }
}

pub fn editable() -> Option<bool> {
    idle_from_states(
        [
            "/run/prismswitch/instant-owned.json",
            "/run/prismswitch/eco.json",
            "/etc/initrd-release",
        ]
        .map(fs::symlink_metadata),
    )
}

pub fn read(path: &Path) -> Result<()> {
    let c = config::load(path)?;
    println!(
        "{}",
        serde_json::json!({
            "shortcuts": c.shortcuts,
            "defaults": Config::default().shortcuts,
            "profiles": c.profiles.keys().collect::<Vec<_>>(),
            "editable": editable(),
            "keyd": os::active("keyd", &["--version"]),
        })
    );
    Ok(())
}

pub fn apply(path: &Path, install: impl FnOnce(&Config) -> Result<()>) -> Result<()> {
    let old = instant_boot::secure_read(path).context("read installed settings")?;
    let c: Config = serde_json::from_slice(&old)?;
    c.validate()?;
    let new = updated(c, parse(io::stdin().lock())?)?;
    persist(path, &old, &new, install)?;
    println!("PrismSwitch shortcuts saved");
    Ok(())
}

fn persist(
    path: &Path,
    old: &[u8],
    new: &Config,
    install: impl FnOnce(&Config) -> Result<()>,
) -> Result<()> {
    let mut data = serde_json::to_vec_pretty(new)?;
    data.push(b'\n');
    os::atomic(path, &data, 0o644)?;
    if let Err(error) = install(new) {
        os::atomic(path, old, 0o644).context("failed to restore configuration")?;
        return Err(error);
    }
    ensure!(fs::read(path)? == data, "settings readback changed");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn inaccessible_runtime_is_unknown_not_locked() {
        let missing = || Err(io::Error::from(io::ErrorKind::NotFound));
        let denied = || Err(io::Error::from(io::ErrorKind::PermissionDenied));
        assert_eq!(idle_from_states([missing(), missing()]), Some(true));
        assert_eq!(idle_from_states([denied(), missing()]), None);
        let known = fs::symlink_metadata(std::env::temp_dir()).unwrap();
        assert_eq!(idle_from_states([denied(), Ok(known)]), Some(false));
    }
    #[test]
    fn preserves_non_shortcut_settings_and_allows_none() {
        let c = Config {
            audio_passthrough: true,
            ..Default::default()
        };
        let new = updated(
            c.clone(),
            Edit {
                expected: c.shortcuts.clone(),
                shortcuts: Shortcuts::new(),
            },
        )
        .unwrap();
        assert!(new.shortcuts.is_empty());
        assert_eq!(new.profiles, c.profiles);
        assert!(new.audio_passthrough);
    }
    #[test]
    fn failed_keyboard_install_restores_exact_original() {
        let path =
            std::env::temp_dir().join(format!("prism-settings-rollback-{}", std::process::id()));
        fs::create_dir(&path).unwrap();
        let file = path.join("config.json");
        let original = b"original fixture";
        fs::write(&file, original).unwrap();
        let c = Config::default();
        assert!(persist(&file, original, &c, |_| anyhow::bail!("fixture failure")).is_err());
        assert_eq!(fs::read(&file).unwrap(), original);
        persist(&file, original, &c, |_| Ok(())).unwrap();
        assert_eq!(
            serde_json::from_slice::<Config>(&fs::read(&file).unwrap()).unwrap(),
            c
        );
        fs::remove_dir_all(path).unwrap();
    }
    #[test]
    fn rejects_stale_and_invalid_requests() {
        let c = Config::default();
        assert!(updated(
            c.clone(),
            Edit {
                expected: Shortcuts::new(),
                shortcuts: Shortcuts::new()
            }
        )
        .is_err());
        let mut bad = c.shortcuts.clone();
        bad.insert("ultra-eco".into(), "Ctrl+Alt+M".into());
        assert!(updated(
            c.clone(),
            Edit {
                expected: c.shortcuts.clone(),
                shortcuts: bad
            }
        )
        .is_err());
        assert!(parse(&b"{\"expected\":{},\"shortcuts\":{},\"reboot\":true}"[..]).is_err());
        assert!(parse(&vec![b' '; 65537][..]).is_err());
    }
}
