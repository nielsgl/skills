import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_config import BASIC
from delivery import repair_diff, review
from pack import ROOT, begin, git, ticket
from types import SimpleNamespace


@contextlib.contextmanager
def fixture():
    old = Path.cwd()
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        repo = root / "project"
        git("init", "--quiet", "--bare", "-b", "trunk", str(root / "remote"))
        git("clone", "--quiet", str(root / "remote"), str(repo))
        os.chdir(repo)
        try:
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            Path(".agents").mkdir()
            Path(".agents/workflow.toml").write_text(BASIC)
            Path("product").write_text("base\n")
            git("add", ".")
            git("commit", "-qm", "base")
            git("push", "-qu", "origin", "trunk")
            yield root
        finally:
            os.chdir(old)


def change(filename, content):
    Path(filename).write_text(content)
    git("add", filename)
    git("commit", "-qm", filename)
    return git("rev-parse", "HEAD")


class PinnedConfigTest(unittest.TestCase):
    def test_published_policy_and_resume(self):
        with fixture(), patch("pack.gh", side_effect=lambda *args: dict(nameWithOwner="a/b", defaultBranchRef=dict(name="trunk"))
                    if args[0] == "repo" else dict(login="me") if args[-1] == "user" else dict(state="open", assignees=[dict(login="me")], labels=[dict(name="ready-for-agent")],
                                                  issue_dependencies_summary=dict(blocked_by=0))):
            base = git("rev-parse", "HEAD")
            change(".agents/workflow.toml", BASIC.replace('["claude"]', '["codex"]'))
            checkout_head = git("rev-parse", "HEAD")
            state = begin(4, "session")
            self.assertNotIn(".git", Path(state["worktree"]).parts)
            self.assertNotEqual(Path(state["worktree"]), Path.cwd())
            self.assertEqual(git("-C",state["worktree"],"rev-parse","HEAD"), base)
            self.assertEqual(git("rev-parse","HEAD"), checkout_head)
            self.assertEqual(git("branch","--show-current"), "trunk")
            self.assertEqual(state["policy"], base)
            self.assertEqual(begin(4, "session"), state)
            with patch("pack.ROOT", Path(state["pack"])):
                self.assertEqual(ticket(4)[2]["review"]["required"], "claude")

            with self.assertRaisesRegex(ValueError, "Already active"):
                begin(4, "other")
            with self.assertRaisesRegex(ValueError, "active attempt"):
                begin(4, "session", fresh=True)
            from pack import save, read, storage
            save(storage()/"4/run.json", dict(state, worker=None, released=True))
            git("-C", state["worktree"], "commit", "--allow-empty", "-qm", "old candidate")
            old = git("-C", state["worktree"], "rev-parse", "HEAD")
            fresh = begin(4, "other", fresh=True)
            self.assertNotEqual(fresh["worktree"], state["worktree"])
            self.assertEqual(git("-C", fresh["worktree"], "rev-parse", "HEAD"), base)
            self.assertEqual(git("rev-parse", state["ticket_branch"]), old)
            self.assertNotEqual(fresh["pack"], state["pack"])
            self.assertEqual(read(Path(state["pack"]).parent/"archived-run.json")["revision"], state["revision"])


class RepairScopeTest(unittest.TestCase):
    def test_conflict_and_upstream(self):
        with fixture():
            git("switch", "-qc", "ticket")
            reviewed = change("product", "candidate\n")
            git("switch", "-q", "trunk")
            change("irrelevant", "unrelated-upstream-only\n")
            change("product", "upstream value\n")
            git("switch", "-q", "ticket")
            change("repair", "repair-only\n")
            with self.assertRaises(subprocess.CalledProcessError):
                git("merge", "trunk")
            Path("product").write_text("manual resolution\n")
            git("add", "product")
            git("commit", "-qm", "resolve")
            scope = repair_diff(reviewed, git("rev-parse", "HEAD"), "trunk")
            self.assertIn("repair-only", scope)
            self.assertIn("manual resolution", scope)
            self.assertNotIn("unrelated-upstream-only", scope)


OK = dict(report=dict(verdict="approve", findings=[]))
FINDING = dict(stop_reason="crash_or_hang", stop_run="run product → hangs", input_case="other", level="blocker", method="ran", trigger_type="normal", basis="new", base_run="", head_run="", owner_check="", evidence="product:1 returns wrong value",
               required_outcome=False, criterion_quote="", irrecoverable_data_loss=False, prior_id="",
               location="product:1", trigger="open", consequence="wrong output")
BUG = dict(report=dict(verdict="changes_required", findings=[FINDING]))


class ReviewSequenceTest(unittest.TestCase):
    def test_optional_timeout_stream_is_saved_only_in_the_failed_attempt(self):
        from pack import config, read
        with fixture() as area:
            git("switch", "-qc", "ticket")
            head = change("product", "candidate")
            c = config(BASIC)
            c["review"].update(required="codex", reviewers=["claude", "codex"])
            state = dict(repo="a/b", issue=4, revision="pack", policy=git("rev-parse","trunk"), branch="trunk")
            timeout = dict(error="timed out", stdout="unique-stream-marker", stderr="partial", output="")
            with patch("delivery.provider",side_effect=lambda name,*a: dict(timeout) if name=="claude" else OK), patch("delivery.gh",return_value={}):
                review(area,state,c,dict(number=8,headRefOid=head,body="claims"),SimpleNamespace(decisions=None))
            attempt, = area.glob("*-failed-*.json")
            self.assertEqual(read(attempt)["claude"]["stdout"], timeout["stdout"])
            for path in [area/"review.json", *area.glob("*-reports.json")]:
                self.assertIn(attempt.name, path.read_text())
                self.assertNotIn(timeout["stdout"], path.read_text())

    def test_scoped_looks_and_dispositions(self):
        from pack import config, save
        from left_open import review_summary
        for case in ("noted", "minor_listed", "minor_fixed", "final_blocker", "unavailable"):
            with self.subTest(case=case), fixture() as area:
                git("switch","-qc","ticket")
                head = change("product","candidate")
                state = dict(repo="a/b",issue=4,revision="pack",policy=git("rev-parse","trunk"),branch="trunk")
                c = config(BASIC)
                c["review"]["reviewers"] = ["claude","codex"]
                opt = SimpleNamespace(decisions=None, checks="tests passed")
                pr = dict(number=8,headRefOid=head,body="claims")
                level = case.split("_")[0] if case.startswith(("noted","minor")) else "blocker"
                report = dict(report=dict(verdict="changes_required" if level=="blocker" else "approve",
                                          findings=[dict(FINDING, level=level, stop_reason="crash_or_hang" if level=="blocker" else "none")]))
                def fake(name,*args):
                    if name=="claude" and case=="unavailable":
                        return {"error":"offline"}
                    if case == "minor_fixed" and name == "claude":
                        # Independent regression at each step, unlike the repeatedly unfixed blocker.
                        return dict(report=dict(report["report"], findings=[dict(FINDING, level=level, stop_reason="none", location=pr["headRefOid"], basis="regression",base_run=head+" open passed",head_run=pr["headRefOid"]+" open failed")]))
                    if case=="final_blocker" and name=="claude":
                        return dict(report=dict(report["report"],findings=[dict(FINDING,basis="unfixed",prior_id="broad-claude-1")]))
                    return report if name=="claude" else OK
                with patch("delivery.provider",side_effect=fake) as provider, patch("delivery.gh",return_value={}):
                    def invoke():
                        return review(area,state,c,pr,opt)
                    if case=="unavailable":
                        with self.assertRaisesRegex(ValueError,"Required reviewer unavailable: claude at broad: offline"):
                            invoke()
                        from pack import read
                        self.assertEqual(read(area/"review-unavailable.json"),dict(pr=8,failures=["claude at broad: offline"]))
                        continue
                    result=invoke()
                    if case=="noted":
                        self.assertEqual(result["next"], "done")
                        self.assertEqual(result["reviewed_head"],head)
                    elif case=="minor_listed":
                        opt.decisions=area/"choices"
                        save(opt.decisions,{next(iter(result["pending"])):dict(action="listed",evidence="larger than a small fix")})
                        self.assertEqual(invoke()["next"],"done")
                    else:
                        opt.decisions=area/"choices"
                        for stage in ("check1","check2"):
                            save(opt.decisions,{next(iter(result["pending"])):dict(action="fixed",evidence="tests passed",rule="valid output",paths=["caller"])})
                            pr["headRefOid"]=change("guide.md",stage)
                            result=invoke()
                            self.assertEqual(result["look"],stage)
                        final_head=pr["headRefOid"]
                        pr["headRefOid"]=change("product","post-check edit")
                        save(opt.decisions,{next(iter(result["pending"])):dict(action="remaining" if level=="blocker" else "listed", evidence="final check")})
                        with self.assertRaisesRegex(ValueError,"final check"):
                            invoke()
                        pr["headRefOid"]=final_head
                        action="remaining" if level=="blocker" else "listed"
                        save(opt.decisions,{next(iter(result["pending"])):dict(action=action,evidence="final check")})
                        result=invoke()
                        self.assertEqual(result["next"], "auto_repair" if level=="blocker" else "done")
                        self.assertEqual(result["reviewed_head"],final_head)
                    prompts=[call.args[1] for call in provider.call_args_list]
                    self.assertEqual(prompts[::2],prompts[1::2])
                    lines,counts=review_summary(area,8,None)
                    self.assertTrue(any(f"[{level}]" in line for line in lines))
                    if case in {"minor_fixed","final_blocker"}:
                        self.assertEqual(counts["fixed"][level],2 if case=="minor_fixed" else 0)
                        self.assertEqual(len(prompts),6)
                    else:
                        self.assertEqual(len(prompts),2)

class LateFixTest(unittest.TestCase):
    def test_qualification_after_change(self):
        from pack import config, save
        for case in ("main", "conflict", "topic", "fix_passes", "failed_check"):
            with self.subTest(case=case), fixture() as area:
                git("switch", "-qc", "ticket")
                reviewed = change("product", "reviewed\n")
                pr = dict(number=8, body="claims", headRefOid=reviewed)
                state = dict(repo="a/b", issue=4, branch="trunk", policy=git("rev-parse", "trunk"), revision="pack")
                c = config(BASIC)
                c["review"]["reviewers"].append("codex")
                args = SimpleNamespace(decisions=None, checks="check passed")
                save(area/"review.json", dict(pr=8, head=reviewed, reviewed_head=reviewed, look="broad", next="done", pending={}))
                if case in ("conflict", "failed_check"):
                    args.cause = "conflict-resolution" if case == "conflict" else "failed-required-check"
                    save(area/"review.json", dict(pr=8, head=reviewed, reviewed_head=reviewed, look="check2", next="done", pending={}))
                if case in ("main", "fix_passes"):
                    save(area/"review.json", dict(pr=8, head=reviewed, reviewed_head=reviewed,
                         look="broad", next="triage", pending={"original":FINDING},
                         history=[dict(stage="broad",head=reviewed,reviewers={"claude":OK})]))
                    args.decisions = str(area/"declined")
                    save(Path(args.decisions), {"original":dict(action="not_confirmed", evidence="traced the caller")})
                if case in ("main", "conflict", "topic"):
                    branch = "trunk"
                    if case == "topic":
                        git("switch", "-qc", "side", "trunk")
                        branch = "side"
                    else:
                        git("switch", "-q", branch)
                    change("upstream", "branch addition")
                    if case == "conflict":
                        change("product", "upstream\n")
                    if branch == "trunk":
                        git("push", "-q", "origin", branch)
                    git("switch", "-q", "ticket")
                    if case == "conflict":
                        with self.assertRaises(subprocess.CalledProcessError):
                            git("merge", branch)
                        change("product", "manual resolution")
                    else:
                        git("merge", "--no-edit", branch)
                else:
                    change("ci", "late change")
                pr["headRefOid"] = git("rev-parse", "HEAD")
                responses = [dict(report=dict(verdict="changes_required",findings=[dict(FINDING,basis="regression",base_run=reviewed+" open passed",head_run=pr["headRefOid"]+" open failed")])), OK] if case.startswith("fix") else [OK, OK]
                with patch("delivery.gh", return_value={}), patch("delivery.provider", side_effect=responses) as runner:
                    def invoke():
                        return review(area, state, c, pr, args)
                    if case == "failed_check":
                        with self.assertRaisesRegex(ValueError, "configured check must have failed"):
                            invoke()
                        runner.assert_not_called()
                        save(area/"failed-required-check.json", dict(pr=8, head=reviewed, checks=["test"]))
                    first = invoke()
                    args.decisions = None
                    self.assertEqual(invoke(), first)
                    if case == "main":
                        self.assertEqual(first["change_size"], "0 files changed")
                        runner.assert_not_called()
                        from finish import qualifying_review
                        self.assertEqual(qualifying_review(area,state,pr)["reviewed_head"],reviewed)
                        self.assertEqual(first["next"], "done")
                    elif case in ("failed_check", "conflict"):
                        self.assertEqual(first["look"], "landing_check")
                        self.assertEqual(first["reviewed_head"],pr["headRefOid"])
                        self.assertIn(args.cause, runner.call_args.args[1])
                        self.assertEqual(runner.call_count, 2)
                        pr["headRefOid"] = change("product","another repair")
                        with self.assertRaisesRegex(ValueError,"final check"):
                            invoke()
                    elif case == "topic":
                        prompt = runner.call_args.args[1]
                        self.assertIn("manual resolution" if case == "conflict" else "branch addition", prompt)
                        self.assertEqual(runner.call_count, 2)
                    else:
                        self.assertEqual(first["look"], "late")
                        key = next(iter(first["pending"]))
                        decisions = area/"choices"
                        save(decisions,{key:dict(action="remaining", evidence="reproduced")})
                        args.decisions=str(decisions)
                        final=invoke()
                        self.assertEqual(final["next"], "auto_repair")
                        self.assertEqual(final["reviewed_head"], pr["headRefOid"])

class TakeoverTest(unittest.TestCase):
    def test_transfer_and_resume_pinned_review(self):
        from pack import save, read, storage
        repo = dict(nameWithOwner="a/b", defaultBranchRef=dict(name="trunk"))
        with fixture(), patch("pack.gh", return_value=repo), patch("pack.claim"), patch("pack.claim_login", return_value="me"), patch("pack.require_ready"):
            with self.assertRaisesRegex(ValueError, "No active claim"):
                begin(4, "new", takeover=True)
            first = begin(4, "old")
            area = storage() / "4"
            save(area / "review.json", dict(next="settle", head="candidate", pending={"item":"fix"}))
            prior = (area / "review.json").read_bytes()
            with self.assertRaisesRegex(ValueError, "no longer owns"):
                begin(4, "new", takeover=True, expected="outdated")
            with patch("pack.git", wraps=git) as commands:
                new = begin(4, "new", takeover=True, expected="old")
                self.assertFalse(any("fetch" in c.args for c in commands.call_args_list))
            self.assertEqual(new["policy"], first["policy"])
            self.assertEqual(new["revision"], first["revision"])
            self.assertEqual(new["worktree"], first["worktree"])
            self.assertEqual([(e["from"], e["to"]) for e in new["takeovers"]], [("old","new")])
            self.assertEqual(begin(4, "new", takeover=True, expected="old"), new)
            self.assertEqual(begin(4, "new"), new)
            with self.assertRaisesRegex(ValueError, "no longer owns"):
                begin(4, "third", takeover=True, expected="old")
            with self.assertRaisesRegex(ValueError, "Already active"):
                begin(4, "old")
            for entry in ["review", "finish"]:
                with self.assertRaises(subprocess.CalledProcessError):
                    subprocess.run([str(Path(first["pack"])/"scripts"/entry),"1","--issue","4"],
                                   capture_output=True, check=True)
            result = subprocess.run([str(ROOT/"scripts/workflow-config"),"release","4","--worker","old"],
                                    capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(read(area/"run.json"), new)
            with patch("pack.ROOT", Path(new["pack"])):
                self.assertEqual(ticket(4)[0], area)
            self.assertEqual(prior, (area/"review.json").read_bytes())
            save(area/"run.json", dict(new, released=True, worker=None))
            with self.assertRaisesRegex(ValueError, "No active claim"):
                begin(4, "third", takeover=True)

class WorktreeTest(unittest.TestCase):
    def test_host_checkout_and_existing_ticket_branch(self):
        from pack import ticket_worktree
        with fixture() as area:
            main = Path.cwd()
            host = area.resolve() / "host"
            git("worktree", "add", "--detach", str(host), "trunk")
            os.chdir(host)
            args = (4, "agent/issue-4", "trunk", False, "agent/issue-")
            self.assertEqual(ticket_worktree(*args), (str(host), False))
            Path("uncommitted").write_text("keep")
            os.chdir(main)
            self.assertEqual(ticket_worktree(*args), (str(host), False))
            self.assertEqual((host/"uncommitted").read_text(), "keep")

    def test_cleanup_protects_files_and_unpushed_commits(self):
        from pack import ticket_worktree
        from delivery import cleanup
        with fixture():
            path, owned = ticket_worktree(4, "agent/issue-4", "trunk", False, "agent/issue-")
            state = dict(worktree=path, ticket_branch="agent/issue-4", branch="trunk", managed=owned)
            head = git("rev-parse", "HEAD")
            untracked = Path(path) / "scratch"
            untracked.touch()
            self.assertIn("retained", cleanup(state, head))
            untracked.unlink()
            git("-C", path, "commit", "--allow-empty", "-qm", "local only")
            self.assertIn("retained", cleanup(state, head))
            self.assertTrue(Path(path).exists())
            self.assertIn("Removed", cleanup(state, git("-C", path, "rev-parse", "HEAD")))
            self.assertFalse(Path(path).exists())
            self.assertFalse(git("branch", "--list", "agent/issue-4"))

    def test_worktree_failure_precedes_assignment(self):
        repo = dict(nameWithOwner="a/b", defaultBranchRef=dict(name="trunk"))
        with fixture(), patch("pack.gh", return_value=repo), patch("pack.claim_login", return_value="me"), patch("pack.require_ready"), patch("pack.claim") as claim:
            with patch("pack.ticket_worktree", side_effect=ValueError("checkout unavailable")):
                with self.assertRaisesRegex(ValueError, "checkout unavailable"):
                    begin(4, "worker")
            claim.assert_not_called()

    def test_refused_claim_restores_only_this_invocations_checkout(self):
        from pack import worktrees, ClaimRefused
        for kind in ("managed", "detached", "named", "existing_branch", "existing_checkout"):
            with self.subTest(kind=kind), fixture() as area:
                repo = dict(nameWithOwner="a/b", defaultBranchRef=dict(name="trunk"))
                issue = dict(assignees=[], labels=[dict(name="ready-for-agent")], state="open",
                             issue_dependencies_summary=dict(blocked_by=0))
                host = area/"host"
                branch = "agent/issue-4"
                if kind in {"detached", "named", "existing_checkout"}:
                    args = ["--detach"] if kind == "detached" else ["-b", branch if kind == "existing_checkout" else "host"]
                    git("worktree", "add", *args, str(host), "trunk")
                    os.chdir(host)
                if kind == "existing_branch":
                    git("branch", branch)
                before = worktrees()
                branches = git("show-ref", "--heads")
                with patch("pack.gh", side_effect=[repo, issue, dict(login="me"), {}, dict(assignees=[dict(login="other")])]):
                    with self.assertRaises(ClaimRefused):
                        begin(4, "worker")
                self.assertEqual(worktrees(), before)
                self.assertEqual(git("show-ref", "--heads"), branches)

    def test_claim_readback_recovers_lost_response(self):
        from pack import claim
        with patch("pack.gh", side_effect=[OSError("response lost"), dict(assignees=[dict(login="me")])]):
            claim("a/b", 4, dict(assignees=[]), "me")

    def test_cleanup_of_ignored_outputs_and_kept_paths(self):
        from pack import config, ticket_worktree
        from delivery import cleanup
        with fixture():
            head = change(".gitignore", "node_modules/\nbuild/\n*.private\n")
            path, owned = ticket_worktree(4, "agent/issue-4", head, False, "agent/issue-")
            checkout = Path(path)
            state = dict(worktree=path, ticket_branch="agent/issue-4", branch="trunk", managed=owned)
            for name in ("node_modules/dependency", "build/binary", "notes/result.private"):
                target = checkout/name
                target.parent.mkdir()
                target.touch()
            for name in ("build", "build/binary", "notes", "notes/result.private"):
                with self.subTest(keep=name):
                    self.assertIn(repr(name), cleanup(state, head, [name]))
                    self.assertTrue(checkout.exists())
            self.assertIn("host", cleanup(dict(state, managed=False), head))
            scratch = checkout/"scratch"
            scratch.touch()
            options = config(BASIC + '\n[landing]\nkeep = ["build/missing"]')
            retained = cleanup(state, head, options["landing"]["keep"])
            self.assertIn("scratch", retained)
            self.assertNotIn("build/missing", retained)
            scratch.unlink()
            (checkout/"product").write_text("local edits")
            self.assertIn("product", cleanup(state, head))
            git("-C", path, "restore", "product")
            self.assertEqual(config(BASIC)["landing"]["keep"], [])
            self.assertIn("Removed", cleanup(state, head))
            self.assertFalse(checkout.exists())

class OwnerRepairTest(unittest.TestCase):
    def test_one_authorized_repair_needs_all_configured_reports(self):
        for names in (["claude"], ["codex", "claude"]):
            with self.subTest(reviewers=names):
                self.check_owner_repair(names)

    def check_owner_repair(self, names):
        from delivery import dispatch
        from pack import config, save, read
        from finish import qualifying_review
        from acceptance import REPAIR
        with fixture() as area:
            git("switch","-qc","ticket")
            head = change("product","candidate")
            state = dict(repo="a/b",issue=4,revision="pack",policy=git("rev-parse","trunk"),
                         branch="trunk", worktree=str(Path.cwd()))
            c = config(BASIC)
            c["review"]["reviewers"] = names
            c["finish"] = "land"
            pr = dict(number=8,headRefOid=head,body="claims",url="url")
            history = [dict(stage="broad", head=state["policy"], reviewers={}), dict(stage="check2", head=head, reviewers={}),
                       dict(stage="disposition",head=head, findings={"x":FINDING},
                            decisions={"x":dict(action="remaining", evidence="reproduced")})]
            save(area/"review.json",dict(state,pr=8,head=head,reviewed_head=head,checked_head=head,
                                         next="done",look="check2",history=history,remaining_blockers=True))
            args = ["8","--issue","4","--authorize-repair",head,"--approval-ref","latest"]
            with patch("delivery.storage",return_value=area), patch("delivery.ticket",return_value=(area,state,c)), patch(
                "delivery.pr_info",return_value=pr), patch("acceptance.chat_reply",return_value={"reply":REPAIR}) as reply:
                dispatch("review",args)
                self.assertEqual(reply.call_args.args[-2], {REPAIR})
                with self.assertRaises(ValueError):
                    dispatch("review",args)
            with self.assertRaises(ValueError):
                qualifying_review(area,state,pr)
            pr["headRefOid"] = change("product","repaired")
            decisions = area/"repair.json"
            save(decisions, {"x":dict(action="fixed",rule="rule",paths=["product"],evidence="ran")})
            opt = SimpleNamespace(decisions=decisions,checks="passed")
            with patch("delivery.gh",return_value={"body":""}), patch("delivery.provider",side_effect=lambda n,*a: OK if len(names) > 1 and n==c["review"]["required"] else {"error":"offline"}):
                with self.assertRaisesRegex(ValueError,"every configured reviewer|Required reviewer unavailable"):
                    review(area,state,c,pr,opt)
            attempt, = area.glob("owner_check-*-failed-*.json")
            failed = read(attempt)
            with patch("delivery.gh",return_value={"body":""}), patch("delivery.provider",return_value=OK) as providers:
                result = review(area,state,c,pr,opt)
                self.assertEqual(set(x.args[0] for x in providers.call_args_list), set(names))
                self.assertTrue(any("error" in entry for entry in failed.values()))
                self.assertEqual(read(attempt), failed)
                self.assertEqual(qualifying_review(area,state,pr)["look"],"owner_check")
                self.assertFalse(result["remaining_blockers"])
                pr["headRefOid"] = change("product","unreviewed")
                with self.assertRaises(ValueError):
                    review(area,state,c,pr,SimpleNamespace(decisions=None,checks="passed"))

class FixedReferenceTest(unittest.TestCase):
    def test_repairs_use_broad_head_and_remember_fixed_inputs(self):
        from pack import config, save
        from left_open import review_summary
        for stage in ("check1", "check2", "owner_check"):
            with self.subTest(stage=stage), fixture() as area:
                git("switch", "-qc", "ticket")
                broad = change("product", "broad")
                previous = broad if stage == "check1" else change("product", "intermediate")
                merged_default = git("rev-parse","trunk")
                if stage == "check2":
                    git("switch","-q","trunk")
                    merged_default = change("shared","supported")
                    upstream_tip = change("later","outside the candidate")
                    git("push","-q","origin","trunk")
                    git("switch","-q","ticket")
                    git("merge","--no-ff","--no-edit",merged_default)
                head = change("product", "repair")
                first = dict(FINDING, trigger="first input")
                second = dict(FINDING, trigger="second input", level="minor")
                fix = dict(action="fixed", evidence="ran", rule="valid response", paths=["product"])
                history = [dict(stage="broad", head=broad, reviewers={})]
                if stage != "check1":
                    history.extend([dict(stage="disposition", findings={"first":first}, decisions={"first":fix}),
                                    dict(stage="check1", base=broad, head=previous, reviewers={})])
                save(area/"review.json",dict(pr=1, head=previous, history=history,
                     look={"check1":"broad","check2":"check1","owner_check":"check2"}[stage],
                     next="owner_repair" if stage=="owner_check" else "triage", pending={"second":second}))
                save(area/"fix", {"second":fix})
                def reviewer(name, prompt, *args):
                    self.assertIn(f"Diff base {previous}. Ticket regression reference (T) {broad}. Head {head}",prompt)
                    findings = [dict(FINDING, trigger="regression", basis="regression",
                                     base_run=f"{broad} run → ok", head_run=f"{head} run → broken")]
                    self.assertIn(f"Merged default branch {merged_default}", prompt)
                    if stage == "check2":
                        findings.extend(dict(FINDING,trigger=label,basis="regression",
                                             base_run=f"{sha} run → ok",head_run=f"{head} run → broken")
                                        for label,sha in (("default regression",merged_default),("unmerged tip",upstream_tip)))
                    findings.append(dict(second,basis="unfixed",prior_id="second"))
                    if stage != "check1":
                        self.assertIn('"first": "first input"', prompt)
                        findings += [dict(FINDING,trigger="temporary behavior",basis="regression",
                                          base_run=f"{previous} run → ok", head_run=f"{head} run → broken"),
                                     dict(first,basis="unfixed",prior_id="first")]
                    return dict(report=dict(verdict="changes_required",findings=findings))
                c = config(BASIC)
                state = dict(issue=2, repo="a/b", revision="pack", policy=broad, branch="trunk")
                opt = SimpleNamespace(decisions=area/"fix", checks="tests passed")
                pr = dict(number=1,headRefOid=head,body="")
                with patch("delivery.provider",side_effect=reviewer), patch("delivery.gh",return_value={"body":""}):
                    result = review(area,state,c,pr,opt)
                self.assertEqual(result["pending"]["second"]["level"], "minor")
                key = next(k for k,f in result["pending"].items() if f["trigger"]=="regression")
                self.assertEqual(result["pending"][key]["level"],"blocker")
                if stage=="check1":
                    continue
                self.assertEqual(result["pending"]["first"]["level"],"blocker")
                lines, counts = review_summary(area,1,None)
                self.assertEqual(counts["scope_lowered_blockers"],{"claude":2 if stage=="check2" else 1})
                self.assertTrue(any("temporary behavior" in line for line in lines))
                if stage == "check2":
                    self.assertTrue(any("unmerged tip" in line for line in lines))
                dispositions = {"first":dict(action="remaining", evidence="reproduced"),
                                "second":dict(action="listed", evidence="small effect")}
                if stage == "check2":
                    upstream_key = next(k for k,f in result["pending"].items() if f["trigger"]=="default regression")
                    self.assertEqual(result["pending"][upstream_key]["level"],"blocker")
                    dispositions[key] = dict(action="remaining", evidence="reproduced")
                    dispositions[upstream_key] = dict(action="preexisting", evidence="same failure",base_run=f"{broad} run → broken")
                    save(opt.decisions, dispositions)
                    with self.assertRaisesRegex(ValueError,"base run"):
                        review(area,state,c,pr,opt)
                    dispositions[upstream_key]["base_run"] = f"{merged_default} run → broken"
                for reference in (previous,broad):
                    dispositions[key] = dict(action="preexisting", evidence="same failure",base_run=f"{reference} run → broken")
                    save(opt.decisions, dispositions)
                    if reference == previous:
                        with self.assertRaisesRegex(ValueError,"base run"):
                            review(area,state,c,pr,opt)
                    else:
                        self.assertEqual(review(area,state,c,pr,opt)["next"], "auto_repair" if stage=="check2" else "done")

    def test_check2_default_branch_evidence_and_preexisting_routes(self):
        from pack import config, save
        from left_open import review_summary
        cases = [
            # E, T, D, head, default advanced, eligible for two-run disposition
            ("absent", "absent", "right", "wrong", True, False),
            ("old", "old", "new", "old", True, False),
            ("right", "right", "right", "wrong", True, False),
            ("right", "wrong", "right", "wrong", True, True),
            ("right", "wrong", "right", "wrong", False, False),
        ]
        for e, t, d, h, advanced, eligible in cases:
            with self.subTest(case=(e,t,d,h,advanced)), fixture() as area:
                earlier = change("product", e)
                git("push","-q","origin","trunk")
                git("switch","-qc","ticket")
                change("feature","new")
                ticket = git("rev-parse","HEAD") if t==e else change("product",t)
                previous = change("product","intermediate")
                merged = earlier
                if advanced:
                    git("switch","-q","trunk")
                    merged = change("other","arrived") if e==d else change("product",d)
                    git("push","-q","origin","trunk")
                    git("switch","-q","ticket")
                    git("merge","--no-ff","-s","ours","--no-edit","trunk")
                head = change("product",h)
                history = [dict(stage="broad", head=ticket, reviewers={}),
                           dict(stage="check1", base=ticket, head=previous, reviewers={})]
                save(area/"review.json",dict(pr=1,head=previous,history=history,look="check1",
                                             next="triage",pending={"prior":FINDING}))
                opt = SimpleNamespace(decisions=area/"decision",checks="passed")
                save(opt.decisions,{"prior":dict(action="fixed",rule="rule",paths=["product"],evidence="ran")})
                state = dict(issue=2,repo="a/b",revision="pack",policy=earlier,branch="trunk")
                c = config(BASIC)
                pr = dict(number=1,headRefOid=head,body="")
                def replay(sha):
                    return f"git show {sha}:product → {git('show',sha+':product')}"
                report = dict(verdict="changes_required",findings=[dict(FINDING, basis="regression",
                              base_run=replay(merged),head_run=replay(head))])
                with patch("delivery.provider",return_value=dict(report=report)) as provider, patch("delivery.gh",return_value={"body":""}):
                    result = review(area,state,c,pr,opt)
                self.assertIn(f"Earlier default branch {earlier}",provider.call_args.args[1])
                entry = next(s for s in result["history"] if s["stage"]=="check2")
                self.assertEqual((entry["earlier_default"],entry["merged_default"]), (earlier,merged))
                if not advanced:
                    self.assertFalse(result["pending"])
                    self.assertEqual(review_summary(area,1,None)[1]["scope_lowered_blockers"],{"claude":1})
                    continue
                key, = result["pending"]
                self.assertEqual(result["pending"][key]["level"],"blocker")
                pair = dict(ticket_run=replay(ticket),earlier_default_run=replay(earlier))
                for fields in ({"ticket_run":pair["ticket_run"]},{"earlier_default_run":pair["earlier_default_run"]},pair):
                    save(opt.decisions,{key:dict(action="preexisting",evidence="compared results",**fields)})
                    if eligible and fields==pair:
                        self.assertEqual(review(area,state,c,pr,opt)["next"],"done")
                        lines,counts = review_summary(area,1,None)
                        self.assertEqual(counts["listed"]["noted"],1)
                        self.assertTrue(all(run in lines[0] for run in pair.values()))
                    else:
                        with self.assertRaisesRegex(ValueError,"both replays"):
                            review(area,state,c,pr,opt)
