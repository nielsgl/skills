import unittest
import test_config
from delivery import assess, legacy_approval, validate
class ReviewTest(unittest.TestCase):
    def test_verdict(self):
        valid = dict(verdict="approve", must_fix=[], should_fix=[])
        self.assertEqual(validate(valid), valid)
        for value in ("LGTM", dict(valid, verdict="changes_required"), dict(valid, must_fix=[{}])):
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
