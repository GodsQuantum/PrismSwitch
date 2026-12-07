#!/usr/bin/env python3
"""Offline guest smoke test: native evdev and RAM-to-RAM switch_root.

No install, host service, host disk, network or host input device is used.
The supplied kernel must be a trusted x86_64 Linux bzImage with initramfs,
devtmpfs, tmpfs, ACPI button and evdev built in.
This is not an iMac, TDM, systemd-logind or electrical power certification.
"""
import argparse
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import time

APPLET_NAMES = ("sh", "mount", "mkdir", "cat", "grep", "sleep", "kill",
                "poweroff", "readlink", "cp", "switch_root", "ls", "sync")
INIT = r"""#!/bin/sh
set -eu
export PATH=/bin:/usr/bin:/usr/local/bin
fail() { echo "PRISM_GUEST_FAIL: $*"; poweroff -f; }
mount -t proc proc /proc || fail proc
mount -t sysfs sysfs /sys || fail sys
mount -t devtmpfs devtmpfs /dev || fail dev
mkdir -p /run /newroot
echo "PRISM_GUEST_BOOT"
prismswitch validate || fail validate
if prismswitch instant-monitor > /run/gate 2>&1; then fail boot_gate; fi
grep -q 'explicit experimental cold-boot' /run/gate || fail gate_message
echo "PRISM_GUEST_BOOT_GATE_PASS"
prismswitch instant-probe > /run/probe || fail inventory
grep -q 'instant_monitor_read_only_inventory' /run/probe || fail inventory_output
echo "PRISM_GUEST_PROBE_PASS"
id=""
for node in /sys/class/input/event*/device; do
    [ -e "$node" ] || continue
    path=$(readlink -f "$node")
    case "$path" in
      */LNXPWRBN:??/*|*/PNP0C0C:??/*)
        oldifs=$IFS
        IFS=/
        for part in $path; do
            case "$part" in
                LNXPWRBN:??|PNP0C0C:??) id=$part;;
            esac
        done
        IFS=$oldifs
        [ -n "$id" ] && break
        ;;
    esac
done
if [ -z "$id" ]; then
    echo "PRISM_GUEST_NO_ACPI_INPUT"
    ls /sys/class/input /dev/input || true
else
    echo "PRISM_GUEST_ACPI_ID=$id"
    # First verify cancellation while blocked in the kernel, not just replay.
    prismswitch instant-input-test "$id" 116 > /run/cancel 2>&1 &
    pid=$!
    i=0
    while ! grep -q 'physical Power armed' /run/cancel; do
        kill -0 "$pid" 2>/dev/null || { cat /run/cancel; fail input_open; }
        i=$((i+1)); [ "$i" -lt 100 ] || fail input_timeout
        sleep 0.1
    done
    kill -TERM "$pid"
    if wait "$pid"; then fail cancel_exit; fi
    grep -q 'interrupted' /run/cancel || { cat /run/cancel; fail cancel_message; }
    echo "PRISM_GUEST_CANCEL_PASS"
    echo "PRISM_GUEST_WAIT_QMP"
    prismswitch instant-input-test "$id" 116 || fail input_event
    echo "PRISM_GUEST_INPUT_PASS"
fi

# Demonstrate loading a second root wholly into tmpfs and retaining the
# same running kernel/PID 1. This is intentionally not a systemd switch-root
# or a promise to retain audio/SSH processes across the real transition.
mount -t tmpfs -o size=160m tmpfs /newroot || fail tmpfs
cp -a /bin /usr /lib /lib64 /second-init /newroot/ || fail copy_root
mkdir -p /newroot/proc /newroot/sys /newroot/dev /newroot/run
echo "$$" > /newroot/boot-pid
cat /proc/sys/kernel/random/boot_id > /newroot/boot-id
mount --move /proc /newroot/proc || fail move_proc
mount --move /sys /newroot/sys || fail move_sys
mount --move /dev /newroot/dev || fail move_dev
exec switch_root /newroot /second-init
"""
SECOND = r"""#!/bin/sh
set -eu
export PATH=/bin:/usr/bin:/usr/local/bin
fail() { echo "PRISM_GUEST_FAIL: $*"; poweroff -f; }
[ "$$" = 1 ] && [ "$(cat /boot-pid)" = 1 ] || fail pid1
[ "$(cat /boot-id)" = "$(cat /proc/sys/kernel/random/boot_id)" ] || fail boot_id
grep -q ' / .* - tmpfs ' /proc/self/mountinfo || fail ram_root
prismswitch validate || fail new_root_binary
printf '%s\n' '{"event":"monitor_ready","key_code":116,"key_down":false}' '{"event":"input","event_type":1,"code":116,"value":1}' '{"event":"input","event_type":0,"code":0,"value":0}' '{"event":"input","event_type":1,"code":116,"value":0}' '{"event":"input","event_type":0,"code":0,"value":0}' '{"event":"restore_succeeded"}' | prismswitch instant-replay > /run/replay
grep -q '"action":"start_computer"' /run/replay || fail replay
grep -q '"stage":"computer","action":"release_power_inhibitor"' /run/replay || fail replay_end
echo "PRISM_GUEST_RAM_SWITCH_PASS"
poweroff -f
"""
UDEV_STUB = r"""#!/bin/sh
# The tiny guest deliberately contains no udev daemon. Qualify only
# actual ACPI sysfs parents; this fixture supplies the tag, not the event.
path=
while [ "$#" -gt 0 ]; do
    case "$1" in
        --path=*) path=${1#--path=};;
        --path) shift; [ "$#" -gt 0 ] || exit 1; path=$1;;
    esac
    shift
done
[ -n "${path:-}" ] || exit 1
p=$(readlink -f "$path/device")
case "$p" in */PNP0C0C:??/*|*/LNXPWRBN:??/*) echo 'CURRENT_TAGS=:power-switch:';; *) exit 1;; esac
"""


def write_file(root, name, data, mode=0o755):
    p = root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(data, encoding="utf-8")
    p.chmod(mode)


def copy_binary(root, source, target):
    dest = root / target.lstrip("/")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, dest)
    out = subprocess.run(["ldd", str(source)], capture_output=True, text=True, check=False)
    if "not a dynamic executable" in out.stderr or "statically linked" in out.stdout:
        return
    if out.returncode or "not found" in out.stdout:
        raise RuntimeError(f"unresolved guest binary dependencies: {source}: {out.stdout} {out.stderr}")
    for line in out.stdout.splitlines():
        # Copy to the path reported by the trusted local ELF interpreter,
        # following the host's symlinks. No host files are mapped into VM.
        m = re.search(r"(?:=>\s*)?(/[^\s]+)\s+\(0x", line)
        if m:
            lib = Path(m.group(1))
            p = root / str(lib).lstrip("/")
            p.parent.mkdir(parents=True, exist_ok=True)
            if not p.exists():
                shutil.copy2(lib, p)


def initramfs(root, archive):
    # Deterministic newc format; no privileged mknod or cpio dependency.
    with archive.open("wb") as compressed, gzip.GzipFile(filename="", mode="wb", fileobj=compressed, mtime=0) as out:
        def entry(name, mode, data, ino, major=0, minor=0):
            encoded = os.fsencode(name) + b"\0"
            header = "070701" + "".join(f"{n:08x}" for n in (
                ino, mode, 0, 0, 1, 0, len(data), 0, 0, major, minor, len(encoded), 0))
            out.write(header.encode("ascii"))
            out.write(encoded)
            out.write(b"\0" * (-(110 + len(encoded)) % 4))
            out.write(data)
            out.write(b"\0" * (-len(data) % 4))
        for ino, p in enumerate(sorted(root.rglob("*")), 1):
            name = p.relative_to(root).as_posix()
            mode = p.lstat().st_mode
            if stat.S_ISLNK(mode):
                data = os.fsencode(os.readlink(p))
            elif stat.S_ISREG(mode):
                data = p.read_bytes()
            elif stat.S_ISDIR(mode):
                data = b""
            else:
                raise RuntimeError(f"unexpected archive path: {p}")
            entry(name, mode, data, ino)
        entry("dev/console", stat.S_IFCHR | 0o600, b"", 0xffff, 5, 1)
        entry("dev/null", stat.S_IFCHR | 0o666, b"", 0xfffe, 1, 3)
        entry("TRAILER!!!", 0, b"", 0)


def qmp_power(path):
    # Connect only to the per-test private QMP socket inside our temporary
    # directory; this command generates a virtual ACPI power-button event.
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(4)
        s.connect(str(path))
        with s.makefile("rwb") as stream:
            def request(cmd):
                stream.write(json.dumps({"execute": cmd}).encode() + b"\r\n")
                stream.flush()
                while True:
                    line = stream.readline()
                    if not line:
                        raise RuntimeError("QMP closed")
                    response = json.loads(line)
                    if "error" in response:
                        raise RuntimeError(response)
                    if "return" in response:
                        return response["return"]
            greeting = json.loads(stream.readline())
            if "QMP" not in greeting:
                raise RuntimeError("not a QMP socket")
            request("qmp_capabilities")
            request("system_powerdown")


def run(args):
    with tempfile.TemporaryDirectory(prefix="prism-qemu-") as tmp:
        base = Path(tmp)
        root = base / "root"
        for directory in ("bin", "usr/bin", "usr/local/bin", "proc", "sys", "dev", "lib", "lib64", "run"):
            (root / directory).mkdir(parents=True, exist_ok=True)
        copy_binary(root, args.busybox, "/bin/busybox")
        copy_binary(root, args.binary, "/usr/local/bin/prismswitch")
        # Use the same timeout program used by PrismSwitch, not BusyBox's
        # differently parsed long options.
        copy_binary(root, Path("/usr/bin/timeout"), "/usr/bin/timeout")
        for app in APPLET_NAMES:
            (root / "bin" / app).symlink_to("busybox")
        write_file(root, "init", INIT)
        write_file(root, "second-init", SECOND)
        write_file(root, "usr/bin/udevadm", UDEV_STUB)
        archive = base / "initrd.gz"
        initramfs(root, archive)
        serial = base / "serial.log"
        qmp = base / "qmp.sock"
        cmd = ["qemu-system-x86_64", "-machine", "q35,accel=kvm:tcg",
               "-m", "384", "-smp", "1", "-nodefaults", "-display", "none",
               "-serial", f"file:{serial}", "-monitor", "none", "-qmp", f"unix:{qmp},server=on,wait=off",
               "-nic", "none", "-no-reboot", "-kernel", str(args.kernel),
               "-initrd", str(archive), "-append",
               "console=ttyS0 rdinit=/init panic=1 quiet prismswitch.input-test=1"]
        sent = False
        with (base / "qemu.stderr").open("wb") as err:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err)
            try:
                deadline = time.monotonic() + args.timeout
                while proc.poll() is None and time.monotonic() < deadline:
                    log = serial.read_text(errors="replace") if serial.exists() else ""
                    if not sent and "PRISM_GUEST_WAIT_QMP" in log and "physical Power armed" in log:
                        qmp_power(qmp)
                        sent = True
                    time.sleep(0.1)
                if proc.poll() is None:
                    raise RuntimeError("QEMU guest timeout")
                log = serial.read_text(errors="replace") if serial.exists() else ""
                required = ["PRISM_GUEST_BOOT_GATE_PASS", "PRISM_GUEST_PROBE_PASS", "PRISM_GUEST_RAM_SWITCH_PASS"]
                if not args.allow_missing_acpi:
                    required += ["PRISM_GUEST_CANCEL_PASS", "PRISM_GUEST_INPUT_PASS"]
                if proc.returncode != 0 or "PRISM_GUEST_FAIL" in log or any(mark not in log for mark in required):
                    raise RuntimeError("guest smoke checks failed")
                print(log)
                print("PRISM_QEMU_PASS", "input=PASS" if "PRISM_GUEST_INPUT_PASS" in log else "input=SKIPPED", flush=True)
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", required=True, type=Path)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--busybox", default=Path("/usr/bin/busybox"), type=Path)
    parser.add_argument("--timeout", type=int, default=45)
    parser.add_argument("--allow-missing-acpi", action="store_true",
                        help="report RAM-only result; do not claim input PASS")
    args = parser.parse_args()
    args.kernel = args.kernel.resolve(strict=True)
    args.binary = args.binary.resolve(strict=True)
    args.busybox = args.busybox.resolve(strict=True)
    if not 5 <= args.timeout <= 180:
        parser.error("timeout must be 5..180 seconds")
    run(args)
