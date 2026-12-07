#!/usr/bin/env python3
import importlib.util
from pathlib import Path
import unittest
import tempfile
import fcntl
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("settings", Path(__file__).with_name("prismswitch-boot-settings.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

BASE = """timeout: 5
default_entry: Example/linux
remember_last_entry: no
/+Example
//linux
protocol: linux
module_path: boot():/initrd
path: boot():/kernel
cmdline: quiet root=UUID=fixture
//fallback
protocol: linux
module_path: boot():/fallback.img
path: boot():/fallback
cmdline: quiet root=UUID=fixture
"""
identity = lambda _, value: value

class BootSettings(unittest.TestCase):
    def setUp(self):
        self.menu = m.limine.transform(BASE, Path("/boot"), normal="Example/linux",
                                      mode="enable", verify=identity)
    def test_native_default_and_monitor_button_workflow(self):
        normal, power = m.qualified_menu(self.menu, Path("/boot"), verify=identity)
        self.assertEqual((normal, power), ("Example/linux", True))
        off = m.select_default(self.menu, normal)
        self.assertEqual(m.qualified_menu(off, Path("/boot"), verify=identity), (normal, False))
        self.assertEqual(m.select_default(off, m.limine.MONITOR), self.menu)
        self.assertIn("//fallback", off)
        self.assertEqual(m.monitor_body(off), m.monitor_body(self.menu))
    def test_unmanaged_and_modified_entries_refused(self):
        for text in (self.menu.replace(m.limine.MARK, "unknown"),
                     self.menu.replace("prismswitch.instant=1", "prismswitch.instant=0"),
                     self.menu.replace("default_entry: " + m.limine.MONITOR, "default_entry: other")):
            with self.assertRaises(ValueError):
                m.qualified_menu(text, Path("/boot"), verify=identity)
    def test_large_snapshot_menu_verifies_only_matching_kernel(self):
        snapshots = "".join(
            f"/Snapshot {i}\nprotocol: linux\nmodule_path: boot():/initrd\n"
            f"path: boot():/kernel\ncmdline: quiet root=UUID=fixture rootflags=subvol=/snapshot{i}\n"
            for i in range(600))
        text = m.limine.transform(BASE + snapshots, Path("/boot"), normal="Example/linux",
                                  mode="enable", verify=identity)
        self.assertGreater(len(text.encode()), 65536)
        with patch.object(m, "safe_read", return_value=text) as read:
            self.assertEqual(m.read_menu(), text)
            read.assert_called_once_with(m.MENU, m.MENU_LIMIT)
        calls = []
        def verify(path, value):
            calls.append(value)
            return identity(path, value)
        self.assertEqual(m.qualified_menu(text, Path("/boot"), verify=verify), ("Example/linux", True))
        self.assertEqual(calls, ["boot():/kernel", "boot():/initrd"])
        self.assertEqual(m.select_default(text, "Example/linux").replace(
            "default_entry: Example/linux", "default_entry: " + m.limine.MONITOR, 1), text)

    def test_request_schema(self):
        valid = '{"revision":"' + "a"*64 + '","power":true,"ram":true}'
        self.assertTrue(m.request(valid)["ram"])
        for raw in (valid.replace('"power":true', '"power":false'),
                    valid.replace('"ram":true', '"ram":1'),
                    valid.replace('"ram":true', '"ram":true,"reboot":true')):
            with self.assertRaises(ValueError): m.request(raw)
    def test_invalid_ram_plan(self):
        for p in ("/etc/shadow", "/boot/../etc/shadow"):
            with self.assertRaises(ValueError):
                m.parse_plan(f"RAM_IMAGE={p}\nRAM_SHA256={'a'*64}")
    def test_stale_revision_does_not_mutate(self):
        from contextlib import nullcontext
        with patch.object(m, "boot_locked", nullcontext), patch.object(m, "snapshot", return_value=(
            {"revision": "new", "ram_available": True}, self.menu, "Example/linux", (True, True, True))):
            with patch.object(m, "atomic") as write:
                with self.assertRaises(ValueError):
                    m.apply({"revision": "old", "power": False, "ram": False})
                write.assert_not_called()

    def test_boot_transaction_restores_menu_after_failed_readback(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            menu = base / "limine.conf"
            menu.write_text(self.menu)
            state = (True, True, True)
            before = ({"revision": "old", "power": True, "ram": True,
                       "ram_available": True}, self.menu, "Example/linux", state)
            after = ({"revision": "new", "power": True, "ram": False,
                      "ram_available": True}, self.menu, "Example/linux", (True, False, False))
            with patch.object(m, "MENU", menu), patch.object(m, "BACKUP", base / "rollback"), \
                 patch.object(m, "EFI", base / "efi"), patch.object(m, "read_menu", menu.read_text), \
                 patch.object(m, "BOOT_LOCK", base / "boot.lock"), patch.object(m, "guarded_installed"), \
                 patch.object(m, "snapshot", side_effect=[before, after]), \
                 patch.object(m, "change_next") as service, patch.object(m.os, "getuid", return_value=0):
                # The fixture directory belongs to the test user. Exercise the
                # transaction in its actual filesystem, with ownership metadata
                # mocked only for the backup directory.
                backup = base / "rollback"
                backup.mkdir(mode=0o700)
                original_stat = Path.stat
                def owned(path, *args, **kwargs):
                    result = original_stat(path, *args, **kwargs)
                    if path == backup:
                        from types import SimpleNamespace
                        return SimpleNamespace(st_uid=0, st_mode=result.st_mode)
                    return result
                def assert_unlocked(*_):
                    with open(base / "boot.lock", "ab") as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                service.side_effect = assert_unlocked
                with patch.object(Path, "stat", owned):
                    with self.assertRaisesRegex(ValueError, "readback mismatch"):
                        m.apply({"revision": "old", "power": False, "ram": False})
                self.assertEqual(menu.read_text(), self.menu)
                self.assertEqual([x.args for x in service.call_args_list],
                                 [(True, False, False), state])
                self.assertEqual(next(backup.glob("*/limine.conf")).read_text(), self.menu)


if __name__ == "__main__":
    unittest.main()
