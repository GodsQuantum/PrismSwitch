#!/usr/bin/env python3
"""Exercise the fixed iSight-only parsing and reject foreign USB/IP endpoints."""
from pathlib import Path
import re
import subprocess
import unittest

ROOT=Path(__file__).resolve().parent
class CameraContract(unittest.TestCase):
    def setUp(self):
        self.text=(ROOT/"prismswitch-usbip-source-admin").read_text()
        self.port=re.search(r"usbip port \| awk -v url=\"[^\"]+\" '(.*?)'\n}",self.text,re.S).group(1)
        self.listing=re.search(r"awk -v bus=\"[^\"]+\" '(.*?)' <<<",self.text,re.S).group(1)
    def parse(self,data,bus="1-3"):
        return subprocess.run(["awk","-v","url=usbip://127.0.0.1:32400/"+bus,self.port],input=data,text=True,capture_output=True)
    def test_exact_camera_port(self):
        sample="Port 00: <Port in Use>\n    Apple : iSight (05ac:8502)\n    3-1 -> usbip://127.0.0.1:32400/1-3\n"
        self.assertEqual(self.parse(sample).stdout.strip(),"0")
        self.assertEqual(self.parse(sample.replace("/1-3","/1-30")).stdout,"")
        self.assertNotEqual(self.parse(sample.replace("05ac:8502","1234:5678")).returncode,0)
        self.assertNotEqual(self.parse(sample+sample.replace("Port 00","Port 01")).returncode,0)
    def test_only_listed_isight(self):
        for text,ok in (("  1-3: Apple : iSight (05ac:8502)\n",True),("  1-3: Apple : other (05ac:9999)\n",False),("  1-30: Apple : iSight (05ac:8502)\n",False),("1-3: Apple (05ac:8502)\n1-3: Apple (05ac:8502)\n",False)):
            r=subprocess.run(["awk","-v","bus=1-3:",self.listing],input=text,text=True)
            self.assertEqual(r.returncode==0,ok)
    def test_protocol_and_privilege_scope(self):
        for name in ("prismswitch-camera-lease","prismswitch-usbip-source-admin"):
            self.assertEqual(subprocess.check_output([str(ROOT/name),"--protocol"],text=True).strip(),"2")
        policy=(ROOT/"prismswitch-camera-permissions").read_text()
        self.assertIn("NOPASSWD: NOSETENV: %s",policy)
        self.assertNotIn("NOPASSWD: ALL",policy)
        lease=(ROOT/"prismswitch-camera-lease").read_text()
        self.assertIn("IPAddressDeny=any",lease)
        self.assertIn("PRISM_CAMERA_READY",lease)
        self.assertLess(lease.index('[[ $request == bind ]]'),lease.index('usbip bind -b "$bus"'))
if __name__=="__main__":
    unittest.main()
