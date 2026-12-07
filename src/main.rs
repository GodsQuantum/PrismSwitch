// SPDX-License-Identifier: GPL-2.0-only
mod audio;
mod config;
mod hardware;
mod instant;
mod instant_boot;
mod instant_input;
mod instant_pm;
mod instant_probe;
mod instant_ram;
mod os;
mod peripherals;
mod power;
mod settings;
mod ultra;
use anyhow::{bail, ensure, Result};
use config::Config;
use hardware::Mode;
use os::*;
use std::{fs, path::Path};

const CONFIG: &str = "/etc/prismswitch/config.json";
const STATE: &str = "/run/prismswitch/eco.json";
const LOCK: &str = "/run/lock/prismswitch.lock";
const KEYD: &str = "/etc/keyd/prismswitch.conf";

fn usage() {
    println!("PrismSwitch {} — Two inputs. One screen.\nUsage: prismswitch <status|on|off|toggle|kick|profile NAME|restore|configure [--no-hotkeys]|hotkeys-install [--if-safe]|validate|keyd-config|audio-sync|watch-mode|instant-probe|instant-smc|instant-pm-plan|instant-replay|instant-input-test ACPI_ID KEY_CODE [ACPI_ID...]|instant-inhibitor-test|instant-ram-plan|instant-device-wait PATH SECONDS|instant-thermal-check|instant-ram-handoff|ultra-eco|ultra-eco-check|settings-read|settings-init [USER]|settings-apply-audio|settings-apply-shortcuts|instant-monitor|instant-cleanup|instant-recover|instant-computer>\nUse sudo for hardware, configuration and power actions.",env!("CARGO_PKG_VERSION"));
}
fn root_required() -> Result<()> {
    ensure!(root(), "run this command with sudo");
    Ok(())
}
fn config_write(c: &Config) -> Result<()> {
    c.validate()?;
    let mut bytes = serde_json::to_vec_pretty(c)?;
    bytes.push(b'\n');
    atomic(Path::new(CONFIG), &bytes, 0o644)
}
fn install_hotkeys(c: &Config) -> Result<()> {
    let path = Path::new(KEYD);
    let old = match fs::symlink_metadata(path) {
        Ok(_) => {
            let bytes = instant_boot::secure_read(path)?;
            ensure!(
                bytes.starts_with(b"# PrismSwitch: physical shortcuts;"),
                "unmanaged keyd configuration"
            );
            Some(bytes)
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(e) => return Err(e.into()),
    };
    let was_active = active("systemctl", &["is-active", "--quiet", "keyd.service"]);
    if c.shortcuts.is_empty() {
        if let Some(bytes) = old {
            fs::remove_file(path)?;
            if was_active {
                if let Err(e) = exec("keyd", &["reload"], 15) {
                    atomic(path, &bytes, 0o644)?;
                    exec("keyd", &["reload"], 15)?;
                    return Err(e);
                }
            }
        }
        println!("PrismSwitch keyboard bindings disabled");
        return Ok(());
    }
    ensure!(
        !foreign_keyd_config(path)?,
        "existing keyd configuration; use configure --no-hotkeys and merge keyd-config manually"
    );
    // Record activation state before the only branch that may enable a
    // service. Refuse an unmanaged/masked unit rather than changing it.
    let enabled = exec(
        "systemctl",
        &["show", "-p", "UnitFileState", "--value", "keyd.service"],
        5,
    )?;
    ensure!(
        matches!(enabled.as_str(), "enabled" | "disabled"),
        "keyd must be installed as a regular unit"
    );
    let text = c.keyd()?;
    if old.as_deref() == Some(text.as_bytes()) && was_active && enabled == "enabled" {
        println!("Physical keyboard bindings already active");
        return Ok(());
    }
    let check = Path::new("/run/prismswitch/keyd-check.conf");
    atomic(check, text.as_bytes(), 0o600)?;
    let result = exec("keyd", &["check", check.to_str().unwrap()], 10);
    let _ = fs::remove_file(check);
    result?;
    atomic(path, text.as_bytes(), 0o644)?;
    let result = if was_active {
        exec("keyd", &["reload"], 15).and_then(|_| {
            if enabled == "disabled" {
                exec("systemctl", &["enable", "keyd.service"], 15)?;
            }
            Ok(String::new())
        })
    } else {
        exec("systemctl", &["enable", "--now", "keyd.service"], 20)
    };
    let result = result.and_then(|_| {
        ensure!(
            active("systemctl", &["is-active", "--quiet", "keyd.service"]),
            "keyd not active"
        );
        Ok(())
    });
    if let Err(e) = result {
        if let Some(bytes) = old {
            atomic(path, &bytes, 0o644)?;
        } else {
            fs::remove_file(path)?;
        }
        if was_active {
            exec("keyd", &["reload"], 15)?;
        } else {
            // Restore the exact prior service state if activation failed.
            exec("systemctl", &["stop", "keyd.service"], 20)?;
        }
        if enabled == "disabled" {
            exec("systemctl", &["disable", "keyd.service"], 20)?;
        }
        return Err(e);
    }
    ensure!(
        active("systemctl", &["is-active", "--quiet", "keyd.service"]),
        "keyd not active"
    );
    println!("Physical keyboard bindings installed");
    Ok(())
}
fn foreign_keyd_config(path: &Path) -> Result<bool> {
    let dir = match fs::read_dir(path.parent().expect("keyd path parent")) {
        Ok(dir) => dir,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        Err(e) => return Err(e.into()),
    };
    for entry in dir {
        let entry = entry?.path();
        if entry != path && entry.extension().is_some_and(|s| s == "conf") {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Installer reconciliation is deliberately narrower than explicit edits:
/// never claim a foreign keyboard configuration or unsupported hardware.
fn install_default_hotkeys(c: &Config) -> Result<()> {
    ensure!(
        settings::editable() == Some(true),
        "restore the current profile before installing shortcuts"
    );
    let path = Path::new(KEYD);
    if hardware::device(Path::new("/sys"), c).is_err() {
        println!("Shortcuts not activated: no qualified iMac hardware");
        return Ok(());
    }
    if foreign_keyd_config(path)? {
        println!("Shortcuts not activated: existing keyd configuration; use keyd-config to merge manually");
        return Ok(());
    }
    match fs::symlink_metadata(path) {
        Ok(_) => {
            if !instant_boot::secure_read(path)
                .is_ok_and(|v| v.starts_with(b"# PrismSwitch: physical shortcuts;"))
            {
                println!("Shortcuts not activated: unmanaged keyd configuration");
                return Ok(());
            }
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        Err(e) => return Err(e.into()),
    }
    if !c.shortcuts.is_empty() {
        if !active("keyd", &["--version"]) {
            println!("Shortcuts saved but inactive: install keyd and run sudo prismswitch hotkeys-install");
            return Ok(());
        }
        let unit = exec(
            "systemctl",
            &["show", "-p", "UnitFileState", "--value", "keyd.service"],
            5,
        );
        if !unit.is_ok_and(|v| matches!(v.as_str(), "enabled" | "disabled")) {
            println!(
                "Shortcuts saved but inactive: keyd service is unavailable or managed externally"
            );
            return Ok(());
        }
    }
    install_hotkeys(c)
}

fn configure(c: Config, hotkeys: bool) -> Result<()> {
    ensure!(
        !Path::new(STATE).exists(),
        "restore current profile before configuring"
    );
    let c = config::wizard(c)?;
    let path = Path::new(CONFIG);
    let old = fs::read(path).ok();
    config_write(&c)?;
    if hotkeys {
        if let Err(e) = install_hotkeys(&c) {
            if let Some(bytes) = old {
                atomic(path, &bytes, 0o644)?;
            } else {
                fs::remove_file(path)?;
            }
            return Err(e);
        }
    }
    println!("Configuration saved");
    Ok(())
}
fn run() -> Result<()> {
    signals();
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    let a: Vec<&str> = args.iter().map(String::as_str).collect();
    match a.as_slice() {
        [] | ["--help"] | ["-h"] => {
            usage();
            return Ok(());
        }
        ["--version"] | ["-V"] => {
            println!("prismswitch {}", env!("CARGO_PKG_VERSION"));
            return Ok(());
        }
        ["watch-mode"] => return peripherals::watch(),
        ["instant-probe"] => {
            println!(
                "{}",
                serde_json::to_string_pretty(&instant_probe::probe(
                    Path::new("/sys"),
                    Path::new("/proc")
                ))?
            );
            return Ok(());
        }
        ["instant-pm-plan"] => return instant_pm::preview(),
        ["instant-ram-plan"] => return instant_ram::plan(),
        ["instant-thermal-check"] => {
            root_required()?;
            let _lock = lock(Path::new(LOCK))?;
            let c = config::load(Path::new(CONFIG))?;
            let sys = Path::new("/sys");
            hardware::device(sys, &c)?;
            hardware::verify_automatic_fans(sys)?;
            println!("PrismSwitch native automatic SMC fan control verified");
            return Ok(());
        }
        ["instant-device-wait", device, seconds] => {
            return os::udev_wait_initialized(device, seconds.parse()?)
        }
        ["ultra-eco"] => return ultra::request(Path::new(CONFIG), false),
        ["ultra-eco-check"] => return ultra::request(Path::new(CONFIG), true),
        ["settings-read"] => return settings::read(Path::new(CONFIG)),
        ["settings-init"] | ["settings-init", _] | ["settings-apply-audio"] => {
            root_required()?;
            let _lock = lock(Path::new(LOCK))?;
            ensure!(settings::editable() == Some(true),
                "return to the installed desktop and restore the active profile before editing settings");
            return if a[0] == "settings-init" {
                settings::initialize(Path::new(CONFIG), a.get(1).copied())
            } else {
                settings::apply_audio(Path::new(CONFIG))
            };
        }
        ["settings-apply-shortcuts"] => {
            root_required()?;
            let _lock = lock(Path::new(LOCK))?;
            ensure!(settings::editable() == Some(true),
                "return to the installed desktop and restore the active profile before editing shortcuts");
            return settings::apply(Path::new(CONFIG), install_hotkeys);
        }

        ["instant-ram-handoff"] => return instant_ram::handoff(Path::new(STATE), Path::new(LOCK)),
        ["instant-inhibitor-test"] => return instant_boot::inhibitor_test(),
        ["instant-monitor"] => {
            return instant_boot::monitor(Path::new(CONFIG), Path::new(STATE), Path::new(LOCK))
        }
        ["instant-cleanup"] => return instant_boot::cleanup(Path::new(STATE), Path::new(LOCK)),
        ["instant-recover"] => {
            return instant_boot::recover(Path::new(STATE), Path::new(LOCK), false)
        }
        ["instant-computer"] => {
            return instant_boot::recover(Path::new(STATE), Path::new(LOCK), true)
        }
        ["instant-input-test", acpi, key, extra @ ..] => {
            instant_boot::input_test_gate()?;
            if extra.is_empty() {
                return instant_input::Button::open(acpi, key.parse()?)?.wait();
            }
            let extra = extra.iter().map(|id| (*id).into()).collect::<Vec<String>>();
            return instant_input::wait_buttons(instant_input::open_buttons(
                acpi,
                &extra,
                key.parse()?,
            )?);
        }
        ["instant-replay"] => {
            return instant::replay(std::io::stdin().lock(), std::io::stdout().lock())
        }
        ["validate"] => {
            config::load(Path::new(CONFIG))?;
            println!("Configuration valid");
            return Ok(());
        }
        ["keyd-config"] => {
            print!("{}", config::load(Path::new(CONFIG))?.keyd()?);
            return Ok(());
        }
        ["status"]
        | ["on"]
        | ["off"]
        | ["toggle"]
        | ["kick"]
        | ["audio-sync"]
        | ["instant-smc"]
        | ["restore"]
        | ["profile", _]
        | ["configure"]
        | ["configure", "--no-hotkeys"]
        | ["hotkeys-install"]
        | ["hotkeys-install", "--if-safe"] => {}
        _ => {
            usage();
            bail!("invalid arguments")
        }
    }
    root_required()?;
    let _lock = lock(Path::new(LOCK))?;
    if instant_boot::owned() {
        match a.as_slice() {
            ["kick"] | ["audio-sync"] => return instant_boot::headless_action(a[0]),
            ["status"] | ["instant-smc"] => {}
            _ => bail!(
                "Instant Monitor owns the hardware; use instant-computer to return to the desktop"
            ),
        }
    }
    let sys = Path::new("/sys");
    let state_path = Path::new(STATE);
    if a == ["restore"] {
        return power::restore(sys, state_path);
    }
    let c = config::load(Path::new(CONFIG))?;
    match a.as_slice() {
        ["configure"] => return configure(c, true),
        ["configure", "--no-hotkeys"] => return configure(c, false),
        ["hotkeys-install"] => return install_hotkeys(&c),
        ["hotkeys-install", "--if-safe"] => return install_default_hotkeys(&c),
        _ => {}
    }
    let dev = hardware::device(sys, &c)?;
    if a == ["instant-smc"] {
        let keys = hardware::mux_snapshot(&dev)?;
        println!(
            "{}",
            serde_json::to_string_pretty(&serde_json::json!({
                "schema": 1, "raw_mux_keys": keys,
                "note": "Raw bytes only. Missing keys are not supported or not exposed. MVDS/MVMS link semantics require hardware validation."
            }))?
        );
        return Ok(());
    }
    let current = hardware::native(&dev)?;
    let state = power::state(state_path)?;
    if a == ["audio-sync"] {
        peripherals::publish(current)?;
        return audio::sync(sys, &c, current);
    }
    if a == ["status"] {
        println!(
            "TDM={} profile={}{}",
            current.as_str(),
            state
                .as_ref()
                .map(|s| s.profile.as_str())
                .unwrap_or("normal"),
            if state.as_ref().is_some_and(|s| !s.active) {
                " (incomplete)"
            } else {
                ""
            }
        );
        ensure!(
            !state.as_ref().is_some_and(|s| !s.active),
            "incomplete profile; run restore"
        );
        ensure!(
            current != Mode::Internal || hardware::edid_present(sys),
            "internal panel EDID unavailable"
        );
        if c.audio_passthrough {
            println!("audio={}", audio::status(sys, current)?);
            println!("audio_profile={}", audio::profile(sys, current)?);
        }
        return Ok(());
    }
    let leaving_external = match a.as_slice() {
        ["off"] | ["kick"] => true,
        ["toggle"] => current == Mode::External,
        ["profile", name] => state
            .as_ref()
            .is_some_and(|s| s.active && s.profile == *name),
        _ => false,
    };
    if leaving_external {
        if let Err(e) = audio::stop() {
            eprintln!("Audio stop: {e:#}; continuing display recovery");
        }
    }
    let transition = (|| -> Result<()> {
        match a.as_slice() {
            ["profile", name] => {
                ensure!(
                    c.profiles.contains_key(*name),
                    "unknown power profile: {name}"
                );
                let toggling_off = state
                    .as_ref()
                    .is_some_and(|s| s.active && s.profile == *name);
                power::restore(sys, state_path)?;
                if toggling_off {
                    hardware::route(sys, &dev, Mode::Internal)?;
                } else {
                    if current != Mode::External {
                        hardware::route(sys, &dev, Mode::External)?;
                    }
                    power::apply(sys, state_path, &c, name)?;
                }
            }
            ["kick"] => {
                power::restore(sys, state_path)?;
                hardware::route(sys, &dev, Mode::Internal)?;
                pause(3);
                hardware::route(sys, &dev, Mode::External)?;
                if let Some(s) = state.filter(|s| s.active) {
                    if c.profiles.contains_key(&s.profile) {
                        power::apply(sys, state_path, &c, &s.profile)?;
                    }
                }
            }
            ["on"] | ["off"] | ["toggle"] => {
                power::restore(sys, state_path)?;
                let target = match a[0] {
                    "on" => Mode::External,
                    "off" => Mode::Internal,
                    _ => current.flip(),
                };
                if target != current || target == Mode::Internal {
                    hardware::route(sys, &dev, target)?;
                } else {
                    println!("External route already requested");
                }
            }
            _ => unreachable!(),
        }
        Ok(())
    })();
    // Reconcile against verified SMC readback, not the requested mode. A
    // failed audio relay must never trap the user in the external route.
    let audio_result = match hardware::native(&dev) {
        Ok(mode) => {
            if let Err(e) = peripherals::publish(mode) {
                eprintln!("Peripheral state: {e:#}");
            }
            audio::sync(sys, &c, mode)
        }
        Err(e) => {
            let _ = audio::stop();
            let _ = peripherals::publish(Mode::Internal);
            Err(e)
        }
    };
    if let Err(e) = transition {
        if let Err(audio_error) = audio_result {
            eprintln!("Audio reconciliation: {audio_error:#}");
        }
        return Err(e);
    }
    audio_result
}
fn main() {
    if let Err(e) = run() {
        eprintln!("PrismSwitch: {e:#}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod install_tests {
    use super::*;
    #[test]
    fn foreign_keyboard_files_are_not_claimed() {
        let dir = std::env::temp_dir().join(format!("prism-keyd-policy-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let owned = dir.join("prismswitch.conf");
        assert!(!foreign_keyd_config(&owned).unwrap());
        fs::write(&owned, "owned").unwrap();
        fs::write(dir.join("notes.txt"), "not a config").unwrap();
        assert!(!foreign_keyd_config(&owned).unwrap());
        fs::write(dir.join("default.conf"), "foreign").unwrap();
        assert!(foreign_keyd_config(&owned).unwrap());
        fs::remove_dir_all(dir).unwrap();
    }
}
