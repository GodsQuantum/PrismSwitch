#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Manage an already qualified Limine Power workflow, never install one.

Root-only, narrow JSON IPC. The graphical client remains unprivileged.
Normal Linux and explicit recovery entries are preserved.
"""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
def sibling(name):
    spec = importlib.util.spec_from_file_location(name, HERE / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
limine = sibling("prismswitch-limine-refresh")
trial = sibling("prismswitch-ram-trial")
NEXT = "prismswitch-ram-next.service"
MENU = Path("/boot/limine.conf")
PLAN = Path("/etc/prismswitch/ram-next.conf")
BACKUP = Path("/var/lib/prismswitch/rollback")
EFI = Path("/sys/firmware/efi/efivars")
BOOT_LOCK = Path("/run/lock/boot-partition.lock")
MENU_LIMIT = 4 * 1024 * 1024


def safe_read(path, limit=65536):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid or st.st_mode & 0o022:
            raise ValueError("unqualified installed settings file")
        if st.st_size > limit:
            raise ValueError(f"{path.name} exceeds its {limit}-byte limit")
        data = f.read(limit + 1)
        if len(data) > limit:
            raise ValueError("oversized settings file")
        return data.decode("utf-8")


def read_menu():
    # Snapshot-aware boot managers can legitimately create large menus.
    # Keep a bounded, root-owned read; small JSON requests keep 64 KiB.
    return safe_read(MENU, MENU_LIMIT)


@contextmanager
def boot_locked():
    with open(BOOT_LOCK, "ab",
              opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW, 0o600)) as boot:
        fcntl.flock(boot, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def command(*args):
    return subprocess.check_output(args, text=True, timeout=20).strip()


def select_default(text, entry):
    if len(list(limine.DEFAULT.finditer(text))) != 1:
        raise ValueError("ambiguous default entry")
    return limine.DEFAULT.sub(lambda _: "default_entry: " + entry, text, count=1)


def monitor_body(text):
    _, _, b, e = limine.unique_entry(limine.entries(text), limine.MONITOR)
    body = text[b:e]
    if limine.MARK not in body:
        raise ValueError("unmanaged monitor boot entry")
    return (limine.field(body, "protocol"), limine.field(body, "path"),
            limine.fields(body, "module_path"), limine.field(body, "cmdline"))


def qualified_menu(text, boot, verify=limine.verified_image):
    """Match the managed monitor to exactly one verified native entry."""
    monitor = monitor_body(text)
    if monitor[0] != "linux":
        raise ValueError("unqualified monitor protocol")
    defaults = list(limine.DEFAULT.finditer(text))
    if len(defaults) != 1:
        raise ValueError("ambiguous default entry")
    default = defaults[0].group(1).strip()
    hits = []
    for name, _, b, e in limine.entries(text):
        if name in (limine.MONITOR, limine.OLD, limine.RAM_TRIAL):
            continue
        block = text[b:e]
        if (limine.fields(block, "path") != [monitor[1]]
                or limine.fields(block, "module_path") != monitor[2]):
            continue
        try:
            # Snapshot entries commonly share kernel and initrd paths.
            # Compare the native arguments before hashing large images.
            if default not in (name, limine.MONITOR) or limine.monitor_cmdline(block) != monitor[3]:
                continue
            expected = limine.transform(text, boot, normal=name, verify=verify)
            if monitor_body(expected) == monitor:
                hits.append(name)
        except (ValueError, OSError):
            continue
    if len(hits) != 1:
        raise ValueError("cannot identify the qualified native boot entry")
    if default not in (hits[0], limine.MONITOR):
        raise ValueError("unmanaged default entry")
    return hits[0], default == limine.MONITOR


def parse_plan(text):
    pairs = [line.split("=", 1) for line in text.splitlines()]
    if len(pairs) != 2 or any(len(v) != 2 for v in pairs):
        raise ValueError("invalid RAM image plan")
    data = dict(pairs)
    if set(data) != {"RAM_IMAGE", "RAM_SHA256"}:
        raise ValueError("unknown RAM image plan")
    if not re.fullmatch(r"[a-f0-9]{64}", data["RAM_SHA256"]):
        raise ValueError("invalid RAM digest")
    path = Path(data["RAM_IMAGE"])
    if not path.is_relative_to("/boot") or ".." in path.parts:
        raise ValueError("invalid RAM image location")
    return path, data["RAM_SHA256"]


def ram_valid(text, menu, normal, plan):
    image, digest = parse_plan(plan)
    qualified = select_default(text, limine.MONITOR)
    # A qualified non-CachyOS entry may not contain the CachyOS flag.
    return trial.transform(qualified, menu.parent, image, digest, auto=True,
                           normal_entry=normal) == qualified


def next_state():
    out = command("systemctl", "show", NEXT, "-p", "LoadState",
                  "-p", "UnitFileState", "-p", "ActiveState")
    info = dict(line.split("=", 1) for line in out.splitlines())
    if info.get("LoadState") == "not-found":
        return False, False, False
    if (info.get("LoadState") != "loaded" or info.get("UnitFileState") not in
            ("enabled", "disabled") or info.get("ActiveState") not in ("active", "inactive")):
        raise ValueError("RAM next-boot service is not in a qualified state")
    return True, info["UnitFileState"] == "enabled", info["ActiveState"] == "active"


def guarded_installed():
    if os.getuid() != 0:
        raise ValueError("administrator authentication required")
    if (Path("/etc/initrd-release").exists() or
            Path("/run/prismswitch/instant-owned.json").exists() or
            Path("/run/prismswitch/eco.json").exists()):
        raise ValueError("return to the installed desktop and restore the active profile")
    if command("systemctl", "show", "-p", "SystemState", "--value") not in ("running", "degraded"):
        raise ValueError("system is transitioning")
    if command("findmnt", "-n", "-o", "FSTYPE", "--mountpoint", "/boot") != "vfat":
        raise ValueError("no qualified Limine ESP mounted at /boot")


def snapshot():
    guarded_installed()
    text = read_menu()
    normal, power = qualified_menu(text, MENU.parent)
    if not json.loads(safe_read(Path("/etc/prismswitch/instant.json"))).get("enabled", False):
        raise ValueError("Instant Monitor is disabled in its qualified configuration")
    if command("systemctl", "show", "-p", "LoadState", "--value",
               "prismswitch-instant.service") != "loaded":
        raise ValueError("monitor controller is not installed")
    present, enabled, active = next_state()
    try:
        available = present and ram_valid(text, MENU, normal, safe_read(PLAN))
    except (OSError, ValueError, subprocess.SubprocessError):
        available = False
    revision = hashlib.sha256(json.dumps([text, present, enabled, active, available],
                                         separators=(",", ":")).encode()).hexdigest()
    return {"available": True, "power": power, "ram": enabled,
            "ram_available": available, "revision": revision}, text, normal, (present, enabled, active)


def request(raw):
    obj = json.loads(raw)
    if (type(obj) is not dict or set(obj) != {"revision", "power", "ram"}
            or type(obj["power"]) is not bool or type(obj["ram"]) is not bool
            or not isinstance(obj["revision"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", obj["revision"])):
        raise ValueError("invalid boot settings request")
    if obj["ram"] and not obj["power"]:
        raise ValueError("RAM boot requires the monitor fallback")
    return obj


def atomic(path, text):
    fd, temp = tempfile.mkstemp(prefix=".prism-settings-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def change_next(present, enabled, active):
    if not present:
        if enabled or active:
            raise ValueError("RAM next-boot service unavailable")
        return
    command("systemctl", "enable" if enabled else "disable", NEXT)
    command("systemctl", "start" if active else "stop", NEXT)
    if next_state() != (present, enabled, active):
        raise ValueError("RAM next-boot service readback mismatch")


def no_pending_boot():
    if list(EFI.glob("LoaderEntryOneShot-*")):
        raise ValueError("a one-shot boot selection is pending; preserve it")


def apply(edit):
    # The outer PrismSwitch lock serializes settings clients. The native
    # shutdown unit takes boot-partition.lock itself during ExecStop.
    # Never wait for systemctl start/stop while holding that lock.
    with boot_locked():
        info, old, normal, state = snapshot()
        if info["revision"] != edit["revision"]:
            raise ValueError("boot settings changed; reload them")
        if edit["ram"] and not info["ram_available"]:
            raise ValueError("RAM image is not qualified for this kernel")
        if info["power"] == edit["power"] and state[1:] == (edit["ram"], edit["ram"]):
            return info
        no_pending_boot()
        new = select_default(old, limine.MONITOR if edit["power"] else normal)
        backup = BACKUP
        backup.mkdir(mode=0o700, parents=True, exist_ok=True)
        if backup.is_symlink() or backup.stat().st_uid or backup.stat().st_mode & 0o022:
            raise ValueError("unsafe rollback directory")
        folder = Path(tempfile.mkdtemp(prefix="boot-settings-", dir=backup))
        atomic(folder / "limine.conf", old)
        atomic(folder / "ram-next.json", json.dumps(state))

    service_attempted = False
    write_attempted = False
    try:
        # Disable the RAM hook before changing the fallback default.
        if not edit["ram"] and state[1:] != (False, False):
            service_attempted = True
            change_next(state[0], False, False)
        with boot_locked():
            guarded_installed()
            no_pending_boot()
            if read_menu() != old:
                raise ValueError("boot configuration changed concurrently")
            if new != old:
                write_attempted = True
                atomic(MENU, new)
        if edit["ram"] and state[1:] != (True, True):
            service_attempted = True
            change_next(state[0], True, True)
        with boot_locked():
            after, actual, _, after_state = snapshot()
            if (actual != new or (after["power"], after["ram"]) != (edit["power"], edit["ram"])
                    or after_state[1:] != (edit["ram"], edit["ram"])):
                raise ValueError("boot settings readback mismatch")
        return after
    except Exception as error:
        # Do not overwrite another boot-manager update. Restore only our
        # own exact preimage, and never reactivate a stale RAM hook.
        restored = False
        failures = []
        try:
            with boot_locked():
                guarded_installed()
                no_pending_boot()
                current = read_menu()
                if write_attempted and current == new:
                    atomic(MENU, old)
                    current = read_menu()
                if current != old:
                    raise ValueError("boot menu changed externally; preserved concurrent update")
                restored = True
        except Exception as rollback_error:
            failures.append(str(rollback_error))
        if service_attempted:
            try:
                if restored:
                    change_next(*state)
                else:
                    # Fail safe without arming RAM against another menu.
                    change_next(state[0], False, False)
            except Exception as rollback_error:
                failures.append(str(rollback_error))
        if failures:
            raise ValueError(f"{error}; rollback incomplete: {'; '.join(failures)}; backup {folder}") from error
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("read", "apply"))
    args = parser.parse_args()
    if os.getuid() != 0:
        parser.error("administrator authentication required")
    try:
        with open("/run/lock/prismswitch.lock", "ab", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW, 0o600)) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.operation == "read":
                with boot_locked():
                    result = snapshot()[0]
            else:
                raw = sys.stdin.buffer.read(65537)
                if len(raw) > 65536:
                    raise ValueError("oversized request")
                result = apply(request(raw))
        print(json.dumps(result))
    except (ValueError, OSError, subprocess.SubprocessError) as e:
        if args.operation == "read":
            print(json.dumps({"available": False, "reason": str(e)}))
        else:
            parser.exit(1, f"PrismSwitch: {e}\n")


if __name__ == "__main__":
    main()
