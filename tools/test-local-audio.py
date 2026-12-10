#!/usr/bin/env python3
import importlib.machinery
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).parent
loader = importlib.machinery.SourceFileLoader("local_audio", str(HERE / "prismswitch-local-audio"))
spec = importlib.util.spec_from_loader(loader.name, loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)
SRC = (HERE.parent / "assets/audio/imac11-1.conf").read_text()


class LocalAudio(unittest.TestCase):
    def test_graph_derived_from_canonical(self):
        files = m.render(SRC, "0000:00:1b.0")
        alsa = files[m.ALSA]
        for line in SRC.splitlines():
            if line.strip().startswith("ttable ") or line.strip().startswith(tuple(str(i) + " {" for i in range(81))):
                self.assertIn(line, alsa)
        self.assertIn("type route", alsa)
        self.assertEqual(alsa.count("type lfloat"), 2)
        self.assertNotIn("</usr/share/alsa/alsa.conf>", alsa)
        self.assertIn("paths-output = analog-output-speaker", files[m.PROFILE])
        self.assertIn(".include /usr/share/alsa-card-profile/mixer/profile-sets/default.conf", files[m.PROFILE])
        self.assertIn("alsa_card.pci-0000_00_1b.0", files[m.WP])
        self.assertIn("alsa_output.pci-0000_00_1b.0.prismswitch-speakers", files[m.WP])
        self.assertNotIn("device.profile-priority", files[m.WP])

    def test_refuses_unqualified_graph_and_pci(self):
        for source, pci in [("", "0000:00:1b.0"), (SRC, '0";bad'), (SRC + SRC, "0000:00:1b.0")]:
            with self.assertRaises(ValueError):
                m.render(source, pci)

    def test_hardware_detection_and_card_renumbering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys = root / "sys"
            proc = root / "proc"
            dmi = sys / "class/dmi/id"
            dmi.mkdir(parents=True)
            (dmi / "product_name").write_text("iMac11,1\n")
            card = proc / "card7"
            for pcm in ("pcm0p", "pcm0c", "pcm1c"):
                (card / pcm).mkdir(parents=True)
            codec = card / "codec#0"
            codec.write_text("Vendor Id: 0x10134206\nSubsystem Id: 0x106b5100\n")
            pci = sys / "devices/0000:00:1b.0"
            pci.mkdir(parents=True)
            sound = sys / "class/sound/card7"
            sound.mkdir(parents=True)
            (sound / "device").symlink_to(pci)
            self.assertEqual(m.identify(sys, proc), "0000:00:1b.0")
            codec.write_text("Vendor Id: 0x10134206\nSubsystem Id: 0x106b9999\n")
            with self.assertRaises(ValueError):
                m.identify(sys, proc)
            (dmi / "product_name").write_text("iMac12,1\n")
            with self.assertRaises(ValueError):
                m.identify(sys, proc)

    def test_transaction_rolls_back(self):
        paths = tuple(Path("/fake") / str(i) for i in range(3))
        old = dict.fromkeys(paths, "old")
        new = dict.fromkeys(paths, "new")
        with patch.object(m, "FILES", paths), patch.object(m, "atomic", side_effect=[None, OSError("test"), None]) as f:
            with self.assertRaises(OSError):
                m.apply(old, new)
            self.assertEqual([x.args for x in f.call_args_list],
                             [(paths[0], "new"), (paths[1], "new"), (paths[0], "old")])

    def test_unmanaged_and_symlink_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "p"
            p.write_text("unmanaged")
            with self.assertRaises(ValueError):
                m.existing([p])
            q = Path(tmp) / "q"
            q.symlink_to(p)
            with self.assertRaises(ValueError):
                m.existing([q])


if __name__ == "__main__":
    unittest.main()
