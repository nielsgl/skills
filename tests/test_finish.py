from unittest.mock import patch
import unittest
import test_config
from finish import ci_status

class CiTest(unittest.TestCase):
    def test_run_and_actual_jobs(self):
        run = dict(head_sha="h", pull_requests=[dict(number=3, base=dict(ref="trunk"))],
                   run_number=9, run_attempt=2, status="completed", conclusion="success", html_url="run", id=2)
        job = dict(name="test", status="completed", conclusion="success")
        for runs, jobs, ok in [([run], [job], True), ([], [job], False),
                               ([dict(run, head_sha="other")], [job], False),
                               ([run, dict(run, run_number=10, conclusion="failure")], [job], False),
                               ([run], [], False), ([run], [dict(job, conclusion="skipped")], False)]:
            with self.subTest(runs=runs, jobs=jobs), patch("finish.gh", side_effect=[dict(workflow_runs=runs), [dict(jobs=jobs)]]):
                args = (dict(repo="a/b", branch="trunk"), dict(ci=dict(workflow="ci.yml", required_checks=["test"])),
                        dict(number=3, headRefOid="h"))
                if ok:
                    self.assertEqual(ci_status(*args), "run")
                else:
                    with self.assertRaises(ValueError):
                        ci_status(*args)
