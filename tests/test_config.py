import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pack import config

BASIC = """
[review]
reviewers = ["claude"]
required = "claude"
[checks]
fast = "make test"
[ci]
workflow = "ci.yml"
required_checks = ["test"]
"""

class ConfigTest(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(config(BASIC)["finish"], "pr")

    def test_bad_values(self):
        for change in ('oops=true\n' + BASIC, BASIC.replace('required = "claude"', 'required = "codex"'),
                       BASIC.replace('["test"]', '[]'), BASIC.replace('"make test"', 'true')):
            with self.subTest(change=change), self.assertRaises(ValueError):
                config(change)
