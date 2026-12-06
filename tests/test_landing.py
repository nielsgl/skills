from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
import subprocess
import unittest
from unittest.mock import patch

from test_delivery import fixture, change
from pack import config, git, save
from test_config import BASIC
from landing import land, approved


class LandingTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.area = stack.enter_context(fixture())
        self.base = git("rev-parse","HEAD")
        git("switch","-qc","ticket")
        self.head = change("product","candidate")
        self.tree = git("rev-parse","HEAD^{tree}")
        self.s = dict(repo="a/b", branch="trunk", issue=4, revision="pack", policy=self.base)
        self.c = config('finish="land"\n' + BASIC.split("[ci]")[0])
        self.c["landing"]["local_checks"] = ["test \"$(cat product)\" = candidate"]
        self.pr = dict(number=9,url="pr",state="OPEN",isDraft=False,isCrossRepository=False,baseRefName="trunk",
                       headRefOid=self.head, closingIssuesReferences=[dict(number=4,url="https://github.com/a/b/issues/4")])
        self.issue = dict(state="open", labels=[], issue_dependencies_summary={"blocked_by":0})
        self.proof = dict(self.s, pr=9, head=self.head, reviewed_head=self.head, checked_head=self.head,
                          next="done", history=[dict(stage="broad", head=self.head, reviewers={"codex":{}})], change_size="0 files changed")
        save(self.area/"review.json", self.proof)
        self.tips = [self.base,self.base]
        self.comments = []
        self.merge_calls = 0
        self.interrupt = False
        self.bad_tree = False
        self.opt = SimpleNamespace(pr=9,partial=False,approval_ref=None)
        for module in ("delivery","landing","left_open"):
            stack.enter_context(patch(module+".gh", side_effect=self.api))
        stack.enter_context(patch("landing.run", side_effect=self.command))

    def api(self,*args):
        path = args[-1]
        if path == "user":
            return dict(login="worker")
        if path.endswith("/comments?per_page=100"):
            return [self.comments]
        if "POST" in args:
            self.comments.append(dict(id=1,user=dict(login="worker"),body=path.removeprefix("body=")))
            return self.comments[-1]
        if args[:2] == ("pr","view"):
            return dict(self.pr)
        if path == "repos/a/b":
            return {"default_branch":"trunk"}
        if path.endswith("/issues/4"):
            return self.issue
        if path.endswith("/branches/trunk"):
            return {"commit":{"sha":self.tips.pop(0)}}
        if "/git/commits/" in path:
            sha = path.split("/")[-1]
            return dict(tree=dict(sha=git("rev-parse",sha+"^{tree}")),parents=[dict(sha=git("rev-parse",sha+"^"))])
        if "/reviews?" in path:
            return [[]]
        self.fail(args)

    def command(self,*args):
        if args[:3] == ("gh","pr","merge"):
            self.assertEqual(args[-2:], ("--match-head-commit",self.head))
            self.merge_calls += 1
            tree = git("rev-parse", self.base+"^{tree}") if self.bad_tree else self.tree
            sha = git("commit-tree",tree,"-p",self.base,"-m","squash")
            self.pr.update(state="MERGED",mergeCommit=dict(oid=sha))
            if self.interrupt:
                raise OSError("network interrupted after merge")
        elif args[:3] == ("gh","issue","close"):
            self.issue["state"] = "closed"
        else:
            self.fail(args)

    def invoke(self):
        return land(self.area,self.s,self.c,self.opt)

    def final_disposition(self, reason, input_case, *, stage="check2", required=False):
        from delivery import review
        from left_open import review_summary
        from test_delivery import FINDING
        finding = dict(FINDING, stop_reason=reason, stop_run="replay → observed failure" if reason!="none" else "",
                       input_case=input_case, required_outcome=required, criterion_quote="named check" if required else "")
        self.proof.update(look=stage, next="triage", pending={"check2-1":finding})
        self.proof["history"].append(dict(stage=stage, head=self.head, reviewers={}))
        save(self.area/"review.json",self.proof)
        decisions = self.area/"choices"
        save(decisions, {"check2-1":dict(action="remaining", evidence="confirmed on final commit")})
        result = review(self.area,self.s,self.c,self.pr,SimpleNamespace(decisions=decisions))
        self.opt.left_open, counts = review_summary(self.area,9,None)
        self.assertEqual(counts["listed"]["blocker"],1)
        return result

    def test_final_blocker_without_stop_reason_lands(self):
        self.final_disposition("none","other")
        self.assertEqual(self.invoke()["outcome"],"merged")
        self.assertIn("[blocker]",self.comments[-1]["body"])

    def test_unlisted_input_with_wrong_saved_value_lands(self):
        self.final_disposition("binding_rule","unlisted_free_form")
        self.assertEqual(self.invoke()["outcome"],"merged")

    def test_each_recorded_reason_enters_automatic_repair(self):
        from delivery import STOP_REASONS
        for reason in STOP_REASONS[1:]:
            with self.subTest(reason=reason):
                self.assertEqual(self.final_disposition(reason,"other")["next"], "auto_repair")
                with self.assertRaisesRegex(ValueError, "qualifying review"):
                    self.invoke()
                self.assertEqual(self.merge_calls,0)

    def exercise_automatic_repair(self, stage, survives):
        from delivery import review
        from pack import read
        from test_delivery import FINDING, OK
        self.c["review"]["reviewers"] = ["codex", "claude"]
        record = self.final_disposition("none", "other", stage=stage, required=True)
        self.assertEqual(record["next"], "auto_repair")
        key, = record["pending"]
        finding = record["pending"][key]
        self.assertTrue(finding["inferred_stop_reason"])
        self.assertEqual(finding["stop_reason"], "listed_check")
        with self.assertRaisesRegex(ValueError, "qualifying review"):
            self.invoke()
        self.head = self.pr["headRefOid"] = change("repair", "handle listed input")
        self.tree = git("rev-parse","HEAD^{tree}")
        self.pr["body"] = "named check"
        choices = self.area/"choices"
        save(choices,{key:dict(action="fixed", evidence="replayed input", rule="named check", paths=["repair"])})
        args = SimpleNamespace(decisions=choices, checks="replay passed")
        with patch("delivery.gh", return_value={"body":"named check"}), patch("delivery.provider") as provider:
            provider.side_effect = lambda name,*a: OK if name=="claude" else {"error":"unavailable"}
            with self.assertRaisesRegex(ValueError,"Required reviewer unavailable"):
                review(self.area,self.s,self.c,self.pr,args)
            self.assertEqual(read(self.area/"review.json")["next"], "auto_repair")
            provider.reset_mock()
            again = dict(report=dict(verdict="changes_required", findings=[dict(FINDING, basis="unfixed", prior_id=key)]))
            provider.side_effect = lambda name,*a: again if survives and name=="claude" else OK
            checked = review(self.area,self.s,self.c,self.pr,args)
            self.assertEqual(checked["look"], "auto_check")
            self.assertEqual({call.args[0] for call in provider.call_args_list}, {"codex", "claude"})
        if survives:
            save(choices,{key:dict(action="remaining", evidence="input still fails")})
            checked = review(self.area,self.s,self.c,self.pr,args)
            self.assertEqual(checked["next"], "done")
            result = self.invoke()
            self.assertEqual(result["outcome"], "waiting_for_human")
            for reply in ("yes", "fix"):
                self.assertIn("reply: " + reply, result["owner_prompt"])
            self.assertEqual(self.merge_calls, 0)
        else:
            result = self.invoke()
            self.assertEqual(result["outcome"], "merged")
            self.assertEqual(result["reviewed_head"], self.head)
            self.assertEqual(self.merge_calls, 1)

    def test_clean_automatic_repair_after_check2_merges(self):
        self.exercise_automatic_repair("check2", False)

    def test_unfixed_automatic_repair_after_check2_shows_card(self):
        self.exercise_automatic_repair("check2", True)

    def test_clean_automatic_repair_after_landing_check_merges(self):
        self.exercise_automatic_repair("landing_check", False)

    def test_unfixed_automatic_repair_after_landing_check_shows_card(self):
        self.exercise_automatic_repair("landing_check", True)

    def test_local_checks_and_interrupted_merge(self):
        self.interrupt = True
        with self.assertRaises(OSError):
            self.invoke()
        result = self.invoke()
        self.assertEqual(result["outcome"], "merged")
        self.assertEqual(result["tree"], self.tree)
        self.assertTrue(result["checks"]["local"])
        self.assertEqual(self.issue["state"],"closed")
        self.assertEqual(self.invoke(),result)
        self.assertEqual(self.merge_calls,1)

    def test_accepted_blocker_uses_verified_landing_and_survives_interruption(self):
        self.proof["remaining_blockers"] = True
        self.proof["history"].append(dict(stage="disposition", decisions={"B1":{"action":"remaining","evidence":"reproduced"}},
                                           findings={"B1":dict(trigger="open",consequence="lost")}))
        save(self.area/"review.json",self.proof)
        self.assertIn("open → lost",self.invoke()["owner_prompt"])
        self.opt.accept_blockers = self.head
        self.opt.approval_ref = "reply"
        receipt=dict(owner="owner",head=self.head,ref="reply",items={"B1":"open → lost"})
        self.interrupt = True
        with patch("acceptance.verify",return_value=receipt) as verifier:
            with self.assertRaises(OSError):
                self.invoke()
            self.assertEqual(verifier.call_count,2)
        result=self.invoke()
        self.assertEqual(result["outcome"],"merged")
        self.assertEqual(result["acceptance"],receipt)
        self.assertTrue(result["checks"]["local"])
        self.assertIn("Accepted by owner owner",self.comments[0]["body"])

    def test_owner_restart_evidence_and_combined_approval(self):
        from acceptance import APPROVE, OBSERVED
        self.issue["labels"] = [dict(name="human-review")]
        self.c["landing"]["chat_approval"] = True
        check = "Restart and sign in; the bookmark completes a typed nap interaction."
        self.proof["owner_checks"] = {"broad-codex-1":check, "broad-claude-1":check}
        save(self.area/"review.json",self.proof)
        with patch("finish.gh",side_effect=self.api):
            wait = self.invoke()
            self.assertEqual(wait["outcome"],"waiting_for_human")
            self.assertEqual(wait["owner_prompt"].count(check),1)
            self.opt.observation_ref = "reply"
            reply = OBSERVED+" "+APPROVE
            receipt = dict(owner="owner", head=self.head, ref="reply", reply=reply)
            self.pr["body"] = check
            with patch("acceptance.chat_reply",return_value=receipt):
                with self.assertRaisesRegex(ValueError,"PR body"):
                    self.invoke()
                self.pr["body"] = "\n".join([check, reply,"reply"])
                result = self.invoke()
            self.assertEqual(result["head"],self.head)
            self.assertEqual(result["outcome"],"merged")
            self.assertEqual(result["human_approval"]["reply"],reply)

    def test_ordinary_chat_approval_and_github_only_policy(self):
        from acceptance import APPROVE
        self.issue["labels"] = [dict(name="human-review")]
        self.assertNotIn("owner_prompt",self.invoke())
        self.c["landing"]["chat_approval"] = True
        self.assertIn(self.head,self.invoke()["owner_prompt"])
        self.opt.approval_ref = "latest"
        receipt = dict(owner="owner",head=self.head,ref="reply",reply=APPROVE)
        with patch("acceptance.chat_reply",return_value=receipt) as verify:
            result = self.invoke()
            self.assertEqual(verify.call_count,2)
        self.assertEqual(result["human_approval"],receipt)

    def test_stale_review(self):
        save(self.area/"review.json",dict(self.proof, checked_head=self.base))
        with self.assertRaisesRegex(ValueError,"qualifying review"):
            self.invoke()
        self.assertEqual(self.merge_calls,0)

    def test_no_checks(self):
        self.c["checks"]["fast"] = ""
        self.c["landing"]["local_checks"] = []
        with self.assertRaisesRegex(ValueError,"No local checks"):
            self.invoke()

    def test_failed_checks(self):
        self.c["landing"]["local_checks"] = ["exit 2"]
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke()
        self.assertEqual(self.merge_calls,0)
        from pack import read
        receipt = read(self.area/"failed-required-check.json")
        self.assertEqual((receipt["head"], receipt["pr"], receipt["checks"]), (self.head,9,["exit 2"]))

    def test_moved_base(self):
        self.tips[1] = self.head
        with self.assertRaisesRegex(ValueError,"Base moved"):
            self.invoke()
        self.assertEqual(self.merge_calls,0)

    def test_post_merge_race(self):
        self.bad_tree = True
        self.assertEqual(self.invoke()["outcome"], "merged_unverified")
        self.assertEqual(self.merge_calls,1)
        self.assertEqual(self.issue["state"],"closed")

    def test_external_merge_closes_without_claiming_checks(self):
        self.pr.update(state="MERGED", mergeCommit=dict(oid=self.head))
        result = self.invoke()
        self.assertEqual(result["outcome"], "merged_unverified")
        self.assertNotIn("checked_head", result)
        self.assertEqual(self.issue["state"], "closed")
        self.assertEqual(self.invoke(), result)
        self.assertEqual(self.merge_calls, 0)

    def test_waits_for_human(self):
        self.issue["labels"] = [dict(name="human-review")]
        self.assertEqual(self.invoke()["outcome"],"waiting_for_human")
        self.assertEqual(self.merge_calls,0)

    def test_unknown_blockers(self):
        self.issue.pop("issue_dependencies_summary")
        with self.assertRaisesRegex(ValueError,"blockers"):
            self.invoke()

    def test_owner_approval_sources(self):
        self.c["owners"] = ["Owner"]
        review = dict(state="APPROVED",commit_id=self.head,user=dict(login="Owner"))
        for records, ok in [([review], True), ([dict(review,commit_id=self.base)],False),
                            ([review,dict(review,state="DISMISSED")],False)]:
            with patch("landing.gh",return_value=[records]):
                self.assertEqual(approved(self.s,self.c,self.pr,None),ok)
        with patch("landing.gh",return_value=[[]]), patch("landing.Path.home",return_value=self.area):
            verifier = self.area/".config/ticket-workflow/verify-chat-approval"
            verifier.parent.mkdir(parents=True)
            verifier.write_text("#!/bin/sh\n")
            verifier.chmod(0o700)
            import json
            reply = dict(ref="reply",repo="a/b",pr=9,head=self.head,login="owner",approved=True)
            for msg,ok in [(reply,True),(dict(reply,head=self.base),False),(dict(reply,ref="other"),False)]:
                with patch("landing.run",return_value=json.dumps(msg)):
                    self.assertEqual(approved(self.s,self.c,self.pr,"reply"),ok)

    def test_strict_server_policy(self):
        from landing import check_policy
        self.c["landing"]["base"] = "protected"
        for strict in (True, False):
            protection = dict(enforce_admins=dict(enabled=True),
                              required_status_checks=dict(strict=strict,contexts=["test"]))
            with patch("landing.gh",side_effect=[dict(default_branch="trunk"),protection]):
                if strict:
                    check_policy(self.s,self.c)
                else:
                    with self.assertRaisesRegex(ValueError,"strict checks"):
                        check_policy(self.s,self.c)

    def test_configured_ci_requires_the_matching_pair(self):
        self.c["ci"] = dict(workflow="checks.yml", required_checks=["product"])
        run = dict(event="pull_request", head_sha=self.head, run_number=8, run_attempt=1, status="completed", conclusion="success",
                   html_url="ci-run", id=17)
        job = dict(name="product", status="completed", conclusion="success")
        for tested_base in ("other", self.base):
            run["pull_requests"] = [dict(number=9, base=dict(ref="trunk",sha=tested_base), head=dict(sha=self.head))]
            self.tips = [self.base,self.base]
            with patch("finish.gh", side_effect=[dict(workflow_runs=[run]),[dict(jobs=[job])]]):
                if tested_base == self.base:
                    self.assertEqual(self.invoke()["checks"], {"ci":"ci-run"})
                else:
                    with self.assertRaisesRegex(ValueError, "this base"):
                        self.invoke()
                    self.assertEqual(self.merge_calls, 0)

    def test_tracker_resolution_after_merge_only_once(self):
        self.c["landing"]["resolution_comment"] = True
        result = self.invoke()
        self.assertEqual(self.invoke(),result)
        self.assertEqual(len(self.comments),1)
        body = self.comments[0]["body"]
        self.assertIn(result["merged"], body)
        self.assertIn(self.c["landing"]["local_checks"][0], body)
        self.assertNotIn("{'local'", body)

    def test_external_merge_releases_run_for_both_finish_modes(self):
        from delivery import dispatch
        from pack import storage, read
        self.pr.update(state="MERGED", mergeCommit=dict(oid=self.head))
        shared = storage()/"4"
        for mode in ("pr", "land"):
            self.c["finish"] = mode
            state = dict(self.s, worker="worker", worktree=str(Path.cwd()), released=False)
            with self.subTest(mode=mode), patch("delivery.ticket", return_value=(self.area,state,self.c)):
                result = dispatch("finish", ["9", "--issue", "4"])
                self.assertEqual(result["outcome"], "merged_unverified")
                self.assertTrue(read(shared/"run.json")["released"])
                self.assertIsNone(read(shared/"run.json")["worker"])
                self.assertEqual(dispatch("finish", ["9", "--issue", "4"]), result)

    def test_remote_branch_cleanup_preserves_new_work(self):
        from landing import delete_remote_branch
        remote = git("remote", "get-url", "origin")
        git("push", "origin", "HEAD:refs/heads/ticket")
        self.assertIn("retained", delete_remote_branch(remote, "ticket", self.base))
        self.assertEqual(delete_remote_branch(remote, "ticket", self.head), "deleted")
        self.assertEqual(delete_remote_branch(remote, "ticket", self.head), "already absent")

    def test_both_finish_modes_enforce_reviewed_head_and_blocker_handoff(self):
        from finish import finish
        for mode in ("pr", "land"):
            def invoke():
                if mode == "land":
                    return self.invoke()
                return finish(self.area,self.s,self.c,self.pr,self.opt)
            save(self.area/"review.json",dict(self.proof,reviewed_head=self.base))
            with self.assertRaisesRegex(ValueError,"last review"):
                invoke()
            save(self.area/"review.json",dict(self.proof,remaining_blockers=True))
            self.assertEqual(invoke()["outcome"],"waiting_for_human")
            self.assertEqual(self.merge_calls,0)

    def test_external_merge_can_reconcile_acceptance_separately_from_checks(self):
        from acceptance import remaining
        self.proof['history'].append(dict(stage='disposition',decisions={'x':dict(action='remaining',evidence='ran')},
                                          findings={'x':dict(trigger='open',consequence='lost')}))
        detail = remaining(self.proof)['x']['detail']
        self.proof['blocker_acceptance'] = dict(head=self.head,owner='owner',ref='reply',items={'x':detail})
        save(self.area/'review.json', self.proof)
        self.opt.left_open = [detail]
        self.pr.update(state='MERGED',mergeCommit=dict(oid=change('product','different')))
        self.assertNotIn('acceptance',self.invoke())
        self.pr['mergeCommit']['oid'] = self.head
        self.comments.clear()
        result = self.invoke()
        self.assertEqual(result['outcome'],'merged_unverified')
        self.assertEqual(result['acceptance']['ref'],'reply')
        self.assertIn('Accepted by owner',self.comments[0]['body'])
        self.assertIn('Merged, unverified',self.comments[0]['body'])

    def exercise_updated_acceptance(self, kind):
        from acceptance import remaining
        from delivery import assess, review
        from test_delivery import FINDING, OK
        self.proof.update(look="check2", remaining_blockers=True, auto_repair=self.head)
        self.proof["history"].append(dict(stage="disposition", decisions={"B1":dict(action="remaining", evidence="ran")},
                                          findings={"B1":FINDING}))
        save(self.area/"review.json", self.proof)
        original = self.head
        items = {k:v["detail"] for k,v in remaining(self.proof).items()}
        receipt = dict(owner="owner", head=original, ref="reply", items=items)
        git("switch","-q","trunk")
        conflict = kind in {"conflict", "default regression"}
        self.base = change("product" if conflict else "shared", "upstream")
        git("push","-q","origin","trunk")
        git("switch","-q","ticket")
        self.tips = [self.base]*3
        self.opt.accept_blockers = original
        self.opt.approval_ref = "reply"
        with patch("acceptance.verify",return_value=receipt) as verifier:
            with self.assertRaisesRegex(ValueError,"Base moved"):
                self.invoke()
            if conflict:
                with self.assertRaises(subprocess.CalledProcessError):
                    git("merge","--no-ff","trunk")
                Path("product").write_text("candidate")
                git("add","product")
                git("commit","-qm","resolve conflict")
            else:
                git("merge","--no-ff","--no-edit","trunk")
            if kind == "edit":
                change("shared","ticket edit")
            self.head = self.pr["headRefOid"] = git("rev-parse","HEAD")
            self.tree = git("rev-parse","HEAD^{tree}")
            if kind == "edit":
                save(self.area/"failed-required-check.json", dict(pr=9, head=original, checks=["test"]))
            opt = SimpleNamespace(decisions=None, checks="tests passed",
                                  cause="failed-required-check" if kind=="edit" else "conflict-resolution")
            # The conflict resolution must differ from Git's automatic merge tree.
            def reviewer(name, prompt, *args):
                if kind != "default regression":
                    return OK
                self.assertIn(f"Merged default branch {self.base}",prompt)
                def replay(sha):
                    return f"git show {sha}:product → {git('show',sha+':product')}"
                finding = dict(FINDING, basis="regression", trigger="read integrated product",
                               base_run=replay(self.base), head_run=replay(self.head))
                return dict(report=dict(verdict="changes_required",findings=[finding]))
            with patch("delivery.provider",side_effect=reviewer) as provider, patch("delivery.gh",return_value={"body":""}):
                reviewed = review(self.area,self.s,self.c,dict(self.pr,body="changes"),opt)
                stage = reviewed["history"][-1]["stage"]
                self.assertEqual(stage, "carry_forward" if kind=="clean" else "landing_check")
                self.assertEqual(provider.call_count, 0 if kind=="clean" else len(self.c["review"]["reviewers"]))
            if kind == "default regression":
                key, = reviewed["pending"]
                self.assertEqual(reviewed["pending"][key]["level"],"blocker")
                opt.decisions = self.area/"decision"
                # The single-run disposition still takes the D used by this landing finding.
                entry = reviewed["history"][-1]
                replay = dict(action="preexisting", evidence="author reproduced the failure on D",
                              base_run=f"git show {self.base}:product → failed")
                save(opt.decisions,{key:replay})
                self.assertEqual(assess(reviewed["pending"],opt.decisions,self.s,entry)[key], replay)
                save(opt.decisions,{key:dict(action="remaining",evidence="reproduced on integrated head")})
                review(self.area,self.s,self.c,self.pr,opt)
            if kind != "clean":
                self.opt.accept_blockers = self.opt.approval_ref = None
            result = self.invoke()
            verifier.assert_called_once()
            if kind in {"edit", "default regression"}:
                if kind == "default regression":
                    self.assertIn("read integrated product",result["owner_prompt"])
                self.assertEqual(result["outcome"],"waiting_for_human")
                self.assertIn(self.head,result["owner_prompt"])
                self.assertEqual(self.merge_calls,0)
            else:
                self.assertEqual(result["outcome"],"merged")
                self.assertEqual((result["accepted_head"],result["landed_head"]),(original,self.head))
                self.assertEqual(result["acceptance"],receipt)

    def test_acceptance_survives_clean_default_merge(self):
        self.exercise_updated_acceptance("clean")

    def test_acceptance_survives_reviewed_conflict_resolution(self):
        self.exercise_updated_acceptance("conflict")

    def test_ticket_edit_requires_new_acceptance(self):
        self.exercise_updated_acceptance("edit")

    def test_default_branch_regression_requires_new_acceptance(self):
        self.exercise_updated_acceptance("default regression")
