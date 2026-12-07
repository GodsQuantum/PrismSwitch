#!/usr/bin/env python3
"""Native initrd systemd switch-root test with a disposable virtual ext4 disk.

Uses the same explicitly selected distro files as instant-qemu-systemd.py.
No real hardware, host filesystem mapping, host service, host disk or
network. Does not construct a production appliance or claim SSD watts.
"""
import argparse
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("native", HERE / "instant-qemu-systemd.py")
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)
smoke = native.smoke
UUID = "15433bfe-9d79-4307-ae15-e3bd4d65a027"

# The only hardware substitution is the monitor command, which waits for
# an actual kernel Power event under the shipped systemd-inhibit wrapper.
# Cleanup and handoff run the candidate Rust binary and shipped units.
RAM_PRE = r"""#!/bin/sh
set -eu
export PATH=/usr/local/bin:/usr/bin:/usr/sbin:/bin:/sbin
fail() { echo "PRISM_RAM_FAIL: $*"; exit 1; }
[ -f /etc/initrd-release ] || fail not_initrd
grep -q ' / .* - tmpfs ' /proc/self/mountinfo || fail not_ram_root
disk=/dev/disk/by-uuid/@UUID@
udevadm wait --timeout=10 --initialized=yes "$disk" || fail virtual_disk
devno=$(cat /sys/class/block/vda/dev)
if awk -v d="$devno" '$3==d{found=1} END{exit !found}' /proc/self/mountinfo; then
    fail disk_mounted_before_power
fi
awk 'NR>1 && NF{exit 1}' /proc/swaps || fail swap_active
awk '$3=="vda"{print $4,$6,$8,$10,$15,$17,$19}' /proc/diskstats > /run/prism-ram-stats
[ -s /run/prism-ram-stats ] || fail diskstats
cat /proc/sys/kernel/random/boot_id > /run/prism-ram-boot-id
systemctl show -p MainPID --value prism-ram-probe.service > /run/prism-ram-old-pid
pid=$(cat /run/prism-ram-old-pid)
[ "$pid" -gt 1 ] && [ -r "/proc/$pid/stat" ] || fail old_process
awk '{print $22}' "/proc/$pid/stat" > /run/prism-ram-old-start
echo "PRISM_RAM_WAIT_POWER"
"""
RAM_WRAPPER = r"""#!/bin/sh
set -eu
case "$1" in
  instant-monitor)
    exec /usr/local/bin/prismswitch-real instant-input-test LNXPWRBN:00 116
    ;;
  instant-cleanup)
    /usr/local/bin/prismswitch-real "$@"
    if [ "${SERVICE_RESULT:-}" = success ] && [ "${EXIT_CODE:-}" = exited ] && [ "${EXIT_STATUS:-}" = 0 ]; then
        after=$(awk '$3=="vda"{print $4,$6,$8,$10,$15,$17,$19}' /proc/diskstats)
        [ "$(cat /run/prism-ram-stats)" = "$after" ] || { echo "PRISM_RAM_FAIL: unexpected_disk_io"; exit 1; }
        echo PRISM_RAM_NO_DISK_IO_PASS
        # The real monitor records this only after hardware recovery.
        # In this guest there is no SMC/PM transaction.
        mkdir -p /run/prismswitch
        (umask 077; printf '1\n' > /run/prismswitch/ram-handoff-request)
    fi
    ;;
  *) exec /usr/local/bin/prismswitch-real "$@";;
esac
"""

MAIN = r"""#!/bin/sh
set -eu
fail() { echo "PRISM_RAM_FAIL: $*"; systemctl poweroff --force; exit 1; }
[ ! -f /etc/initrd-release ] || fail still_initrd
[ "$(cat /etc/prism-main-id)" = prism-qa-main ] || fail root_identity
[ ! -e /run/prismswitch/ram-handoff-request ] || fail stale_request
echo PRISM_RAM_ROOT_MOUNT_PASS
[ "$(cat /proc/1/comm)" = systemd ] || fail pid1
[ "$(cat /proc/sys/kernel/random/boot_id)" = "$(cat /run/prism-ram-boot-id)" ] || fail rebooted
grep -q ' / .* - ext4 ' /proc/self/mountinfo || fail not_disk_root
pid=$(cat /run/prism-ram-old-pid)
if [ -r "/proc/$pid/stat" ] && [ "$(awk '{print $22}' "/proc/$pid/stat")" = "$(cat /run/prism-ram-old-start)" ]; then
    fail ordinary_initrd_process_survived
fi
/usr/local/bin/prismswitch-real validate || fail candidate_binary
echo PRISM_RAM_SYSTEMD_SWITCH_ROOT_PASS
echo PRISM_RAM_OLD_PROCESS_STOPPED_PASS
echo PRISM_RAM_GUEST_PASS
systemctl poweroff --force
"""


REJECT = r"""#!/bin/sh
set -eu
fail() { echo "PRISM_RAM_FAIL: $*"; systemctl poweroff --force; exit 1; }
grep -q ' / .* - tmpfs ' /proc/self/mountinfo || fail switched_on_rejection
if awk '$5=="/sysroot"{found=1} END{exit !found}' /proc/self/mountinfo; then
    fail mounted_root_left_after_rejection
fi
[ -f /run/prismswitch/ram-handoff-request ] || fail missing_recovery_request
[ "$(systemctl show -p Result --value prismswitch-ram-handoff.service)" = exit-code ] || fail handoff_result
journalctl -b -u prismswitch-ram-handoff.service -o cat --no-pager | grep -q '@REASON@' || fail wrong_rejection
echo PRISM_RAM_REJECTED_ROOT_PASS
echo PRISM_RAM_REJECT_CLEANUP_PASS
systemctl poweroff --force
"""


def run(args):
    with tempfile.TemporaryDirectory(prefix="prism-ram-") as tmp:
        base = Path(tmp)
        stage = base / "stage"
        for d in ("bin", "proc", "sys", "dev", "lib", "lib64", "usr/lib"):
            (stage / d).mkdir(parents=True, exist_ok=True)
        smoke.copy_binary(stage, args.busybox, "/bin/busybox")
        for app in ("sh", "mount", "mkdir", "cp", "switch_root"):
            native.link(stage, "bin/" + app, "busybox")
        native.put(stage, "init", native.INIT, 0o755)
        ram = stage / "guest"
        native.make_root(ram, args.binary, args.busybox, qa=False)
        native.put(ram, "etc/initrd-release", 'ID=prism-qa\nNAME="PrismSwitch QA initrd"\n')
        native.put(ram, "usr/local/bin/prism-ram-pre", RAM_PRE.replace("@UUID@", UUID), 0o755)
        native.put(ram, "usr/local/bin/prismswitch", RAM_WRAPPER, 0o755)
        expected_os = "wrong-os" if args.reject_root == "os-id" else "prism-qa"
        native.put(ram, "etc/prismswitch/ram.json",
                   '{"enabled":true,"root_uuid":"' + UUID + '","fs_type":"ext4","fs_root":"/","os_id":"' + expected_os + '"}\n', 0o600)
        smoke.copy_binary(ram, Path("/usr/bin/findmnt"), "/usr/bin/findmnt")
        # systemd's native initrd-parse-etc invokes this executable.
        # Copy under its invocation name, not the generator search path:
        # early automatic generation would mount the fixture root.
        fstab_check = Path("/usr/lib/systemd/systemd-sysroot-fstab-check")
        if fstab_check.is_file():
            smoke.copy_binary(ram, fstab_check, str(fstab_check))
        for filename in ("prismswitch-instant.service", "prismswitch-instant-recovery.service",
                         "prismswitch-ram.target", "prismswitch-ram-handoff.service",
                         "prismswitch-ram-trial.timer", "prismswitch-ram-trial.service",
                         "prismswitch-ram-auto-recovery.service", "prismswitch-ram-ready.service"):
            shutil.copy2(HERE / filename, ram / "etc/systemd/system" / filename)
        native.put(ram, "etc/systemd/system/prismswitch-instant.service.d/ram.conf",
                   (HERE / "prismswitch-ram-on-success.conf").read_text())
        native.put(ram, "etc/systemd/system/prismswitch-instant.service.d/qa.conf",
                   "[Unit]\nWants=prism-ram-probe.service\nAfter=prism-ram-probe.service\n[Service]\nExecStartPre=/usr/local/bin/prism-ram-pre\nStandardOutput=journal+console\nStandardError=journal+console\n")
        native.put(ram, "etc/systemd/system/prismswitch-ram-handoff.service.d/qa.conf",
                   "[Service]\nStandardOutput=journal+console\nStandardError=journal+console\n")
        mount_uuid = "ffffffff-ffff-4fff-8fff-ffffffffffff" if args.reject_root == "mount-unit" else UUID
        native.put(ram, "etc/systemd/system/sysroot.mount",
                   "[Unit]\nDefaultDependencies=no\n[Mount]\nWhat=/dev/disk/by-uuid/" + mount_uuid + "\nWhere=/sysroot\nType=ext4\nOptions=rw\n")
        if args.reject_root:
            reason = "mounted root OS ID mismatch" if args.reject_root == "os-id" else "sysroot.mount differs"
            native.put(ram, "usr/local/bin/prism-ram-reject", REJECT.replace("@REASON@", reason), 0o755)
            native.put(ram, "etc/systemd/system/prismswitch-ram-handoff.service.d/reject-qa.conf",
                       "[Unit]\nOnFailure=prism-ram-reject.service\n")
            native.put(ram, "etc/systemd/system/prism-ram-reject.service",
                       "[Unit]\nAfter=prismswitch-ram-handoff.service\n[Service]\nType=oneshot\nExecStart=/usr/local/bin/prism-ram-reject\nStandardOutput=journal+console\nStandardError=journal+console\n")
        native.put(ram, "etc/systemd/system/prism-ram-probe.service",
                   "[Unit]\nDescription=Ordinary initrd process to test shutdown\n[Service]\nType=exec\nExecStart=/bin/sleep 3600\n")
        main = base / "main"
        native.make_root(main, args.binary, args.busybox, qa=False)
        native.put(main, "etc/prism-main-id", "prism-qa-main\n")
        native.put(main, "usr/local/bin/prism-main-qa", MAIN, 0o755)
        native.put(main, "etc/systemd/system/prism-main-qa.service",
                   "[Service]\nType=oneshot\nExecStart=/usr/local/bin/prism-main-qa\nStandardOutput=journal+console\nStandardError=journal+console\nTimeoutStartSec=90s\n")
        native.link(main, "etc/systemd/system/graphical.target.wants/prism-main-qa.service", "../prism-main-qa.service")
        archive = base / "initrd.gz"
        smoke.initramfs(stage, archive)
        # mke2fs accepts a tarball, allowing root ownership without mounting
        # a filesystem or using root privileges on the host.
        tarball = base / "main.tar"
        subprocess.run(["tar", "--sort=name", "--mtime=@0", "--owner=0", "--group=0",
                        "-cf", str(tarball), "-C", str(main), "."], check=True)
        disk = base / "main.ext4"
        with disk.open("wb") as file:
            file.truncate(256 * 1024 * 1024)
        subprocess.run(["mkfs.ext4", "-q", "-F", "-U", UUID, "-E",
                        "lazy_itable_init=0,lazy_journal_init=0", "-d", str(tarball), str(disk)], check=True)
        print(f"RAM image: {archive.stat().st_size} bytes; disposable virtual ext4 disk: {disk.stat().st_size} bytes", flush=True)
        serial = base / "serial.log"
        qmp = base / "qmp.sock"
        cmd = ["qemu-system-x86_64", "-machine", "q35,accel=kvm:tcg",
               "-m", "768", "-smp", "1", "-nodefaults", "-display", "none",
               "-serial", f"file:{serial}", "-monitor", "none",
               "-qmp", f"unix:{qmp},server=on,wait=off", "-nic", "none",
               "-drive", f"file={disk},format=raw,if=none,id=qa",
               "-device", "virtio-blk-pci,drive=qa",
               "-no-reboot", "-kernel", str(args.kernel), "-initrd", str(archive),
               "-append", f"console=ttyS0 rdinit=/init panic=1 quiet rd.systemd.unit=prismswitch-ram.target systemd.unit=graphical.target prismswitch.ram=1 root=UUID={UUID} systemd.log_target=console systemd.show_status=error"]
        armed_at = None
        sent = False
        with (base / "qemu.stderr").open("wb") as err:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err)
            try:
                deadline = time.monotonic() + args.timeout
                while proc.poll() is None and time.monotonic() < deadline:
                    log = serial.read_text(errors="replace") if serial.exists() else ""
                    if not sent and "PRISM_RAM_WAIT_POWER" in log and "physical Power armed" in log:
                        if armed_at is None:
                            armed_at = time.monotonic()
                        elif time.monotonic() - armed_at >= 2:
                            smoke.qmp_power(qmp)
                            sent = True
                    time.sleep(0.1)
                log = serial.read_text(errors="replace") if serial.exists() else ""
                required = ("PRISM_RAM_NO_DISK_IO_PASS",)
                if args.reject_root:
                    required += ("PRISM_RAM_REJECTED_ROOT_PASS", "PRISM_RAM_REJECT_CLEANUP_PASS")
                    if "PRISM_RAM_GUEST_PASS" in log:
                        raise RuntimeError("guest switched to a rejected root")
                else:
                    required += ("PRISM_RAM_ROOT_MOUNT_PASS", "PRISM_RAM_SYSTEMD_SWITCH_ROOT_PASS",
                                 "PRISM_RAM_OLD_PROCESS_STOPPED_PASS", "PRISM_RAM_GUEST_PASS")
                if proc.poll() != 0 or "PRISM_RAM_FAIL" in log or any(mark not in log for mark in required):
                    raise RuntimeError("native RAM switch-root guest QA did not pass")
                print(log)
                print("PRISM_RAM_QEMU_PASS", args.reject_root or "valid-root", flush=True)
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
    p.add_argument("--reject-root", choices=("os-id", "mount-unit"))
    args = p.parse_args()
    args.kernel = args.kernel.resolve(strict=True)
    args.binary = args.binary.resolve(strict=True)
    args.busybox = args.busybox.resolve(strict=True)
    if not 10 <= args.timeout <= 180:
        p.error("timeout must be 10..180 seconds")
    run(args)
