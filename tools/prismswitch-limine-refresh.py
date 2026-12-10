#!/usr/bin/env python3
"""Refresh the opt-in PrismSwitch menu entry after native Limine updates.

Installed as a limine-entry-tool post-hook, before config enrollment.
Never edits the normal kernel entry or installs a new kernel/image.
Run manually only while holding the native boot-partition lock.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import tempfile

NORMAL = "CachyOS/linux-cachyos"
MONITOR = "PrismSwitch Instant Monitor"
OLD = "PrismSwitch Instant Monitor (test)"
RAM_TRIAL = "PrismSwitch Ultra Eco RAM"
RAM_LEGACY = "PrismSwitch Ultra Eco RAM (test)"
RAM_NAMES = (RAM_TRIAL, RAM_LEGACY)
RAM_MARK = "# PrismSwitch experimental one-shot RAM trial"
MARK = "### Managed by PrismSwitch Instant Monitor"
HEAD = re.compile(r"^\s*(/+)(?:\+)?([^\n]+?)\s*$")
DEFAULT = re.compile(r"(?m)^default_entry:[ \t]*([^\n]+)$")


def entries(text):
    """Return exact entry paths and character ranges (header + own body)."""
    headers = []
    stack = []
    at = 0
    for line in text.splitlines(keepends=True):
        m = HEAD.match(line.rstrip("\r\n"))
        if m:
            depth = len(m[1])
            if depth > len(stack) + 1:
                raise ValueError("invalid Limine entry nesting")
            stack = stack[:depth - 1] + [m[2].strip()]
            headers.append(("/".join(stack), at, at + len(line)))
        at += len(line)
    return [(path, start, body, headers[i + 1][1] if i + 1 < len(headers) else len(text))
            for i, (path, start, body) in enumerate(headers)]


def unique_entry(table, name):
    hits = [e for e in table if e[0] == name]
    if len(hits) != 1:
        raise ValueError(f"expected exactly one entry {name!r}, found {len(hits)}")
    return hits[0]


def fields(block, key):
    return [v.strip() for v in re.findall(r"(?m)^\s*" + re.escape(key) + r":[ \t]*([^\n]+)$", block)]


def field(block, key):
    vals = fields(block, key)
    if len(vals) != 1:
        raise ValueError(f"expected exactly one {key}")
    return vals[0]


def verified_image(boot, value):
    if not value.startswith("boot():/"):
        raise ValueError("only ESP-relative native kernel paths are supported")
    name, sep, digest = value.removeprefix("boot():/").rpartition("#")
    if not sep or not re.fullmatch(r"[a-f0-9]{128}", digest):
        raise ValueError("missing BLAKE2b verification hash")
    path = (boot / name).resolve(strict=True)
    if not path.is_relative_to(boot.resolve()) or not path.is_file():
        raise ValueError("kernel image escapes ESP or is missing")
    with path.open("rb") as f:
        if hashlib.file_digest(f, "blake2b").hexdigest() != digest:
            raise ValueError(f"native image verification failed: {name}")
    return value


def monitor_cmdline(source):
    args = field(source, "cmdline").split()
    if len([v for v in args if v.startswith("root=")]) != 1:
        raise ValueError("missing or ambiguous native root")
    if any(v.startswith(("systemd.unit=", "rd.systemd.unit=", "prismswitch.", "plymouth.enable=")) for v in args):
        raise ValueError("normal boot contains a conflicting override")
    cmdline = re.sub(r"(?<!\S)splash(?!\S)", "", field(source, "cmdline")).strip()
    return cmdline + " plymouth.enable=0 systemd.unit=prismswitch-instant.target prismswitch.instant=1"


def transform(text, boot, normal=NORMAL, mode="refresh", verify=verified_image):
    table = entries(text)
    _, _, body, end = unique_entry(table, normal)
    source = text[body:end]
    if field(source, "protocol") != "linux":
        raise ValueError("not a native Linux entry")
    kernel = verify(boot, field(source, "path"))
    modules = [verify(boot, v) for v in fields(source, "module_path")]
    if not modules:
        raise ValueError("no initramfs")
    # Keep the native root arguments byte-for-byte; never re-quote a
    # bootloader command line with shell quoting semantics.
    cmdline = monitor_cmdline(source)
    if re.findall(r"(?m)^remember_last_entry:[ \t]*([^\n]+)$", text) != ["no"]:
        raise ValueError("remember_last_entry must be explicitly disabled")
    d = list(DEFAULT.finditer(text))
    if len(d) != 1 or d[0][1].strip() not in (normal, OLD, MONITOR):
        raise ValueError("default entry is not one of the qualified paths")
    current = d[0][1].strip()
    ranges = []
    for name in (OLD, MONITOR):
        hits = [e for e in table if e[0] == name]
        if len(hits) > 1 or any(e[0].startswith(name + "/") for e in table):
            raise ValueError("ambiguous managed entry")
        if hits:
            _, start, b, e = hits[0]
            block = text[b:e]
            if MARK not in block and not (name == OLD and "comment: PrismSwitch R&D " in block):
                raise ValueError("refusing to overwrite an unmanaged menu entry")
            ranges.append((start, e))
    # A qualified RAM image is tied to the exact native kernel hash.
    # On a kernel update or disable, remove only our stale test entry.
    trials = [e for e in table if e[0] in RAM_NAMES]
    if len(trials) > 1 or any(e[0].startswith(name + "/") for name in RAM_NAMES for e in table):
        raise ValueError("ambiguous RAM trial entry")
    if trials:
        _, start, b, e = trials[0]
        block = text[b:e]
        if RAM_MARK in block and "prismswitch.ram=1" in block:
            try:
                valid = (field(block, "path") == kernel
                         and field(block, "protocol") == "linux"
                         and bool(verify(boot, field(block, "module_path"))))
            except (ValueError, OSError):
                valid = False
            if mode == "disable" or not valid:
                ranges.append((start, e))
    out = text
    for start, end in sorted(ranges, reverse=True):
        out = out[:start] + out[end:]
    desired = (MONITOR if mode == "enable" or (mode == "refresh" and current in (OLD, MONITOR))
               else normal)
    out = DEFAULT.sub(lambda _: "default_entry: " + desired, out, count=1)
    suffix = ("\n\n/" + MONITOR + "\n" + MARK + "\n"
              "comment: Native monitor boot; select normal Linux for recovery\n"
              "protocol: linux\n" + "".join("module_path: " + x + "\n" for x in modules)
              + "path: " + kernel + "\ncmdline: " + cmdline + "\n")
    return out.rstrip("\n") + suffix


def monitor_body(text):
    _, _, b, e = unique_entry(entries(text), MONITOR)
    body = text[b:e]
    if MARK not in body:
        raise ValueError("unmanaged monitor boot entry")
    return (field(body, "protocol"), field(body, "path"),
            fields(body, "module_path"), field(body, "cmdline"))


def qualified_menu(text, boot, verify=verified_image):
    """Match the managed monitor to exactly one verified native entry."""
    monitor = monitor_body(text)
    if monitor[0] != "linux":
        raise ValueError("unqualified monitor protocol")
    defaults = list(DEFAULT.finditer(text))
    if len(defaults) != 1:
        raise ValueError("ambiguous default entry")
    default = defaults[0].group(1).strip()
    hits = []
    for name, _, b, e in entries(text):
        if name in (MONITOR, OLD, *RAM_NAMES):
            continue
        block = text[b:e]
        if (fields(block, "path") != [monitor[1]]
                or fields(block, "module_path") != monitor[2]):
            continue
        try:
            # Snapshot entries commonly share kernel and initrd paths.
            # Compare the native arguments before hashing large images.
            if default not in (name, MONITOR) or monitor_cmdline(block) != monitor[3]:
                continue
            expected = transform(text, boot, normal=name, verify=verify)
            if monitor_body(expected) == monitor:
                hits.append(name)
        except (ValueError, OSError):
            continue
    if len(hits) != 1:
        raise ValueError("cannot identify the qualified native boot entry")
    if default not in (hits[0], MONITOR):
        raise ValueError("unmanaged default entry")
    return hits[0], default == MONITOR


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/boot/limine.conf"))
    parser.add_argument("--normal-entry", default=NORMAL)
    parser.add_argument("--mode", choices=("refresh", "enable", "disable"), default="refresh")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    p = args.config
    original = p.read_text()
    try:
        updated = transform(original, p.parent, args.normal_entry, args.mode)
    except (ValueError, OSError) as exc:
        # Never leave a stale generated entry selected if refresh cannot
        # validate the source. Preserve existing native menu contents.
        d = list(DEFAULT.finditer(original))
        if (len(d) == 1 and d[0][1].strip() in (OLD, MONITOR)
                and any(e[0] == args.normal_entry for e in entries(original))):
            updated = DEFAULT.sub(lambda _: "default_entry: " + args.normal_entry, original, count=1)
            print(f"PrismSwitch refresh refused: {exc}; normal default restored", flush=True)
        else:
            raise
    if args.dry_run:
        print("PrismSwitch menu refresh:", "unchanged" if updated == original else "would update")
        return
    if updated == original:
        return
    fd, temporary = tempfile.mkstemp(prefix=".prismswitch-limine-", dir=p.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(updated)
            f.flush()
            os.fsync(f.fileno())
        if p.read_text() != original:
            raise RuntimeError("Limine config changed concurrently")
        os.replace(temporary, p)
        print("PrismSwitch: native boot entry refreshed")
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


if __name__ == "__main__":
    main()
