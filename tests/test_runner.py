from unittest import TestCase
from unittest.mock import patch

from test_config import BASIC
from pack import config
from runner import order, reconcile, verified


class RunnerTest(TestCase):
    def setUp(self):
        self.labels = config(BASIC)["labels"]
        self.issues = {str(n):dict(number=n,state="open",title=str(n),assignees=[], labels=[dict(name=self.labels["ready"])],
                        html_url=f"https://github.com/a/b/issues/{n}", issue_dependencies_summary={"blocked_by":0})
                       for n in (4,5,6,7)}
        self.state = dict(parallel=2,max=6,before=order([[4,5]], self.issues),workers={})

    def step(self, statuses=None, records=None):
        return reconcile(self.state, "a/b", self.labels,self.issues,statuses or {},records or {})

    def test_overlap_restart_handoff_and_missing_dependency(self):
        self.issues["6"]["labels"].append(dict(name=self.labels["human"]))
        self.issues["7"].pop("issue_dependencies_summary")
        result = self.step()
        self.assertEqual([x["issue"] for x in result["start"]],[4,6])
        self.assertEqual(result["tickets"]["7"]["outcome"],"unknown")
        self.assertFalse(self.step()["start"])
        self.assertEqual(len(self.step()["recover"]),2)
        self.state["workers"]["4"]["thread"] = "worker"
        with patch("runner.verified",side_effect=lambda r,i,rec: ("ready_pr","url") if i["number"]==4 else None):
            self.assertNotIn("4", self.step()["occupied"])
            self.assertFalse(self.step()["start"])
        with patch("runner.verified",side_effect=lambda r,i,rec: ("merged","url") if i["number"]==4 else None):
            self.assertEqual([x["issue"] for x in self.step()["start"]],[5])

    def test_retry_once_and_operator_exclusion(self):
        self.issues["6"]["labels"].append(dict(name=self.labels["operator"]))
        self.step()
        worker = self.state["workers"]["4"]
        worker["thread"]="first"
        retry = self.step({"first":"failed"})
        self.assertEqual(retry["start"][0]["previous"], "first")
        self.assertNotIn("6",self.state["workers"])
        worker["thread"]="second"
        self.assertEqual(self.step({"second":"failed"})["tickets"]["4"]["outcome"], "failed")

    def test_actual_pr_evidence(self):
        issue=self.issues["4"]
        record=dict(repo="a/b",issue=4,last_finish=dict(number=17,outcome="ready_pr",head="a"))
        pr=dict(state="OPEN",isDraft=False,headRefOid="a",url="url",closingIssuesReferences=[dict(url=issue["html_url"])])
        for data, expected in [(pr,("ready_pr","url")), (dict(pr,headRefOid="b"),None), (dict(pr,closingIssuesReferences=[]),None)]:
            with patch("runner.gh",return_value=data):
                self.assertEqual(verified("a/b", issue,record),expected)
        self.assertIsNone(verified("a/b", issue,None))

    def test_archive_only_the_clean_verified_host_checkout(self):
        from runner import archive_candidates
        from pack import git
        from test_delivery import fixture
        with fixture() as area:
            host=area/"host"
            git("worktree","add","--detach",str(host),"trunk")
            rec={"4":dict(worktree=str(host),managed=False,ticket_branch="issue-4",
                          terminal=dict(head=git("rev-parse","trunk")))}
            outcomes={"4":dict(outcome="merged")}
            workers={"4":dict(thread="worker")}
            def candidates(status):
                return archive_candidates(outcomes,workers,{"worker":status},rec)
            self.assertFalse(candidates("running"))
            self.assertEqual(candidates("finished")[0]["path"],str(host))
            (host/"private-note").touch()
            self.assertFalse(candidates("finished"))
            self.assertTrue((host/"private-note").exists())

class RunnerCommandsTest(TestCase):
    def test_commands_persist_reservations_in_a_detached_checkout(self):
        import os
        from pack import git
        from runner import main
        from test_delivery import fixture
        with fixture() as area:
            host=area/"host"
            git("worktree","add","--detach",str(host),"trunk")
            os.chdir(host)
            case=RunnerTest()
            case.setUp()
            with patch("runner.inventory",return_value=("a/b",case.labels,case.issues)):
                first=main(["next","1","--order","[[4,5]]","--max-tickets","1"])
                launch=first["start"][0]
                self.assertEqual(main(["next","1"])["recover"][0]["token"],launch["token"])
                args=["started","1","--issue","4","--token",launch["token"],"--thread","host-thread"]
                self.assertEqual(main(args),main(args))
                self.assertEqual(main(["threads","1"])["4"]["thread"],"host-thread")
                with self.assertRaises(ValueError):
                    main(["closeout","1"])
                result=main(["next","1","--statuses",'{"host-thread":"finished"}'])
                self.assertTrue(result["done"])
                self.assertEqual(result["tickets"]["4"]["outcome"],"unknown")
                with patch("runner.reconcile_parent",return_value=["#4: a remaining item"]):
                    self.assertEqual(main(["closeout","1"])["left_open"],["#4: a remaining item"])
