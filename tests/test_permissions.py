import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from test_delivery import fixture
from pack import git, ROOT


class OptionalHookTest(unittest.TestCase):
    def test_installer_and_decisions(self):
        with fixture() as area:
            primary = Path.cwd()
            home = area/"owner"
            home.mkdir()
            env = dict(os.environ, CODEX_HOME=str(home))
            other = {"matcher":"*", "hooks":[{"type":"command","command":"existing"}]}
            cfg = home/"hooks.json"
            cfg.write_text(json.dumps({"hooks":{"PermissionRequest":[other],"Stop":[]}}))
            install = ROOT/"scripts/install-permission-hook"
            for _ in range(2):
                subprocess.run([install, primary], env=env, check=True, capture_output=True)
            groups = json.loads(cfg.read_text())["hooks"]
            self.assertEqual(groups["Stop"], [])
            self.assertEqual(groups["PermissionRequest"][0], other)
            self.assertEqual(len(groups["PermissionRequest"]), 2)
            hook, = (home/"hooks").glob("*.py")
            linked = area/"linked"
            git("worktree","add","--detach",str(linked),"HEAD")
            foreign = area/"foreign"
            git("init","-q",str(foreign))
            fake = area/"fake"
            fake.mkdir()
            (fake/".git").write_text(f"gitdir: {primary}/.git\n")
            for cwd,allow in [(primary,True),(linked,True),(foreign,False),(area,False),(fake,False),(None,False)]:
                event = dict(tool_input={"command":"git status"},hook_event_name="PermissionRequest",cwd=str(cwd) if cwd else None)
                out = subprocess.run([sys.executable,hook], env=env,input=json.dumps(event),capture_output=True,text=True,check=True)
                if allow:
                    self.assertEqual(json.loads(out.stdout)["hookSpecificOutput"]["decision"]["behavior"], "allow")
                else:
                    self.assertEqual(out.stdout,"")
            rows = [json.loads(l) for l in (home/"log/ticket-workflow-permissions.jsonl").read_text().splitlines()]
            self.assertTrue(all(r["command"] == "git status" for r in rows))
            decisions = [r["decision"] for r in rows]
            self.assertEqual(decisions, ["allow","allow","abstain","abstain","abstain","abstain"])
