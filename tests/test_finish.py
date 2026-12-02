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
                               ([run, dict(run, run_number=10, pull_requests=[])], [job], False),
                               ([run], [], False), ([run], [dict(job, conclusion="skipped")], False)]:
            with self.subTest(runs=runs, jobs=jobs), patch("finish.time.sleep"), patch("finish.gh", side_effect=lambda *a: [dict(jobs=jobs)] if "--paginate" in a else dict(workflow_runs=runs)):
                args = (dict(repo="a/b", branch="trunk"), dict(ci=dict(workflow="ci.yml", required_checks=["test"])),
                        dict(number=3, headRefOid="h"))
                if ok:
                    self.assertEqual(ci_status(*args), "run")
                else:
                    with self.assertRaises(ValueError):
                        ci_status(*args)

class NoCiTest(unittest.TestCase):
    def test_handoff_without_ci(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from types import SimpleNamespace
        from pack import save
        from finish import finish
        with TemporaryDirectory() as temp:
            area = Path(temp)
            s = dict(repo="a/b", policy="base", revision="pack")
            pr = dict(number=1, headRefOid="sha", url="pr")
            save(area/"review.json", dict(s, pr=1, head="sha", reviewed_head="sha", checked_head="sha", history=[dict(head="sha",reviewers={"claude":{}})], change_size="0 files changed", next="done"))
            for status, labels, head, expected in [
                ("open", [], "sha", "ready_pr"), ("open", ["human"], "sha", "waiting_for_human"),
                ("closed", [], "sha", None), ("open", [], "other", None)
            ]:
                issue = dict(state=status, labels=[dict(name=n) for n in labels])
                with self.subTest(expected=expected), patch("finish.gh", return_value=issue), patch(
                    "delivery.pr_info", return_value=dict(headRefOid=head)
                ), patch("finish.ci_status", side_effect=AssertionError):
                    args = (area,s,dict(ci=dict(workflow=""),labels=dict(human="human")),pr,
                            SimpleNamespace(pr=1,issue=2,partial=False))
                    if expected:
                        result = finish(*args)
                        self.assertEqual((result["outcome"], result["ci"]), (expected,"unconfigured"))
                    else:
                        with self.assertRaises(ValueError):
                            finish(*args)

class DelayedCiTest(unittest.TestCase):
    def test_delayed_index_uses_branch_fallback_and_checks_exact_attempt(self):
        state = dict(repo="a/b", branch="main")
        config = dict(ci=dict(workflow="ci.yml", required_checks=["test"]))
        pr = dict(number=7, headRefOid="candidate", headRefName="feature")
        run = dict(id=19, head_sha="candidate", run_number=5, run_attempt=2, status="completed",
                   conclusion="success", html_url="run", pull_requests=[
                       dict(number=7, head=dict(sha="candidate"), base=dict(ref="main",sha="base"))])
        empty = dict(workflow_runs=[])
        for base in ("base", "other"):
            responses = [empty, empty, empty, dict(workflow_runs=[dict(run,head_sha="stale"),run]),
                         [dict(jobs=[dict(name="test", status="completed", conclusion="success")])]]
            with patch("finish.time.sleep") as wait, patch("finish.gh", side_effect=responses) as api:
                if base == "base":
                    self.assertEqual(ci_status(state,config,pr,base), "run")
                    self.assertIn("/attempts/2/jobs", api.call_args.args[-1])
                else:
                    with self.assertRaisesRegex(ValueError,"this base"):
                        ci_status(state,config,pr,base)
                wait.assert_called_once_with(30)
                self.assertIn("branch=feature", api.call_args_list[1].args)
