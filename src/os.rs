// SPDX-License-Identifier: GPL-2.0-only
use anyhow::{bail, ensure, Context, Result};
use std::{
    ffi::OsStr,
    fs::{self, OpenOptions},
    io::Write,
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    process::Command,
    sync::atomic::{AtomicBool, Ordering},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
static INTERRUPTED: AtomicBool = AtomicBool::new(false);
extern "C" fn interrupted(_: libc::c_int) {
    INTERRUPTED.store(true, Ordering::Relaxed);
}
pub fn signals() {
    unsafe {
        libc::signal(
            libc::SIGTERM,
            interrupted as *const () as libc::sighandler_t,
        );
        libc::signal(libc::SIGINT, interrupted as *const () as libc::sighandler_t);
        libc::signal(libc::SIGHUP, interrupted as *const () as libc::sighandler_t);
    }
}
pub fn check_interrupt() -> Result<()> {
    ensure!(
        !INTERRUPTED.load(Ordering::Relaxed),
        "interrupted; reverting incomplete transaction"
    );
    Ok(())
}
pub fn pause(seconds: u64) {
    std::thread::sleep(Duration::from_secs(seconds));
}
pub fn root() -> bool {
    unsafe { libc::geteuid() == 0 }
}
pub fn read(p: impl AsRef<Path>) -> Result<String> {
    let p = p.as_ref();
    Ok(fs::read_to_string(p)
        .with_context(|| format!("read {}", p.display()))?
        .trim()
        .to_owned())
}
pub fn write(p: impl AsRef<Path>, v: impl AsRef<str>) -> Result<()> {
    let p = p.as_ref();
    fs::write(p, format!("{}\n", v.as_ref())).with_context(|| format!("write {}", p.display()))
}
// CPUFreq QoS updates can become visible asynchronously. Write once, then
// verify the effective kernel value with a bounded wait; never force a retry.
pub fn wait_value(
    mut read_value: impl FnMut() -> Result<String>,
    expected: &str,
    timeout: Duration,
) -> Result<()> {
    let start = Instant::now();
    loop {
        let actual = read_value()?;
        if actual == expected {
            return Ok(());
        }
        ensure!(
            start.elapsed() < timeout,
            "readback mismatch: expected {expected}, got {actual}"
        );
        std::thread::sleep(Duration::from_millis(5));
    }
}
pub fn verify(p: &Path, v: &str) -> Result<()> {
    wait_value(|| read(p), v, Duration::from_secs(2))
        .with_context(|| format!("effective value of {}", p.display()))
}
pub fn set(p: &Path, v: &str) -> Result<()> {
    if read(p)? != v {
        write(p, v)?;
        verify(p, v)?;
    }
    Ok(())
}
pub fn dirs(p: &Path, prefix: &str) -> Vec<PathBuf> {
    let mut v = fs::read_dir(p)
        .into_iter()
        .flatten()
        .flatten()
        .filter(|e| e.file_name().to_string_lossy().starts_with(prefix))
        .map(|e| e.path())
        .collect::<Vec<_>>();
    v.sort();
    v
}
pub fn atomic(path: &Path, data: &[u8], mode: u32) -> Result<()> {
    let parent = path.parent().context("missing parent")?;
    if !parent.exists() {
        fs::create_dir_all(parent)?;
        fs::set_permissions(parent, fs::Permissions::from_mode(0o700))?;
    }
    let suffix = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
    let temp = parent.join(format!(".prismswitch-{}-{suffix}", std::process::id()));
    let result = (|| -> Result<()> {
        let mut f = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(mode)
            .open(&temp)?;
        f.set_permissions(fs::Permissions::from_mode(mode))?;
        f.write_all(data)?;
        f.sync_all()?;
        fs::rename(&temp, path)?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(temp);
    }
    result
}
fn lock_file(path: &Path) -> Result<std::fs::File> {
    Ok(OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(path)?)
}
fn try_flock(file: &std::fs::File) -> Result<bool> {
    use std::os::fd::AsRawFd;
    // SAFETY: File owns the fd; the advisory lock is released on close.
    let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
    if rc == 0 {
        return Ok(true);
    }
    let error = std::io::Error::last_os_error();
    if error.kind() == std::io::ErrorKind::WouldBlock {
        return Ok(false);
    }
    Err(error).context("acquire PrismSwitch transaction lock")
}
pub fn lock(path: &Path) -> Result<std::fs::File> {
    let file = lock_file(path)?;
    ensure!(try_flock(&file)?, "another PrismSwitch command is running");
    Ok(file)
}
// Used only during a one-shot Instant Monitor handoff/recovery, not
// while idle. Bounded and interruptible when a manual kick is in flight.
pub fn lock_wait(path: &Path, timeout: Duration) -> Result<std::fs::File> {
    let file = lock_file(path)?;
    let start = Instant::now();
    loop {
        check_interrupt()?;
        if try_flock(&file)? {
            return Ok(file);
        }
        ensure!(
            start.elapsed() < timeout,
            "timed out waiting for PrismSwitch transaction"
        );
        std::thread::sleep(Duration::from_millis(50).min(timeout.saturating_sub(start.elapsed())));
    }
}
pub fn exec<S: AsRef<OsStr>>(program: &str, args: &[S], seconds: u64) -> Result<String> {
    let out = Command::new("/usr/bin/timeout")
        .args(["--kill-after=2s", &format!("{seconds}s"), program])
        .args(args)
        .output()
        .with_context(|| format!("launch {program}"))?;
    let stdout = String::from_utf8_lossy(&out.stdout);
    if !out.status.success() {
        bail!(
            "{program}: {} {}",
            out.status,
            String::from_utf8_lossy(&out.stderr).trim()
        );
    }
    Ok(stdout.trim().into())
}
// udevadm wait was introduced in systemd 251. Older releases expose
// the initialized device timestamp through udevadm info instead.
// Only a bounded cold-start/transition wait, never a steady-state poll.
fn udev_initialized(properties: &str, device: &Path) -> bool {
    let names: Vec<_> = properties
        .lines()
        .filter_map(|s| s.strip_prefix("DEVNAME="))
        .collect();
    let stamps: Vec<_> = properties
        .lines()
        .filter_map(|s| s.strip_prefix("USEC_INITIALIZED="))
        .collect();
    if names.len() != 1 || stamps.len() != 1 || !stamps[0].parse::<u64>().is_ok_and(|v| v > 0) {
        return false;
    }
    let Some(actual) = fs::canonicalize(device).ok() else {
        return false;
    };
    let path = Path::new(names[0]);
    path.starts_with("/dev") && fs::canonicalize(path).is_ok_and(|p| p == actual)
}

pub fn udev_wait_initialized(device: &str, seconds: u64) -> Result<()> {
    ensure!(
        device.starts_with("/dev/") && !device.contains("..") && (1..=60).contains(&seconds),
        "invalid device wait request"
    );
    let version = exec("udevadm", &["--version"], 3)?
        .split_whitespace()
        .next()
        .context("missing udev version")?
        .parse::<u32>()
        .context("unrecognized udev version")?;
    if version >= 251 {
        exec(
            "udevadm",
            &[
                "wait",
                &format!("--timeout={seconds}"),
                "--initialized=yes",
                device,
            ],
            seconds + 2,
        )?;
        return Ok(());
    }
    let deadline = Instant::now() + Duration::from_secs(seconds);
    loop {
        check_interrupt()?;
        if exec(
            "udevadm",
            &["info", "--query=property", "--name", device],
            1,
        )
        .is_ok_and(|p| udev_initialized(&p, Path::new(device)))
        {
            return Ok(());
        }
        ensure!(
            Instant::now() < deadline,
            "timed out waiting for initialized device {device}"
        );
        std::thread::sleep(
            Duration::from_millis(100).min(deadline.saturating_duration_since(Instant::now())),
        );
    }
}

pub fn active(program: &str, args: &[&str]) -> bool {
    exec(program, args, 15).is_ok()
}
pub fn user_command(user: &str, tail: &[&str]) -> Result<Vec<String>> {
    let uid = exec("id", &["-u", user], 5)?.parse::<u32>()?;
    ensure!(uid != 0, "root user services are not supported");
    let runtime = format!("/run/user/{uid}");
    let mut args = vec![
        "-u".into(),
        user.into(),
        "--".into(),
        "env".into(),
        format!("XDG_RUNTIME_DIR={runtime}"),
        format!("DBUS_SESSION_BUS_ADDRESS=unix:path={runtime}/bus"),
    ];
    args.extend(tail.iter().map(|s| s.to_string()));
    Ok(args)
}
pub fn userctl(user: &str, tail: &[&str]) -> Result<String> {
    let mut cmd = vec!["systemctl", "--user"];
    cmd.extend(tail);
    exec("runuser", &user_command(user, &cmd)?, 30)
}
pub fn user_active(user: &str, service: &str) -> Result<bool> {
    let args = user_command(
        user,
        &[
            "systemctl",
            "--user",
            "show",
            "-p",
            "ActiveState",
            "--value",
            service,
        ],
    )?;
    let value = exec("runuser", &args, 15)?;
    match value.as_str() {
        "active" => Ok(true),
        "inactive" | "failed" => Ok(false),
        _ => bail!("user unit {service} is in transitional state: {value}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn legacy_udev_requires_initialized_matching_node() {
        for p in [
            "DEVNAME=/dev/null",
            "DEVNAME=/dev/null\nUSEC_INITIALIZED=0",
            "DEVNAME=/dev/zero\nUSEC_INITIALIZED=123",
            "DEVNAME=/dev/null\nUSEC_INITIALIZED=1\nUSEC_INITIALIZED=2",
        ] {
            assert!(!udev_initialized(p, Path::new("/dev/null")));
        }
        assert!(udev_initialized(
            "DEVNAME=/dev/null\nUSEC_INITIALIZED=123",
            Path::new("/dev/null")
        ));
    }

    #[test]
    fn asynchronous_readback() {
        let mut count = 0;
        wait_value(
            || {
                count += 1;
                Ok(if count < 3 { "old" } else { "new" }.into())
            },
            "new",
            Duration::from_millis(100),
        )
        .unwrap();
        assert_eq!(count, 3);
    }
    #[test]
    fn readback_timeout() {
        assert!(wait_value(|| Ok("old".into()), "new", Duration::from_millis(10)).is_err());
    }
    #[test]
    fn bounded_lock_wait() {
        let path =
            std::env::temp_dir().join(format!("prismswitch-lock-wait-test-{}", std::process::id()));
        let one = lock(&path).unwrap();
        assert!(lock_wait(&path, Duration::from_millis(20)).is_err());
        drop(one);
        let two = lock_wait(&path, Duration::from_secs(1)).unwrap();
        drop(two);
        fs::remove_file(path).unwrap();
    }
    #[test]
    fn exclusive_lock() {
        let path =
            std::env::temp_dir().join(format!("prismswitch-lock-test-{}", std::process::id()));
        let one = lock(&path).unwrap();
        assert!(lock(&path).is_err());
        drop(one);
        let two = lock(&path).unwrap();
        drop(two);
        fs::remove_file(path).unwrap();
    }
}
