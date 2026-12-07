// SPDX-License-Identifier: GPL-2.0-only
//! Experimental, cold-boot-only integration. Units are not installed by
//! the normal installer. All hardware changes use existing PrismSwitch
//! transactions; a root-owned runtime journal permits post-mortem recovery.
use crate::{
    audio,
    config::{self, Config},
    hardware::{self, Mode},
    instant::{KEY_POWER, KEY_POWER2},
    instant_input, instant_pm, instant_ram, os, peripherals, power,
};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{fs, os::unix::fs::MetadataExt, path::Path, time::Duration};

const OPT_IN: &str = "/etc/prismswitch/instant.json";
const OWNED: &str = "/run/prismswitch/instant-owned.json";
const SYS: &str = "/sys";
const UNIT: &str = "prismswitch-instant.service";
const WHO: &str = "PrismSwitch-Instant";
const BOOT_FLAG: &str = "prismswitch.instant=1";
const BOOT_TARGET: &str = "systemd.unit=prismswitch-instant.target";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Settings {
    enabled: bool,
    button_acpi_id: String,
    #[serde(default)]
    additional_button_acpi_ids: Vec<String>,
    button_key: u16,
    network_unit: String,
    ssh_unit: String,
    cpu_profile: Option<String>,
    #[serde(default)]
    pm: Option<instant_pm::Plan>,
}

impl Settings {
    fn validate(&self) -> Result<()> {
        ensure!(self.enabled, "Instant Monitor is disabled");
        ensure!(
            instant_input::valid_button_ids(&self.button_acpi_id, &self.additional_button_acpi_ids)
                && matches!(self.button_key, KEY_POWER | KEY_POWER2),
            "qualify a physical ACPI power button first"
        );
        ensure!(
            matches!(
                self.network_unit.as_str(),
                "NetworkManager.service" | "systemd-networkd.service"
            ),
            "select a supported local network manager"
        );
        ensure!(
            matches!(
                self.ssh_unit.as_str(),
                "sshd.service" | "ssh.service" | "ssh.socket"
            ),
            "select the existing SSH server unit"
        );
        Ok(())
    }
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Owned {
    schema: u32,
    smc_device: String,
    config: Config,
    #[serde(default)]
    pm: Vec<instant_pm::Change>,
}

fn boot_selected(cmdline: &str) -> bool {
    let words: Vec<_> = cmdline.split_whitespace().collect();
    words
        .iter()
        .filter(|w| w.starts_with("prismswitch.instant="))
        .count()
        == 1
        && words.contains(&BOOT_FLAG)
        && words
            .iter()
            .filter(|w| w.starts_with("systemd.unit="))
            .count()
            == 1
        && words.contains(&BOOT_TARGET)
}
fn gate() -> Result<()> {
    ensure!(os::root(), "run as root");
    let cmdline = fs::read_to_string("/proc/cmdline")?;
    if instant_ram::selected(&cmdline) {
        return instant_ram::gate();
    }
    ensure!(
        boot_selected(&cmdline)
            && !cmdline
                .split_whitespace()
                .any(|w| w.starts_with("prismswitch.ram=")),
        "Instant Monitor requires the explicit experimental cold-boot entry"
    );
    Ok(())
}
fn ram_boot() -> Result<bool> {
    Ok(instant_ram::selected(&fs::read_to_string("/proc/cmdline")?))
}
pub(crate) fn invocation() -> Result<()> {
    ensure!(
        std::env::var("INVOCATION_ID")
            .is_ok_and(|s| s.len() == 32 && s.bytes().all(|b| b.is_ascii_hexdigit())),
        "run through the experimental systemd service"
    );
    Ok(())
}

pub(crate) fn secure_read(path: &Path) -> Result<Vec<u8>> {
    use std::{io::Read, os::unix::fs::OpenOptionsExt};
    let mut f = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC)
        .open(path)
        .with_context(|| format!("open {}", path.display()))?;
    let m = f.metadata()?;
    ensure!(
        m.is_file() && m.uid() == 0 && m.mode() & 0o022 == 0 && m.len() <= 65536,
        "unsafe Instant Monitor settings or recovery file"
    );
    let mut out = Vec::new();
    f.by_ref().take(65537).read_to_end(&mut out)?;
    ensure!(
        out.len() <= 65536,
        "oversized Instant Monitor settings or recovery file"
    );
    Ok(out)
}

fn inhibitor_owned(reply: &Value, parent: u32) -> bool {
    reply["type"] == "a(ssssuu)"
        && reply["data"]
            .as_array()
            .filter(|data| data.len() == 1)
            .and_then(|data| data[0].as_array())
            .is_some_and(|rows| {
                rows.iter().any(|row| {
                    let Some(r) = row.as_array() else {
                        return false;
                    };
                    if r.len() != 6 || r[1] != WHO || r[3] != "block" || r[4] != 0 || r[5] != parent
                    {
                        return false;
                    }
                    let Some(what) = r[0].as_str() else {
                        return false;
                    };
                    ["handle-power-key", "sleep", "idle"]
                        .iter()
                        .all(|w| what.split(':').any(|v| v == *w))
                })
            })
}

fn verify_inhibitor() -> Result<()> {
    let reply = os::exec(
        "busctl",
        &[
            "--system",
            "--json=short",
            "call",
            "org.freedesktop.login1",
            "/org/freedesktop/login1",
            "org.freedesktop.login1.Manager",
            "ListInhibitors",
        ],
        8,
    )?;
    // SAFETY: getppid is a side-effect-free POSIX query.
    let parent = u32::try_from(unsafe { libc::getppid() })?;
    ensure!(
        parent > 1 && inhibitor_owned(&serde_json::from_str(&reply)?, parent),
        "required power/sleep/idle inhibitor is not owned by the systemd-inhibit parent"
    );
    Ok(())
}

pub fn inhibitor_test() -> Result<()> {
    ensure!(os::root(), "run as root");
    verify_inhibitor()?;
    println!("Instant Monitor: inherited logind inhibitor verified");
    Ok(())
}

pub fn input_test_gate() -> Result<()> {
    ensure!(os::root(), "run as root");
    // A bare initramfs in the explicitly marked QEMU test has no logind.
    // On a real workstation, require the same verified temporary inhibitor
    // before inviting a physical Power press.
    let cmdline = fs::read_to_string("/proc/cmdline")?;
    let model = os::read("/sys/class/dmi/id/product_name").unwrap_or_default();
    if cmdline
        .split_whitespace()
        .any(|w| w == "prismswitch.input-test=1")
        && (model.contains("QEMU") || model.starts_with("Standard PC"))
        && os::read("/proc/1/comm")?.as_str() != "systemd"
    {
        return Ok(());
    }
    verify_inhibitor()
}

fn unit_state(unit: &str) -> Result<String> {
    os::exec(
        "systemctl",
        &["show", "-p", "ActiveState", "--value", unit],
        8,
    )
}
pub(crate) fn require_inactive(unit: &str) -> Result<()> {
    ensure!(
        matches!(unit_state(unit)?.as_str(), "inactive" | "failed"),
        "{unit} must not already be running"
    );
    Ok(())
}
fn start_required(unit: &str) -> Result<()> {
    os::exec("systemctl", &["start", unit], 45)?;
    ensure!(
        unit_state(unit)? == "active",
        "required unit not active: {unit}"
    );
    Ok(())
}

fn verify_pm_ownership(settings: &Settings) -> Result<()> {
    if settings.cpu_profile.is_none() && settings.pm.as_ref().is_none_or(|p| p.actions.is_empty()) {
        return Ok(());
    }
    for unit in [
        "tlp.service",
        "power-profiles-daemon.service",
        "tuned.service",
        "auto-cpufreq.service",
        "laptop-mode.service",
    ] {
        require_inactive(unit)
            .with_context(|| format!("coordinate PM owner {unit} before enabling tuning"))?;
    }
    Ok(())
}

fn prepare(settings: &Settings, c: &Config) -> Result<()> {
    // Refuse to stop a logged-in desktop or change the current boot target.
    for unit in ["graphical.target", "display-manager.service"] {
        require_inactive(unit)?;
    }
    ensure!(
        c.audio_passthrough && !c.user.is_empty(),
        "configure DP audio and the existing paired peripheral account first"
    );
    if let Some(profile) = &settings.cpu_profile {
        ensure!(
            c.profiles.contains_key(profile),
            "unknown cold-boot CPU profile"
        );
    }
    let uid = os::exec("id", &["-u", &c.user], 5)?.parse::<u32>()?;
    ensure!(uid != 0, "root audio user is not supported");
    start_required(&settings.network_unit)?;
    start_required(&settings.ssh_unit)?;
    start_required(&format!("user@{uid}.service"))?;
    // Use the existing user's native manager and sockets; no auto-login,
    // new transport, password, global linger or graphical session.
    os::userctl(
        &c.user,
        &[
            "start",
            "pipewire.socket",
            "pipewire-pulse.socket",
            "wireplumber.service",
        ],
    )?;
    ensure!(
        ["/usr/bin/usbip", "/usr/sbin/usbip"]
            .iter()
            .any(|p| Path::new(p).is_file())
            && ["/usr/bin/usbipd", "/usr/sbin/usbipd"]
                .iter()
                .any(|p| Path::new(p).is_file()),
        "install the existing USB/IP peripheral prerequisites"
    );
    Ok(())
}
fn verify_microphone(c: &Config) -> Result<()> {
    let args = os::user_command(&c.user, &["pactl", "get-default-source"])?;
    let source = os::exec("runuser", &args, 10)?;
    ensure!(
        !source.is_empty() && !source.ends_with(".monitor"),
        "headless microphone source unavailable"
    );
    Ok(())
}

fn journal() -> Result<Option<Owned>> {
    let path = Path::new(OWNED);
    match fs::symlink_metadata(path) {
        Ok(_) => {
            let j: Owned = serde_json::from_slice(&secure_read(path)?)?;
            ensure!(
                j.schema == 1 && hardware::valid_smc_name(&j.smc_device),
                "invalid Instant recovery record"
            );
            j.config.validate()?;
            Ok(Some(j))
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e.into()),
    }
}

pub fn owned() -> bool {
    // A corrupt/unreadable journal must block normal hardware mutators too.
    !matches!(fs::symlink_metadata(OWNED), Err(e) if e.kind() == std::io::ErrorKind::NotFound)
}

fn save_owned(j: &Owned) -> Result<()> {
    ensure!(
        !owned(),
        "recover existing Instant Monitor transaction first"
    );
    let bytes = serde_json::to_vec_pretty(j)?;
    ensure!(bytes.len() <= 65536, "oversized Instant recovery journal");
    os::atomic(Path::new(OWNED), &bytes, 0o600)
}

trait Recovery {
    fn unpublish(&mut self) -> Result<()>;
    fn stop_audio(&mut self) -> Result<()>;
    fn restore_tuning(&mut self) -> Result<()>;
    fn restore_power(&mut self) -> Result<()>;
    fn restore_display(&mut self) -> Result<()>;
    fn clear(&mut self) -> Result<()>;
}

fn recover_steps(r: &mut impl Recovery) -> Result<()> {
    // Attempt every independent rollback even if one fails. Never discard
    // the journal or start a desktop after a partial restoration.
    let mut failures = Vec::new();
    for (name, result) in [
        ("peripherals", r.unpublish()),
        ("audio", r.stop_audio()),
        ("tuning", r.restore_tuning()),
        ("power", r.restore_power()),
        ("display", r.restore_display()),
    ] {
        if let Err(e) = result {
            failures.push(format!("{name}: {e:#}"));
        }
    }
    ensure!(
        failures.is_empty(),
        "Instant recovery incomplete: {}",
        failures.join("; ")
    );
    r.clear()
}

struct LiveRecovery<'a> {
    j: &'a Owned,
    state: &'a Path,
}
impl Recovery for LiveRecovery<'_> {
    fn unpublish(&mut self) -> Result<()> {
        peripherals::publish(Mode::Internal)
    }
    fn stop_audio(&mut self) -> Result<()> {
        audio::stop()
    }
    fn restore_tuning(&mut self) -> Result<()> {
        instant_pm::restore(Path::new(SYS), &self.j.pm)
    }
    fn restore_power(&mut self) -> Result<()> {
        power::restore_headless(Path::new(SYS), self.state)
    }
    fn restore_display(&mut self) -> Result<()> {
        let sys = Path::new(SYS);
        hardware::recover_binding(sys, &self.j.config, &self.j.smc_device)?;
        let dev = hardware::device(sys, &self.j.config)?;
        ensure!(
            dev.file_name().and_then(|n| n.to_str()) == Some(self.j.smc_device.as_str()),
            "SMC identity changed"
        );
        // Even if MVHR is already internal, retrain if the internal EDID
        // is missing. Do not claim visible pixels from a mux register.
        if hardware::native(&dev)? != Mode::Internal || !hardware::edid_present(sys) {
            hardware::route(sys, &dev, Mode::Internal)?;
        }
        hardware::verify_automatic_fans(sys)?;
        ensure!(
            hardware::native(&dev)? == Mode::Internal && hardware::edid_present(sys),
            "internal route/EDID recovery not verified"
        );
        Ok(())
    }
    fn clear(&mut self) -> Result<()> {
        fs::remove_file(OWNED)?;
        Ok(())
    }
}

fn cleanup_locked(state: &Path) -> Result<()> {
    if let Some(j) = journal()? {
        recover_steps(&mut LiveRecovery { j: &j, state })?;
    }
    Ok(())
}

fn start_computer() -> Result<()> {
    ensure!(!owned(), "Instant recovery journal still present");
    os::check_interrupt()?;
    let state = os::exec("systemctl", &["show", "-p", "SystemState", "--value"], 8)?;
    ensure!(
        matches!(
            state.as_str(),
            "initializing" | "starting" | "running" | "degraded"
        ),
        "not starting graphical.target during manager state {state}"
    );
    // Starting is additive, not isolate; no existing session is terminated.
    os::exec("systemctl", &["start", "graphical.target"], 90)?;
    ensure!(
        unit_state("graphical.target")? == "active"
            && unit_state("display-manager.service")? == "active",
        "graphical target or display manager not active"
    );
    Ok(())
}

pub fn monitor(config_path: &Path, state: &Path, lock: &Path) -> Result<()> {
    gate()?;
    invocation()?;
    verify_inhibitor()?;
    if ram_boot()? {
        instant_ram::ready()?;
    }
    let settings: Settings = serde_json::from_slice(&secure_read(Path::new(OPT_IN))?)?;
    settings.validate()?;
    let c = config::load(config_path)?;
    let sys = Path::new(SYS);
    // Keep ownership across the one-shot cold monitor session. Existing
    // mutating commands cannot race the route, power or peripheral changes.
    let guard = os::lock(lock)?;
    ensure!(
        !owned() && !state.exists(),
        "restore earlier transactions first"
    );
    let dev = hardware::device(sys, &c)?;
    let original = hardware::native(&dev)?;
    let name = dev
        .file_name()
        .and_then(|n| n.to_str())
        .context("SMC device name")?;
    ensure!(
        hardware::valid_smc_name(name),
        "unsupported SMC device name"
    );
    hardware::verify_automatic_fans(sys)?;
    let buttons = instant_input::open_buttons(
        &settings.button_acpi_id,
        &settings.additional_button_acpi_ids,
        settings.button_key,
    )?;
    prepare(&settings, &c)?;
    if ram_boot()? {
        instant_ram::ready()?;
    }
    verify_inhibitor()?;
    os::check_interrupt()?;
    verify_pm_ownership(&settings)?;
    let pm = match &settings.pm {
        Some(plan) => {
            // The DRM card must finish initialization even when optional
            // tuning has to be skipped following a kernel upgrade.
            instant_pm::wait_ready(plan)?;
            if os::read("/proc/sys/kernel/osrelease")? == plan.kernel_release {
                instant_pm::snapshot(sys, Path::new("/proc"), plan)?
            } else {
                eprintln!("Instant Monitor: optional PM plan is from another kernel; using untuned hardware until requalified");
                Vec::new()
            }
        }
        None => Vec::new(),
    };
    let owned = Owned {
        schema: 1,
        smc_device: name.to_owned(),
        config: c.clone(),
        pm,
    };
    save_owned(&owned)?;

    // If any step fails or is interrupted, the service's ExecStopPost
    // runs cleanup in a fresh process (also after SIGKILL).
    if original != Mode::External {
        hardware::route(sys, &dev, Mode::External)?;
    }
    if let Some(profile) = &settings.cpu_profile {
        power::apply_headless(sys, state, &c, profile)?;
    }
    instant_pm::apply(sys, &owned.pm)?;
    peripherals::publish(Mode::External)?;
    // A missing source clock must not force a surprise computer boot.
    // Preserve native DP routing and allow an explicit audio-sync/kick.
    if let Err(e) = audio::sync(sys, &c, Mode::External) {
        eprintln!("Instant Monitor: audio pending; use audio-sync after source returns: {e:#}");
    }
    if let Err(e) = verify_microphone(&c) {
        eprintln!("Instant Monitor: microphone not yet verified: {e:#}");
    }
    verify_inhibitor()?;
    // The durable journal gates normal mutators. Release the transaction
    // lock while idle so diagnostics and explicit headless link recovery
    // remain available. No other profile can take ownership.
    drop(guard);
    instant_input::wait_buttons_armed(buttons, || {
        if ram_boot()? {
            instant_ram::monitor_armed()?;
        }
        Ok(())
    })?;
    os::check_interrupt()?;
    verify_inhibitor()?;
    let guard = os::lock_wait(lock, Duration::from_secs(90))?;
    cleanup_locked(state)?;
    drop(guard);
    if ram_boot()? {
        instant_ram::request()
    } else {
        start_computer()
    }
}

// Caller owns the existing transaction lock. Only the two recovery
// actions that preserve the headless power policy are accepted.
pub fn headless_action(action: &str) -> Result<()> {
    gate()?;
    let j = journal()?.context("Instant Monitor recovery record missing")?;
    let sys = Path::new(SYS);
    let dev = hardware::device(sys, &j.config)?;
    ensure!(
        dev.file_name().and_then(|n| n.to_str()) == Some(j.smc_device.as_str()),
        "SMC identity changed"
    );
    let result = if action == "kick" {
        (|| -> Result<()> {
            audio::stop()?;
            hardware::route(sys, &dev, Mode::Internal)?;
            os::pause(3);
            hardware::route(sys, &dev, Mode::External)
        })()
    } else {
        ensure!(action == "audio-sync", "unsupported headless action");
        Ok(())
    };
    // Even on route failure, reconcile peer leases with observed routing.
    // The cold-boot CPU policy is deliberately not restored/reapplied here.
    let reconcile = match hardware::native(&dev) {
        Ok(mode) => (|| -> Result<()> {
            peripherals::publish(mode)?;
            audio::sync(sys, &j.config, mode)?;
            if mode == Mode::External {
                verify_microphone(&j.config)?;
            }
            Ok(())
        })(),
        Err(e) => {
            let _ = peripherals::publish(Mode::Internal);
            let _ = audio::stop();
            Err(e)
        }
    };
    if let Err(e) = result {
        if let Err(r) = reconcile {
            eprintln!("Headless recovery reconciliation: {r:#}");
        }
        return Err(e);
    }
    reconcile
}

pub fn cleanup(state: &Path, lock: &Path) -> Result<()> {
    gate()?;
    let _guard = os::lock_wait(lock, Duration::from_secs(90))?;
    cleanup_locked(state)
}

pub fn recover(state: &Path, lock: &Path, manual: bool) -> Result<()> {
    gate()?;
    if manual {
        // Explicit SSH/console recovery; stopping the monitor unit invokes
        // its post-mortem cleanup. Never stop the normal desktop.
        if let Err(e) = os::exec("systemctl", &["stop", UNIT], 250) {
            eprintln!("Monitor service stop: {e:#}; checking recovery journal");
        }
    } else {
        invocation()?;
    }
    // A timed-out stop may leave the monitor waiting on evdev. Its idle
    // transaction lock is free, so acquiring that lock alone is insufficient.
    require_inactive(UNIT)?;
    let guard = os::lock_wait(lock, Duration::from_secs(90))?;
    cleanup_locked(state)?;
    drop(guard);
    if ram_boot()? {
        instant_ram::request()?;
        os::exec(
            "systemctl",
            &["--no-block", "start", "prismswitch-ram-handoff.service"],
            10,
        )?;
        Ok(())
    } else {
        start_computer()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn exact_opt_in_and_no_ambiguous_boot_parameters() {
        assert!(boot_selected(
            "quiet systemd.unit=prismswitch-instant.target prismswitch.instant=1"
        ));
        for bad in ["quiet", "prismswitch.instant=1", "systemd.unit=prismswitch-instant.target",
            "systemd.unit=prismswitch-instant.target prismswitch.instant=0",
            "systemd.unit=prismswitch-instant.target systemd.unit=graphical.target prismswitch.instant=1",
            "systemd.unit=prismswitch-instant.target prismswitch.instant=1 prismswitch.instant=0"] {
            assert!(!boot_selected(bad));
        }
    }
    #[test]
    fn lock_must_belong_to_parent_and_cover_all_three_actions() {
        let valid = json!({"type":"a(ssssuu)","data":[[[
            "sleep:idle:handle-power-key",WHO,"reason","block",0,42
        ]]]});
        assert!(inhibitor_owned(&valid, 42));
        assert!(!inhibitor_owned(&valid, 43));
        let mut bad = valid.clone();
        bad["data"][0][0][0] = json!("sleep:idle");
        assert!(!inhibitor_owned(&bad, 42));
        bad = valid.clone();
        bad["data"][0][0][3] = json!("delay");
        assert!(!inhibitor_owned(&bad, 42));
        assert!(!inhibitor_owned(&json!({"data":[]}), 42));
    }
    #[test]
    fn settings_fail_closed() {
        let mut s = Settings {
            enabled: true,
            button_acpi_id: "LNXPWRBN:00".into(),
            additional_button_acpi_ids: vec![],
            button_key: KEY_POWER,
            network_unit: "NetworkManager.service".into(),
            ssh_unit: "sshd.service".into(),
            cpu_profile: None,
            pm: None,
        };
        assert!(s.validate().is_ok());
        s.enabled = false;
        assert!(s.validate().is_err());
        s.enabled = true;
        s.network_unit = "graphical.target".into();
        assert!(s.validate().is_err());
        s.network_unit = "systemd-networkd.service".into();
        s.button_acpi_id = "event0".into();
        assert!(s.validate().is_err());
    }
    #[derive(Default)]
    struct Mock {
        fail: Option<&'static str>,
        calls: Vec<&'static str>,
    }
    impl Mock {
        fn act(&mut self, step: &'static str) -> Result<()> {
            self.calls.push(step);
            if self.fail == Some(step) {
                anyhow::bail!("fixture failure")
            }
            Ok(())
        }
    }
    impl Recovery for Mock {
        fn unpublish(&mut self) -> Result<()> {
            self.act("peripherals")
        }
        fn stop_audio(&mut self) -> Result<()> {
            self.act("audio")
        }
        fn restore_tuning(&mut self) -> Result<()> {
            self.act("tuning")
        }
        fn restore_power(&mut self) -> Result<()> {
            self.act("power")
        }
        fn restore_display(&mut self) -> Result<()> {
            self.act("display")
        }
        fn clear(&mut self) -> Result<()> {
            self.act("clear")
        }
    }
    #[test]
    fn rollback_all_independent_steps_and_keep_journal_on_failure() {
        for failed in ["peripherals", "audio", "tuning", "power", "display"] {
            let mut r = Mock {
                fail: Some(failed),
                ..Default::default()
            };
            assert!(recover_steps(&mut r).is_err());
            assert_eq!(
                r.calls,
                ["peripherals", "audio", "tuning", "power", "display"]
            );
        }
        let mut r = Mock::default();
        recover_steps(&mut r).unwrap();
        assert_eq!(
            r.calls,
            [
                "peripherals",
                "audio",
                "tuning",
                "power",
                "display",
                "clear"
            ]
        );
    }
}
