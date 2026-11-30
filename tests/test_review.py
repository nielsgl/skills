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
