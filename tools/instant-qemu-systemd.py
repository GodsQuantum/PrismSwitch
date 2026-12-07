#!/usr/bin/env python3
"""Real systemd/logind/udev lifecycle QA in a diskless, networkless QEMU guest.

Requires a trusted local Linux bzImage with ACPI button/evdev built in and
an installed systemd + dbus-broker + udev toolchain. Copies selected package
files and trusted executable dependencies, never host /etc, /home, /run,
keys, machine identity, disks or network. Hardware TDM remains untested.
"""
import argparse
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("smoke", HERE / "instant-qemu-smoke.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)

INIT = r"""#!/bin/sh
set -eu
export PATH=/bin:/usr/bin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mkdir /newroot
mount -t tmpfs -o size=320m tmpfs /newroot
cp -a /guest/. /newroot/
mkdir -p /newroot/proc /newroot/sys /newroot/dev /newroot/run
mount --move /proc /newroot/proc
mount --move /sys /newroot/sys
mount --move /dev /newroot/dev
exec switch_root /newroot /usr/lib/systemd/systemd
"""
# Only the hardware-bearing monitor command is substituted, inside the VM.
# Real cleanup and recovery commands and the three shipped units are used.
WRAPPER = r"""#!/bin/sh
set -eu
case "$1" in
  instant-monitor)
    if [ -f /run/prism-qa-real ]; then
        exec /usr/local/bin/prismswitch-real "$@"
    fi
    exec /usr/local/bin/prismswitch-real instant-input-test LNXPWRBN:00 116
    ;;
  instant-cleanup|instant-recover)
    /usr/local/bin/prismswitch-real "$@"
    touch "/run/prism-qa-$1-ok"
    ;;
  *) exec /usr/local/bin/prismswitch-real "$@";;
esac
"""
QA = r"""#!/bin/sh
set -eu
export PATH=/usr/local/bin:/usr/bin:/usr/sbin:/bin:/sbin
unit=prismswitch-instant.service
recovery=prismswitch-instant-recovery.service
fail() {
    echo "PRISM_SYSTEMD_FAIL: $*"
    systemctl status "$unit" "$recovery" systemd-logind.service --no-pager || true
    journalctl -b -u "$unit" -u "$recovery" -u systemd-logind.service -n 100 --no-pager || true
    systemctl poweroff --force
    exit 1
}
wait_for() {
    i=0
    until "$@"; do
        i=$((i+1))
        [ "$i" -lt 100 ] || fail "timeout: $*"
        sleep 0.1
    done
}
has_inhibitor() {
    busctl --system --json=short call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager ListInhibitors | grep -q PrismSwitch-Instant
}
no_inhibitor() {
    reply=$(busctl --system --json=short call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager ListInhibitors) || return 1
    ! printf '%s\n' "$reply" | grep -q PrismSwitch-Instant
}
armed() { journalctl -b -u "$unit" --no-pager -o cat | grep -q 'physical Power armed'; }
stopped() {
    case "$(systemctl show -p ActiveState --value "$unit")" in inactive|failed) return 0;; *) return 1;; esac
}
is_file() { test -f "$1"; }
wait_for armed
wait_for has_inhibitor
systemctl is-active --quiet graphical.target && fail unexpected_desktop
echo PRISM_SYSTEMD_NATIVE_ARMED
# Host QMP sends the virtual ACPI button after the real Rust process is armed.
wait_for stopped
wait_for is_file /run/prism-qa-instant-cleanup-ok
wait_for no_inhibitor
[ "$(systemctl show -p Result --value "$unit")" = success ] || fail normal_exit
echo PRISM_SYSTEMD_POWER_RELEASE_PASS

# A real service failure (unsupported DMI) must never touch a real SMC.
touch /run/prism-qa-real
rm -f /run/prism-qa-instant-cleanup-ok /run/prism-qa-instant-recover-ok
systemctl start "$unit" || true
wait_for stopped
wait_for is_file /run/prism-qa-instant-cleanup-ok
wait_for is_file /run/prism-qa-instant-recover-ok
systemctl is-active --quiet graphical.target || fail recovery_graphical
systemctl is-active --quiet display-manager.service || fail recovery_display_manager
journalctl -b -u "$unit" -o cat --no-pager | grep -q 'unsupported or experimental' || fail unsupported_dmi
wait_for no_inhibitor
echo PRISM_SYSTEMD_UNSUPPORTED_FALLBACK_PASS

# Test abrupt loss while waiting for input. These stop commands run only
# in the disposable guest, whose display manager is a test marker.
systemctl stop graphical.target display-manager.service multi-user.target
rm -f /run/prism-qa-real /run/prism-qa-instant-cleanup-ok /run/prism-qa-instant-recover-ok
systemctl reset-failed "$unit" "$recovery" || true
systemctl start "$unit"
wait_for has_inhibitor
systemctl kill --kill-whom=all --signal=KILL "$unit"
wait_for stopped
wait_for is_file /run/prism-qa-instant-cleanup-ok
wait_for is_file /run/prism-qa-instant-recover-ok
systemctl is-active --quiet graphical.target || fail kill_recovery_graphical
systemctl is-active --quiet display-manager.service || fail kill_recovery_display
wait_for no_inhibitor
echo PRISM_SYSTEMD_KILL_RECOVERY_PASS
# Native logind call used by Ctrl+Alt+U. There is deliberately no desktop,
# session unlock or confirmation agent involved in this isolated guest.
systemctl start prism-qa-shutdown-inhibit.service
shutdown_lock() {
    busctl --system call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager ListInhibitors | grep -q PrismSwitch-QA-Shutdown
}
wait_for shutdown_lock
if busctl --system --allow-interactive-authorization=no call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager RebootWithFlags t 1; then
    fail shutdown_inhibitor_ignored
fi
[ "$(busctl --system get-property org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager PreparingForShutdown)" = "b false" ] || fail unexpected_shutdown
echo PRISM_SYSTEMD_REBOOT_INHIBITOR_PASS
systemctl stop prism-qa-shutdown-inhibit.service
if shutdown_lock; then fail stale_shutdown_inhibitor; fi
echo PRISM_SYSTEMD_GUEST_PASS
echo PRISM_SYSTEMD_NATIVE_REBOOT_REQUEST
busctl --system --allow-interactive-authorization=no call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager RebootWithFlags t 1 || fail native_reboot
echo PRISM_SYSTEMD_NATIVE_REBOOT_ACCEPTED
# The VM is launched with -no-reboot and must exit on a real reset.
sleep 15
fail native_reboot_did_not_occur
"""

# The first guest uses real packaged systemd units, executables and udev rules.
# Limit package file copying to selected public package-owned data prefixes.
PACKAGES = (
    "systemd", "udev", "dbus-broker", "dbus-system-bus-common",
    "libsystemd-shared", "libnss-systemd",
)
PREFIXES = (
    "/usr/lib/systemd/system/", "/usr/lib/udev/rules.d/",
    "/usr/lib/udev/hwdb.d/", "/usr/share/dbus-1/system.d/",
    "/usr/share/dbus-1/system-services/", "/usr/lib/sysusers.d/",
    "/usr/lib/tmpfiles.d/",
)
EXES = (
    "/usr/lib/systemd/systemd", "/usr/lib/systemd/systemd-executor",
    "/usr/lib/systemd/systemd-logind", "/usr/lib/systemd/systemd-journald",
    "/usr/lib/systemd/systemd-shutdown", "/usr/bin/systemctl",
    "/usr/bin/systemd-inhibit", "/usr/bin/busctl", "/usr/bin/udevadm",
    "/usr/bin/systemd-sysusers", "/usr/bin/systemd-tmpfiles",
    "/usr/bin/systemd-notify", "/usr/bin/systemd-hwdb",
    "/usr/bin/journalctl", "/usr/bin/dbus-broker", "/usr/bin/dbus-broker-launch",
    "/usr/bin/timeout", "/usr/sbin/modprobe", "/usr/bin/mount", "/usr/bin/umount",
)
SYSINIT = (
    "systemd-journald.service", "systemd-sysusers.service",
    "systemd-udevd.service", "systemd-udev-trigger.service",
    "systemd-tmpfiles-setup.service", "systemd-tmpfiles-setup-dev.service",
    "systemd-tmpfiles-setup-dev-early.service",
)
SOCKETS = (
    "dbus.socket", "systemd-journald.socket", "systemd-journald-dev-log.socket",
    "systemd-udevd-control.socket", "systemd-udevd-kernel.socket",
    "systemd-udevd-varlink.socket",
)


def put(root, path, text, mode=0o644):
    smoke.write_file(root, path.lstrip("/"), text, mode)


def link(root, path, target):
    dst = root / path.lstrip("/")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.exists():
        return
    dst.symlink_to(target)


def package_files(root):
    for pkg in PACKAGES:
        paths = subprocess.check_output(["dpkg-query", "-L", pkg], text=True).splitlines()
        for name in paths:
            if not name.startswith(PREFIXES):
                continue
            # Recreate an explicit minimal dependency set, not the host's
            # boot graph, enabled units or custom configuration.
            if any(part.endswith((".wants", ".requires")) for part in Path(name).parts):
                continue
            source = Path(name)
            if source.is_dir() or not (source.is_file() or source.is_symlink()):
                continue
            dst = root / name.lstrip("/")
            if dst.exists() or dst.is_symlink():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            if source.is_symlink():
                dst.symlink_to(os.readlink(source))
            else:
                shutil.copy2(source, dst)


def libraries(root):
    # Some systemd facilities use dlopen rather than ELF NEEDED entries.
    # Include only the known system libraries required by the guest.
    prefixes = ("libnss_systemd.so", "libnss_files.so", "libpam.so",
                "libcap.so", "libacl.so", "libkmod.so", "libseccomp.so",
                "libblkid.so", "libmount.so", "libaudit.so", "libselinux.so",
                "libcrypto.so", "libpcre2-8.so", "liblz4.so", "libzstd.so",
                "libbpf.so", "libapparmor.so", "libudev.so", "libsystemd.so")
    seen = set()
    for line in subprocess.check_output(["ldconfig", "-p"], text=True).splitlines():
        m = re.search(r"^\s*(\S+).*=>\s+(/\S+)", line)
        if not m or not m[1].startswith(prefixes) or m[1] in seen:
            continue
        seen.add(m[1])
        smoke.copy_binary(root, Path(m[2]), m[2])


def make_root(root, binary, busybox, qa=True):
    for d in ("usr/bin", "usr/sbin", "usr/lib", "usr/lib64", "usr/local/bin",
              "etc/systemd/system", "etc/dbus-1/system.d", "run", "proc", "sys",
              "dev", "tmp", "var/tmp", "var/lib", "var/log", "root"):
        (root / d).mkdir(parents=True, exist_ok=True)
    for name in ("bin", "sbin", "lib", "lib64"):
        link(root, name, "usr/" + name)
    smoke.copy_binary(root, busybox, "/usr/bin/busybox")
    for app in ("sh", "cat", "grep", "sleep", "mkdir", "rm", "touch", "cp",
                "ls", "readlink", "kill", "awk", "sed", "id", "sync", "true", "false",
                "poweroff"):
        link(root, "usr/bin/" + app, "busybox")
    package_files(root)
    for exe in EXES:
        smoke.copy_binary(root, Path(exe), exe)
    libraries(root)
    link(root, "usr/lib/systemd/systemd-udevd", "../../bin/udevadm")
    link(root, "etc/systemd/system/dbus.service", "/usr/lib/systemd/system/dbus-broker.service")
    shutil.copy2("/usr/share/dbus-1/system.conf", root / "usr/share/dbus-1/system.conf")
    for unit in SYSINIT:
        link(root, "etc/systemd/system/sysinit.target.wants/" + unit, "/usr/lib/systemd/system/" + unit)
    for unit in SOCKETS:
        link(root, "etc/systemd/system/sockets.target.wants/" + unit, "/usr/lib/systemd/system/" + unit)
    # No host accounts, password hashes, identity or locale.
    put(root, "etc/passwd", "root:x:0:0:root:/root:/bin/sh\nmessagebus:x:100:100:DBus:/nonexistent:/bin/false\nnobody:x:65534:65534:nobody:/nonexistent:/bin/false\n")
    put(root, "etc/group", "root:x:0:\nmessagebus:x:100:\nsystemd-journal:x:101:\ninput:x:102:\ntty:x:5:\nwheel:x:10:\nnogroup:x:65534:\n")
    put(root, "etc/nsswitch.conf", "passwd: files\ngroup: files\nshadow: files\nhosts: files\n")
    put(root, "etc/machine-id", "50a2596d8d194d57a4cce4997e3b1a2a\n")
    put(root, "etc/hostname", "prism-qa\n")
    put(root, "etc/os-release", 'ID=prism-qa\nNAME="PrismSwitch disposable QA"\n')
    put(root, "etc/fstab", "")
    put(root, "etc/systemd/journald.conf", "[Journal]\nStorage=volatile\nRuntimeMaxUse=8M\n")
    smoke.copy_binary(root, binary, "/usr/local/bin/prismswitch-real")
    if not qa:
        return
    put(root, "etc/prismswitch/instant.json", (HERE / "instant.example.json").read_text().replace('"enabled": false', '"enabled": true'), 0o600)
    put(root, "usr/local/bin/prismswitch", WRAPPER, 0o755)
    put(root, "usr/local/bin/prism-systemd-qa", QA, 0o755)
    for src in HERE.glob("prismswitch-instant*"):
        if src.suffix in (".service", ".target"):
            dst = root / "etc/systemd/system" / src.name
            shutil.copy2(src, dst)
    put(root, "etc/systemd/system/prismswitch-instant.service.d/qa.conf",
        "[Service]\nStandardOutput=journal+console\nStandardError=journal+console\n")
    put(root, "etc/systemd/system/prism-systemd-qa.service",
        "[Unit]\nAfter=prismswitch-instant.service\n[Service]\nType=oneshot\nExecStart=/usr/local/bin/prism-systemd-qa\nStandardOutput=journal+console\nStandardError=journal+console\nTimeoutStartSec=90s\n")
    link(root, "etc/systemd/system/prismswitch-instant.target.wants/prism-systemd-qa.service", "../prism-systemd-qa.service")
    put(root, "etc/systemd/system/prism-qa-shutdown-inhibit.service",
        "[Service]\nExecStart=/usr/bin/systemd-inhibit --what=shutdown --mode=block --who=PrismSwitch-QA-Shutdown --why=fixture /usr/bin/sleep 120\n")
    # Real target and dependencies, dummy display manager only.
    put(root, "etc/systemd/system/display-manager.service",
        "[Unit]\nDescription=QA display-manager marker\n[Service]\nType=oneshot\nRemainAfterExit=yes\nExecStart=/bin/true\n")


def run(args):
    with tempfile.TemporaryDirectory(prefix="prism-systemd-") as tmp:
        base = Path(tmp)
        stage = base / "stage"
        for d in ("bin", "proc", "sys", "dev", "lib", "lib64", "usr/lib"):
            (stage / d).mkdir(parents=True, exist_ok=True)
        smoke.copy_binary(stage, args.busybox, "/bin/busybox")
        for app in ("sh", "mount", "mkdir", "cp", "switch_root"):
            link(stage, "bin/" + app, "busybox")
        put(stage, "init", INIT, 0o755)
        make_root(stage / "guest", args.binary, args.busybox)
        archive = base / "initrd.gz"
        smoke.initramfs(stage, archive)
        print(f"guest image: {archive.stat().st_size} bytes", flush=True)
        serial = base / "serial.log"
        qmp = base / "qmp.sock"
        cmd = ["qemu-system-x86_64", "-machine", "q35,accel=kvm:tcg",
               "-m", "768", "-smp", "1", "-nodefaults", "-display", "none",
               "-serial", f"file:{serial}", "-monitor", "none",
               "-qmp", f"unix:{qmp},server=on,wait=off", "-nic", "none",
               "-no-reboot", "-kernel", str(args.kernel), "-initrd", str(archive),
               "-append", "console=ttyS0 rdinit=/init panic=1 quiet systemd.unit=prismswitch-instant.target prismswitch.instant=1 systemd.log_target=console systemd.show_status=error"]
        sent = False
        with (base / "qemu.stderr").open("wb") as err:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err)
            try:
                deadline = time.monotonic() + args.timeout
                while proc.poll() is None and time.monotonic() < deadline:
                    log = serial.read_text(errors="replace") if serial.exists() else ""
                    if not sent and "PRISM_SYSTEMD_NATIVE_ARMED" in log:
                        smoke.qmp_power(qmp)
                        sent = True
                    time.sleep(0.1)
                log = serial.read_text(errors="replace") if serial.exists() else ""
                required = ("PRISM_SYSTEMD_POWER_RELEASE_PASS", "PRISM_SYSTEMD_UNSUPPORTED_FALLBACK_PASS",
                            "PRISM_SYSTEMD_KILL_RECOVERY_PASS", "PRISM_SYSTEMD_REBOOT_INHIBITOR_PASS",
                            "PRISM_SYSTEMD_GUEST_PASS", "PRISM_SYSTEMD_NATIVE_REBOOT_REQUEST",
                            "PRISM_SYSTEMD_NATIVE_REBOOT_ACCEPTED")
                if proc.poll() != 0 or "PRISM_SYSTEMD_FAIL" in log or any(mark not in log for mark in required):
                    raise RuntimeError("native systemd guest QA did not pass")
                print(log)
                print("PRISM_SYSTEMD_QEMU_PASS", flush=True)
            except Exception:
                print(serial.read_text(errors="replace") if serial.exists() else "no guest serial")
                print((base / "qemu.stderr").read_text(errors="replace"))
                raise
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kernel", required=True, type=Path)
    p.add_argument("--binary", required=True, type=Path)
    p.add_argument("--busybox", default=Path("/usr/bin/busybox"), type=Path)
    p.add_argument("--timeout", type=int, default=75)
    args = p.parse_args()
    args.kernel = args.kernel.resolve(strict=True)
    args.binary = args.binary.resolve(strict=True)
    args.busybox = args.busybox.resolve(strict=True)
    if not 10 <= args.timeout <= 180:
        p.error("timeout must be 10..180 seconds")
    run(args)
