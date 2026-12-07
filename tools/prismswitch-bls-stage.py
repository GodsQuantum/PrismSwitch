#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Stage a Boot Loader Specification Type #1 monitor entry.

This does not enroll an entry or change firmware/defaults. The verified
native kernel and initrd paths remain on the existing ESP/XBOOTLDR.
A distro's integration must qualify enrollment, fallback and upgrades.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

MARK = "# Managed by PrismSwitch (staging only)"
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def artifact(boot, name):
    if not name.startswith("/") or not re.fullmatch(r"/[A-Za-z0-9_./+@-]+", name):
        raise ValueError("unqualified boot artifact path")
    path = (boot / name.lstrip("/")).resolve(strict=True)
    if not path.is_relative_to(boot.resolve()) or not path.is_file():
        raise ValueError("boot artifact missing or escapes boot filesystem")
    return path


def parse(text):
    fields = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            raise ValueError("invalid BLS record")
        key, value = parts
        if key not in ("title", "version", "machine-id", "sort-key", "architecture",
                       "linux", "initrd", "options", "grub_users", "grub_arg", "grub_class"):
            raise ValueError(f"unsupported BLS key: {key}")
        if key != "initrd" and key in fields:
            raise ValueError("duplicate BLS record")
        if any(c in value for c in ("\x00", "\r", "\n")):
            raise ValueError("invalid BLS value")
        fields.setdefault(key, []).append(value)
    if not all(key in fields for key in ("title", "linux", "initrd", "options")):
        raise ValueError("native Type #1 kernel, initrd and options required")
    if fields.get("architecture", ["x64"]) not in (["x64"], ["x86-64"]):
        raise ValueError("not a qualified x86-64 entry")
    return fields


def stage(text, boot, mode, ram_image=None, ram_sha=None):
    f = parse(text)
    args = f["options"][0]
    words = args.split()
    if any(c in args for c in ('$',';','`','\\','"',"'")):
        raise ValueError("dynamic/quoted kernel arguments must be qualified by a native backend")
    roots = [x[5:] for x in words if x.startswith("root=")]
    if len(roots) != 1 or not roots[0]:
        raise ValueError("ambiguous root device")
    if any(x.startswith(("prismswitch.", "systemd.unit=", "rd.systemd.unit=", "rdinit=", "plymouth.enable=")) for x in words):
        raise ValueError("conflicting native kernel arguments")
    native = [f["linux"][0], *f["initrd"]]
    hashes = {name: digest(artifact(boot, name)) for name in native}
    options = " ".join(x for x in words if x != "splash")
    if mode == "disk":
        initrds = f["initrd"]
        title = "PrismSwitch Instant Monitor"
        options += " plymouth.enable=0 systemd.unit=prismswitch-instant.target prismswitch.instant=1"
    elif mode == "ram":
        if not roots[0].startswith("UUID=") or not UUID.fullmatch(roots[0][5:]):
            raise ValueError("RAM staging requires a qualified direct filesystem UUID")
        if any(x.startswith(("rd.luks.", "rd.lvm.", "cryptdevice=", "resume=", "panic=")) for x in words):
            raise ValueError("unqualified RAM root/hibernation layout")
        if ram_image is None or ram_sha is None or not re.fullmatch(r"[a-f0-9]{64}", ram_sha):
            raise ValueError("explicit RAM appliance and SHA256 required")
        image = artifact(boot, ram_image)
        if digest(image) != ram_sha:
            raise ValueError("RAM appliance SHA256 mismatch")
        hashes[ram_image] = ram_sha
        initrds = [ram_image]
        title = "PrismSwitch Ultra Eco RAM (test)"
        options += (" plymouth.enable=0 rdinit=/init panic=15 rd.systemd.unit=prismswitch-ram.target"
                    " systemd.unit=graphical.target prismswitch.ram=1 prismswitch.ram_trial=1")
    else:
        raise ValueError("unknown staging mode")
    # Keep any GRUB authorization metadata and architecture constraints.
    # Do not copy native sort-key or machine-id into a generic artifact.
    lines = [MARK, "title " + title]
    for key in ("version", "architecture", "grub_users", "grub_arg", "grub_class"):
        if key in f:
            lines.append(key + " " + f[key][0])
    lines.append("linux " + f["linux"][0])
    lines.extend("initrd " + x for x in initrds)
    lines.append("options " + options)
    entry = "\n".join(lines) + "\n"
    receipt = {"schema": 1, "mode": mode, "native_entry_sha256": hashlib.sha256(text.encode()).hexdigest(),
               "artifacts": hashes, "entry_sha256": hashlib.sha256(entry.encode()).hexdigest(),
               "enrolled": False}
    return entry, receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--boot", type=Path, required=True)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--mode", choices=("disk", "ram"), required=True)
    p.add_argument("--ram-image")
    p.add_argument("--ram-sha256")
    p.add_argument("--output", type=Path, help="new staging file outside boot filesystem; default stdout")
    a = p.parse_args()
    boot = a.boot.resolve(strict=True)
    source = a.source.resolve(strict=True)
    if source.parent != (boot / "loader/entries").resolve(strict=True) or source.suffix != ".conf":
        p.error("select an existing native BLS entry under loader/entries")
    if source.stat().st_size > 65536:
        p.error("oversized BLS entry")
    entry, receipt = stage(source.read_text(), boot, a.mode, a.ram_image, a.ram_sha256)
    if a.output:
        dest = a.output.resolve()
        if dest.is_relative_to(boot):
            p.error("stage outside the boot filesystem")
        with dest.open("x") as f:
            f.write(entry)
    else:
        print(entry, end="")
    print(json.dumps(receipt, sort_keys=True), file=sys.stderr)


if __name__ == "__main__":
    main()
