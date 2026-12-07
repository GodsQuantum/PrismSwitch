// SPDX-License-Identifier: GPL-2.0-only
//! Event-only public display-state notification for explicitly paired SSH clients.
use crate::{hardware::Mode, os};
use anyhow::{ensure, Context, Result};
use std::{
    ffi::CString,
    fs::File,
    io::{self, Read, Write},
    os::fd::{AsRawFd, FromRawFd},
    path::Path,
};
const STATE: &str = "/run/prismswitch-display-mode";
fn current(path: &Path) -> &'static str {
    match os::read(path) {
        Ok(s) if s == "on" => "on",
        _ => "off",
    }
}
pub fn publish(mode: Mode) -> Result<()> {
    let path = Path::new(STATE);
    if os::read(path).ok().as_deref() != Some(mode.as_str()) {
        os::atomic(path, format!("{}\n", mode.as_str()).as_bytes(), 0o644)?;
    }
    Ok(())
}
fn relevant_events(buf: &[u8], name: &[u8]) -> bool {
    let mut i = 0;
    let header = std::mem::size_of::<libc::inotify_event>();
    while i + header <= buf.len() {
        let event =
            unsafe { std::ptr::read_unaligned(buf[i..].as_ptr().cast::<libc::inotify_event>()) };
        let end = i + header + event.len as usize;
        if end > buf.len() {
            return true;
        }
        if event.mask & libc::IN_Q_OVERFLOW != 0 {
            return true;
        }
        let field = &buf[i + header..end];
        if field.split(|b| *b == 0).next() == Some(name) {
            return true;
        }
        i = end;
    }
    false
}
pub fn watch() -> Result<()> {
    // Watch the root-owned parent rather than the file inode (atomic replacement).
    // Establish the watch before reading state, so no transition is missed.
    let path = Path::new(STATE);
    let fd = unsafe { libc::inotify_init1(libc::IN_CLOEXEC | libc::IN_NONBLOCK) };
    ensure!(fd >= 0, "inotify: {}", io::Error::last_os_error());
    let mut events = unsafe { File::from_raw_fd(fd) };
    let parent = CString::new(path.parent().unwrap().as_os_str().as_encoded_bytes())?;
    let mask = libc::IN_MOVED_TO
        | libc::IN_MOVED_FROM
        | libc::IN_DELETE
        | libc::IN_CREATE
        | libc::IN_CLOSE_WRITE;
    let wd = unsafe { libc::inotify_add_watch(fd, parent.as_ptr(), mask) };
    ensure!(wd >= 0, "inotify watch: {}", io::Error::last_os_error());
    let mut out = io::stdout().lock();
    let mut last = current(path);
    writeln!(out, "{last}")?;
    out.flush()?;
    let mut buf = [0u8; 8192];
    loop {
        let mut fds = [
            libc::pollfd {
                fd: events.as_raw_fd(),
                events: libc::POLLIN,
                revents: 0,
            },
            libc::pollfd {
                fd: libc::STDIN_FILENO,
                events: libc::POLLIN,
                revents: 0,
            },
        ];
        let n = unsafe { libc::poll(fds.as_mut_ptr(), fds.len() as libc::nfds_t, -1) };
        if n < 0 {
            if io::Error::last_os_error().kind() == io::ErrorKind::Interrupted {
                os::check_interrupt()?;
                continue;
            }
            return Err(io::Error::last_os_error()).context("display-mode watch");
        }
        // The authenticated SSH client's open stdin acts as a session lease.
        // Any input or disconnection terminates this read-only watcher.
        if fds[1].revents != 0 {
            return Ok(());
        }
        ensure!(
            fds[0].revents & (libc::POLLERR | libc::POLLHUP | libc::POLLNVAL) == 0,
            "inotify watch disconnected"
        );
        if fds[0].revents & libc::POLLIN == 0 {
            continue;
        }
        let size = match events.read(&mut buf) {
            Ok(n) => n,
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => continue,
            Err(e) => return Err(e.into()),
        };
        if relevant_events(&buf[..size], path.file_name().unwrap().as_encoded_bytes()) {
            let new = current(path);
            if new != last {
                writeln!(out, "{new}")?;
                out.flush()?;
                last = new;
            }
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn missing_marker_is_off() {
        assert_eq!(current(Path::new("/nonexistent/prismswitch-mode")), "off");
    }
    #[test]
    fn validates_event_names() {
        let mut buf = vec![0u8; 32];
        let e = libc::inotify_event {
            wd: 1,
            mask: libc::IN_MOVED_TO,
            cookie: 0,
            len: 16,
        };
        unsafe { std::ptr::write_unaligned(buf.as_mut_ptr().cast::<libc::inotify_event>(), e) };
        buf[16..20].copy_from_slice(b"mode");
        assert!(relevant_events(&buf, b"mode"));
        assert!(!relevant_events(&buf, b"other"));
    }
}
