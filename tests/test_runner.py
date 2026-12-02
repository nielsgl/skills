from pathlib import Path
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
            with patch.dict(os.environ, {"CODEX_THREAD_ID":""}), patch("runner.inventory",return_value=("a/b",case.labels,case.issues)):
                first=main(["next","1","--order","[[4,5]]","--max-tickets","1"])
                launch=first["start"][0]
                self.assertEqual(main(["next","1"])["recover"][0]["token"],launch["token"])
                args=["started","1","--issue","4","--token",launch["token"],"--thread","host-thread","--worktree",str(host)]
                self.assertEqual(main(args),main(args))
                self.assertEqual(main(["threads","1"])["4"]["thread"],"host-thread")
                with self.assertRaises(ValueError):
                    main(["closeout","1"])
                result=main(["next","1","--statuses",'{"host-thread":"finished"}'])
                self.assertTrue(result["done"])
                self.assertEqual(result["tickets"]["4"]["outcome"],"unknown")
                from pack import save, storage
                counts = dict(fixed=dict(blocker=2, minor=1), listed=dict(blocker=0, minor=1, noted=3))
                save(storage()/"4"/"run.json",dict(repo="a/b",issue=4,last_finish=dict(number=17,outcome="ready_pr",head="a",review_counts=counts)))
                pr = dict(state="OPEN",isDraft=False,headRefOid="a",url="url",closingIssuesReferences=[dict(url=case.issues["4"]["html_url"])])
                with patch("runner.gh",return_value=pr), patch("runner.reconcile_parent",return_value=["#4: a remaining item"]):
                    for k, reason in [("5", "completed"), ("6", "not_planned")]:
                        self.assertEqual(result["tickets"][k]["outcome"], "blocked")
                        case.issues[k].update(state="closed", state_reason=reason)
                    final=main(["closeout","1"])
                    self.assertEqual(final["earlier"], {"closed": 2})
                    for k in ("5", "6"):
                        self.assertEqual(final["tickets"][k]["outcome"], "closed")
                        self.assertEqual(final["tickets"][k]["reason"], case.issues[k]["state_reason"])
                    self.assertEqual(final["tickets"]["7"]["outcome"], "blocked")
                    self.assertEqual(set(final["batch"]), {"4"})
                    self.assertEqual(final["tickets"]["4"]["review_counts"],counts)
                    self.assertEqual(final["left_open"],["#4: a remaining item"])
                    self.assertEqual(final["tickets"]["4"]["thread"],"host-thread")
                    self.assertEqual(final["tickets"]["4"]["worktree"],str(host))

class UnattendedTest(TestCase):
    setUp = RunnerTest.setUp
    step = RunnerTest.step

    def test_github_order_only_and_two_permanent_failures(self):
        self.state["before"]={}
        first=self.step()
        self.assertEqual([x["issue"] for x in first["start"]],[4,5])
        for k,w in self.state["workers"].items():
            w.update(thread=k,attempt=2)
        result=self.step({"4":"failed","5":"failed"})
        self.assertTrue(result["done"])
        self.assertFalse(result["start"])
        self.assertFalse(self.step()["start"])

    def test_handoff_frees_slot_and_wakes_dependents(self):
        self.state["before"]={}
        self.issues["5"]["issue_dependencies_summary"]["blocked_by"]=1
        self.state["workers"]={"4":dict(thread="human",attempt=1)}
        self.issues["7"]["labels"]=[]
        with patch("runner.verified",side_effect=lambda r,i,rec: ("waiting_for_human","pr") if i["number"]==4 else None):
            self.assertEqual([x["issue"] for x in self.step()["start"]],[6])
            self.state["workers"].pop("6")
            self.issues["6"]["labels"]=[]
            with patch("runner.gh",return_value=[[self.issues["4"]]]):
                self.assertFalse(self.step()["done"])
        self.issues["4"]["state"]="closed"
        self.issues["5"]["issue_dependencies_summary"]["blocked_by"]=0
        self.assertEqual(self.step()["start"][0]["issue"],5)

    def test_host_preflight_and_schedule_failure_streak(self):
        import os
        from pack import git
        from runner import main
        from test_delivery import fixture
        with fixture() as area, patch("runner.codex_turn",return_value=dict(origin=str(Path.cwd()),access="full")):
            self.assertTrue(main(["preflight","1","--host","codex"])["ready"])
            git("worktree","add","--detach",str(area/"linked"),"HEAD")
            os.chdir(area/"linked")
            with self.assertRaisesRegex(ValueError,"primary checkout"):
                main(["next","1","--host","codex"])
            for i in range(3):
                self.assertEqual(main(["watch","1","--pass-result","failed"])["failures"], i+1)
            with self.assertRaisesRegex(ValueError,"paused"):
                main(["next","1","--host","claude"])
            self.assertEqual(main(["watch","1","--pass-result","ok"])["failures"],0)

    def test_worker_first_turn_versus_coordinator_latest(self):
        import json
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import uuid
        from runner import codex_turn
        with TemporaryDirectory() as home, patch.dict(os.environ, {"CODEX_HOME":home}):
            tid=str(uuid.uuid4())
            folder=Path(home)/"sessions/2026/12/01"
            folder.mkdir(parents=True)
            rows=[dict(type="session_meta",payload=dict(cwd=home))]
            for approval,sandbox in [("on-request","workspace-write"),("never","danger-full-access")]:
                rows.append(dict(type="turn_context",payload=dict(approval_policy=approval,sandbox_policy=dict(type=sandbox))))
            (folder/f"rollout-test-{tid}.jsonl").write_text("\n".join(map(json.dumps,rows)))
            self.assertEqual(codex_turn(tid)["access"],"restricted")
            self.assertEqual(codex_turn(tid,latest=True)["access"],"full")

    def test_worker_access_event_only_on_first_observation(self):
        from runner import main
        from test_delivery import fixture
        with fixture(), patch("runner.require_coordinator"), patch("runner.codex_turn",return_value={"access":"restricted"}):
            with patch("runner.inventory",return_value=("a/b",self.labels,self.issues)):
                launch = main(["next","1","--host","codex","--max-tickets","1"])["start"][0]
                main(["started","1","--issue","4","--thread","worker","--token",launch["token"]])
                args=["next","1","--host","codex","--statuses",'{"worker":"running"}']
                self.assertEqual(main(args)["events"],[])
                self.assertEqual(main(["threads","1"])["4"]["access"],"restricted")
                self.assertEqual(main(args)["events"],[])
                args[-1] = '{"worker":"waiting"}'
                waiting = main(args)
                self.assertFalse(waiting["done"])
                self.assertIn("worker waiting", waiting["events"][0])
                self.assertEqual(main(args)["events"],[])
