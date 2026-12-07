#!/usr/bin/env python3
"""Pairing is read-only until reciprocal trust and dependencies pass."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent

class Pairing(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.log = self.root / "ssh.log"
        def stub(name, text):
            path = self.root / name
            path.write_text("#!/bin/sh\n" + text)
            path.chmod(0o755)
        stub("id", 'echo 1000\n')
        stub("ssh", """
printf '%s\\n' "$*" >>"$PAIR_TEST_LOG"
case "$*" in
    *" id -u") echo 1000;;
    *"cat /etc/machine-id"*)
        if [ "${PAIR_TEST_MISMATCH:-0}" = 1 ]; then echo wrong; else cat /etc/machine-id; fi
        echo 1000;;
    *"systemctl --user show-environment"*)
        [ "${PAIR_TEST_MISSING:-0}" = 0 ];;
    *"PRISMSWITCH_HOST="*) [ "${PAIR_TEST_FOREIGN:-0}" = 0 ];;
    *) exit 88;;
esac
""")
        self.env = os.environ | {"PATH": str(self.root) + ":" + os.environ["PATH"], "PAIR_TEST_LOG":str(self.log)}
    def invoke(self, *args, **changes):
        return subprocess.run([str(ROOT/"prismswitch-pair-source"), *args],
                              env=self.env | changes, capture_output=True, text=True, timeout=10)
    def test_check_pinned_reciprocal_trust(self):
        result = self.invoke("--check","alex@192.0.2.10","alex@192.0.2.20","--no-mic","--no-camera")
        self.assertEqual(result.returncode,0,result.stderr)
        lines=self.log.read_text().splitlines()
        self.assertEqual(len(lines),4)
        self.assertTrue(all("StrictHostKeyChecking=yes" in x and "ForwardAgent=no" in x for x in lines))
        self.assertNotIn("mktemp", self.log.read_text())
    def test_refuses_wrong_return_machine(self):
        result=self.invoke("source","imac","--no-mic","--no-camera",PAIR_TEST_MISMATCH="1")
        self.assertNotEqual(result.returncode,0)
        self.assertIn("does not identify", result.stderr)
        self.assertNotIn("mktemp", self.log.read_text())
    def test_refuses_missing_prerequisites_before_writes(self):
        result=self.invoke("source","imac","--no-mic","--no-camera",PAIR_TEST_MISSING="1")
        self.assertNotEqual(result.returncode,0)
        self.assertNotIn("mktemp", self.log.read_text())
    def test_refuses_foreign_pair_before_writes(self):
        result=self.invoke("source","imac","--no-mic","--no-camera",PAIR_TEST_FOREIGN="1")
        self.assertNotEqual(result.returncode,0)
        self.assertIn("different iMac",result.stderr)
        self.assertNotIn("mktemp",self.log.read_text())
    def test_rejects_shell_fragments_and_root(self):
        for bad in ("-oProxyCommand=x","a;id","a b","root@source","user@@host","a\nfoo","user@"):
            self.assertNotEqual(self.invoke(bad,"imac").returncode,0)
        self.assertFalse(self.log.exists())

if __name__ == "__main__":
    unittest.main()
