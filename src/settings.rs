// SPDX-License-Identifier: GPL-2.0-only
//! Narrow, revision-checked settings IPC. No root graphical process.
use crate::{
    audio,
    config::{self, Config},
    hardware, instant_boot, os,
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

#[derive(Clone, Copy, Debug, Deserialize, serde::Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Audio {
    relay: bool,
    dsp: bool,
}
impl From<&Config> for Audio {
    fn from(c: &Config) -> Self {
        Self {
            relay: c.audio_passthrough,
            dsp: c.audio_dsp,
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AudioEdit {
    expected: Audio,
    audio: Audio,
}

fn read_request(input: impl Read) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    input.take(65537).read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= 65536, "oversized settings request");
    Ok(bytes)
}

fn parse(input: impl Read) -> Result<Edit> {
    Ok(serde_json::from_slice(&read_request(input)?)?)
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
            "audio": Audio::from(&c),
            "account": c.user,
            "audio_available": audio::available(Path::new("/sys")),
            "dsp_available": audio::dsp_available(),
        })
    );
    Ok(())
}

/// Create fresh settings only. Existing user preferences are never migrated
/// by resetting them. Unsupported models keep the conservative defaults.
pub fn initialize(path: &Path, account: Option<&str>) -> Result<()> {
    match fs::symlink_metadata(path) {
        Ok(_) => {
            let old = instant_boot::secure_read(path)?;
            let c: Config = serde_json::from_slice(&old)?;
            c.validate()?;
            return Ok(());
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => (),
        Err(e) => return Err(e.into()),
    }
    let sys = Path::new("/sys");
    let qualified = hardware::device(sys, &Config::default()).is_ok();
    let mut c = initial_config(qualified, audio::available(sys), audio::dsp_available());
    if let Some(user) = account {
        c.user = user.to_owned();
        c.validate()?;
        ensure!(
            os::exec("id", &["-u", user], 5)?.parse::<u32>()? != 0,
            "non-root desktop account required"
        );
    }
    c.validate()?;
    let mut data = serde_json::to_vec_pretty(&c)?;
    data.push(b'\n');
    os::atomic(path, &data, 0o644)?;
    println!(
        "Fresh settings: DP audio={}, DSP={}",
        c.audio_passthrough, c.audio_dsp
    );
    Ok(())
}

fn initial_config(qualified: bool, relay: bool, dsp: bool) -> Config {
    Config {
        audio_passthrough: qualified && relay,
        audio_dsp: qualified && relay && dsp,
        ..Config::default()
    }
}

fn updated_audio(
    mut c: Config,
    edit: AudioEdit,
    available: bool,
    dsp_available: bool,
) -> Result<Config> {
    ensure!(
        Audio::from(&c) == edit.expected,
        "audio settings changed; reload settings"
    );
    ensure!(
        !edit.audio.relay || available,
        "qualified audio hardware or ALSA utilities unavailable"
    );
    ensure!(
        !edit.audio.dsp || (edit.audio.relay && dsp_available),
        "speaker correction needs the relay and LADSPA plugins"
    );
    c.audio_passthrough = edit.audio.relay;
    c.audio_dsp = edit.audio.dsp;
    c.validate()?;
    Ok(c)
}

pub fn apply_audio(path: &Path) -> Result<()> {
    let old = instant_boot::secure_read(path)?;
    let c: Config = serde_json::from_slice(&old)?;
    c.validate()?;
    let sys = Path::new("/sys");
    let dev = hardware::device(sys, &c)?;
    ensure!(
        hardware::native(&dev)? == hardware::Mode::Internal,
        "return to the internal display before changing audio settings"
    );
    let edit = serde_json::from_slice(&read_request(io::stdin().lock())?)?;
    let new = updated_audio(c, edit, audio::available(sys), audio::dsp_available())?;
    // The internal mode owns the normal desktop audio. No mixer or PCM
    // change on save; the next external transition uses the new policy.
    persist(path, &old, &new, |_| Ok(()))?;
    println!("PrismSwitch audio settings saved");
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
    fn fresh_audio_defaults_require_qualified_hardware() {
        for (hardware, relay, dsp) in [
            (false, true, true),
            (true, false, true),
            (true, true, false),
            (true, true, true),
        ] {
            let c = initial_config(hardware, relay, dsp);
            assert_eq!(c.audio_passthrough, hardware && relay);
            assert_eq!(c.audio_dsp, hardware && relay && dsp);
            assert_eq!(c.shortcuts, Config::default().shortcuts);
        }
    }
    #[test]
    fn audio_edit_validates_capability_and_preserves_shortcuts() {
        let c = Config::default();
        let request = || AudioEdit {
            expected: Audio::from(&c),
            audio: Audio {
                relay: true,
                dsp: true,
            },
        };
        assert!(updated_audio(c.clone(), request(), false, true).is_err());
        assert!(updated_audio(c.clone(), request(), true, false).is_err());
        let next = updated_audio(c.clone(), request(), true, true).unwrap();
        assert_eq!(next.shortcuts, c.shortcuts);
        assert!(next.audio_passthrough && next.audio_dsp);
        assert!(updated_audio(next, request(), true, true).is_err());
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
