#!/usr/bin/env python3
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("trial", HERE / "prismswitch-ram-trial.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

BASE = """timeout: 5
default_entry: PrismSwitch Instant Monitor
remember_last_entry: no
/+CachyOS
//linux-cachyos
protocol: linux
module_path: boot():/initrd
path: boot():/kernel
cmdline: quiet splash rw rootflags=subvol=/@ root=UUID=fixture
//linux-cachyos-lts
protocol: linux
path: boot():/lts
/PrismSwitch Instant Monitor
protocol: linux
path: boot():/kernel
cmdline: quiet root=UUID=fixture prismswitch.instant=1
"""
class Trial(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.boot = Path(self.tmp.name)
        self.image = self.boot / "ram.img"
        self.image.write_bytes(b"fixture")
        self.digest = hashlib.sha256(b"fixture").hexdigest()
    def tearDown(self):
        self.tmp.cleanup()
    def transform(self, text=BASE, digest=None):
        return m.transform(text, self.boot, self.image, digest or self.digest, verify=lambda _, x:x)
    def test_scoped_idempotent(self):
        t = self.transform()
        self.assertTrue(t.startswith(BASE))
        self.assertEqual(t.count(m.FLAG), 1)
        self.assertEqual(t.count("prismswitch.ram_trial=1"), 1)
        self.assertIn("default_entry: PrismSwitch Instant Monitor", t)
        self.assertEqual(t, self.transform(t))
    def test_legacy_title_migrates_without_changing_guard(self):
        current = self.transform()
        legacy = current.replace(m.TRIAL, m.limine.RAM_LEGACY).replace(
            "comment: RAM monitor;", "comment: RAM trial;")
        self.assertEqual(current, self.transform(legacy))
        self.assertNotIn("(test)", current)
        self.assertIn("prismswitch.ram_trial=1", current)
        with self.assertRaises(ValueError):
            self.transform(legacy + current[current.index("/" + m.TRIAL):])
    def test_auto_still_requires_trial_and_disk_fallback(self):
        t = m.transform(BASE, self.boot, self.image, self.digest,
                        verify=lambda _, x:x, auto=True)
        self.assertIn("prismswitch.ram_trial=1", t)
        self.assertEqual(t.count("prismswitch.ram_auto=1"), 1)
        self.assertTrue(t.startswith(BASE))
        self.assertNotIn("prismswitch.ram_auto=1", self.transform())
    def test_other_native_entry_does_not_inherit_cachyos_flag(self):
        for distro in ("Debian", "Ubuntu", "Fedora", "Arch"):
            base = BASE.replace("CachyOS", distro).replace("linux-cachyos", "linux")
            normal = distro + "/linux"
            t = m.transform(base, self.boot, self.image, self.digest,
                            verify=lambda _, x:x, auto=True, normal_entry=normal)
            self.assertTrue(t.startswith(base))
            self.assertNotIn(m.FLAG, t)
            self.assertIn("prismswitch.ram_auto=1", t)
            self.assertEqual(t, m.transform(t, self.boot, self.image, self.digest,
                                           verify=lambda _, x:x, auto=True, normal_entry=normal))
    def test_check_next_rejects_stale_or_tampered_config(self):
        kernel = self.boot / "kernel"
        kernel.write_bytes(b"kernel")
        base = BASE.replace("boot():/kernel", "boot():/kernel#" +
                            hashlib.blake2b(b"kernel").hexdigest())
        cfg = self.boot / "limine.conf"
        t = m.transform(base, self.boot, self.image, self.digest, auto=True)
        cfg.write_text(t)
        self.assertEqual(t, m.check_next(cfg, self.image, self.digest, normal_entry=m.limine.NORMAL))
        # Snapshot-aware menu writers insert a blank line after an entry.
        # The exact verified boot arguments remain unchanged.
        formatted = t + "\n"
        cfg.write_text(formatted)
        self.assertEqual(formatted, m.check_next(cfg, self.image, self.digest, normal_entry=m.limine.NORMAL))
        cfg.write_text(formatted.replace("prismswitch.ram_auto=1", "prismswitch.ram_auto=0"))
        with self.assertRaises(ValueError):
            m.check_next(cfg, self.image, self.digest, normal_entry=m.limine.NORMAL)
        cfg.write_text(t)
        kernel.write_bytes(b"updated kernel")
        with self.assertRaises(ValueError):
            m.check_next(cfg, self.image, self.digest, normal_entry=m.limine.NORMAL)
    def test_qualified_legacy_menu_survives_upgrade(self):
        kernel = self.boot / "kernel"
        kernel.write_bytes(b"kernel")
        base = BASE.replace("boot():/kernel", "boot():/kernel#" +
                            hashlib.blake2b(b"kernel").hexdigest())
        cfg = self.boot / "limine.conf"
        current = m.transform(base, self.boot, self.image, self.digest, auto=True)
        legacy = current.replace("/" + m.TRIAL + "\n", "/" + m.limine.RAM_LEGACY + "\n").replace(
            "comment: RAM monitor;", "comment: RAM trial;")
        cfg.write_text(legacy)
        self.assertEqual(legacy, m.check_next(cfg, self.image, self.digest, normal_entry=m.limine.NORMAL))
        self.assertEqual(m.limine.RAM_LEGACY, m.installed_title(legacy))
        self.assertEqual(current, m.transform(legacy, self.boot, self.image, self.digest, auto=True))
        cfg.write_text(legacy.replace("prismswitch.ram_auto=1", "prismswitch.ram_auto=0"))
        with self.assertRaises(ValueError):
            m.check_next(cfg, self.image, self.digest, normal_entry=m.limine.NORMAL)
        with self.assertRaises(ValueError):
            m.installed_title(legacy + current[current.index("/" + m.TRIAL):])

    def test_automatic_native_entry_discovery_across_distributions(self):
        for name in ("Arch", "Debian", "Ubuntu", "Fedora", "openSUSE"):
            kernel = self.boot / "kernel"
            initrd = self.boot / "initrd"
            kernel.write_bytes(b"kernel")
            initrd.write_bytes(b"initrd")
            native = BASE.split("/PrismSwitch Instant Monitor\n")[0]
            native = native.replace("default_entry: PrismSwitch Instant Monitor", "default_entry: " + name + "/linux")
            native = native.replace("CachyOS", name).replace("linux-cachyos", "linux")
            native = native.replace("boot():/kernel", "boot():/kernel#" + hashlib.blake2b(b"kernel").hexdigest())
            native = native.replace("boot():/initrd", "boot():/initrd#" + hashlib.blake2b(b"initrd").hexdigest())
            menu = m.limine.transform(native, self.boot, normal=name+"/linux", mode="enable")
            text = m.transform(menu, self.boot, self.image, self.digest, auto=True, normal_entry=name+"/linux")
            cfg = self.boot / "limine.conf"
            cfg.write_text(text)
            self.assertEqual(text, m.check_next(cfg, self.image, self.digest))
            self.assertNotIn(m.FLAG, text)
            cfg.write_text(text.replace("prismswitch.ram_auto=1", "prismswitch.ram_auto=0"))
            with self.assertRaises(ValueError):
                m.check_next(cfg, self.image, self.digest)
    def test_backend_contract_is_read_only_reload(self):
        text = (HERE / "prismswitch-ram-next.service").read_text()
        reload = next(x for x in text.splitlines() if x.startswith("ExecReload="))
        self.assertIn("--preflight", reload)
        self.assertIn("boot-partition.lock", reload)
        self.assertNotIn("--arm-next", reload)
    def test_refuses_bad_default_hash_and_unmanaged_entry(self):
        for text in (BASE.replace("default_entry: PrismSwitch Instant Monitor", "default_entry: CachyOS/linux-cachyos"),
                     BASE.replace("remember_last_entry: no", "remember_last_entry: yes"),
                     BASE + "\n/" + m.TRIAL + "\nprotocol: linux\n"):
            with self.assertRaises(ValueError): self.transform(text)
        with self.assertRaises(ValueError): self.transform(digest="0"*64)
    def test_clean_shutdown_is_fail_closed(self):
        for state, jobs, cmd, ack, expected in [
            ("running", "12 reboot.target start waiting", "", True, False),
            ("stopping", "12 emergency.target start waiting", "", True, False),
            ("stopping", "12 reboot.target start waiting", "prismswitch.ram=1", False, False),
            ("stopping", "12 reboot.target start waiting", "prismswitch.ram=1", True, True),
            ("stopping", "12 poweroff.target start waiting", "", False, True),
            ("stopping", "12 reboot.target stop waiting", "", True, False),
        ]:
            self.assertEqual(m.clean_shutdown(state, jobs, cmd, ack), expected)
    def test_qualified_drm_check(self):
        u=m.drm_unit("0000:01:00.0", "radeon")
        self.assertIn("prismswitch.ram_trial=1", u)
        self.assertIn("ConditionPathExists=!/etc/initrd-release", u)
        self.assertIn("pci-0000:01:00.0-card", u)
        self.assertIn("-ef /sys/bus/pci/drivers/radeon", u)
        for pci, driver in (("../dev", "radeon"), ("0000:01:00.0", "bad;cmd")):
            with self.assertRaises(ValueError): m.drm_unit(pci,driver)
    def test_guard_is_only_for_trial_installed_root(self):
        for file in ("prismswitch-ram-postroot.timer", "prismswitch-ram-postroot.service"):
            t=(HERE/file).read_text()
            self.assertIn("ConditionKernelCommandLine=prismswitch.ram=1", t)
            self.assertIn("ConditionKernelCommandLine=prismswitch.ram_trial=1", t)
            self.assertIn("ConditionPathExists=!/etc/initrd-release", t)
            self.assertIn("IgnoreOnIsolate=yes", t)

if __name__=="__main__": unittest.main()
