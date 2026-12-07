// SPDX-License-Identifier: GPL-2.0-only
//! Desktop-independent, administrator-configured restart into a qualified
//! monitor appliance. Never unlock a session or override shutdown inhibitors.
use crate::{config::Config, hardware, instant_boot, os, power};
use anyhow::{ensure, Context, Result};
use std::path::Path;

const BACKEND: &str = "prismswitch-ram-next.service";
const BUS: &str = "org.freedesktop.login1";
const OBJECT: &str = "/org/freedesktop/login1";
const MANAGER: &str = "org.freedesktop.login1.Manager";

/// The installed boot backend's reload action performs read-only preflight.
/// logind flag 1 (SD_LOGIND_ROOT_CHECK_INHIBITORS) honors even weak locks
/// for root, and is supported by old as well as current systemd versions.
/// Never fall back to a forced, soft, kexec or inhibitor-blind reboot.
fn restart(
    mut run: impl FnMut(&str, &[&str], u64) -> Result<String>,
    check_only: bool,
) -> Result<()> {
    ensure!(
        run(
            "systemctl",
            &["show", "-p", "ActiveState", "--value", BACKEND],
            5
        )? == "active",
        "no qualified automatic RAM boot backend is active"
    );
    ensure!(
        run(
            "systemctl",
            &["show", "-p", "CanReload", "--value", BACKEND],
            5
        )? == "yes",
        "the RAM boot backend needs the qualified preflight integration"
    );
    run("systemctl", &["reload", BACKEND], 50)
        .context("RAM boot preflight failed; no restart requested")?;
    let methods = run(
        "busctl",
        &["--system", "introspect", BUS, OBJECT, MANAGER],
        5,
    )?;
    ensure!(
        methods.lines().any(|line| {
            let mut fields = line.split_whitespace();
            fields.next() == Some(".RebootWithFlags")
                && fields.next() == Some("method")
                && fields.next() == Some("t")
        }),
        "logind does not expose an inhibitor-aware privileged restart"
    );
    ensure!(
        run(
            "busctl",
            &[
                "--system",
                "get-property",
                BUS,
                OBJECT,
                MANAGER,
                "PreparingForShutdown"
            ],
            5
        )? == "b false",
        "shutdown already in progress"
    );
    ensure!(
        run(
            "busctl",
            &[
                "--system",
                "--allow-interactive-authorization=no",
                "call",
                BUS,
                OBJECT,
                MANAGER,
                "CanReboot"
            ],
            5
        )? == "s \"yes\"",
        "logind cannot authorize a noninteractive restart"
    );
    if !check_only {
        os::check_interrupt()?;
        run(
            "busctl",
            &[
                "--system",
                "--allow-interactive-authorization=no",
                "call",
                BUS,
                OBJECT,
                MANAGER,
                "RebootWithFlags",
                "t",
                "1",
            ],
            15,
        )
        .context("logind refused restart (check active shutdown inhibitors)")?;
    }
    Ok(())
}

pub fn request(config: &Path, check_only: bool) -> Result<()> {
    ensure!(
        os::root(),
        "run sudo prismswitch ultra-eco or use the configured physical shortcut"
    );
    ensure!(
        !Path::new("/etc/initrd-release").exists(),
        "already in the RAM appliance"
    );
    let _lock = os::lock(Path::new("/run/lock/prismswitch.lock"))?;
    ensure!(
        !instant_boot::owned() && !Path::new("/run/prismswitch/ram-handoff-request").exists(),
        "Instant Monitor owns the hardware; use Power to return to the installed system"
    );
    ensure!(
        !power::state(Path::new("/run/prismswitch/eco.json"))?.is_some_and(|s| !s.active),
        "incomplete power profile; restore before restarting"
    );
    let c: Config = serde_json::from_slice(&instant_boot::secure_read(config)?)?;
    c.validate()?;
    let sys = Path::new("/sys");
    hardware::device(sys, &c)?;
    hardware::verify_automatic_fans(sys)?;
    restart(
        |program, args, seconds| os::exec(program, args, seconds),
        check_only,
    )?;
    if check_only {
        println!("PRISM_ULTRA_ECO_PREFLIGHT_PASS (no reboot or firmware selection)");
    } else {
        println!("Ultra Eco restart requested through logind; the clean-shutdown hook selects the qualified RAM boot.");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use anyhow::bail;

    fn fixture(program: &str, args: &[&str]) -> Result<String> {
        Ok(match (program, args) {
            ("systemctl", ["show", "-p", "ActiveState", "--value", BACKEND]) => "active",
            ("systemctl", ["show", "-p", "CanReload", "--value", BACKEND]) => "yes",
            ("systemctl", ["reload", BACKEND]) => "",
            ("busctl", ["--system", "introspect", BUS, OBJECT, MANAGER]) => ".RebootWithFlags method t - -",
            ("busctl", ["--system", "get-property", BUS, OBJECT, MANAGER, "PreparingForShutdown"]) => "b false",
            ("busctl", ["--system", "--allow-interactive-authorization=no", "call", BUS, OBJECT, MANAGER, "CanReboot"]) => "s \"yes\"",
            ("busctl", ["--system", "--allow-interactive-authorization=no", "call", BUS, OBJECT, MANAGER, "RebootWithFlags", "t", "1"]) => "",
            _ => bail!("unexpected command: {program} {args:?}"),
        }.into())
    }

    #[test]
    fn immediate_restart_without_session_or_desktop() {
        let mut reboots = 0;
        restart(
            |program, args, _| {
                if args.contains(&"RebootWithFlags") {
                    reboots += 1;
                }
                fixture(program, args)
            },
            false,
        )
        .unwrap();
        assert_eq!(reboots, 1);
    }

    #[test]
    fn preflight_never_restarts() {
        restart(
            |program, args, _| {
                assert!(!args.contains(&"RebootWithFlags"));
                fixture(program, args)
            },
            true,
        )
        .unwrap();
    }

    #[test]
    fn no_reboot_on_failed_backend_or_incompatible_logind() {
        for failure in [
            "ActiveState",
            "CanReload",
            "reload",
            "introspect",
            "PreparingForShutdown",
            "CanReboot",
        ] {
            let result = restart(
                |program, args, _| {
                    assert!(!args.contains(&"RebootWithFlags"));
                    if args.contains(&failure) {
                        bail!("fixture preflight failure");
                    }
                    fixture(program, args)
                },
                false,
            );
            assert!(result.is_err(), "{failure}");
        }
    }

    #[test]
    fn inhibitor_failure_never_falls_back_to_forced_reboot() {
        let mut attempts = 0;
        let result = restart(
            |program, args, _| {
                if args.contains(&"RebootWithFlags") {
                    attempts += 1;
                    bail!("logind: access denied by inhibitor");
                }
                fixture(program, args)
            },
            false,
        );
        assert!(result.is_err());
        assert_eq!(attempts, 1);
    }
}
