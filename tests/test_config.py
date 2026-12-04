import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pack import config, require_ready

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

    def test_review_timeout_default_and_override(self):
        self.assertEqual(config(BASIC)["review"]["timeout"], 1200)
        self.assertEqual(config(BASIC.replace("[review]", "[review]\ntimeout = 180"))["review"]["timeout"], 180)

    def test_bad_values(self):
        for change in ('oops=true\n' + BASIC, BASIC.replace('required = "claude"', 'required = "codex"'),
                       BASIC.replace('["test"]', '[]'), BASIC.replace('"make test"', 'true')):
            with self.subTest(change=change), self.assertRaises(ValueError):
                config(change)

    def test_without_ci(self):
        self.assertEqual(config(BASIC.split("[ci]")[0])["ci"]["workflow"], "")
        self.assertEqual(config('finish="land"\n' + BASIC)["finish"], "land")

    def test_single_test_template_cannot_qualify_a_merge(self):
        focused = 'finish="land"\n' + BASIC.split("[ci]")[0].replace('fast = "make test"', 'focused = "make test-one"')
        with self.assertRaisesRegex(ValueError, "at least one configured local check"):
            config(focused)
        checks = config(focused + '[landing]\nlocal_checks = ["make test-one CASE=reload"]')
        self.assertEqual(checks["landing"]["local_checks"], ["make test-one CASE=reload"])

    def test_readiness(self):
        c = config(BASIC)
        issue = dict(state="open", labels=[dict(name="ready-for-agent"), dict(name="human-review")],
                     issue_dependencies_summary=dict(blocked_by=0))
        require_ready(issue, c)
        for fields in (dict(state="closed"), dict(labels=[]), dict(issue_dependencies_summary={}),
                       dict(labels=[dict(name="needs-operator")]), dict(issue_dependencies_summary=dict(blocked_by=1))):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                require_ready(dict(issue, **fields), c)

class ClaimTest(unittest.TestCase):
    def test_racing_claim(self):
        from pack import claim, claim_login
        from unittest.mock import patch
        me = dict(login="me")
        theirs = dict(login="another")
        with patch("pack.gh", side_effect=[{}, dict(assignees=[me, theirs]), {}]) as api:
            with self.assertRaisesRegex(ValueError, "exclusively"):
                claim("a/b", 3, dict(assignees=[]), "me")
            self.assertIn("DELETE", api.call_args.args)
            self.assertIn("assignees[]=me", api.call_args.args)
        with patch("pack.gh", return_value=me) as api:
            with self.assertRaisesRegex(ValueError, "already assigned"):
                claim_login(dict(assignees=[theirs]))
            self.assertEqual(api.call_count, 1)

class SetupTest(unittest.TestCase):
    def test_scopes_blanket_plan_confirmation(self):
        from pack import planning_rules
        from test_delivery import fixture
        with fixture():
            Path("AGENTS.md").write_text("Confirm the plan with the owner before implementation.\n")
            self.assertEqual(planning_rules()[0]["line"], 1)
