#!/usr/bin/env python3
import importlib.util
from pathlib import Path
import tempfile
import unittest

spec=importlib.util.spec_from_file_location("bls",Path(__file__).with_name("prismswitch-bls-stage.py"))
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
BASE="""title Native Linux
version 1
architecture x64
linux /kernel
initrd /microcode.img
initrd /initrd.img
options root=UUID=12345678-1234-1234-1234-123456789abc rw quiet splash
"""
class BLS(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.boot=Path(self.temp.name)
        for n in ("kernel","microcode.img","initrd.img","ram.img"):
            (self.boot/n).write_bytes(n.encode())
    def tearDown(self):
        self.temp.cleanup()
    def test_native_disk_preserves_initrd_order(self):
        entry, proof=m.stage(BASE,self.boot,"disk")
        self.assertIn("initrd /microcode.img\ninitrd /initrd.img",entry)
        self.assertIn("prismswitch.instant=1",entry)
        self.assertNotIn("splash",entry)
        self.assertFalse(proof["enrolled"])
        self.assertEqual(len(proof["artifacts"]),3)
    def test_ram_is_one_shot_staging_only(self):
        entry, proof=m.stage(BASE,self.boot,"ram","/ram.img",m.digest(self.boot/"ram.img"))
        self.assertIn("initrd /ram.img",entry)
        self.assertNotIn("initrd /initrd.img",entry)
        self.assertIn("prismswitch.ram_trial=1",entry)
        self.assertNotIn("prismswitch.ram_auto=1",entry)
        self.assertFalse(proof["enrolled"])
    def test_unqualified_entries_refused(self):
        for text in (BASE.replace("root=UUID=", "$kernelopts root=UUID="),
                     BASE+"options root=other\n", BASE+"efi /uki.efi\n",
                     BASE.replace("quiet", "systemd.unit=multi-user.target"),
                     BASE.replace("/kernel", "/../etc/shadow")):
            with self.assertRaises((OSError,ValueError)):
                m.stage(text,self.boot,"disk")
    def test_ram_rejects_encryption_resume_and_wrong_hash(self):
        for text in (BASE+"",BASE.replace("quiet","rd.luks.uuid=luks-test"),
                     BASE.replace("quiet","resume=/dev/sda3")):
            with self.assertRaises(ValueError):
                m.stage(text,self.boot,"ram","/ram.img","0"*64)
    def test_grub_authorization_metadata_preserved(self):
        entry,_=m.stage(BASE+"grub_users $grub_users\ngrub_arg --unrestricted\n",
                        self.boot,"disk")
        self.assertIn("grub_users $grub_users",entry)
        self.assertIn("grub_arg --unrestricted",entry)

if __name__=="__main__": unittest.main()
