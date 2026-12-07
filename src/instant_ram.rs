// SPDX-License-Identifier: GPL-2.0-only
//! Experimental initrd-only handoff. The distro owns root-device discovery
//! and the mount unit; PrismSwitch verifies the explicit root identity and
//! requests the native systemd switch-root only after monitor cleanup.
use crate::{instant_boot, os};
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use serde_json::Value;
use std::{
    fs,
    path::{Path, PathBuf},
};

const FLAG: &str = "prismswitch.ram=1";
const TARGET: &str = "rd.systemd.unit=prismswitch-ram.target";
const SETTINGS: &str = "/etc/prismswitch/ram.json";
const REQUEST: &str = "/run/prismswitch/ram-handoff-request";
const MOUNT: &str = "sysroot.mount";
const ROOT: &str = "/sysroot";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Settings {
    enabled: bool,
    root_uuid: String,
    fs_type: String,
    fs_root: String,
    os_id: String,
}

fn uuid(s: &str) -> bool {
    s.len() == 36
        && s.bytes().enumerate().all(|(i, b)| {
            if matches!(i, 8 | 13 | 18 | 23) {
                b == b'-'
            } else {
                b.is_ascii_hexdigit() && !b.is_ascii_uppercase()
            }
        })
}
fn identifier(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 64
        && s.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
}
impl Settings {
    fn validate(&self) -> Result<()> {
        ensure!(self.enabled, "RAM Monitor is disabled");
        ensure!(
            uuid(&self.root_uuid),
            "qualify a canonical root filesystem UUID"
        );
        ensure!(
            matches!(self.fs_type.as_str(), "ext4" | "xfs" | "btrfs"),
            "unsupported root filesystem"
        );
        ensure!(
            self.fs_root.starts_with('/')
                && self.fs_root.len() <= 256
                && self.fs_root.split('/').all(|c| c != "."
                    && c != ".."
                    && c.bytes().all(
                        |b| b.is_ascii_alphanumeric() || matches!(b, b'@' | b'_' | b'-' | b'.')
                    )),
            "invalid filesystem root/subvolume"
        );
        ensure!(
            self.fs_type == "btrfs" || self.fs_root == "/",
            "subvolume requires btrfs"
        );
        ensure!(identifier(&self.os_id), "invalid expected OS ID");
        Ok(())
    }
    fn device(&self) -> String {
        format!("/dev/disk/by-uuid/{}", self.root_uuid)
    }
}

pub fn selected(cmdline: &str) -> bool {
    let words: Vec<_> = cmdline.split_whitespace().collect();
    words
        .iter()
        .filter(|w| w.starts_with("prismswitch.ram="))
        .count()
        == 1
        && words.contains(&FLAG)
        && words
            .iter()
            .filter(|w| w.starts_with("rd.systemd.unit="))
            .count()
            == 1
        && words.contains(&TARGET)
        && !words.iter().any(|w| w.starts_with("prismswitch.instant="))
        && words
            .iter()
            .filter(|w| w.starts_with("systemd.unit="))
            .count()
            <= 1
        && words
            .iter()
            .filter(|w| w.starts_with("systemd.unit="))
            .all(|w| *w == "systemd.unit=graphical.target")
}

fn root_selected(cmdline: &str, settings: &Settings) -> bool {
    let expected = format!("root=UUID={}", settings.root_uuid);
    let words: Vec<_> = cmdline
        .split_whitespace()
        .filter(|w| w.starts_with("root="))
        .collect();
    words == [expected.as_str()]
}

fn ram_mounts(mountinfo: &str, swaps: &str) -> Result<()> {
    // Conservative allowlist: overlays, FUSE, network filesystems and
    // unknown backing stores do not constitute evidence of a RAM root.
    let mut root = 0;
    for line in mountinfo.lines() {
        let (left, right) = line.split_once(" - ").context("invalid mountinfo")?;
        let mut left = left.split_whitespace();
        let dev = left.nth(2).context("missing mount device")?;
        let mountpoint = left.nth(1).context("missing mountpoint")?;
        let fs = right
            .split_whitespace()
            .next()
            .context("missing filesystem type")?;
        ensure!(
            dev.starts_with("0:")
                && matches!(
                    fs,
                    "tmpfs"
                        | "ramfs"
                        | "rootfs"
                        | "devtmpfs"
                        | "proc"
                        | "sysfs"
                        | "cgroup"
                        | "cgroup2"
                        | "devpts"
                        | "securityfs"
                        | "tracefs"
                        | "debugfs"
                        | "configfs"
                        | "bpf"
                        | "efivarfs"
                        | "mqueue"
                        | "hugetlbfs"
                        | "pstore"
                        | "rpc_pipefs"
                        | "fusectl"
                        | "nsfs"
                ),
            "non-RAM or unqualified mounted filesystem: {mountpoint} ({fs})"
        );
        if mountpoint == "/" {
            ensure!(
                matches!(fs, "tmpfs" | "ramfs" | "rootfs"),
                "root is not RAM"
            );
            root += 1;
        }
    }
    ensure!(root == 1, "expected exactly one RAM root mount");
    let mut lines = swaps.lines();
    ensure!(
        lines.next().is_some_and(|s| s.starts_with("Filename"))
            && lines.all(|s| s.trim().is_empty()),
        "swap is active or unreadable"
    );
    Ok(())
}

pub fn gate() -> Result<()> {
    ensure!(os::root(), "run as root");
    ensure!(
        selected(&fs::read_to_string("/proc/cmdline")?)
            && Path::new("/etc/initrd-release").is_file(),
        "RAM handoff requires the explicit experimental systemd initrd entry"
    );
    Ok(())
}
pub fn ready() -> Result<()> {
    gate()?;
    let settings = load()?;
    ensure!(
        root_selected(&fs::read_to_string("/proc/cmdline")?, &settings),
        "boot root UUID differs from the qualified RAM root"
    );
    ram_mounts(
        &fs::read_to_string("/proc/self/mountinfo")?,
        &fs::read_to_string("/proc/swaps")?,
    )
}
/// Acknowledge only from the actual controller, after input arming and
/// monitor publication. The one-shot verifier may wait for native network
/// activation without blocking the physical Power event loop.
pub fn monitor_armed() -> Result<()> {
    ready()?;
    ensure!(instant_boot::owned(), "no active monitor transaction");
    let cmdline = fs::read_to_string("/proc/cmdline")?;
    if cmdline
        .split_whitespace()
        .any(|v| v == "prismswitch.ram_auto=1")
    {
        ensure!(
            cmdline
                .split_whitespace()
                .any(|v| v == "prismswitch.ram_trial=1"),
            "automatic RAM readiness requires the recovery guard"
        );
        os::exec(
            "systemctl",
            &["--no-block", "start", "prismswitch-ram-ready.service"],
            10,
        )?;
    }
    Ok(())
}
fn load() -> Result<Settings> {
    let s: Settings = serde_json::from_slice(&instant_boot::secure_read(Path::new(SETTINGS))?)?;
    s.validate()?;
    Ok(s)
}
pub fn request() -> Result<()> {
    ready()?;
    ensure!(
        !instant_boot::owned(),
        "restore Instant Monitor hardware first"
    );
    os::atomic(Path::new(REQUEST), b"1\n", 0o600)
}

fn unit_property(prop: &str) -> Result<String> {
    os::exec("systemctl", &["show", "-p", prop, "--value", MOUNT], 8)
}
fn mount_verified(reply: &Value, settings: &Settings) -> bool {
    reply["filesystems"].as_array().is_some_and(|rows| {
        rows.len() == 1
            && rows[0]["target"] == ROOT
            && rows[0]["uuid"] == settings.root_uuid
            && rows[0]["fstype"] == settings.fs_type
            && rows[0]["fsroot"] == settings.fs_root
    })
}
fn verified_path(root: &Path, relative: &str) -> Result<PathBuf> {
    let p = fs::canonicalize(root.join(relative))?;
    ensure!(
        p.starts_with(root) && p.is_file(),
        "root file escapes or is missing: {relative}"
    );
    Ok(p)
}
fn verified_systemd(root: &Path) -> Result<PathBuf> {
    // Merged-/usr and legacy split-/usr distributions. An existing
    // invalid/escaping preferred file is never silently bypassed.
    match fs::symlink_metadata(root.join("usr/lib/systemd/systemd")) {
        Ok(_) => verified_path(root, "usr/lib/systemd/systemd"),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            verified_path(root, "lib/systemd/systemd")
        }
        Err(e) => Err(e.into()),
    }
}
fn verified_os_release(root: &Path) -> Result<PathBuf> {
    // os-release(5): /etc takes precedence; only a genuinely missing
    // entry permits the vendor fallback. Reject a broken or escaping link.
    match fs::symlink_metadata(root.join("etc/os-release")) {
        Ok(_) => verified_path(root, "etc/os-release"),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            verified_path(root, "usr/lib/os-release")
        }
        Err(e) => Err(e.into()),
    }
}
fn os_matches(text: &str, id: &str) -> bool {
    let ids: Vec<_> = text.lines().filter_map(|s| s.strip_prefix("ID=")).collect();
    ids.len() == 1 && (ids[0] == id || ids[0] == format!("\"{id}\"") || ids[0] == format!("'{id}'"))
}

pub fn handoff(state: &Path, lock: &Path) -> Result<()> {
    ready()?;
    instant_boot::invocation()?;
    instant_boot::require_inactive("prismswitch-instant.service")?;
    let _guard = os::lock(lock)?;
    ensure!(
        !instant_boot::owned() && !state.exists(),
        "hardware recovery remains incomplete"
    );
    ensure!(
        instant_boot::secure_read(Path::new(REQUEST))? == b"1\n",
        "no explicit RAM handoff request"
    );
    let s = load()?;
    for unit in [
        "initrd-parse-etc.service",
        "initrd-cleanup.service",
        "initrd-switch-root.target",
        "initrd-switch-root.service",
    ] {
        ensure!(
            os::exec(
                "systemctl",
                &["show", "-p", "LoadState", "--value", unit],
                8
            )? == "loaded",
            "native initrd transition unit unavailable: {unit}"
        );
    }
    let device = s.device();
    // Only the native, previously qualified mount unit is accepted. Do
    // not guess a partition, unlock a disk, or mount a different root.
    ensure!(
        unit_property("LoadState")? == "loaded"
            && unit_property("ActiveState")? == "inactive"
            && unit_property("Where")? == ROOT
            && unit_property("What")? == device,
        "sysroot.mount differs from the qualified UUID or is not inactive"
    );
    let fs_type = unit_property("Type")?;
    ensure!(
        fs_type.is_empty() || fs_type == "auto" || fs_type == s.fs_type,
        "sysroot.mount filesystem type differs from qualification"
    );
    os::udev_wait_initialized(&device, 15)?;
    os::check_interrupt()?;
    // The device wait may have overlapped other initrd jobs; reconfirm
    // the RAM-only state and the mount's inactivity immediately before
    // our one-shot transition.
    ready()?;
    ensure!(
        unit_property("ActiveState")? == "inactive" && unit_property("What")? == device,
        "sysroot.mount changed while waiting"
    );
    let result = (|| -> Result<()> {
        os::exec("systemctl", &["start", MOUNT], 90)?;
        let info = os::exec(
            "findmnt",
            &[
                "--json",
                "--mountpoint",
                ROOT,
                "--output",
                "TARGET,FSTYPE,UUID,FSROOT",
            ],
            8,
        )?;
        ensure!(
            mount_verified(&serde_json::from_str(&info)?, &s),
            "mounted root identity mismatch"
        );
        let root = Path::new(ROOT);
        let init = verified_systemd(root)?;
        use std::os::unix::fs::PermissionsExt;
        ensure!(
            fs::metadata(init)?.permissions().mode() & 0o111 != 0,
            "root systemd not executable"
        );
        let release = verified_os_release(root)?;
        ensure!(
            os_matches(&fs::read_to_string(release)?, &s.os_id),
            "mounted root OS ID mismatch"
        );
        os::check_interrupt()?;
        // Never carry the opt-in request into the normal system's /run.
        fs::remove_file(REQUEST)?;
        // Use the native initrd lifecycle. Parsing the installed fstab
        // triggers initrd-cleanup.service on success, which isolates
        // initrd-switch-root.target before PID1 replaces its root.
        if let Err(e) = os::exec(
            "systemctl",
            &["--no-block", "start", "initrd-parse-etc.service"],
            15,
        ) {
            os::atomic(Path::new(REQUEST), b"1\n", 0o600)?;
            return Err(e);
        }
        Ok(())
    })();
    if let Err(e) = result {
        // This transaction started with an inactive mount. Leave the
        // recovery request available and return to the initrd console.
        if let Err(stop) = os::exec("systemctl", &["stop", MOUNT], 45) {
            return Err(e.context(format!("sysroot cleanup also failed: {stop:#}")));
        }
        return Err(e);
    }
    Ok(())
}

// Read-only R1 inventory on the installed system. A draft is never
// enabled automatically; finding a root UUID is not hardware qualification.
fn os_id(text: &str) -> Option<String> {
    let ids: Vec<_> = text.lines().filter_map(|s| s.strip_prefix("ID=")).collect();
    if ids.len() != 1 {
        return None;
    }
    let raw = ids[0];
    let id = raw
        .strip_prefix('"')
        .and_then(|v| v.strip_suffix('"'))
        .or_else(|| raw.strip_prefix('\'').and_then(|v| v.strip_suffix('\'')))
        .unwrap_or(raw);
    identifier(id).then(|| id.to_owned())
}
fn draft(root: &Value, id: &str) -> Option<Value> {
    let s = Settings {
        enabled: true,
        root_uuid: root["uuid"].as_str()?.to_owned(),
        fs_type: root["fstype"].as_str()?.to_owned(),
        fs_root: root["fsroot"].as_str()?.to_owned(),
        os_id: id.to_owned(),
    };
    s.validate().ok()?;
    Some(serde_json::json!({
        "enabled":false, "root_uuid":s.root_uuid, "fs_type":s.fs_type,
        "fs_root":s.fs_root, "os_id":s.os_id
    }))
}
fn executable(name: &str) -> bool {
    use std::os::unix::fs::PermissionsExt;
    std::env::var_os("PATH").is_some_and(|paths| {
        std::env::split_paths(&paths)
            .map(|dir| dir.join(name))
            .any(|p| {
                fs::metadata(p).is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
            })
    })
}
pub fn plan() -> Result<()> {
    use serde_json::json;
    use std::collections::BTreeMap;
    let info = os::exec(
        "findmnt",
        &[
            "--json",
            "--mountpoint",
            "/",
            "--output",
            "TARGET,FSTYPE,UUID,FSROOT,SOURCE",
        ],
        8,
    )
    .ok()
    .and_then(|s| serde_json::from_str::<Value>(&s).ok())
    .unwrap_or(Value::Null);
    let root = info["filesystems"]
        .as_array()
        .filter(|v| v.len() == 1)
        .and_then(|v| v.first())
        .filter(|v| v["target"] == "/");
    let id = fs::read_to_string("/etc/os-release")
        .ok()
        .and_then(|s| os_id(&s));
    let candidate = root.zip(id.as_deref()).and_then(|(r, id)| draft(r, id));
    let kernel = os::read("/proc/sys/kernel/osrelease").ok();
    let module_tree = kernel.as_ref().is_some_and(|k| {
        Path::new("/usr/lib/modules").join(k).is_dir() || Path::new("/lib/modules").join(k).is_dir()
    });
    let tools: BTreeMap<_, _> = [
        "systemctl",
        "systemd-inhibit",
        "busctl",
        "udevadm",
        "findmnt",
        "runuser",
        "timeout",
        "mkinitcpio",
        "mkinitramfs",
        "dracut",
        "bootctl",
        "grub-reboot",
        "grub2-reboot",
        "grubby",
        "pipewire",
        "pipewire-pulse",
        "wireplumber",
        "pactl",
        "amixer",
        "alsaloop",
        "sshd",
        "ssh",
        "usbip",
        "usbipd",
        "sudo",
        "fuser",
        "bash",
        "modprobe",
        "ip",
    ]
    .into_iter()
    .map(|n| (n, executable(n)))
    .collect();
    let assets: BTreeMap<_, _> = [
        "/usr/local/libexec/prismswitch/SmcDumpKey",
        "/usr/local/libexec/prismswitch/camera-lease",
        "/usr/local/share/prismswitch/alsa-imac11-1.conf",
        "/etc/prismswitch/config.json",
    ]
    .into_iter()
    .map(|n| (n, Path::new(n).is_file()))
    .collect();
    let source_kind = root.and_then(|r| r["source"].as_str()).map(|s| {
        if s.starts_with("/dev/mapper/") || s.starts_with("/dev/dm-") {
            "device_mapper"
        } else if s.starts_with("/dev/") {
            "block_candidate"
        } else {
            "other"
        }
    });
    let matching_root_arg = candidate
        .as_ref()
        .and_then(|r| r["root_uuid"].as_str())
        .map(|uuid| {
            let expected = format!("root=UUID={uuid}");
            fs::read_to_string("/proc/cmdline").is_ok_and(|s| {
                s.split_whitespace()
                    .filter(|w| w.starts_with("root="))
                    .collect::<Vec<_>>()
                    == [expected.as_str()]
            })
        });
    println!(
        "{}",
        serde_json::to_string_pretty(&json!({
            "schema":1,"operation":"instant_ram_read_only_plan",
            "kernel_release":kernel,"kernel_module_tree_present":module_tree,
            "root_filesystem":root.and_then(|r|r["fstype"].as_str()),
            "root_source_kind":source_kind,"os_id":id,"root_argument_matches_draft":matching_root_arg,
            "disabled_settings_draft":candidate,"tools_on_path":tools,"installed_assets":assets,
            "activation_allowed":false,
            "note":"No image built, no secret read, no device mounted or changed. Root stack, modules, credentials, native generator, peripheral services and actual iMac require qualification. Run outside energy measurements."
        }))?
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn settings() -> Settings {
        Settings {
            enabled: true,
            root_uuid: "15433bfe-9d79-4307-ae15-e3bd4d65a027".into(),
            fs_type: "ext4".into(),
            fs_root: "/".into(),
            os_id: "cachyos".into(),
        }
    }
    #[test]
    fn split_usr_systemd_is_allowed_but_escape_is_not() {
        let root = std::env::temp_dir().join(format!("prism-split-usr-{}", std::process::id()));
        fs::create_dir_all(root.join("lib/systemd")).unwrap();
        fs::write(root.join("lib/systemd/systemd"), b"fixture").unwrap();
        assert_eq!(
            verified_systemd(&root).unwrap(),
            root.join("lib/systemd/systemd")
        );
        fs::create_dir_all(root.join("usr/lib/systemd")).unwrap();
        std::os::unix::fs::symlink("/dev/null", root.join("usr/lib/systemd/systemd")).unwrap();
        assert!(verified_systemd(&root).is_err());
        fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn installed_root_draft_is_always_disabled() {
        let r =
            json!({"uuid":"15433bfe-9d79-4307-ae15-e3bd4d65a027","fstype":"btrfs","fsroot":"/@"});
        let d = draft(&r, "cachyos").unwrap();
        assert_eq!(d["enabled"], false);
        assert_eq!(d["fs_root"], "/@");
        assert!(draft(&json!({"fstype":"zfs","fsroot":"/"}), "cachyos").is_none());
        assert_eq!(
            os_id("NAME=X\nID=\"cachyos\"\n").as_deref(),
            Some("cachyos")
        );
        assert_eq!(os_id("ID=cachyos\nID=other\n"), None);
    }
    #[test]
    fn exact_initrd_opt_in_and_root_identity() {
        let s = settings();
        let args = format!("quiet {FLAG} {TARGET} root=UUID={}", s.root_uuid);
        assert!(selected(&args));
        assert!(root_selected(&args, &s));
        assert!(!selected(&format!("{args} prismswitch.instant=1")));
        assert!(!selected(&format!("{args} rd.systemd.unit=other.target")));
        assert!(!selected(&format!(
            "{args} systemd.unit=prismswitch-ram.target"
        )));
        assert!(!root_selected(&format!("{args} root=/dev/sda"), &s));
    }
    #[test]
    fn rejects_disk_overlay_swap_and_missing_root() {
        let ram = "1 0 0:1 / / rw - tmpfs tmpfs rw\n2 1 0:2 / /proc rw - proc proc rw\n";
        let swaps = "Filename Type Size Used Priority\n";
        assert!(ram_mounts(ram, swaps).is_ok());
        assert!(ram_mounts(
            &format!("{ram}3 1 0:9 / /sys/fs/fuse/connections rw - fusectl fusectl rw\n"),
            swaps
        )
        .is_ok());
        assert!(ram_mounts(
            &format!("{ram}3 1 0:9 / /data rw - fuse.sshfs remote rw\n"),
            swaps
        )
        .is_err());
        assert!(ram_mounts(
            &format!("{ram}3 1 8:1 / /data rw - ext4 /dev/sda1 rw\n"),
            swaps
        )
        .is_err());
        assert!(ram_mounts(
            &format!("{ram}3 1 0:9 / /data rw - overlay overlay rw\n"),
            swaps
        )
        .is_err());
        assert!(ram_mounts(ram, &format!("{swaps}/dev/sda2 partition 1 0 -2\n")).is_err());
        assert!(ram_mounts("", swaps).is_err());
    }
    #[test]
    fn os_release_uses_authoritative_etc_and_fails_closed() {
        use std::os::unix::fs::symlink;
        let root = std::env::temp_dir().join(format!(
            "prism-os-release-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        fs::create_dir(&root).unwrap();
        fs::create_dir_all(root.join("etc")).unwrap();
        fs::create_dir_all(root.join("usr/lib")).unwrap();
        fs::write(root.join("usr/lib/os-release"), "ID=arch\n").unwrap();
        assert_eq!(
            verified_os_release(&root).unwrap(),
            root.join("usr/lib/os-release")
        );
        fs::write(root.join("etc/os-release"), "ID=cachyos\n").unwrap();
        let authoritative = verified_os_release(&root).unwrap();
        assert!(os_matches(
            &fs::read_to_string(authoritative).unwrap(),
            "cachyos"
        ));
        fs::remove_file(root.join("etc/os-release")).unwrap();
        symlink("/etc/os-release", root.join("etc/os-release")).unwrap();
        assert!(verified_os_release(&root).is_err());
        fs::remove_file(root.join("etc/os-release")).unwrap();
        symlink("missing", root.join("etc/os-release")).unwrap();
        assert!(verified_os_release(&root).is_err());
        fs::remove_file(root.join("etc/os-release")).unwrap();
        symlink("../usr/lib/os-release", root.join("etc/os-release")).unwrap();
        assert_eq!(
            verified_os_release(&root).unwrap(),
            root.join("usr/lib/os-release")
        );
        fs::remove_dir_all(&root).unwrap();
    }
    #[test]
    fn root_mount_identity_and_os_are_strict() {
        let mut s = settings();
        assert!(s.validate().is_ok());
        let reply = json!({"filesystems":[{"target":ROOT,"fstype":"ext4","uuid":s.root_uuid,"fsroot":"/"}]});
        assert!(mount_verified(&reply, &s));
        s.fs_root = "/@".into();
        assert!(!mount_verified(&reply, &s));
        assert!(s.validate().is_err());
        assert!(os_matches("NAME=\"CachyOS\"\nID=cachyos\n", "cachyos"));
        assert!(!os_matches("ID=cachyos\nID=other\n", "cachyos"));
        assert!(!os_matches("ID_LIKE=cachyos\n", "cachyos"));
    }
}
