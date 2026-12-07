// SPDX-License-Identifier: GPL-2.0-only
//! One-shot inventory of potential power-management capabilities. No
//! sysfs writes, raw SMC, SMART, input event reads, mounts or service changes.
use crate::{
    instant::{KEY_POWER, KEY_POWER2},
    os,
};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs, io,
    path::{Path, PathBuf},
};

fn value(p: impl AsRef<Path>) -> Option<String> {
    fs::read_to_string(p).ok().map(|s| s.trim().to_owned())
}

fn entries(base: &Path, prefix: &str) -> io::Result<Vec<PathBuf>> {
    let mut found = Vec::new();
    for entry in fs::read_dir(base)? {
        let entry = entry?;
        if entry.file_name().to_string_lossy().starts_with(prefix) {
            found.push(entry.path());
        }
    }
    found.sort();
    Ok(found)
}

fn unavailable(e: io::Error) -> Value {
    json!({"enumerated":false,"error_kind":format!("{:?}", e.kind()),"nodes":[]})
}

fn name(p: &Path) -> String {
    p.file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned()
}

fn inventory(base: &Path, prefix: &str, attrs: &[&str]) -> Value {
    let paths = match entries(base, prefix) {
        Ok(v) => v,
        Err(e) => return unavailable(e),
    };
    let nodes: Vec<_> = paths
        .iter()
        .map(|p| {
            let fields: BTreeMap<_, _> = attrs.iter().map(|&a| (a, value(p.join(a)))).collect();
            let driver = fs::read_link(p.join("driver"))
                .or_else(|_| fs::read_link(p.join("device/driver")))
                .ok()
                .map(|p| name(&p));
            json!({"name":name(p),"physical_path":fs::canonicalize(p).ok(),"driver":driver,"attributes":fields})
        })
        .collect();
    json!({"enumerated":true,"nodes":nodes})
}

// The supported Intel iMac kernel is x86_64. Linux emits native unsigned
// long words, most significant first; do not guess for other architectures.
fn bitmap_has(bitmap: &str, code: u16) -> Option<bool> {
    if std::env::consts::ARCH != "x86_64" {
        return None;
    }
    let words: Vec<u64> = bitmap
        .split_whitespace()
        .map(|w| u64::from_str_radix(w, 16))
        .collect::<Result<_, _>>()
        .ok()?;
    if words.is_empty() {
        return None;
    }
    let code = usize::from(code);
    Some(
        words
            .iter()
            .rev()
            .nth(code / 64)
            .is_some_and(|word| word & (1u64 << (code % 64)) != 0),
    )
}

fn power_tag(properties: &str) -> bool {
    let tags = properties
        .lines()
        .find_map(|s| s.strip_prefix("CURRENT_TAGS="))
        .or_else(|| properties.lines().find_map(|s| s.strip_prefix("TAGS=")))
        .unwrap_or_default();
    tags.split(':').any(|tag| tag == "power-switch")
}

fn udev_tag(p: &Path) -> Option<bool> {
    let path = p.to_str()?;
    let properties = os::exec("udevadm", &["info", "--query=property", "--path", path], 3).ok()?;
    Some(power_tag(&properties))
}

fn power_inputs(sys: &Path, tag: impl Fn(&Path) -> Option<bool>) -> Value {
    let paths = match entries(&sys.join("class/input"), "event") {
        Ok(v) => v,
        Err(e) => return unavailable(e),
    };
    let mut nodes = Vec::new();
    let mut candidates = 0;
    for p in paths {
        let event_name = name(&p);
        if !event_name
            .strip_prefix("event")
            .is_some_and(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
        {
            continue;
        }
        let device = p.join("device");
        let path = fs::canonicalize(&device).ok();
        let acpi_id = path.as_ref().and_then(|p| {
            p.components().find_map(|c| {
                let c = c.as_os_str().to_str()?;
                crate::instant_input::valid_acpi_id(c).then(|| c.to_owned())
            })
        });
        let acpi = acpi_id.is_some();
        let bitmap = value(device.join("capabilities/key"));
        let power = bitmap.as_deref().and_then(|b| bitmap_has(b, KEY_POWER));
        let power2 = bitmap.as_deref().and_then(|b| bitmap_has(b, KEY_POWER2));
        if !acpi && power != Some(true) && power2 != Some(true) {
            continue;
        }
        let tagged = tag(&p);
        let candidate =
            acpi && tagged == Some(true) && (power == Some(true) || power2 == Some(true));
        candidates += usize::from(candidate);
        nodes.push(json!({
            "event":event_name,"name":value(device.join("name")),
            "physical_path":path,"acpi_power_button":acpi,"acpi_id":acpi_id,
            "key_power":power,"key_power2":power2,"udev_power_switch":tagged,
            "candidate_for_manual_validation":candidate
        }));
    }
    json!({"enumerated":true,"candidate_count":candidates,"nodes":nodes})
}

// Identify the physical kernel device before consulting udev. On a
// cold boot the event node can exist before its udev tag is published.
pub fn physical_button(sys: &Path, acpi_id: &str, key: u16) -> anyhow::Result<String> {
    use anyhow::{ensure, Context};
    ensure!(
        crate::instant_input::valid_acpi_id(acpi_id) && matches!(key, KEY_POWER | KEY_POWER2),
        "invalid physical ACPI selection"
    );
    let inputs = power_inputs(sys, |_| None);
    let nodes = inputs["nodes"]
        .as_array()
        .context("missing input inventory")?;
    let field = if key == KEY_POWER {
        "key_power"
    } else {
        "key_power2"
    };
    let candidates: Vec<_> = nodes
        .iter()
        .filter(|n| {
            n["acpi_power_button"] == true
                && n["acpi_id"].as_str() == Some(acpi_id)
                && n[field] == true
        })
        .collect();
    ensure!(
        candidates.len() == 1,
        "expected exactly one physical ACPI power device, found {}",
        candidates.len()
    );
    Ok(candidates[0]["event"]
        .as_str()
        .context("missing event node")?
        .to_owned())
}

pub fn select_button(sys: &Path, acpi_id: &str, key: u16) -> anyhow::Result<String> {
    use anyhow::ensure;
    let event = physical_button(sys, acpi_id, key)?;
    ensure!(
        udev_tag(&sys.join("class/input").join(&event)) == Some(true),
        "physical ACPI device has no initialized udev power-switch tag"
    );
    Ok(event)
}

fn devno(s: &str) -> bool {
    s.split_once(':')
        .is_some_and(|(major, minor)| major.parse::<u32>().is_ok() && minor.parse::<u32>().is_ok())
}

fn mounted_devnos(contents: &str) -> Option<BTreeSet<String>> {
    contents
        .lines()
        .map(|line| {
            let id = line.split_whitespace().nth(2)?;
            devno(id).then(|| id.to_owned())
        })
        .collect()
}

fn visible_storage_usage(proc: &Path) -> Value {
    // Only the current mount namespace is observed. Device-mapper, Btrfs,
    // loop and other stacked or multi-device filesystems need extra checks.
    // Never use this inventory alone to authorize disk suspension.
    let mounts = fs::read_to_string(proc.join("self/mountinfo"))
        .ok()
        .and_then(|s| mounted_devnos(&s));
    let swaps = fs::read_to_string(proc.join("swaps")).ok().and_then(|s| {
        let mut lines = s.lines();
        lines
            .next()
            .filter(|header| header.starts_with("Filename"))?;
        Some(lines.filter(|line| !line.trim().is_empty()).count())
    });
    json!({
        "visible_mount_device_numbers":mounts,
        "visible_swap_entries":swaps,
        "note":"Current namespace only; a missing mount device number does not prove a disk is unused."
    })
}

fn block_inventory(sys: &Path, proc: &Path) -> Value {
    let base = sys.join("class/block");
    let mut section = inventory(
        &base,
        "",
        &[
            "dev",
            "partition",
            "device/model",
            "device/power/control",
            "device/power/runtime_status",
            "queue/rotational",
        ],
    );
    if let Some(nodes) = section["nodes"].as_array_mut() {
        for node in nodes {
            let Some(name) = node["name"].as_str() else {
                continue;
            };
            let device = base.join(name);
            for relation in ["holders", "slaves"] {
                let peers = entries(&device.join(relation), "")
                    .ok()
                    .map(|paths| paths.iter().map(|p| self::name(p)).collect::<Vec<_>>());
                node[relation] = json!(peers);
            }
        }
    }
    section["usage"] = visible_storage_usage(proc);
    section
}

pub fn probe(sys: &Path, proc: &Path) -> Value {
    json!({
        "schema":1,"operation":"instant_monitor_read_only_inventory",
        "model":value(sys.join("class/dmi/id/product_name")),
        "kernel_release":value(proc.join("sys/kernel/osrelease")),
        "note":"Null means unavailable/unreadable; candidates and exposed controls are not proof of safe suspension, physical power-off or TDM compatibility.",
        "cpu_idle_driver":value(sys.join("devices/system/cpu/cpuidle/current_driver")),
        "cpu_boost":value(sys.join("devices/system/cpu/cpufreq/boost")),
        "intel_pstate_no_turbo":value(sys.join("devices/system/cpu/intel_pstate/no_turbo")),
        "cpu_idle_governor":value(sys.join("devices/system/cpu/cpuidle/current_governor")),
        "cpu_idle_states_cpu0":inventory(&sys.join("devices/system/cpu/cpu0/cpuidle"),"state",&["name","desc","latency","residency","disable","usage","time"]),
        "cpu_policies":inventory(&sys.join("devices/system/cpu/cpufreq"),"policy",&["scaling_driver","scaling_available_governors","scaling_governor","cpuinfo_min_freq","cpuinfo_max_freq","scaling_min_freq","scaling_max_freq","energy_performance_preference"]),
        "pci":inventory(&sys.join("bus/pci/devices"),"",&["vendor","device","class","power/control","power/runtime_status","power/runtime_suspended_time","d3cold_allowed","power_method","power_profile","power_dpm_state","power_dpm_force_performance_level"]),
        "usb":inventory(&sys.join("bus/usb/devices"),"",&["idVendor","idProduct","bDeviceClass","bInterfaceClass","busnum","devnum","product","power/control","power/runtime_status","power/autosuspend_delay_ms","power/wakeup"]),
        "sata_hosts":inventory(&sys.join("class/scsi_host"),"host",&["proc_name","link_power_management_policy"]),
        "block":block_inventory(sys,proc),
        "network":inventory(&sys.join("class/net"),"",&["type","operstate","device/power/control","device/power/runtime_status"]),
        "drm":inventory(&sys.join("class/drm"),"card",&["status","enabled","dpms"]),
        "smc":inventory(&sys.join("bus/platform/drivers/applesmc"),"applesmc.",&["key_count"]),
        "power_inputs":power_inputs(sys, udev_tag)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn native_word_order_and_bad_bitmap() {
        if std::env::consts::ARCH == "x86_64" {
            assert_eq!(bitmap_has("10000000000000 0", KEY_POWER), Some(true));
            assert_eq!(bitmap_has("0", KEY_POWER), Some(false));
            assert_eq!(bitmap_has("invalid 0", KEY_POWER), None);
            assert_eq!(bitmap_has("", KEY_POWER), None);
            assert_eq!(bitmap_has("1000000000 0 0 0 0 0", KEY_POWER2), Some(true));
        }
    }

    #[test]
    fn mount_inventory_reports_device_numbers_without_paths() {
        let contents = "42 1 8:2 / / rw - ext4 /dev/sda2 rw\n43 42 0:27 / /home rw - tmpfs tmpfs rw\n44 42 8:2 /private /data rw - ext4 /dev/sda2 rw\n";
        let devices = mounted_devnos(contents).unwrap();
        assert_eq!(devices.into_iter().collect::<Vec<_>>(), ["0:27", "8:2"]);
        assert!(mounted_devnos("invalid").is_none());
        assert!(mounted_devnos("42 1 bad / /").is_none());
        assert!(mounted_devnos("42 1 8:2:3 / /").is_none());
    }

    #[test]
    fn prefers_current_tags_and_exact_match() {
        assert!(power_tag("CURRENT_TAGS=:seat:power-switch:"));
        assert!(power_tag("TAGS=:power-switch:"));
        assert!(!power_tag("CURRENT_TAGS=:seat:\nTAGS=:power-switch:"));
        assert!(!power_tag("TAGS=:not-power-switch:"));
    }

    #[test]
    fn physical_acpi_candidate_is_not_generic_keyboard() {
        use std::{
            os::unix::fs::symlink,
            sync::atomic::{AtomicUsize, Ordering},
        };
        static ID: AtomicUsize = AtomicUsize::new(0);
        let root = std::env::temp_dir().join(format!(
            "prismswitch-probe-{}-{}",
            std::process::id(),
            ID.fetch_add(1, Ordering::Relaxed)
        ));
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(root.clone());
        for (i, parent) in [(0, "PNP0C0C:00"), (1, "usb-keyboard"), (2, "LNXPWRBN:00")] {
            let d = root.join(parent);
            fs::create_dir_all(d.join("capabilities")).unwrap();
            fs::write(d.join("capabilities/key"), "10000000000000 0").unwrap();
            fs::write(d.join("name"), "Power Button").unwrap();
            let e = root.join(format!("class/input/event{i}"));
            fs::create_dir_all(&e).unwrap();
            symlink(d, e.join("device")).unwrap();
        }
        let result = power_inputs(&root, |p| {
            if name(p) == "event2" {
                None
            } else {
                Some(true)
            }
        });
        if std::env::consts::ARCH == "x86_64" {
            assert_eq!(result["candidate_count"], 1);
            assert_eq!(result["nodes"][0]["candidate_for_manual_validation"], true);
            assert_eq!(result["nodes"][1]["candidate_for_manual_validation"], false);
            assert_eq!(result["nodes"][2]["udev_power_switch"], Value::Null);
            assert_eq!(
                physical_button(&root, "LNXPWRBN:00", KEY_POWER).unwrap(),
                "event2"
            );
            assert!(physical_button(&root, "LNXPWRBN:00", KEY_POWER2).is_err());
            assert!(physical_button(&root, "PNP0C0C:01", KEY_POWER).is_err());
        }
        assert_eq!(
            inventory(&root.join("missing"), "", &[])["enumerated"],
            false
        );
    }
}
