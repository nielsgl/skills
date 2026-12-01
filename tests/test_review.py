import unittest
import test_config
from delivery import assess, legacy_approval, validate
class ReviewTest(unittest.TestCase):
    def test_verdict(self):
        valid = dict(verdict="approve", findings=[])
        self.assertEqual(validate(valid), valid)
        for value in ("LGTM", dict(valid, verdict="changes_required"), dict(valid, findings=[{}])):
            with self.assertRaises(ValueError):
                validate(value)
    def test_compatibility(self):
        self.assertTrue(legacy_approval("**LGTM**"))
        self.assertFalse(legacy_approval("example: LGTM"))
    def test_missing_disposition(self):
        with self.assertRaises(ValueError):
            assess(["claude-1"], None)

    def test_required_outcomes_cannot_be_excluded(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as temp:
            path = Path(temp)/"choices.json"
            path.write_text(json.dumps({"item":{"action":"out_of_scope","exclusion":"another ticket",
                                                 "evidence":"inspected acceptance criteria"}}))
            with self.assertRaisesRegex(ValueError,"Required ticket outcomes"):
                assess({"item":{"required_outcome":True}},path)

class ProviderOptionsTest(unittest.TestCase):
    def test_model_and_effort(self):
        from delivery import provider
        from unittest.mock import patch
        for name in ["codex", "claude"]:
            with self.subTest(provider=name), patch("delivery.subprocess.run", side_effect=OSError("offline")) as cli:
                provider(name, "prompt", 30, {"model":"example-model","effort":"high"})
                args = cli.call_args.args[0]
                self.assertEqual(args[args.index("--model")+1], "example-model")
                self.assertIn('model_reasoning_effort="high"' if name == "codex" else "--effort", args)

class CriterionTest(unittest.TestCase):
    def test_quote_must_be_in_the_tickets_own_criteria(self):
        from delivery import quotes_requirement
        body = "## What to build\nFuture: play a sound\n## Acceptance criteria\n- Show a timer\n## Evidence to close\n- Attach a screenshot"
        self.assertFalse(quotes_requirement(body, "play a sound"))
        self.assertTrue(quotes_requirement(body, "Show a timer"))
        self.assertTrue(quotes_requirement(body, "Attach a screenshot"))

    def test_scope_transfer_needs_an_open_issue_and_its_criterion(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from pack import save
        finding = dict(required_outcome=True, criterion_quote="Show elapsed time")
        decision = dict(action="out_of_scope", evidence="Sound belongs to alerts", covering_issue=4,
                        covering_criterion="Play an alert")
        with TemporaryDirectory() as temp:
            path = Path(temp)/"dispositions"
            save(path, {"item": decision})
            for state, body, valid in [("open","- Play an alert",True), ("closed","Play an alert",False),
                                       ("open","Other requirement",False)]:
                with patch("delivery.gh", return_value=dict(state=state, body=body)):
                    if valid:
                        self.assertEqual(assess({"item":finding},path,dict(repo="a/b", issue=3))["item"], decision)
                    else:
                        with self.assertRaises(ValueError):
                            assess({"item":finding},path,dict(repo="a/b", issue=3))

class LevelTest(unittest.TestCase):
    def test_forced_trigger_and_caps(self):
        from test_delivery import FINDING
        for level,loss,valid in [("blocker",False,False),("blocker",True,True),("minor",False,False),("noted",False,True)]:
            f=dict(FINDING, level=level, trigger_type="forced", irrecoverable_data_loss=loss)
            report=dict(verdict="changes_required" if level=="blocker" else "approve",findings=[f])
            if valid:
                self.assertEqual(validate(report),report)
            else:
                with self.assertRaises(ValueError):
                    validate(report)
        for level in ("minor","noted"):
            with self.assertRaises(ValueError):
                validate(dict(verdict="approve", findings=[dict(FINDING,level=level)]*6))
