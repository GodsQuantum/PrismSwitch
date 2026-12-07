#!/usr/bin/env python3
import importlib.machinery
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch, call
import subprocess

loader = importlib.machinery.SourceFileLoader("dp_audio", str(Path(__file__).with_name("prismswitch-dp-audio")))
spec = importlib.util.spec_from_loader(loader.name, loader)
dp = importlib.util.module_from_spec(spec)
loader.exec_module(dp)
D = {"drm_pci": "0000:65:00.0", "connector": "DP-1", "card": "alsa_card.test",
     "profile": "output:hdmi-stereo-extra1", "sink": "alsa_output.test.hdmi-stereo-extra1"}

def card(**kw):
    d = {"name": D["card"], "index": 10, "properties": {"device.bus_path": "pci-0000:65:00.1"},
         "active_profile": D["profile"], "profiles": {D["profile"]: {"available": True, "sinks": 1}}}
    d.update(kw)
    return d

class Recovery(unittest.TestCase):
    def test_only_exact_missing_sink(self):
        self.assertEqual(dp.decision(D, [card()], []), "recover")
        self.assertEqual(dp.decision(D, [card()], [{"name": D["sink"]}]), "healthy")
        self.assertEqual(dp.decision(D, [card()], [{"name": "other", "card": 10}]), "skip")
    def test_never_change_different_or_unavailable_profile(self):
        self.assertEqual(dp.decision(D, [card(active_profile="off")], []), "skip")
        self.assertEqual(dp.decision(D, [card(profiles={})], []), "skip")
        self.assertEqual(dp.decision(D, [card(properties={"device.bus_path": "pci-0000:66:00.1"})], []), "skip")
    def test_restore_does_not_depend_on_extra_query(self):
        with patch.object(dp, "pactl") as cmd, patch.object(dp, "cards", side_effect=OSError):
            dp.toggle_profile(D)
            self.assertEqual(cmd.call_args_list, [call("set-card-profile", D["card"], "off"), call("set-card-profile", D["card"], D["profile"])])
    def test_restore_retries_only_own_off_state(self):
        with patch.object(dp, "pactl", side_effect=[None, subprocess.TimeoutExpired("pactl", 3), None]) as cmd, patch.object(dp, "active_profile", return_value=["off"]):
            dp.toggle_profile(D)
            self.assertEqual(cmd.call_count, 3)
        with patch.object(dp, "pactl", side_effect=[None, subprocess.TimeoutExpired("pactl", 3)]) as cmd, patch.object(dp, "active_profile", return_value=["output:other"]):
            with self.assertRaises(subprocess.TimeoutExpired):
                dp.toggle_profile(D)
            self.assertEqual(cmd.call_count, 2)
    def test_ambiguous_or_missing_card(self):
        self.assertEqual(dp.decision(D, [], []), "skip")
        self.assertEqual(dp.decision(D, [card(), card()], []), "skip")

if __name__ == "__main__":
    unittest.main()
