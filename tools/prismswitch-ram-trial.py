#!/usr/bin/env python3
"""Stage a one-shot RAM trial from the verified native Limine entry.

The caller holds the boot-partition lock and installs the rollback guard
before selecting the test entry. The optional shutdown hook selects
only a verified, already installed entry for one boot. Never reboots.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("limine", HERE / "prismswitch-limine-refresh.py")
limine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(limine)
TRIAL = limine.RAM_TRIAL
FLAG = "cachyos-drm-awaiter.disable"
MARK = limine.RAM_MARK


def transform(text, boot, image, digest, verify=limine.verified_image, auto=False,
              normal_entry=limine.NORMAL, cachyos_drm_awaiter=None, title=TRIAL):
    if title not in limine.RAM_NAMES:
        raise ValueError("invalid RAM entry title")
    if re.findall(r"(?m)^default_entry:[ \t]*([^\n]+)$", text) != [limine.MONITOR]:
        raise ValueError("disk monitor must remain the default")
    if re.findall(r"(?m)^remember_last_entry:[ \t]*([^\n]+)$", text) != ["no"]:
        raise ValueError("remember_last_entry must remain disabled")
    table = limine.entries(text)
    _, _, b, e = limine.unique_entry(table, normal_entry)
    normal = text[b:e]
    if limine.field(normal, "protocol") != "linux":
        raise ValueError("not a native Linux entry")
    kernel = verify(boot, limine.field(normal, "path"))
    args = limine.field(normal, "cmdline").split()
    if len([v for v in args if v.startswith("root=UUID=")]) != 1:
        raise ValueError("unqualified native root")
    if any(v.startswith(("prismswitch.", "systemd.unit=", "rd.systemd.unit=", "rdinit=", "panic=", "plymouth.enable=")) or v in (FLAG, "nomodeset") for v in args):
        raise ValueError("conflicting native kernel argument")
    image = image.resolve(strict=True)
    if not image.is_relative_to(boot.resolve()) or not image.is_file():
        raise ValueError("image is not on qualified ESP")
    with image.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError("RAM image SHA256 mismatch")
    with image.open("rb") as f:
        ref = "boot():/" + str(image.relative_to(boot.resolve())) + "#" + hashlib.file_digest(f, "blake2b").hexdigest()
    verify(boot, ref)
    cmd = " ".join(v for v in args if v != "splash") + (
        " plymouth.enable=0 rdinit=/init panic=15 rd.systemd.unit=prismswitch-ram.target"
        " systemd.unit=graphical.target prismswitch.ram=1 prismswitch.ram_trial=1")
    # Preserve the qualified CachyOS entry, but never impose its
    # distro-specific workaround on an unrelated native boot entry.
    if cachyos_drm_awaiter is None:
        cachyos_drm_awaiter = normal_entry == limine.NORMAL
    if cachyos_drm_awaiter:
        cmd += " " + FLAG
    if auto:
        cmd += " prismswitch.ram_auto=1"
    comment = "RAM trial" if title == limine.RAM_LEGACY else "RAM monitor"
    block = ("\n/" + title + "\n" + MARK + "\n"
             "comment: " + comment + "; disk monitor remains default\nprotocol: linux\n"
             "module_path: " + ref + "\npath: " + kernel + "\ncmdline: " + cmd + "\n")
    hits = [x for x in table if x[0] in limine.RAM_NAMES]
    if len(hits) > 1 or any(x[0].startswith(name + "/") for name in limine.RAM_NAMES for x in table):
        raise ValueError("ambiguous RAM trial entry")
    if hits:
        _, a, b, e = hits[0]
        if MARK not in text[b:e] or "prismswitch.ram=1" not in text[b:e]:
            raise ValueError("unmanaged RAM entry")
        # Native menu generators can insert whitespace around entries.
        # Keep their bytes when every nonblank record is exactly the
        # verified generated record. Unexpected directives still differ.
        if [line.strip() for line in text[a:e].splitlines() if line.strip()] == [
                line.strip() for line in block.splitlines() if line.strip()]:
            return text
        return text[:a] + block.lstrip("\n") + text[e:]
    return text.rstrip("\n") + "\n" + block


def drm_unit(pci, driver):
    if not re.fullmatch(r"[a-f0-9]{4}:[a-f0-9]{2}:[a-f0-9]{2}\.[0-7]", pci):
        raise ValueError("invalid DRM PCI address")
    if driver not in ("radeon", "amdgpu"):
        raise ValueError("unqualified DRM driver")
    return ("[Unit]\nDescription=PrismSwitch qualified physical DRM device after RAM trial\n"
            "ConditionKernelCommandLine=prismswitch.ram=1\n"
            "ConditionKernelCommandLine=prismswitch.ram_trial=1\n"
            "ConditionPathExists=!/etc/initrd-release\n"
            "Requires=systemd-udevd.service\nAfter=systemd-udevd.service systemd-udev-trigger.service\n"
            "Before=display-manager.service\n"
            "[Service]\nType=oneshot\nRemainAfterExit=yes\nTimeoutStartSec=30s\n"
            f"ExecStart=/usr/local/bin/prismswitch instant-device-wait /dev/dri/by-path/pci-{pci}-card 20\n"
            f"ExecStart=/usr/bin/test /sys/bus/pci/devices/{pci}/driver -ef /sys/bus/pci/drivers/{driver}\n")


def clean_shutdown(state, jobs, cmdline, acknowledged):
    """Only real shutdown, never service stop/isolation or failed handoff."""
    if state.strip() != "stopping":
        return False
    if not any(len(parts := line.split()) >= 3
               and parts[1] in ("reboot.target", "poweroff.target")
               and parts[2] == "start" for line in jobs.splitlines()):
        return False
    return "prismswitch.ram=1" not in cmdline.split() or acknowledged


def arm_next(config, image, digest, normal_entry=None, cachyos_drm_awaiter=None):
    if os.getuid() != 0:
        raise ValueError("root required")
    if Path("/etc/initrd-release").exists():
        raise ValueError("installed system required")
    def systemctl(*args):
        return subprocess.check_output(["systemctl", *args], text=True,
                                       timeout=8)
    cmdline = Path("/proc/cmdline").read_text()
    acknowledged = "prismswitch.ram=1" not in cmdline.split() or (
        systemctl("show", "-p", "ActiveState", "--value",
                  "prismswitch-ram-postroot-ready.service").strip() == "active")
    if not clean_shutdown(systemctl("show", "-p", "SystemState", "--value"),
                          systemctl("list-jobs", "--no-legend", "--no-pager"),
                          cmdline, acknowledged):
        print("PrismSwitch: no qualified clean shutdown; disk fallback unchanged")
        return
    variables = Path("/sys/firmware/efi/efivars")
    if not variables.is_dir():
        raise ValueError("EFI variables unavailable")
    if list(variables.glob("LoaderEntryOneShot-*")):
        print("PrismSwitch: preserving an existing one-shot boot selection")
        return
    old = check_next(config, image, digest, normal_entry, cachyos_drm_awaiter)
    if config.read_text() != old:
        raise ValueError("boot config changed concurrently")
    title = installed_title(old)
    subprocess.run(["bootctl", "--esp-path=" + str(config.parent),
                    "set-oneshot", title], check=True, timeout=15)
    entries = list(variables.glob("LoaderEntryOneShot-*"))
    if len(entries) != 1 or entries[0].read_bytes()[4:].decode("utf-16-le").rstrip(chr(0)) != title:
        raise ValueError("one-shot readback failed")
    print("PRISM_RAM_NEXT_BOOT_ARMED")


def installed_title(text):
    titles = [name for name, *_ in limine.entries(text) if name in limine.RAM_NAMES]
    if len(titles) != 1:
        raise ValueError("expected one installed RAM entry")
    return titles[0]


def check_next(config, image, digest, normal_entry=None, cachyos_drm_awaiter=None):
    old = config.read_text()
    if normal_entry is None:
        normal_entry, _ = limine.qualified_menu(old, config.parent)
    if transform(old, config.parent, image, digest, auto=True,
                 normal_entry=normal_entry, cachyos_drm_awaiter=cachyos_drm_awaiter,
                 title=installed_title(old)) != old:
        raise ValueError("RAM entry no longer matches the qualified native kernel")
    return old

def preflight(config, image, digest, normal_entry=None, cachyos_drm_awaiter=None):
    """Read-only check for the boot backend reload contract."""
    if os.getuid() != 0 or Path("/etc/initrd-release").exists():
        raise ValueError("installed system and root required")
    if Path("/run/prismswitch/instant-owned.json").exists() or Path("/run/prismswitch/ram-handoff-request").exists():
        raise ValueError("Instant Monitor owns the hardware")
    def systemctl(*args):
        return subprocess.check_output(["systemctl", *args], text=True, timeout=8).strip()
    if systemctl("show", "-p", "SystemState", "--value") not in ("running", "degraded"):
        raise ValueError("system is transitioning")
    if "prismswitch.ram=1" in Path("/proc/cmdline").read_text().split() and systemctl(
            "show", "-p", "ActiveState", "--value", "prismswitch-ram-postroot-ready.service") != "active":
        raise ValueError("previous RAM handoff has not been acknowledged")
    if systemctl("show", "-p", "LoadState", "--value", "prismswitch-instant.service") != "loaded":
        raise ValueError("disk monitor controller is missing")
    if not json.loads(Path("/etc/prismswitch/instant.json").read_text()).get("enabled", False):
        raise ValueError("Instant Monitor is disabled")
    variables = Path("/sys/firmware/efi/efivars")
    if not variables.is_dir() or any(variables.glob("LoaderEntryOneShot-*")):
        raise ValueError("EFI one-shot selection is unavailable or already pending")
    check_next(config, image, digest, normal_entry, cachyos_drm_awaiter)
    print("PRISM_RAM_BACKEND_PREFLIGHT_PASS")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path, default=Path("/boot/limine.conf"))
    p.add_argument("--normal-entry", default=None,
                   help="qualified native entry path; default discovers the matching managed monitor")
    p.add_argument("--cachyos-drm-awaiter", action=argparse.BooleanOptionalAction,
                   default=None, help="apply the qualified CachyOS-only DRM workaround")
    p.add_argument("--image", type=Path)
    p.add_argument("--sha256")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--check-next", action="store_true", help="read-only validation of the qualified RAM boot entry")
    p.add_argument("--preflight", action="store_true", help="read-only installed-system RAM backend check")
    p.add_argument("--arm-next", action="store_true", help="select verified RAM entry at clean installed-system shutdown")
    p.add_argument("--auto", action="store_true", help="enable verified automatic readiness acknowledgement")
    p.add_argument("--drm", nargs=2, metavar=("PCI", "DRIVER"))
    a = p.parse_args()
    if a.drm:
        if a.image or a.sha256: p.error("choose DRM unit or menu transform")
        print(drm_unit(*a.drm), end="")
        return
    if not a.image or not a.sha256 or not re.fullmatch(r"[a-f0-9]{64}", a.sha256):
        p.error("image and SHA256 required")
    if a.preflight:
        if a.check_next or a.arm_next or a.dry_run:
            p.error("choose a single operation")
        preflight(a.config, a.image, a.sha256, a.normal_entry, a.cachyos_drm_awaiter)
        return
    if a.check_next:
        if a.arm_next or a.dry_run or a.drm:
            p.error("choose a single operation")
        check_next(a.config, a.image, a.sha256, a.normal_entry, a.cachyos_drm_awaiter)
        print("PRISM_RAM_NEXT_BOOT_VALID")
        return
    if a.arm_next:
        if a.dry_run or a.drm:
            p.error("choose a single operation")
        arm_next(a.config, a.image, a.sha256, a.normal_entry, a.cachyos_drm_awaiter)
        return
    old = a.config.read_text()
    new = transform(old, a.config.parent, a.image, a.sha256, auto=a.auto,
                    normal_entry=a.normal_entry or limine.qualified_menu(old, a.config.parent)[0],
                    cachyos_drm_awaiter=a.cachyos_drm_awaiter)
    if a.dry_run:
        print(new, end="")
        return
    if os.getuid() != 0:
        p.error("root and boot-partition lock required")
    if new == old:
        return
    fd, temp = tempfile.mkstemp(prefix=".prism-ram-", dir=a.config.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(new); f.flush(); os.fsync(f.fileno())
        if a.config.read_text() != old:
            raise ValueError("boot config changed during staging")
        os.replace(temp, a.config)
    finally:
        if os.path.exists(temp): os.unlink(temp)


if __name__ == "__main__":
    main()
