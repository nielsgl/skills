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


OK = dict(report=dict(verdict="approve", must_fix=[], should_fix=["optional"]))
BUG = dict(report=dict(verdict="changes_required", must_fix=[
    dict(required_outcome=False, location="product", trigger="open", consequence="wrong output")], should_fix=[]))


class ReviewSequenceTest(unittest.TestCase):
    def test_paths(self):
        for case in ("clean", "dismissed", "excluded", "repair", "normal", "mechanism", "docs", "unavailable"):
            with self.subTest(case=case), fixture() as area:
                self.exercise(case, area)

    def exercise(self, case, area):
        git("switch", "-qc", "ticket")
        change("guide.md", "Original prose")
        first = change("product", "candidate")
        s = dict(repo="a/b", issue=4, branch="trunk", policy=git("rev-parse", "trunk"), revision="pack")
        from pack import config
        c = config(BASIC)
        args = SimpleNamespace(decisions=None, mechanism=None, checks="check passed")
        pr = dict(number=8, headRefOid=first, body="claims")
        reports = {"clean":[OK], "dismissed":[BUG], "repair":[BUG, OK],
                   "normal":[BUG, BUG], "docs":[BUG], "mechanism":[BUG, BUG, BUG], "excluded":[BUG],
                   "unavailable":[{"error":"timeout"}]}[case]
        with patch("delivery.gh", return_value={}), patch("delivery.provider", side_effect=reports) as provider:
            invoke = lambda: review(area, s, c, pr, args)
            if case == "unavailable":
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    invoke()
                self.assertFalse((area / "review.json").exists())
                return
            result = invoke()
            decisions = area / "choices"
            while result["next"] in {"after_broad", "after_repair", "settle"}:
                stage = result["next"]
                action = "not_confirmed" if case == "dismissed" else "fixed"
                if case == "excluded":
                    action = "out_of_scope"
                if action == "fixed":
                    pr["headRefOid"] = change("guide.md" if case == "docs" else stage, "repair")
                choices = {k:dict(action=action, evidence="verified code path", rule="valid state", paths=["restore: revalidates"], exclusion="ticket 5") for k in result["pending"]}
                decisions.write_text(json.dumps(choices))
                args.decisions = str(decisions)
                args.mechanism = "new storage" if case == "mechanism" and stage == "after_repair" else None
                pr["body"] = "new storage"
                result = invoke()
            self.assertEqual(result["next"], "done")
            self.assertEqual(provider.call_count, len(reports))
            self.assertEqual(invoke(), result)
            self.assertEqual(result["checked_head"], pr["headRefOid"])
            if case in {"normal","mechanism","docs"}:
                self.assertNotEqual(result["reviewed_head"], result["checked_head"])
                self.assertIn("file changed", result["change_size"])

class LateFixTest(unittest.TestCase):
    def test_qualification_after_change(self):
        from pack import config, save
        for case in ("main", "conflict", "topic", "fix_passes"):
            with self.subTest(case=case), fixture() as area:
                git("switch", "-qc", "ticket")
                reviewed = change("product", "reviewed\n")
                pr = dict(number=8, body="claims", headRefOid=reviewed)
                state = dict(repo="a/b", issue=4, branch="trunk", policy=git("rev-parse", "trunk"), revision="pack")
                c = config(BASIC)
                c["review"]["reviewers"].append("codex")
                args = SimpleNamespace(decisions=None, mechanism=None, checks="check passed")
                save(area/"review.json", dict(pr=8, head=reviewed, next="done", pending={}))
                if case in ("main", "fix_passes"):
                    save(area/"review.json", dict(pr=8, head=reviewed, reviewed_head=reviewed,
                         next="after_broad", pending={"original":BUG["report"]["must_fix"][0]}))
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
                responses = [BUG] if case.startswith("fix") else [OK]
                with patch("delivery.gh", return_value={}), patch("delivery.provider", side_effect=responses) as runner:
                    def invoke():
                        return review(area, state, c, pr, args)
                    first = invoke()
                    args.decisions = None
                    self.assertEqual(invoke(), first)
                    if case == "main":
                        self.assertEqual(first["change_size"], "0 files changed")
                        runner.assert_not_called()
                        self.assertEqual(first["next"], "done")
                    elif case in ("topic", "conflict"):
                        prompt = runner.call_args.args[1]
                        self.assertIn("manual resolution" if case == "conflict" else "branch addition", prompt)
                        self.assertEqual(runner.call_count, 1)
                    else:
                        self.assertEqual(first["next"], "settle")
                        decisions = area/"choices"
                        decisions.write_text(json.dumps({"claude-1":dict(action="fixed", evidence="regression check", rule="valid state", paths=["caller passes"])}))
                        args.decisions = str(decisions)
                        pr["headRefOid"] = change("ci", "corrected")
                        final = invoke()
                        self.assertEqual([call.args[0] for call in runner.call_args_list], ["claude"])
                        self.assertEqual(final["next"], "done")
                        self.assertEqual(final["checked_head"], pr["headRefOid"])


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
