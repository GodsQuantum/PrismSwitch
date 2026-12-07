// SPDX-License-Identifier: GPL-2.0-only
//! Native Linux x86_64 evdev adapter for a manually qualified ACPI power
//! switch. No input grab, key injection, logging of other keys or polling.
use crate::{
    instant::{Action, Controller, Event, KEY_POWER, KEY_POWER2},
    instant_probe, os,
};
use anyhow::{bail, ensure, Context, Result};
use std::{
    fs::{File, OpenOptions},
    io::{self, Read},
    os::{
        fd::AsRawFd,
        unix::fs::{FileTypeExt, MetadataExt, OpenOptionsExt},
    },
    path::Path,
};

// Linux x86_64 input.h / asm-generic/ioctl.h ABI (checked in tests).
const EVENT_SIZE: usize = 24;
const KEY_BYTES: usize = 96; // KEY_MAX=0x2ff, inclusive
const EVIOCGKEY: libc::c_ulong = 0x8060_4518;
const EVIOCGBIT_KEY: libc::c_ulong = 0x8060_4521;
const EVIOCSCLOCKID: libc::c_ulong = 0x4004_45a0;

#[derive(Clone, Copy, Debug)]
struct Frame {
    micros: i64,
    kind: u16,
    code: u16,
    value: i32,
}
impl Frame {
    fn decode(b: &[u8; EVENT_SIZE]) -> Result<Self> {
        let sec = i64::from_ne_bytes(b[0..8].try_into()?);
        let usec = i64::from_ne_bytes(b[8..16].try_into()?);
        ensure!(
            sec >= 0 && (0..1_000_000).contains(&usec),
            "invalid evdev timestamp"
        );
        Ok(Self {
            micros: sec
                .checked_mul(1_000_000)
                .and_then(|s| s.checked_add(usec))
                .context("evdev timestamp overflow")?,
            kind: u16::from_ne_bytes(b[16..18].try_into()?),
            code: u16::from_ne_bytes(b[18..20].try_into()?),
            value: i32::from_ne_bytes(b[20..24].try_into()?),
        })
    }
    fn event(self) -> Event {
        Event::Input {
            event_type: self.kind,
            code: self.code,
            value: self.value,
        }
    }
}

pub fn valid_acpi_id(s: &str) -> bool {
    let Some((id, instance)) = s.split_once(':') else {
        return false;
    };
    matches!(id, "PNP0C0C" | "LNXPWRBN")
        && instance.len() == 2
        && instance.bytes().all(|b| b.is_ascii_hexdigit())
}

fn key_bit(bits: &[u8; KEY_BYTES], code: u16) -> bool {
    let code = usize::from(code);
    bits.get(code / 8)
        .is_some_and(|b| b & (1 << (code % 8)) != 0)
}
fn monotonic_micros() -> Result<i64> {
    let mut time = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // SAFETY: the initialized timespec is a valid writable output buffer.
    if unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut time) } != 0 {
        return Err(io::Error::last_os_error()).context("CLOCK_MONOTONIC");
    }
    ensure!(
        time.tv_sec >= 0 && (0..1_000_000_000).contains(&time.tv_nsec),
        "invalid monotonic timestamp"
    );
    let sec = i64::try_from(time.tv_sec as i128)?;
    sec.checked_mul(1_000_000)
        .and_then(|v| v.checked_add(time.tv_nsec / 1000))
        .context("monotonic timestamp overflow")
}

fn bitmap(f: &File, request: libc::c_ulong) -> Result<[u8; KEY_BYTES]> {
    let mut bits = [0; KEY_BYTES];
    // SAFETY: these two read-only ioctls encode exactly KEY_BYTES output
    // bytes, the initialized array is writable and the File owns the fd.
    ensure!(
        matches!(request, EVIOCGKEY | EVIOCGBIT_KEY),
        "unexpected evdev bitmap ioctl"
    );
    if unsafe { libc::ioctl(f.as_raw_fd(), request, bits.as_mut_ptr()) } < 0 {
        return Err(io::Error::last_os_error()).context("read evdev bitmap");
    }
    Ok(bits)
}

fn wait_readable(fds: &mut [libc::pollfd]) -> Result<()> {
    ensure!(!fds.is_empty(), "no ACPI input descriptors");
    // Mask cancellation signals while checking the flag, then ppoll with
    // the previous mask. This closes the check-then-sleep signal race.
    // SAFETY: initialized signal sets are passed to POSIX APIs; one thread
    // owns this synchronous wait and always restores its previous mask.
    let mut blocked: libc::sigset_t = unsafe { std::mem::zeroed() };
    let mut old: libc::sigset_t = unsafe { std::mem::zeroed() };
    unsafe {
        libc::sigemptyset(&mut blocked);
        for sig in [libc::SIGINT, libc::SIGTERM, libc::SIGHUP] {
            libc::sigaddset(&mut blocked, sig);
        }
    }
    let rc = unsafe { libc::pthread_sigmask(libc::SIG_BLOCK, &blocked, &mut old) };
    if rc != 0 {
        return Err(io::Error::from_raw_os_error(rc)).context("block input wait signals");
    }
    for fd in fds.iter_mut() {
        fd.revents = 0;
    }
    let result = if let Err(e) = os::check_interrupt() {
        Err(e)
    } else {
        // SAFETY: fd is valid, no timeout pointer, old is initialized.
        let n = unsafe {
            libc::ppoll(
                fds.as_mut_ptr(),
                fds.len() as libc::nfds_t,
                std::ptr::null(),
                &old,
            )
        };
        if n < 0 {
            let error = io::Error::last_os_error();
            if error.kind() == io::ErrorKind::Interrupted {
                Ok(())
            } else {
                Err(error.into())
            }
        } else if fds
            .iter()
            .any(|fd| fd.revents & (libc::POLLERR | libc::POLLHUP | libc::POLLNVAL) != 0)
        {
            Err(anyhow::anyhow!("ACPI input device disconnected"))
        } else {
            Ok(())
        }
    };
    let rc = unsafe { libc::pthread_sigmask(libc::SIG_SETMASK, &old, std::ptr::null_mut()) };
    if rc != 0 {
        return Err(io::Error::from_raw_os_error(rc)).context("restore input wait signal mask");
    }
    result?;
    os::check_interrupt()
}

pub struct Button {
    acpi_id: String,
    file: File,
    key: u16,
}

impl Button {
    pub fn open(acpi_id: &str, key: u16) -> Result<Self> {
        ensure!(
            cfg!(target_arch = "x86_64"),
            "evdev adapter requires Linux x86_64"
        );
        ensure!(
            valid_acpi_id(acpi_id) && matches!(key, KEY_POWER | KEY_POWER2),
            "invalid ACPI button selection"
        );
        let sys = Path::new("/sys");
        let event = instant_probe::physical_button(sys, acpi_id, key)?;
        let dev_path = Path::new("/dev/input").join(&event);
        let sys_path = sys.join("class/input").join(&event);
        // Wait only on the already identified device, never on a global
        // udev queue or in a steady-state polling loop. A tag still has
        // to be verified after waiting; unsupported udev fails closed.
        if instant_probe::select_button(sys, acpi_id, key).is_err() {
            os::udev_wait_initialized(dev_path.to_str().context("invalid input node path")?, 10)
                .context("wait for physical ACPI udev initialization")?;
        }
        ensure!(
            instant_probe::select_button(sys, acpi_id, key)? == event,
            "ACPI input changed during initialization"
        );
        let dev = os::read(sys_path.join("dev"))?;
        let (major, minor) = dev.split_once(':').context("invalid input device number")?;
        let file = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW | libc::O_CLOEXEC)
            .open(&dev_path)
            .with_context(|| format!("open qualified ACPI device {}", dev_path.display()))?;
        let m = file.metadata()?;
        ensure!(
            m.file_type().is_char_device()
                && libc::major(m.rdev()) == major.parse::<u32>()?
                && libc::minor(m.rdev()) == minor.parse::<u32>()?,
            "input identity changed during open"
        );
        ensure!(
            key_bit(&bitmap(&file, EVIOCGBIT_KEY)?, key),
            "selected key not supported by opened device"
        );
        // Recheck identity after opening, including udev/physical ACPI path.
        ensure!(
            instant_probe::select_button(Path::new("/sys"), acpi_id, key)? == event,
            "ACPI input changed during open"
        );
        let clock: libc::c_int = libc::CLOCK_MONOTONIC;
        // SAFETY: EVIOCSCLOCKID reads one initialized c_int. It sets only
        // this fd's event timestamp clock, not the device's input behavior.
        if unsafe { libc::ioctl(file.as_raw_fd(), EVIOCSCLOCKID, &clock) } < 0 {
            return Err(io::Error::last_os_error()).context("select monotonic evdev clock");
        }
        Ok(Self {
            acpi_id: acpi_id.into(),
            file,
            key,
        })
    }

    fn snapshot(&self) -> Result<(bool, i64)> {
        let down = key_bit(&bitmap(&self.file, EVIOCGKEY)?, self.key);
        // Discard all events up to this boundary, including events queued
        // while taking the snapshot. A press at the boundary may be missed
        // (safe); it can never turn a stale key into a new user action.
        Ok((down, monotonic_micros()?))
    }

    fn frame(&mut self) -> Result<Option<Frame>> {
        let mut bytes = [0; EVENT_SIZE];
        loop {
            os::check_interrupt()?;
            match self.file.read(&mut bytes) {
                Ok(EVENT_SIZE) => return Ok(Some(Frame::decode(&bytes)?)),
                Ok(_) => bail!("short/closed evdev input frame"),
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => return Ok(None),
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => return Err(e).context("read ACPI input"),
            }
        }
    }

    pub fn wait(self) -> Result<()> {
        wait_buttons(vec![self])
    }
}

/// Each explicitly qualified ACPI node has an independent controller.
/// A press from one node and a release from another cannot be combined.
/// The first complete press wins; duplicate reports cannot start twice.
pub fn wait_buttons(buttons: Vec<Button>) -> Result<()> {
    wait_buttons_armed(buttons, || Ok(()))
}

/// Run the one-time readiness hook only after all qualified input devices
/// have been snapshotted. The subsequent input loop remains event driven.
pub fn wait_buttons_armed(
    buttons: Vec<Button>,
    on_armed: impl FnOnce() -> Result<()>,
) -> Result<()> {
    ensure!(
        !buttons.is_empty() && buttons.len() <= 4,
        "invalid ACPI button count"
    );
    let mut fds = Vec::with_capacity(buttons.len());
    let mut armed = Vec::with_capacity(buttons.len());
    for button in buttons {
        let (down, cutoff) = button.snapshot()?;
        let mut controller = Controller::default();
        ensure!(
            controller
                .step(Event::MonitorReady {
                    key_code: button.key,
                    key_down: down,
                })
                .is_none(),
            "unable to arm input"
        );
        fds.push(libc::pollfd {
            fd: button.file.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        });
        armed.push((button, controller, cutoff));
    }
    on_armed()?;
    println!("PrismSwitch Instant Monitor: physical Power armed");
    use std::io::Write;
    io::stdout().flush()?;
    loop {
        wait_readable(&mut fds)?;
        for (fd, (button, c, cutoff)) in fds.iter().zip(armed.iter_mut()) {
            if fd.revents & libc::POLLIN == 0 {
                continue;
            }
            let Some(frame) = button.frame()? else {
                continue;
            };
            if frame.micros <= *cutoff {
                continue;
            }
            match c.step(frame.event()) {
                Some(Action::StartComputer) => {
                    println!(
                        "PrismSwitch Instant Monitor: Power accepted on {}",
                        button.acpi_id
                    );
                    io::stdout().flush()?;
                    return Ok(());
                }
                Some(Action::SnapshotRequired) => {
                    let (down, next) = button.snapshot()?;
                    *cutoff = next;
                    ensure!(
                        c.step(Event::Resync { key_down: down }).is_none(),
                        "unexpected input resync action"
                    );
                }
                Some(_) => bail!("unexpected input action"),
                None => {}
            }
        }
    }
}

/// Do not broaden discovery to generic keyboards or accept duplicate nodes.
pub fn valid_button_ids(primary: &str, extra: &[String]) -> bool {
    if extra.len() > 3 || !valid_acpi_id(primary) {
        return false;
    }
    let mut ids = std::collections::BTreeSet::from([primary]);
    extra
        .iter()
        .all(|id| valid_acpi_id(id) && ids.insert(id.as_str()))
}

pub fn open_buttons(primary: &str, extra: &[String], key: u16) -> Result<Vec<Button>> {
    ensure!(
        valid_button_ids(primary, extra),
        "invalid or duplicate ACPI buttons"
    );
    std::iter::once(primary)
        .chain(extra.iter().map(String::as_str))
        .map(|id| Button::open(id, key))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn multiple_explicit_acpi_ids_are_unique_and_bounded() {
        assert!(valid_button_ids("PNP0C0C:00", &["LNXPWRBN:00".into()]));
        assert!(!valid_button_ids("PNP0C0C:00", &["PNP0C0C:00".into()]));
        assert!(!valid_button_ids("PNP0C0C:00", &["event2".into()]));
        assert!(!valid_button_ids(
            "PNP0C0C:00",
            &["LNXPWRBN:00".into(), "LNXPWRBN:00".into()]
        ));
    }
    #[test]
    fn acpi_id_is_not_path_or_keyboard() {
        assert!(valid_acpi_id("PNP0C0C:00"));
        assert!(valid_acpi_id("LNXPWRBN:01"));
        for invalid in [
            "",
            "event0",
            "PNP0C0C:../../",
            "PNP0C0C:0",
            "PNP0C0C:ZZ",
            "PNP0C0C:000",
        ] {
            assert!(!valid_acpi_id(invalid));
        }
    }
    #[test]
    fn input_abi_and_timestamp_are_checked() {
        assert_eq!(std::mem::size_of::<libc::input_event>(), EVENT_SIZE);
        let mut b = [0; EVENT_SIZE];
        b[0..8].copy_from_slice(&12_i64.to_ne_bytes());
        b[8..16].copy_from_slice(&345_i64.to_ne_bytes());
        b[16..18].copy_from_slice(&1_u16.to_ne_bytes());
        b[18..20].copy_from_slice(&KEY_POWER.to_ne_bytes());
        b[20..24].copy_from_slice(&1_i32.to_ne_bytes());
        let f = Frame::decode(&b).unwrap();
        assert_eq!(
            (f.micros, f.kind, f.code, f.value),
            (12_000_345, 1, KEY_POWER, 1)
        );
        b[8..16].copy_from_slice(&1_000_000_i64.to_ne_bytes());
        assert!(Frame::decode(&b).is_err());
        assert!(monotonic_micros().unwrap() >= 0);
    }
    #[test]
    fn bitmap_bounds() {
        let mut b = [0; KEY_BYTES];
        b[usize::from(KEY_POWER) / 8] = 1 << (KEY_POWER % 8);
        assert!(key_bit(&b, KEY_POWER));
        assert!(!key_bit(&b, KEY_POWER2));
        assert!(!key_bit(&b, u16::MAX));
    }
}
