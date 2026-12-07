// SPDX-License-Identifier: GPL-2.0-only
//! Request the desktop's own reboot confirmation, never reboot as root.
//! Only enabled explicitly by an administrator with a qualified RAM entry.
use crate::{config::Config, hardware, instant_boot, os};
use anyhow::{bail, ensure, Context, Result};
use std::{collections::BTreeMap, path::Path};

const NEXT: &str = "/etc/prismswitch/ram-next.conf";
const HELPER: &str = "/usr/local/libexec/prismswitch/prismswitch-ram-trial.py";
const REFRESH: &str = "/usr/local/libexec/prismswitch/prismswitch-limine-refresh.py";

fn properties(text: &str) -> Result<BTreeMap<&str, &str>> {
    let mut result = BTreeMap::new();
    for line in text.lines() {
        let (key, value) = line.split_once('=').context("invalid property")?;
        ensure!(
            !key.is_empty() && result.insert(key, value).is_none(),
            "duplicate property"
        );
    }
    Ok(result)
}

fn plan(text: &str) -> Result<(&str, &str)> {
    let p = properties(text)?;
    ensure!(p.len() == 2, "invalid RAM boot plan");
    let image = *p.get("RAM_IMAGE").context("missing RAM_IMAGE")?;
    let hash = *p.get("RAM_SHA256").context("missing RAM_SHA256")?;
    ensure!(
        image.starts_with("/boot/")
            && !image.split('/').any(|v| v == "..")
            && image
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"/._+-".contains(&b)),
        "invalid RAM image path"
    );
    ensure!(
        hash.len() == 64
            && hash
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)),
        "invalid RAM image digest"
    );
    Ok((image, hash))
}

fn local_session(text: &str, user: &str, uid: &str) -> Result<()> {
    let p = properties(text)?;
    ensure!(
        p.get("Name") == Some(&user)
            && p.get("User") == Some(&uid)
            && p.get("Active") == Some(&"yes")
            && p.get("Remote") == Some(&"no")
            && p.get("Class") == Some(&"user")
            && p.get("LockedHint") == Some(&"no")
            && matches!(p.get("Type").copied(), Some("x11" | "wayland")),
        "no unlocked local graphical session for the paired account"
    );
    Ok(())
}

fn session(user: &str, uid: &str) -> Result<String> {
    let id = os::exec(
        "loginctl",
        &["show-seat", "seat0", "-p", "ActiveSession", "--value"],
        5,
    )?;
    ensure!(
        !id.is_empty() && id.bytes().all(|b| b.is_ascii_alphanumeric()),
        "no active local session"
    );
    let info = os::exec(
        "loginctl",
        &[
            "show-session",
            &id,
            "-p",
            "Name",
            "-p",
            "User",
            "-p",
            "Active",
            "-p",
            "Remote",
            "-p",
            "Class",
            "-p",
            "LockedHint",
            "-p",
            "Type",
        ],
        5,
    )?;
    local_session(&info, user, uid)?;
    Ok(id)
}

fn root_file(path: &str) -> Result<()> {
    use std::os::unix::fs::MetadataExt;
    let m = std::fs::symlink_metadata(path)?;
    ensure!(
        m.is_file() && m.uid() == 0 && m.mode() & 0o022 == 0,
        "unsafe installed RAM helper"
    );
    Ok(())
}

fn user_bus(user: &str, args: &[&str]) -> Result<String> {
    let mut command = vec!["/usr/bin/busctl", "--user"];
    command.extend(args);
    os::exec("runuser", &os::user_command(user, &command)?, 10)
}

#[derive(Debug, PartialEq, Eq)]
enum Prompt {
    Plasma,
    Gnome,
}

fn prompt(kde: bool, gnome: bool) -> Result<Prompt> {
    match (kde, gnome) {
        (true, false) => Ok(Prompt::Plasma),
        (false, true) => Ok(Prompt::Gnome),
        _ => bail!(
            "no unique supported native reboot dialog; save work and reboot from your desktop"
        ),
    }
}

pub fn request(config: &Path) -> Result<()> {
    ensure!(
        os::root(),
        "run sudo prismswitch ultra-eco or use the opt-in physical shortcut"
    );
    ensure!(
        !Path::new("/etc/initrd-release").exists() && !instant_boot::owned(),
        "already in Instant Monitor; use the Power button to enter the desktop"
    );
    ensure!(
        os::active("systemctl", &["is-active", "--quiet", "graphical.target"]),
        "a running graphical desktop is required"
    );
    ensure!(
        os::active(
            "systemctl",
            &["is-active", "--quiet", "prismswitch-ram-next.service"]
        ),
        "no qualified automatic RAM boot backend is active"
    );
    let c: Config = serde_json::from_slice(&instant_boot::secure_read(config)?)?;
    c.validate()?;
    ensure!(
        !c.user.is_empty(),
        "configure the paired non-root local account"
    );
    let uid = os::exec("id", &["-u", &c.user], 5)?;
    ensure!(
        uid.parse::<u32>().is_ok_and(|n| n > 0),
        "invalid local account"
    );
    let id = session(&c.user, &uid)?;
    // The shutdown hook deliberately preserves an existing EFI selection.
    // Do not suggest a RAM restart if another selection is already pending.
    let vars =
        std::fs::read_dir("/sys/firmware/efi/efivars").context("EFI variables unavailable")?;
    for entry in vars {
        ensure!(
            !entry?
                .file_name()
                .to_string_lossy()
                .starts_with("LoaderEntryOneShot-"),
            "another one-shot boot selection is pending"
        );
    }
    // No firmware writes or restart until the existing clean-shutdown hook.
    root_file(HELPER)?;
    root_file(REFRESH)?;
    let raw = String::from_utf8(instant_boot::secure_read(Path::new(NEXT))?)?;
    let (image, digest) = plan(&raw)?;
    ensure!(
        os::exec(
            "/usr/bin/python3",
            &[
                "-B",
                HELPER,
                "--check-next",
                "--image",
                image,
                "--sha256",
                digest
            ],
            25
        )? == "PRISM_RAM_NEXT_BOOT_VALID",
        "RAM entry has not been qualified"
    );
    {
        let _lock = os::lock(Path::new("/run/lock/prismswitch.lock"))?;
        ensure!(!instant_boot::owned(), "Instant Monitor owns the hardware");
        let sys = Path::new("/sys");
        let dev = hardware::device(sys, &c)?;
        ensure!(
            hardware::native(&dev)? == hardware::Mode::Internal && hardware::edid_present(sys),
            "return to the internal display (normal toggle) before requesting Ultra Eco"
        );
    }
    let has_owner = |name| -> Result<bool> {
        let reply = user_bus(
            &c.user,
            &[
                "call",
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "NameHasOwner",
                "s",
                name,
            ],
        )?;
        match reply.as_str() {
            "b true" => Ok(true),
            "b false" => Ok(false),
            _ => bail!("invalid D-Bus ownership reply"),
        }
    };
    let choice = prompt(
        has_owner("org.kde.LogoutPrompt")?,
        has_owner("org.gnome.SessionManager")?,
    )?;
    ensure!(session(&c.user, &uid)? == id, "active session changed");
    match choice {
        Prompt::Plasma => user_bus(
            &c.user,
            &[
                "call",
                "org.kde.LogoutPrompt",
                "/LogoutPrompt",
                "org.kde.LogoutPrompt",
                "promptReboot",
            ],
        )?,
        Prompt::Gnome => user_bus(
            &c.user,
            &[
                "call",
                "org.gnome.SessionManager",
                "/org/gnome/SessionManager",
                "org.gnome.SessionManager",
                "Reboot",
            ],
        )?,
    };
    println!("Confirm the desktop's normal restart after saving your work. The qualified shutdown hook selects RAM for the next boot.");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_unlocked_local_user_session() {
        let valid =
            "Name=demo\nUser=1000\nActive=yes\nRemote=no\nClass=user\nLockedHint=no\nType=wayland";
        assert!(local_session(valid, "demo", "1000").is_ok());
        for (old, new) in [
            ("Remote=no", "Remote=yes"),
            ("LockedHint=no", "LockedHint=yes"),
            ("Class=user", "Class=greeter"),
            ("Type=wayland", "Type=tty"),
            ("Active=yes", "Active=no"),
            ("User=1000", "User=1001"),
        ] {
            assert!(local_session(&valid.replace(old, new), "demo", "1000").is_err());
        }
    }
    #[test]
    fn boot_plan_is_not_shell() {
        let valid = format!("RAM_IMAGE=/boot/example.img\nRAM_SHA256={}", "a".repeat(64));
        assert!(plan(&valid).is_ok());
        assert!(plan(&valid.replace("example.img", "../etc/shadow")).is_err());
        assert!(plan(&valid.replace("example.img", "$(cmd)")).is_err());
        assert!(plan(&format!("{valid}\nRAM_IMAGE=/boot/other")).is_err());
    }
    #[test]
    fn native_prompts_only() {
        assert_eq!(prompt(true, false).unwrap(), Prompt::Plasma);
        assert_eq!(prompt(false, true).unwrap(), Prompt::Gnome);
        assert!(prompt(false, false).is_err());
        assert!(prompt(true, true).is_err());
    }
}
