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

    def test_skill_entrypoints_resolve_pack(self):
        import os
        import shutil
        with tempfile.TemporaryDirectory() as temp:
            host = Path(temp) / "host skills"
            subprocess.run([str(ROOT / "scripts/install"), str(host)], check=True)
            for entry in host.iterdir():
                copied = Path(temp) / 'standalone' / 'skills' / entry.name
                shutil.copytree(entry, copied)
                for target, valid in [(entry, True), (entry.resolve(), True), (copied, False)]:
                    with self.subTest(target=target):
                        skill = (target / "SKILL.md").read_text()
                        check = skill.split("```sh\n", 1)[1].split("\n```", 1)[0]
                        result = subprocess.run(["sh", "-c", check], cwd=temp, text=True,
                                                env=dict(os.environ, SKILL_DIR=str(target)), capture_output=True)
                        if valid:
                            self.assertEqual(result.returncode, 0)
                            self.assertEqual(result.stdout.strip(), str(ROOT))
                        else:
                            self.assertNotEqual(result.returncode, 0)
                            self.assertEqual(result.stderr.strip(), 'Install with `<pack>/scripts/install`.')
