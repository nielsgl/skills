from unittest.mock import patch
import unittest
import test_config
from finish import ci_status

class CiTest(unittest.TestCase):
    def test_run_and_actual_jobs(self):
        run = dict(event="pull_request", head_sha="h", pull_requests=[dict(number=3, base=dict(ref="trunk"))],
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

    def test_only_a_failed_required_job_leaves_repair_evidence(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from pack import read
        run = dict(event="pull_request", head_sha="h", pull_requests=[dict(number=3, base=dict(ref="trunk",sha="b"),head=dict(sha="h"))],
                   run_number=9, run_attempt=2, status="completed", conclusion="failure", html_url="run", id=2)
        args = (dict(repo="a/b",branch="trunk"), dict(ci=dict(workflow="ci.yml",required_checks=["test"])),
                dict(number=3,headRefOid="h"), "b")
        with TemporaryDirectory() as temp:
            path = Path(temp)/"failure"
            for name, conclusion in (("test","failure"), ("optional","failure"), ("test","cancelled")):
                job = dict(name=name,status="completed",conclusion=conclusion)
                with patch("finish.gh", side_effect=[dict(workflow_runs=[run]),[dict(jobs=[job])]]), self.assertRaises(ValueError):
                    ci_status(*args, path)
                if name=="test" and conclusion=="failure":
                    self.assertEqual(read(path),dict(pr=3,head="h",checks=["test"],run="run"))
                else:
                    self.assertFalse(path.exists())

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
    def test_delayed_index_uses_unfiltered_fallback_and_checks_exact_attempt(self):
        state = dict(repo="a/b", branch="main")
        config = dict(ci=dict(workflow="ci.yml", required_checks=["test"]))
        pr = dict(number=7, headRefOid="candidate", headRefName="feature")
        run = dict(id=19, event="pull_request", head_sha="candidate", run_number=5, run_attempt=2, status="completed",
                   conclusion="success", html_url="run", pull_requests=[
                       dict(number=7, head=dict(sha="candidate"), base=dict(ref="main",sha="base"))])
        empty = dict(workflow_runs=[])
        for base in ("base", "other"):
            fallback_calls = []
            def lookup(*args):
                if "--paginate" in args:
                    return [dict(jobs=[dict(name="test", status="completed", conclusion="success")])]
                if any(arg.startswith(("event=", "branch=", "head_sha=")) for arg in args):
                    return empty
                fallback_calls.append(args)
                if len(fallback_calls) == 1:
                    return empty
                return dict(workflow_runs=[dict(run, head_sha="stale", run_number=6),
                                           dict(run, event="push", run_number=7), run])
            with patch("finish.time.sleep") as wait, patch("finish.gh", side_effect=lookup) as api:
                if base == "base":
                    self.assertEqual(ci_status(state,config,pr,base), "run")
                    self.assertIn("/attempts/2/jobs", api.call_args.args[-1])
                else:
                    with self.assertRaisesRegex(ValueError,"this base"):
                        ci_status(state,config,pr,base)
                wait.assert_called_once_with(30)
                self.assertEqual(len(fallback_calls), 2)
