// SPDX-License-Identifier: GPL-2.0-only
//! Explicit, model/kernel-qualified experiments using supported PM sysfs
//! attributes only. No raw PCI writes, driver unbind, port power-off, disk
//! sleep commands, fan overrides, or automatic choice of a device.
use crate::os;
use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeSet,
    fs,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Plan {
    pub schema: u32,
    pub model: String,
    pub kernel_release: String,
    pub actions: Vec<Action>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Action {
    RadeonLevel {
        pci: String,
        device: String,
        legacy_profile: bool,
        low: bool,
    },
    SataAlpm {
        host: String,
        device_path: String,
        policy: Alpm,
    },
    PciAuto {
        pci: String,
        vendor: String,
        device: String,
        driver: String,
    },
    UsbAuto {
        port: String,
        vendor: String,
        product: String,
        interface_classes: Vec<String>,
    },
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Alpm {
    MediumPower,
    MedPowerWithDipm,
    MinPower,
}

impl Alpm {
    fn value(self) -> &'static str {
        match self {
            Self::MediumPower => "medium_power",
            Self::MedPowerWithDipm => "med_power_with_dipm",
            Self::MinPower => "min_power",
        }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Change {
    action: Action,
    path: PathBuf,
    fingerprint: String,
    #[serde(default)]
    usb_generation: Option<[u64; 3]>,
    original: String,
    desired: String,
}

struct Resolved {
    path: PathBuf,
    fingerprint: String,
    usb_generation: Option<[u64; 3]>,
    allowed: &'static [&'static str],
    current: String,
    desired: String,
}

fn digits(s: &str) -> bool {
    !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit())
}
fn hex(s: &str, len: usize) -> bool {
    s.len() == len && s.bytes().all(|b| b.is_ascii_hexdigit())
}
fn bdf(s: &str) -> bool {
    let v: Vec<_> = s.split([':', '.']).collect();
    v.len() == 4
        && hex(v[0], 4)
        && hex(v[1], 2)
        && hex(v[2], 2)
        && matches!(v[3], "0" | "1" | "2" | "3" | "4" | "5" | "6" | "7")
        && s.as_bytes().get(4) == Some(&b':')
        && s.as_bytes().get(7) == Some(&b':')
        && s.as_bytes().get(10) == Some(&b'.')
}
fn pci_id(s: &str) -> bool {
    s.strip_prefix("0x").is_some_and(|v| hex(v, 4))
}
fn usb_port(s: &str) -> bool {
    let Some((bus, route)) = s.split_once('-') else {
        return false;
    };
    digits(bus) && route.split('.').all(digits)
}
fn driver(node: &Path) -> Result<String> {
    let link = fs::read_link(node.join("driver"))?;
    Ok(link
        .file_name()
        .and_then(|v| v.to_str())
        .context("driver name")?
        .into())
}
fn within_devices(sys: &Path, path: &Path) -> Result<PathBuf> {
    let actual = fs::canonicalize(path)?;
    let base = fs::canonicalize(sys.join("devices"))?;
    ensure!(
        actual.starts_with(&base) && actual != base,
        "PM attribute outside physical sysfs device tree"
    );
    Ok(actual)
}
fn same(node: &Path, field: &str, expected: &str) -> Result<()> {
    ensure!(
        os::read(node.join(field))? == expected,
        "hardware identity changed: {field}"
    );
    Ok(())
}
fn usb_generation(node: &Path) -> Result<[u64; 3]> {
    Ok([
        fs::metadata(node)?.ino(),
        os::read(node.join("busnum"))?.parse()?,
        os::read(node.join("devnum"))?.parse()?,
    ])
}

fn no_protected_descendants(sys: &Path, node: &Path) -> Result<()> {
    for class in ["block", "net", "sound", "video4linux", "input"] {
        let entries = match fs::read_dir(sys.join("class").join(class)) {
            Ok(entries) => entries,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e.into()),
        };
        for entry in entries {
            let path = entry?.path();
            let physical = match fs::canonicalize(&path) {
                Ok(p) => p,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
                Err(e) => return Err(e.into()),
            };
            ensure!(
                !physical.starts_with(node),
                "controller has a protected {class} descendant"
            );
        }
    }
    Ok(())
}

fn finish(
    sys: &Path,
    node: &Path,
    attr: &str,
    identity: String,
    desired: &str,
    allowed: &'static [&'static str],
) -> Result<Resolved> {
    let path = within_devices(sys, &node.join(attr))?;
    let current = os::read(&path)?;
    ensure!(
        allowed.contains(&current.as_str()) && allowed.contains(&desired),
        "unknown or unsupported PM value: {current}"
    );
    Ok(Resolved {
        path,
        fingerprint: identity,
        usb_generation: None,
        allowed,
        current,
        desired: desired.into(),
    })
}

impl Action {
    fn resolve(&self, sys: &Path) -> Result<Resolved> {
        match self {
            Self::RadeonLevel {
                pci,
                device,
                legacy_profile,
                low,
            } => {
                ensure!(bdf(pci) && pci_id(device), "invalid GPU identity");
                let node = within_devices(sys, &sys.join("bus/pci/devices").join(pci))?;
                same(&node, "vendor", "0x1002")?;
                same(&node, "device", device)?;
                ensure!(
                    os::read(node.join("class"))?.starts_with("0x03"),
                    "not a display controller"
                );
                let drv = driver(&node)?;
                ensure!(
                    matches!(drv.as_str(), "radeon" | "amdgpu"),
                    "unsupported GPU driver"
                );
                let (attr, allowed): (&str, &[&str]) = if *legacy_profile {
                    ensure!(drv == "radeon", "legacy profile requires radeon");
                    same(&node, "power_method", "profile")?;
                    ("power_profile", &["default", "auto", "low", "mid", "high"])
                } else {
                    // Restoring "manual" alone would not reconstruct custom
                    // clock masks. Do not touch custom/compute profiles.
                    (
                        "power_dpm_force_performance_level",
                        &["auto", "low", "high"],
                    )
                };
                finish(
                    sys,
                    &node,
                    attr,
                    format!("{pci}:0x1002:{device}:{drv}"),
                    if *low { "low" } else { "auto" },
                    allowed,
                )
            }
            Self::SataAlpm {
                host,
                device_path,
                policy,
            } => {
                ensure!(
                    host.strip_prefix("host").is_some_and(digits),
                    "invalid SCSI host"
                );
                let node = within_devices(sys, &sys.join("class/scsi_host").join(host))?;
                same(&node, "proc_name", "ahci")?;
                ensure!(
                    node.to_str() == Some(device_path.as_str()),
                    "SATA port identity changed"
                );
                finish(
                    sys,
                    &node,
                    "link_power_management_policy",
                    format!("{device_path}:ahci"),
                    policy.value(),
                    &[
                        "max_performance",
                        "medium_power",
                        "med_power_with_dipm",
                        "min_power",
                        "min_power_with_partial",
                    ],
                )
            }
            Self::PciAuto {
                pci,
                vendor,
                device,
                driver: expected,
            } => {
                ensure!(
                    bdf(pci) && pci_id(vendor) && pci_id(device) && !expected.is_empty(),
                    "invalid PCI identity"
                );
                let node = within_devices(sys, &sys.join("bus/pci/devices").join(pci))?;
                same(&node, "vendor", vendor)?;
                same(&node, "device", device)?;
                let class = os::read(node.join("class"))?;
                // Only known optional controller classes in this prototype.
                // Storage, GPU, NIC, bridge, audio and USB controllers are excluded.
                ensure!(
                    class.starts_with("0x0c00") || class.starts_with("0x0805"),
                    "protected or unqualified PCI class"
                );
                let drv = driver(&node)?;
                ensure!(drv == *expected, "PCI driver changed");
                finish(
                    sys,
                    &node,
                    "power/control",
                    format!("{pci}:{vendor}:{device}:{class}:{drv}"),
                    "auto",
                    &["on", "auto"],
                )
            }
            Self::UsbAuto {
                port,
                vendor,
                product,
                interface_classes,
            } => {
                ensure!(
                    usb_port(port) && hex(vendor, 4) && hex(product, 4),
                    "invalid USB leaf identity"
                );
                // Do not assume Apple proprietary devices are nonessential.
                ensure!(
                    !vendor.eq_ignore_ascii_case("05ac"),
                    "Apple USB device requires a separate hardware qualification"
                );
                let bus = sys.join("bus/usb/devices");
                let node = within_devices(sys, &bus.join(port))?;
                same(&node, "idVendor", vendor)?;
                same(&node, "idProduct", product)?;
                let class = os::read(node.join("bDeviceClass"))?;
                ensure!(
                    matches!(class.as_str(), "00" | "07" | "0b"),
                    "protected or unqualified USB device class"
                );
                let mut classes = Vec::new();
                let mut drivers = Vec::new();
                let prefix = format!("{port}:");
                let child = format!("{port}.");
                for item in fs::read_dir(&bus)? {
                    let item = item?;
                    let n = item.file_name().to_string_lossy().into_owned();
                    ensure!(!n.starts_with(&child), "USB node is not a leaf");
                    if n.starts_with(&prefix) {
                        let c = os::read(item.path().join("bInterfaceClass"))?;
                        ensure!(
                            matches!(c.as_str(), "07" | "0b"),
                            "protected or unqualified USB interface"
                        );
                        classes.push(c);
                        drivers.push(driver(&item.path())?);
                    }
                }
                classes.sort();
                let mut expected = interface_classes.clone();
                expected.sort();
                ensure!(
                    !classes.is_empty() && classes == expected,
                    "USB interfaces changed"
                );
                drivers.sort();
                let generation = usb_generation(&node)?;
                let mut resolved = finish(
                    sys,
                    &node,
                    "power/control",
                    format!("{port}:{vendor}:{product}:{classes:?}:{drivers:?}"),
                    "auto",
                    &["on", "auto"],
                )?;
                resolved.usb_generation = Some(generation);
                Ok(resolved)
            }
        }
    }
}

// On a cold boot a PCI node may already exist while DRM is still
// initializing the device and has not published the PM attributes.
fn drm_card_path(pci: &str) -> Result<String> {
    ensure!(bdf(pci), "invalid GPU identity");
    Ok(format!("/dev/dri/by-path/pci-{pci}-card"))
}

pub fn wait_ready(plan: &Plan) -> Result<()> {
    for action in &plan.actions {
        if let Action::RadeonLevel { pci, .. } = action {
            os::check_interrupt()?;
            let path = drm_card_path(pci)?;
            os::udev_wait_initialized(&path, 45)
                .with_context(|| format!("wait for qualified DRM card {pci}"))?;
        }
    }
    Ok(())
}

pub fn snapshot(sys: &Path, proc: &Path, plan: &Plan) -> Result<Vec<Change>> {
    ensure!(
        plan.schema == 1 && plan.actions.len() <= 32,
        "invalid tuning schema or too many actions"
    );
    ensure!(
        os::read(sys.join("class/dmi/id/product_name"))? == plan.model,
        "tuning model mismatch"
    );
    ensure!(
        os::read(proc.join("sys/kernel/osrelease"))? == plan.kernel_release,
        "tuning kernel mismatch; requalify"
    );
    let mut paths = BTreeSet::new();
    let mut changes = Vec::new();
    for action in &plan.actions {
        let r = action.resolve(sys)?;
        if let Action::PciAuto { pci, .. } = action {
            no_protected_descendants(
                sys,
                &within_devices(sys, &sys.join("bus/pci/devices").join(pci))?,
            )?;
        }
        ensure!(paths.insert(r.path.clone()), "duplicate PM attribute");
        if r.current != r.desired {
            changes.push(Change {
                action: action.clone(),
                path: r.path,
                fingerprint: r.fingerprint,
                usb_generation: r.usb_generation,
                original: r.current,
                desired: r.desired,
            });
        }
    }
    Ok(changes)
}

fn resolve_change(sys: &Path, change: &Change) -> Result<Resolved> {
    let r = change.action.resolve(sys)?;
    ensure!(
        r.path == change.path
            && r.fingerprint == change.fingerprint
            && r.usb_generation == change.usb_generation
            && r.desired == change.desired
            && r.allowed.contains(&change.original.as_str()),
        "PM device identity or policy changed"
    );
    ensure!(
        r.current == change.original || r.current == change.desired,
        "PM setting changed by another owner; refusing overwrite"
    );
    Ok(r)
}

// Caller durably records the complete snapshot before any mutation.
pub fn apply(sys: &Path, changes: &[Change]) -> Result<()> {
    for change in changes {
        os::check_interrupt()?;
        let r = resolve_change(sys, change)?;
        if let Action::PciAuto { pci, .. } = &change.action {
            no_protected_descendants(
                sys,
                &within_devices(sys, &sys.join("bus/pci/devices").join(pci))?,
            )?;
        }
        os::set(&r.path, &change.desired)?;
    }
    for change in changes {
        let r = resolve_change(sys, change)?;
        ensure!(r.current == change.desired, "PM readback mismatch");
    }
    Ok(())
}

pub fn restore(sys: &Path, changes: &[Change]) -> Result<()> {
    let mut failures = Vec::new();
    for change in changes.iter().rev() {
        let result = (|| -> Result<()> {
            // A removed USB device has no live setting left to restore.
            // If replaced, never write the saved setting to the new device.
            if let Action::UsbAuto { port, .. } = &change.action {
                ensure!(usb_port(port), "invalid journal USB port");
                match fs::symlink_metadata(sys.join("bus/usb/devices").join(port)) {
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                        eprintln!("PM restore: removed USB leaf {port}; no live setting remains");
                        return Ok(());
                    }
                    Err(e) => return Err(e.into()),
                    Ok(_) => {
                        let node = within_devices(sys, &sys.join("bus/usb/devices").join(port))?;
                        let generation = usb_generation(&node)?;
                        let original = change
                            .usb_generation
                            .context("missing USB generation in recovery journal")?;
                        if generation != original {
                            eprintln!("PM restore: USB leaf {port} replaced; leaving new device untouched");
                            return Ok(());
                        }
                    }
                }
            }
            let r = resolve_change(sys, change)?;
            os::set(&r.path, &change.original)
        })();
        if let Err(e) = result {
            failures.push(format!("{}: {e:#}", change.path.display()));
        }
    }
    if !failures.is_empty() {
        bail!("PM rollback incomplete: {}", failures.join("; "));
    }
    Ok(())
}

pub fn preview() -> Result<()> {
    use std::io::Read;
    let mut bytes = Vec::new();
    std::io::stdin()
        .lock()
        .take(65537)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= 65536, "oversized PM plan");
    let plan: Plan = serde_json::from_slice(&bytes)?;
    let changes = snapshot(Path::new("/sys"), Path::new("/proc"), &plan)?;
    println!("{}", serde_json::to_string_pretty(&changes)?);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    use std::sync::atomic::{AtomicUsize, Ordering};
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    struct Fixture(PathBuf);
    impl Fixture {
        fn new() -> Self {
            let p = std::env::temp_dir().join(format!(
                "prism-pm-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            fs::create_dir(&p).unwrap();
            Self(p)
        }
        fn put(&self, p: &str, s: &str) {
            let p = self.0.join(p);
            fs::create_dir_all(p.parent().unwrap()).unwrap();
            fs::write(p, s).unwrap();
        }
        fn link(&self, p: &str, target: impl AsRef<Path>) {
            let p = self.0.join(p);
            fs::create_dir_all(p.parent().unwrap()).unwrap();
            symlink(target, p).unwrap();
        }
        fn pci(&self, class: &str) -> Action {
            let d = "sys/devices/pci0000:00/0000:00:02.0";
            self.put(&format!("{d}/vendor"), "0x1002");
            self.put(&format!("{d}/device"), "0x1234");
            self.put(&format!("{d}/class"), class);
            self.put(&format!("{d}/power/control"), "on");
            self.put(&format!("{d}/power_dpm_force_performance_level"), "auto");
            self.link(&format!("{d}/driver"), "/drivers/radeon");
            self.link("sys/bus/pci/devices/0000:00:02.0", self.0.join(d));
            Action::RadeonLevel {
                pci: "0000:00:02.0".into(),
                device: "0x1234".into(),
                legacy_profile: false,
                low: true,
            }
        }
        fn plan(&self, actions: Vec<Action>) -> Plan {
            self.put("sys/class/dmi/id/product_name", "iMac11,1");
            self.put("proc/sys/kernel/osrelease", "test-kernel");
            Plan {
                schema: 1,
                model: "iMac11,1".into(),
                kernel_release: "test-kernel".into(),
                actions,
            }
        }
        fn snap(&self, p: &Plan) -> Result<Vec<Change>> {
            snapshot(&self.0.join("sys"), &self.0.join("proc"), p)
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
    #[test]
    fn drm_wait_path_uses_exact_qualified_pci_identity() {
        assert_eq!(
            drm_card_path("0000:01:00.0").unwrap(),
            "/dev/dri/by-path/pci-0000:01:00.0-card"
        );
        assert!(drm_card_path("../card0").is_err());
    }
    #[test]
    fn reversible_gpu_and_conflict() {
        let f = Fixture::new();
        let a = f.pci("0x030000");
        let p = f.plan(vec![a]);
        let c = f.snap(&p).unwrap();
        let sys = f.0.join("sys");
        assert_eq!(c.len(), 1);
        apply(&sys, &c).unwrap();
        assert_eq!(os::read(&c[0].path).unwrap(), "low");
        restore(&sys, &c).unwrap();
        assert_eq!(os::read(&c[0].path).unwrap(), "auto");
        os::set(&c[0].path, "high").unwrap();
        assert!(apply(&sys, &c).is_err());
        assert!(restore(&sys, &c).is_err());
        assert_eq!(os::read(&c[0].path).unwrap(), "high");
    }
    #[test]
    fn rejects_duplicates_wrong_kernel_and_protected_pci() {
        let f = Fixture::new();
        let a = f.pci("0x030000");
        let p = f.plan(vec![a.clone(), a]);
        assert!(f.snap(&p).is_err());
        let mut p = f.plan(vec![Action::PciAuto {
            pci: "0000:00:02.0".into(),
            vendor: "0x1002".into(),
            device: "0x1234".into(),
            driver: "radeon".into(),
        }]);
        assert!(f.snap(&p).is_err());
        p.kernel_release = "different".into();
        assert!(f.snap(&p).is_err());
    }
    #[test]
    fn storage_policy_exact_identity_and_reverse() {
        let f = Fixture::new();
        let d = "sys/devices/pci0000:00/ata1/host0/scsi_host/host0";
        f.put(&format!("{d}/proc_name"), "ahci");
        f.put(
            &format!("{d}/link_power_management_policy"),
            "max_performance",
        );
        f.link("sys/class/scsi_host/host0", f.0.join(d));
        let p = f.plan(vec![Action::SataAlpm {
            host: "host0".into(),
            device_path: f.0.join(d).to_str().unwrap().into(),
            policy: Alpm::MedPowerWithDipm,
        }]);
        let c = f.snap(&p).unwrap();
        let sys = f.0.join("sys");
        apply(&sys, &c).unwrap();
        assert_eq!(os::read(&c[0].path).unwrap(), "med_power_with_dipm");
        restore(&sys, &c).unwrap();
        assert_eq!(os::read(&c[0].path).unwrap(), "max_performance");
    }
    #[test]
    fn refuses_custom_gpu_mode_and_tampered_restore_value() {
        let f = Fixture::new();
        let a = f.pci("0x030000");
        let p = f.plan(vec![a]);
        let mut c = f.snap(&p).unwrap();
        let sys = f.0.join("sys");
        apply(&sys, &c).unwrap();
        c[0].original = "manual".into();
        assert!(restore(&sys, &c).is_err());
        assert_eq!(os::read(&c[0].path).unwrap(), "low");
        os::set(&c[0].path, "manual").unwrap();
        assert!(f.snap(&p).is_err());
    }

    #[test]
    fn optional_pci_rejects_protected_descendants() {
        let f = Fixture::new();
        f.pci("0x080501");
        let p = f.plan(vec![Action::PciAuto {
            pci: "0000:00:02.0".into(),
            vendor: "0x1002".into(),
            device: "0x1234".into(),
            driver: "radeon".into(),
        }]);
        let c = f.snap(&p).unwrap();
        let sys = f.0.join("sys");
        apply(&sys, &c).unwrap();
        let d = "sys/devices/pci0000:00/0000:00:02.0/mmc0/mmcblk0";
        f.put(&format!("{d}/dev"), "179:0");
        f.link("sys/class/block/mmcblk0", f.0.join(d));
        assert!(f.snap(&p).is_err());
        // Restore the original rather than leaving autosuspend enabled.
        restore(&sys, &c).unwrap();
        assert_eq!(os::read(&c[0].path).unwrap(), "on");
    }

    #[test]
    fn usb_replacement_and_protected_interfaces_are_not_modified() {
        let f = Fixture::new();
        let d = "sys/devices/pci0000:00/usb1/1-2";
        for (field, v) in [
            ("idVendor", "1234"),
            ("idProduct", "5678"),
            ("bDeviceClass", "00"),
            ("busnum", "1"),
            ("devnum", "2"),
            ("power/control", "on"),
        ] {
            f.put(&format!("{d}/{field}"), v);
        }
        f.put(&format!("{d}/1-2:1.0/bInterfaceClass"), "07");
        f.link(&format!("{d}/1-2:1.0/driver"), "/drivers/usblp");
        f.link("sys/bus/usb/devices/1-2", f.0.join(d));
        f.link(
            "sys/bus/usb/devices/1-2:1.0",
            f.0.join(format!("{d}/1-2:1.0")),
        );
        let p = f.plan(vec![Action::UsbAuto {
            port: "1-2".into(),
            vendor: "1234".into(),
            product: "5678".into(),
            interface_classes: vec!["07".into()],
        }]);
        let c = f.snap(&p).unwrap();
        let sys = f.0.join("sys");
        apply(&sys, &c).unwrap();
        assert_eq!(os::read(&c[0].path).unwrap(), "auto");
        restore(&sys, &c).unwrap();
        assert_eq!(os::read(&c[0].path).unwrap(), "on");
        apply(&sys, &c).unwrap();
        f.put(&format!("{d}/devnum"), "3");
        restore(&sys, &c).unwrap();
        assert_eq!(os::read(&c[0].path).unwrap(), "auto");
        f.put(&format!("{d}/1-2:1.0/bInterfaceClass"), "03");
        assert!(f.snap(&p).is_err());
    }

    #[test]
    fn no_path_traversal_or_unqualified_usb() {
        assert!(!bdf("0000:00:02/0"));
        assert!(!usb_port("1-2/../x"));
        assert!(usb_port("1-2.3"));
        let f = Fixture::new();
        let _ = f.pci("0x030000");
        let p = f.plan(vec![Action::UsbAuto {
            port: "1-2".into(),
            vendor: "05ac".into(),
            product: "1234".into(),
            interface_classes: vec!["07".into()],
        }]);
        assert!(f.snap(&p).is_err());
    }
}
