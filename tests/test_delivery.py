import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_config import BASIC
from delivery import repair_diff, review
from pack import ROOT, begin, git, ticket
from types import SimpleNamespace


@contextlib.contextmanager
def fixture():
    old = Path.cwd()
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo = root / "project"
        git("init", "--quiet", "--bare", "-b", "trunk", str(root / "remote"))
        git("clone", "--quiet", str(root / "remote"), str(repo))
        os.chdir(repo)
        try:
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            Path(".agents").mkdir()
            Path(".agents/workflow.toml").write_text(BASIC)
            Path("product").write_text("base\n")
            git("add", ".")
            git("commit", "-qm", "base")
            git("push", "-qu", "origin", "trunk")
            yield root
        finally:
            os.chdir(old)


def change(filename, content):
    Path(filename).write_text(content)
    git("add", filename)
    git("commit", "-qm", filename)
    return git("rev-parse", "HEAD")


class PinnedConfigTest(unittest.TestCase):
    def test_published_policy_and_resume(self):
        with fixture(), patch("pack.gh", side_effect=lambda *args: dict(nameWithOwner="a/b", defaultBranchRef=dict(name="trunk"))
                    if args[0] == "repo" else dict(state="open", labels=[dict(name="ready-for-agent")],
                                                  issue_dependencies_summary=dict(blocked_by=0))):
            base = git("rev-parse", "HEAD")
            change(".agents/workflow.toml", BASIC.replace('["claude"]', '["codex"]'))
            state = begin(4)
            self.assertEqual(state["policy"], base)
            self.assertEqual(begin(4), state)
            with patch("pack.ROOT", Path(state["pack"])):
                self.assertEqual(ticket(4)[2]["review"]["required"], "claude")


class RepairScopeTest(unittest.TestCase):
    def test_conflict_and_upstream(self):
        with fixture():
            git("switch", "-qc", "ticket")
            reviewed = change("product", "candidate\n")
            git("switch", "-q", "trunk")
            change("irrelevant", "unrelated-upstream-only\n")
            change("product", "upstream value\n")
            git("switch", "-q", "ticket")
            change("repair", "repair-only\n")
            with self.assertRaises(subprocess.CalledProcessError):
                git("merge", "trunk")
            Path("product").write_text("manual resolution\n")
            git("add", "product")
            git("commit", "-qm", "resolve")
            scope = repair_diff(reviewed, git("rev-parse", "HEAD"))
            self.assertIn("repair-only", scope)
            self.assertIn("manual resolution", scope)
            self.assertNotIn("unrelated-upstream-only", scope)


OK = dict(report=dict(verdict="approve", must_fix=[], should_fix=["optional"]))
BUG = dict(report=dict(verdict="changes_required", must_fix=[
    dict(location="product", trigger="open", consequence="wrong output")], should_fix=[]))


class ReviewSequenceTest(unittest.TestCase):
    def test_paths(self):
        for case in ("clean", "dismissed", "repair", "final", "docs", "unavailable", "blocked"):
            with self.subTest(case=case), fixture() as area:
                self.exercise(case, area)

    def exercise(self, case, area):
        git("switch", "-qc", "ticket")
        change("guide.md", "Original prose")
        first = change("product", "candidate")
        s = dict(repo="a/b", issue=4, branch="trunk", policy=git("rev-parse", "trunk"), revision="pack")
        from pack import config
        c = config(BASIC)
        args = SimpleNamespace(decisions=None, nonbehavioral=None)
        pr = dict(number=8, headRefOid=first, body="claims")
        reports = {"clean":[OK], "dismissed":[BUG], "repair":[BUG, OK],
                   "final":[BUG, BUG, OK], "docs":[BUG, BUG], "blocked":[BUG, BUG, BUG],
                   "unavailable":[{"error":"timeout"}]}[case]
        with patch("delivery.gh", return_value={}), patch("delivery.provider", side_effect=reports) as provider:
            invoke = lambda: review(area, s, c, pr, args)
            if case == "unavailable":
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    invoke()
                self.assertFalse((area / "review.json").exists())
                return
            result = invoke()
            decisions = area / "choices"
            while result["next"] in {"repair", "final"}:
                stage = result["next"]
                action = "not_confirmed" if case == "dismissed" else "fixed"
                if action == "fixed":
                    pr["headRefOid"] = change("guide.md" if case == "docs" and stage == "final" else stage, "repair")
                choices = {k:dict(action=action, evidence="verified code path") for k in result["pending"]}
                decisions.write_text(json.dumps(choices))
                args.decisions = str(decisions)
                args.nonbehavioral = "comment-only" if case in {"docs", "final"} and stage == "final" else None
                result = invoke()
            self.assertEqual(result["next"], "adjudicate" if case == "blocked" else "done")
            self.assertEqual(provider.call_count, len(reports))
            if case != "blocked":
                pr["headRefOid"] = "changed"
                with self.assertRaisesRegex(ValueError, "changed"):
                    invoke()
