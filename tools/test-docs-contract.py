#!/usr/bin/env python3
"""The published README defaults, GUI demo, assets and build tree agree."""
import ast
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
READMES = (ROOT / "README.md", ROOT / "docs/README.fr.md", ROOT / "docs/README.zh-CN.md")

class PublicationContract(unittest.TestCase):
    def test_default_shortcuts_and_examples_agree(self):
        defaults = json.loads((ROOT / "assets/config.example.json").read_text())["shortcuts"]
        self.assertEqual(defaults, {"toggle": "Ctrl+Alt+M", "eco": "Ctrl+Alt+E", "ultra-eco": "Ctrl+Alt+U"})
        tree = ast.parse((ROOT / "tools/prismswitch-settings").read_text())
        fixtures = [ast.literal_eval(node.value) for node in tree.body
                    if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "DEFAULTS" for t in node.targets)]
        self.assertEqual(fixtures, [defaults])
        for path in READMES:
            text = path.read_text()
            for chord in defaults.values():
                self.assertIn(f"| {chord} |", text, path.name)
    def test_local_readme_links_resolve(self):
        for path in (*READMES, ROOT / "docs/PLATFORMS.md", ROOT / "docs/INSTANT_MONITOR.md"):
            for pair in re.findall(r'\]\(([^ )]+)\)|(?:src|href)="([^"]+)"', path.read_text()):
                target = next(x for x in pair if x).split("#", 1)[0]
                if target and "://" not in target and not target.startswith("mailto:"):
                    self.assertTrue((path.parent / target).exists(), (path, target))

if __name__ == "__main__":
    unittest.main()
