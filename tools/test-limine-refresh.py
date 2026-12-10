#!/usr/bin/env python3
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("refresh", Path(__file__).with_name("prismswitch-limine-refresh.py"))
refresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresh)
BASE = """timeout: 5
default_entry: CachyOS/linux-cachyos
remember_last_entry: no
/+CachyOS
  //linux-cachyos
  comment: Kernel version: 7.3
  protocol: linux
  module_path: boot():/microcode#abc
  module_path: boot():/initramfs#abc
  path: boot():/kernel#abc
  cmdline: quiet splash rw rootflags=subvol=/@ root=UUID=fixture
  //linux-cachyos-lts
  protocol: linux
  path: boot():/other
/EFI fallback
protocol: efi
path: boot():/EFI/BOOT/BOOTX64.EFI
"""
def convert(text, mode="refresh"):
    return refresh.transform(text, Path("/unused"), mode=mode, verify=lambda _, p: p)

class Refresh(unittest.TestCase):
    def test_enable_and_idempotent(self):
        t = convert(BASE, "enable")
        self.assertIn("default_entry: PrismSwitch Instant Monitor\n", t)
        self.assertIn("root=UUID=fixture plymouth.enable=0", t)
        self.assertEqual(t, convert(t))
        self.assertIn(BASE.split("default_entry: CachyOS/linux-cachyos\n")[1], t)
        self.assertEqual(t.count("module_path: boot():/microcode#abc"), 2)
    def test_updated_kernel_replaces_only_managed_entry(self):
        t = convert(BASE, "enable").replace("path: boot():/kernel#abc", "path: boot():/new#def", 1)
        new = convert(t)
        self.assertEqual(new.count("path: boot():/new#def"), 2)
        self.assertNotIn("path: boot():/kernel#abc", new)
    def test_stale_ram_entry_removed_on_update_or_disable(self):
        trial = ("/" + refresh.RAM_TRIAL + "\n" + refresh.RAM_MARK
                 + "\nprotocol: linux\npath: boot():/kernel#abc\n"
                 "module_path: boot():/ram#abc\ncmdline: prismswitch.ram=1\n")
        t = convert(BASE, "enable") + trial
        self.assertIn(refresh.RAM_TRIAL, convert(t))
        self.assertNotIn(refresh.RAM_TRIAL, convert(t, "disable"))
        updated = t.replace("path: boot():/kernel#abc", "path: boot():/new#def", 1)
        self.assertNotIn(refresh.RAM_TRIAL, convert(updated))
        self.assertIn("//linux-cachyos-lts", convert(updated))
    def test_legacy_ram_entry_removed_when_stale(self):
        trial = ("/" + refresh.RAM_LEGACY + "\n" + refresh.RAM_MARK
                 + "\nprotocol: linux\npath: boot():/kernel#abc\n"
                 "module_path: boot():/ram#abc\ncmdline: prismswitch.ram=1\n")
        text = convert(BASE, "enable") + trial
        self.assertIn(refresh.RAM_LEGACY, convert(text))
        self.assertNotIn(refresh.RAM_LEGACY, convert(text, "disable"))
        updated = text.replace("path: boot():/kernel#abc", "path: boot():/new#def", 1)
        self.assertNotIn(refresh.RAM_LEGACY, convert(updated))
    def test_disable_and_preserve_fallback(self):
        t = convert(convert(BASE, "enable"), "disable")
        self.assertIn("default_entry: CachyOS/linux-cachyos\n", t)
        self.assertIn("//linux-cachyos-lts", t)
    def test_refuses_unmanaged_or_ambiguous(self):
        for t in (BASE + "/PrismSwitch Instant Monitor\nprotocol: linux\n",
                  BASE.replace("remember_last_entry: no", "remember_last_entry: yes"),
                  BASE.replace("root=UUID=fixture", "root=UUID=fixture systemd.unit=other.target")):
            with self.assertRaises(ValueError):
                convert(t)

if __name__ == "__main__":
    unittest.main()
