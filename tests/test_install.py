import subprocess
from pathlib import Path
import tempfile
import unittest
from test_config import BASIC
from pack import ROOT

class InstallTest(unittest.TestCase):
    def test_both_hosts_and_uninstall(self):
        with tempfile.TemporaryDirectory() as temp:
            first, second = (Path(temp) / n for n in ("codex","claude"))
            second.mkdir()
            collision = second / "implement-ticket"
            collision.write_text("existing")
            install = [str(ROOT / "scripts/install")]
            dest = [str(first),str(second)]
            self.assertNotEqual(subprocess.run(install + dest, capture_output=True).returncode, 0)
            self.assertFalse(first.exists())
            collision.unlink()
            for _ in range(2):
                subprocess.run(install + dest, check=True)
            for folder in (first,second):
                self.assertEqual((folder/"implement-ticket").resolve(), ROOT/"skills/implement-ticket")
            unrelated = second/"other"
            unrelated.touch()
            subprocess.run(install + ["--uninstall"] + dest, check=True)
            self.assertEqual(list(second.iterdir()), [unrelated])
