#!/usr/bin/env python3
import importlib.util
from pathlib import Path
import unittest
import subprocess
import re
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("builder", Path(__file__).with_name("prismswitch-ram-build.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class NativeRecipe(unittest.TestCase):
    def test_authoritative_os_identity(self):
        for value in ("arch", "cachyos", "debian", "ubuntu", "fedora", "opensuse-tumbleweed"):
            for wrapped in (value, '"' + value + '"', "'" + value + "'"):
                self.assertEqual(m.os_release_id("NAME=Example\nID=" + wrapped + "\nID_LIKE=linux"), value)
        for text in ("", "ID=arch\nID=other", "ID=$(touch /tmp/no)", "ID=../arch", "ID=Bad"):
            with self.assertRaises(ValueError):
                m.os_release_id(text)
        script = Path(__file__).with_name("prismswitch-ram-init").read_text()
        match = re.search(r"""awk -v expected="\$os_id" '(.*?)' "\$release" """.strip(), script, re.S)
        self.assertIsNotNone(match)
        for data, expected in (("ID=arch\n", 0), ('ID="arch"\n', 0),
                               ("ID=other\n", 1), ("ID=arch\nID=arch\n", 1), ("", 1)):
            self.assertEqual(subprocess.run(["awk", "-v", "expected=arch", match.group(1)],
                                            input=data, text=True).returncode, expected)

    def test_only_qualified_layout(self):
        root = {"source": "/dev/sda2[/@]", "fstype": "btrfs", "uuid": "15433bfe-9d79-4307-ae15-e3bd4d65a027", "fsroot": "/@"}
        home = dict(root, source="/dev/sda2[/@home]", fsroot="/@home")
        m.validate_layout(root, home, "demo", 1000, 1000)
        for bad in (dict(root, source="/dev/mapper/root[/@]"), dict(root, fsroot="/"), dict(root, uuid="invalid")):
            with self.assertRaises(ValueError):
                m.validate_layout(bad, home, "demo", 1000, 1000)
    def test_no_enabled_host_graph_or_identity(self):
        for name in ("/etc/shadow", "/home/demo/.ssh/id_ed25519", "/usr/lib/systemd/system/default.target",
                     "/usr/lib/systemd/system/sysinit.target.wants/systemd-resolved.service",
                     "/usr/lib/systemd/user/default.target.wants/syncthing.service"):
            self.assertFalse(m.wanted(name))
        self.assertTrue(m.wanted("/usr/lib/systemd/system/systemd-logind.service"))
        self.assertTrue(m.wanted("/usr/lib/security/pam_unix.so"))
    def test_native_network_naming_and_regulatory_files(self):
        for name in ("/usr/lib/systemd/network/80-iwd.link", "/usr/lib/systemd/network/99-default.link",
                     "/usr/lib/firmware/regulatory.db", "/usr/lib/firmware/regulatory.db.p7s"):
            self.assertTrue(m.wanted(name))
        self.assertFalse(m.wanted("/usr/lib/systemd/system/iwd.service"))

    def test_diagnostic_esp_must_be_on_root_disk(self):
        esp = {"source": "/dev/sda1", "fstype": "vfat", "fsroot": "/", "uuid": "484C-6BA5"}
        root = {"source": "/dev/sda2[/@]"}
        with patch.object(m, "run", return_value="sda"):
            m.validate_esp(esp, root)
        with patch.object(m, "run", side_effect=["sdb", "sdb", "sda"]):
            with self.assertRaisesRegex(ValueError, "root disk"):
                m.validate_esp(esp, root)
        for bad in (dict(esp, fstype="ext4"), dict(esp, uuid="invalid")):
            with self.assertRaises(ValueError):
                m.validate_esp(bad, root)

    def test_single_qualified_active_wifi(self):
        uid = "15433bfe-9d79-4307-ae15-e3bd4d65a027"
        row = uid + ":802-11-wireless:wlan0"
        self.assertEqual(m.active_wifi(row), (uid, "wlan0"))
        self.assertIsNone(m.active_wifi(uid + ":802-3-ethernet:enp2s0"))
        for bad in (row + "\n" + row, uid + ":802-11-wireless:../bad", "bad:802-11-wireless:wlan0"):
            with self.assertRaises(ValueError):
                m.active_wifi(bad)

    def test_volatile_user_manager_lifetime(self):
        unit = m.ram_user_unit("demo")
        self.assertIn("AssertPathExists=/etc/initrd-release", unit)
        self.assertIn("ConditionKernelCommandLine=prismswitch.ram=1", unit)
        self.assertIn("Conflicts=initrd-switch-root.target", unit)
        self.assertIn("ExecStart=/usr/bin/loginctl enable-linger demo", unit)
        self.assertIn("ExecStop=/usr/bin/loginctl disable-linger demo", unit)
        with self.assertRaises(ValueError):
            m.ram_user_unit("root;bad")

    def test_native_wifi_crypto_providers(self):
        data = ("name : ccm(aes)\nmodule : ccm\n\n"
                "name : cmac(aes)\nmodule : kernel\n\n"
                "name : gcm(aes)\nmodule : aesni_intel\n\n"
                "name : sha256\nmodule : unrelated\n")
        self.assertEqual(m.native_wifi_crypto_modules(data), ["aesni_intel", "ccm"])
        self.assertIn("ccm", m.MODULES)
        with self.assertRaises(ValueError):
            m.native_wifi_crypto_modules("name : ccm(aes)\nmodule : ../bad\n")

    def test_thermal_policy_explicit_and_portable(self):
        native = m.thermal_policy_unit()
        self.assertIn("instant-thermal-check", native)
        self.assertNotIn("ExecStartPre", native)
        local = m.thermal_policy_unit("/usr/local/sbin/example-policy")
        self.assertIn("ExecStartPre=/usr/local/sbin/example-policy", local)
        self.assertIn("instant-thermal-check", local)
        for helper in ("/tmp/script", "/usr/local/sbin/../script", "/usr/local/sbin/x;cmd"):
            with self.assertRaises(ValueError):
                m.thermal_policy_unit(helper)

    def test_native_firewall_dependencies(self):
        data = "xt_tcpudp 16384 60 - Live 0x0\nip6t_rt 16384 2 - Live 0x0\nxt_limit 1 1 - Live 0x0\nnft_compat 1 1 - Live 0x0\nradeon 1 1 - Live 0x0\n"
        self.assertEqual(m.native_firewall_modules(data), ["ip6t_rt", "nft_compat", "xt_limit", "xt_tcpudp"])

    def test_pending_btrfs_log_is_rejected(self):
        script = Path(__file__).with_name("prismswitch-ram-init").read_text()
        match = re.search(r"""dump-super -a "\$device" \| awk '(.*?)'\n""", script, re.S)
        self.assertIsNotNone(match)
        for data, expected in (("log_root 0\nlog_root 0\n", 0),
                               ("log_root 0\nlog_root 32768\n", 1),
                               ("log_root_transid 0\n", 1),
                               ("", 1)):
            with self.subTest(data=data):
                result = subprocess.run(["awk", match.group(1)], input=data, text=True)
                self.assertEqual(result.returncode, expected)

    def test_archive_rejects_identity_paths(self):
        for p in ("etc/machine-id", "etc/ssh/ssh_host_ed25519_key", "etc/NetworkManager/system-connections/wifi", "home/demo/.ssh/id", "etc/sudoers"):
            with self.assertRaisesRegex(ValueError, "unexpected"):
                m.check_names([p])

if __name__ == "__main__":
    unittest.main()
