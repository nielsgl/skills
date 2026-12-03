"""Opt in to the live Claude overlap test with PACK_LIVE_PARALLEL=1."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from test_delivery import fixture
from pack import ROOT, begin, check_pack, git


class PinnedCommandsTest(unittest.TestCase):
    def test_pack_tree_has_no_symbolic_links(self):
        for row in git("-C", str(ROOT), "ls-files", "-s", "-z").strip("\0").split("\0"):
            mode, path = row.split("\t", 1)
            self.assertNotEqual(mode.split()[0], "120000", path)
            self.assertFalse((ROOT/path).is_symlink(), path)

    def test_missing_and_quarantined_entry_names_and_recovery(self):
        repo = dict(nameWithOwner="a/b", defaultBranchRef=dict(name="trunk"))
        with fixture(), patch("pack.gh",return_value=repo), patch("pack.claim"), patch("pack.claim_login"), patch("pack.require_ready"):
            state = begin(4,"A")
            entry = Path(state["pack"])/"scripts/review"
            entry.rename(entry.with_name(".review.claude-sandbox-quarantine-0123456789ab"))
            command = subprocess.run([ROOT/"scripts/workflow-config","check-pack","4"],capture_output=True,text=True)
            self.assertNotEqual(command.returncode,0)
            for detail in ("scripts/review",".review.claude-sandbox-quarantine",state["revision"],"restore --source"):
                self.assertIn(detail,command.stderr)
            with self.assertRaisesRegex(ValueError,"Pinned pack incomplete"):
                begin(4,"A")

    @unittest.skipUnless(os.getenv("PACK_LIVE_PARALLEL")=="1","requires a signed-in Claude CLI")
    def test_begin_while_claude_runs_in_sibling_then_review(self):
        repo = dict(nameWithOwner="a/b", defaultBranchRef=dict(name="trunk"))
        with fixture() as area, patch("pack.gh",return_value=repo), patch("pack.claim"), patch("pack.claim_login"), patch("pack.require_ready"):
            a = begin(4,"A")
            barrier = area/"barrier"
            barrier.mkdir()
            probe = Path(a["worktree"])/"overlap.py"
            probe.write_text("import pathlib, sys, time\np=pathlib.Path(sys.argv[1])\n(p/'started').touch()\n"
                             f"for _ in range(300):\n if pathlib.Path({str(area/'continue')!r}).exists(): break\n time.sleep(.2)\n")
            prompt = ("Execute python3 overlap.py SCRATCH replacing SCRATCH with your supplied absolute scratch path. "
                      "After that command completes run git status. Return an empty findings list.")
            code = ("from delivery import provider; import json,sys; "
                    "print(json.dumps(provider('claude',sys.argv[1],150,dict(model='',effort=''))))")
            env = dict(os.environ,PYTHONPATH=str(Path(a["pack"])/"scripts"),TMPDIR=str(barrier))
            with subprocess.Popen([sys.executable,"-c",code,prompt],cwd=a["worktree"],env=env,
                                  stdout=subprocess.PIPE,text=True) as proc:
                try:
                    deadline = time.monotonic()+120
                    while not list(barrier.glob("*/scratch/started")):
                        self.assertIsNone(proc.poll(),"Claude stopped before the overlap")
                        self.assertLess(time.monotonic(),deadline,"Claude did not enter the sandboxed command")
                        time.sleep(.2)
                    b = begin(5,"B")
                finally:
                    (area/"continue").touch()
                self.assertIn("report",json.loads(proc.communicate(timeout=160)[0]))
            check_pack(b)
            scripts = Path(b["pack"])/"scripts"
            subprocess.run([scripts/"review","--help"],cwd=b["worktree"],stdout=subprocess.DEVNULL,check=True)
            head = git("-C",b["worktree"],"rev-parse","HEAD")
            pr = dict(number=9,url="pr",state="OPEN",isDraft=False,isCrossRepository=False,baseRefName="trunk",
                      headRefOid=head,body="No product changes.",closingIssuesReferences=[dict(number=5,url="https://github.com/a/b/issues/5")])
            # Use the pinned review dispatcher and real provider; substitute GitHub reads only.
            exercise = ("import delivery,pack,json,sys; pr=json.loads(sys.argv.pop()); "
                        "delivery.gh=lambda *a: pr if a[0]=='pr' else dict(title='Review fixture',body='Review the empty diff.'); "
                        "pack.main()")
            result = subprocess.check_output([sys.executable,"-c",exercise,"review","9","--issue","5",json.dumps(pr)],
                                            cwd=b["worktree"],env=dict(os.environ,PYTHONPATH=str(scripts)),text=True)
            self.assertEqual(json.loads(result)["reviewed_head"],head)
