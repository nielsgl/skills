from unittest import TestCase
from unittest.mock import patch

from test_delivery import fixture
from pack import save
from left_open import review_summary, publish, reconcile_parent


class TrackerTest(TestCase):
    def test_aborted_stage_is_visible_without_a_resolution_comment(self):
        with fixture() as area, patch("left_open.storage",return_value=area), patch("left_open.managed_comments",return_value=[]), patch("left_open.gh",return_value={"login":"owner"}), patch("left_open.comments",return_value=[]), patch("left_open.upsert"):
            save(area/"4/run.json", {"pack":str(area/"4/pack")})
            save(area/"4/review-unavailable.json",dict(pr=9,failures=["claude at broad: offline"]))
            rows = reconcile_parent("a/b",1,["4"])
            self.assertIn("[review unavailable] claude at broad: offline",rows[0])

    def test_resolution_reports_each_observed_identity_once(self):
        with fixture() as area, patch("left_open.managed_comment", return_value=None), patch("left_open.upsert") as update:
            history = [dict(stage="broad", reviewers={
                "codex": dict(observed_models=["model-a"], observed_effort="medium", report={}),
                "claude": dict(observed_models=["model-b"], settings={"effort":"high"}, error="timed out")})]
            save(area/"review.json", dict(pr=17, history=history * 2))
            publish(dict(repo="a/b", issue=4, pack=str(area/"pack")), None, 17, "url", [], "Merged")
            self.assertEqual(update.call_args.args[-1].splitlines()[-1],
                             "Reviewers: claude: model-b (effort high requested); codex: model-a (effort medium)")

    def test_worker_and_review_items_survive_a_retry(self):
        with fixture() as area:
            decisions = {"r-1":dict(action="out_of_scope", evidence="Sound belongs to alerts",
                           covering_issue=4, covering_criterion="Play an alert")}
            finding = dict(trigger="Timer expires", consequence="No sound", criterion_quote="Show elapsed time")
            save(area/"review.json",dict(pr=17,history=[dict(stage="disposition",decisions=decisions,findings={"r-1":finding})]))
            save(area/"suggestions", [dict(suggestion="Add another font",reason="Current type meets the design")])
            result, counts = review_summary(area,17,area/"suggestions")
            self.assertEqual(counts["listed"], {"blocker":1,"minor":0,"noted":1})
            self.assertEqual(review_summary(area,17,None), (result, counts))
            self.assertEqual(len(result),2)
            self.assertIn("Show elapsed time",result[0])
            self.assertIn("#4",result[0])
            self.assertIn("Current type meets the design",result[1])

    def test_later_review_supersedes_a_listed_finding_by_id(self):
        from types import SimpleNamespace
        from pack import config, git
        from delivery import review
        from test_config import BASIC
        from test_delivery import FINDING, OK, change
        from left_open import compact_rows
        for outcome in ("clean", "unfixed", "traced", "unavailable"):
            with self.subTest(outcome=outcome), fixture() as area:
                git("switch", "-qc", "ticket")
                before = change("product", "broken")
                finding_id = "late-codex-1"
                finding = dict(FINDING, stop_reason="none")
                history = [dict(stage="broad", head=before, reviewers={}),
                           dict(stage="disposition", findings={finding_id:finding},
                                decisions={finding_id:dict(action="listed", evidence="previously confirmed")})]
                save(area/"review.json", dict(pr=17, head=before, look="late", next="done", history=history))
                head = change("product", "corrected")
                save(area/"failed-required-check.json", dict(pr=17, head=before, checks=["test"]))
                fix = dict(action="fixed", evidence="replayed input on the repaired commit", rule="preserve input", paths=["product"])
                save(area/"resolved", {finding_id:fix})
                opt = SimpleNamespace(decisions=None, resolved=area/"resolved", checks="passed", cause="failed-required-check")
                c = config(BASIC)
                c["review"]["reviewers"] = ["claude", "codex"]
                state = dict(repo="a/b", issue=4, branch="trunk", revision="pack", policy=before)
                pr = dict(number=17, headRefOid=head, body="")
                def report(name, prompt, *args):
                    self.assertIn(finding_id, prompt)
                    self.assertIn(fix["evidence"], prompt)
                    if name == "codex" and outcome == "unavailable":
                        return {"error":"offline"}
                    if name == "claude" and outcome in {"unfixed", "traced"}:
                        method = "traced" if outcome == "traced" else "ran"
                        return dict(report=dict(verdict="changes_required", findings=[
                            dict(finding, method=method, basis="unfixed", prior_id=finding_id)]))
                    return OK
                with patch("delivery.provider",side_effect=report), patch("delivery.gh",return_value={"body":""}):
                    if outcome == "unavailable":
                        with self.assertRaisesRegex(ValueError, "reviewer unavailable"):
                            review(area,state,c,pr,opt)
                    else:
                        checked = review(area,state,c,pr,opt)
                        self.assertEqual(finding_id in checked["pending"], outcome == "unfixed")
                lines, counts = review_summary(area,17,None)
                self.assertEqual(counts["fixed"]["blocker"], int(outcome == "clean"))
                self.assertEqual(counts["listed"]["blocker"], int(outcome != "clean"))
                self.assertEqual(bool(list(compact_rows("a/b",4,17,{"id":8},lines))), outcome != "clean")

    def test_rollup_is_short_prioritized_and_links_to_resolution(self):
        from left_open import compact_rows, write_rollup
        lines = ["[noted] (reviewer: blocker) " + "extra words " * 120,
                 "Accepted by owner me at sha (reply) — B1: [blocker] Broken feature — evidence"]
        rows = list(compact_rows("a/b", 3, 10, {"id": 55}, lines))
        with patch("left_open.upsert"):
            result = write_rollup("a/b",1,None,rows)
        self.assertIn("[blocker] accepted by owner",result[0])
        self.assertIn("(reviewer: blocker)",result[1])
        self.assertTrue(all("#issuecomment-55" in row and len(row)<320 for row in result))

    def test_concurrent_sources_rebuild_one_parent_comment(self):
        rows = {}
        def api(*args):
            if args[-1]=="user":
                return dict(login="owner")
            if "--paginate" in args:
                key = args[-1].split("/")[-2]
                return [[c for c in rows.values() if c["issue"]==key]]
            body = args[-1].removeprefix("body=")
            if "POST" in args:
                key = len(rows)+1
                issue=args[3].split("/")[-2]
                rows[key]=dict(issue=issue,id=key,body=body,user=dict(login="owner"))
                return rows[key]
            else:
                rows[int(args[3].split("/")[-1])]["body"]=body
                return rows[int(args[3].split("/")[-1])]
        with fixture(),patch("left_open.gh",side_effect=api):
            for issue, text in [(3,"Suggestion — deferred to #4"),(4,"Merged, unverified — tree mismatch")]:
                for _ in range(2):
                    publish(dict(repo="a/b",issue=issue),"https://api.github.com/repos/a/b/issues/1",
                            issue+10,f"https://github.com/a/b/pull/{issue+10}",[text], "Merged")
            self.assertEqual(len(rows),3)
            parent = next(c for c in rows.values() if c["issue"]=="1")
            parent["body"] = parent["body"].splitlines()[0]
            rebuilt = reconcile_parent("a/b",1,["3","4"])
            self.assertEqual(len(rebuilt),2)
            self.assertTrue(all(x in parent["body"] for x in rebuilt))
            publish(dict(repo="a/b",issue=3),"https://api.github.com/repos/a/b/issues/1",13,
                    "https://github.com/a/b/pull/13",[])
            self.assertEqual(len(reconcile_parent("a/b",1,["3","4"])),1)
            publish(dict(repo="a/b",issue=8),None,18,"pr",["Skipped extra color — outside design"])
            self.assertIn("outside design",rows[4]["body"])

    def test_closeout_proposes_one_next_step_across_tickets(self):
        from left_open import compact_rows, write_rollup
        rows = [next(compact_rows("a/b",n,10+n,{"id":n},["[blocker] parse failed <!-- finding check2-1 -->"])) for n in (3,4)]
        group = dict(cause="Parser drops literal text", ids=["#3/check2-1","#4/check2-1"], action="draft",
                     next_step="Preserve literal text. Replay both inputs and compare the stored value.")
        with patch("left_open.upsert") as update:
            write_rollup("a/b",1,None,rows,[group])
            body = update.call_args.args[-1]
            self.assertLess(body.index(group["cause"]),body.index("### Left open"))
            with self.assertRaises(ValueError):
                write_rollup("a/b",1,None,rows,[dict(group,ids=["#3/check2-1"])])
            with self.assertRaises(ValueError):
                write_rollup("a/b",1,None,rows,[group,group])

    def test_proposal_requires_blockers_and_minors_and_allows_notes(self):
        from left_open import compact_rows, proposal_ids, write_rollup
        rows = list(compact_rows("a/b", 3, 10, {"id": 55}, [
            f"[{level}] finding <!-- finding {level}-1 -->" for level in ("blocker", "minor", "noted")]))
        required = ["#3/blocker-1", "#3/minor-1"]
        self.assertEqual(proposal_ids(rows), set(required))
        self.assertEqual(proposal_ids(rows[-1:]), set())
        with patch("left_open.upsert"):
            for ids in (required, required + ["#3/noted-1"], required[:1], required + ["#3/unknown"]):
                group = dict(cause="Shared cause", ids=ids, action="leave", next_step="Monitor")
                if ids in (required, required + ["#3/noted-1"]):
                    write_rollup("a/b", 1, None, rows, [group])
                else:
                    with self.assertRaises(ValueError):
                        write_rollup("a/b", 1, None, rows, [group])

    def test_author_base_replay_lists_and_counts_lowered_blockers(self):
        from types import SimpleNamespace
        from delivery import review, combine_reports
        from pack import read
        from test_delivery import FINDING
        with fixture() as area:
            base, head = "a"*40, "b"*40
            f = dict(FINDING, basis="regression", trigger="Open. Add. Save.")
            lowered = dict(f, basis="new", level="noted", original_basis="regression",
                           original_level="blocker", scope_lowered=True, trigger="Close")
            reports = {"codex":{"report":{"findings":[f]}}, "claude":{"report":{"findings":[lowered]}}}
            items = combine_reports("check1", reports, {})
            old = dict(pr=17, head=head, reviewed_head=head, look="check1", next="triage",
                       pending={"check1-codex-1":items["check1-codex-1"]},
                       history=[dict(stage="check1", head=head, base=base, reviewers=reports),
                                dict(stage="disposition", findings={"n":lowered}, decisions={"n":dict(action="listed",evidence="outside scope")})])
            save(area/"review.json",old)
            decision = dict(action="preexisting", base_run=f"{base} cart open add save → empty",
                            evidence="The base and candidate both empty the cart.")
            save(area/"decision",{"check1-codex-1":decision})
            result = review(area,dict(repo="a/b",issue=2,revision="pack",policy=base),{},
                            dict(number=17,headRefOid=head),SimpleNamespace(decisions=area/"decision"))
            self.assertEqual(result["next"], "done")
            history = read(area/"review.json")["history"]
            self.assertEqual(history[0]["reviewers"]["codex"]["report"]["findings"][0]["basis"], "regression")
            self.assertEqual(history[-1]["findings"]["check1-codex-1"]["basis"], "new")
            save(area/"extra",[dict(suggestion="Minor cleanup",reason="optional")])
            lines,counts = review_summary(area,17,area/"extra")
            self.assertEqual(counts["scope_lowered_blockers"],{"codex":1,"claude":1})
            self.assertEqual(counts["listed"]["noted"],3)
            self.assertTrue(all("(scope-lowered reviewer blocker)" in s for s in lines[:2]))
            self.assertIn(decision["base_run"]," ".join(lines))
            from left_open import compact_rows, write_rollup
            rows = list(compact_rows("a/b",2,17,{"id":55},lines))
            with patch("left_open.upsert") as update:
                parent = write_rollup("a/b",1,None,rows)
            visible, folded = update.call_args.args[-1].split("<details>")
            self.assertIn("scope-lowered reviewer blocker", visible)
            self.assertNotIn("scope-lowered reviewer blocker", folded)
            self.assertTrue(all("scope-lowered reviewer blocker" in row for row in parent[:2]))

    def test_repeated_trigger_is_one_row_and_notes_fold_by_ticket(self):
        from left_open import compact_rows, write_rollup
        lines = ["[noted] Review concern: Say yes → shows help — evidence",
                 "[minor] Review concern: Say YES → asks twice — evidence",
                 "[noted] Review concern: Say no → shows help — evidence"]
        rows = list(compact_rows("a/b", 3, 10, {"id": 55}, lines))
        self.assertEqual(len(rows), 2)
        self.assertIn("[minor]", rows[0])
        self.assertIn("Details 1, 2", rows[0])
        with patch("left_open.upsert") as update:
            write_rollup("a/b", 1, None, rows)
        body = update.call_args.args[-1]
        self.assertEqual(body.count("<details>"), 1)
        self.assertLess(body.index("[minor]"),body.index("<details>"))
        self.assertLess(body.index("<details>"),body.index("[noted]"))

    def test_missing_reviewer_is_visible_in_closeout_and_parent(self):
        from left_open import compact_rows, write_rollup
        with fixture() as area:
            save(area/"review.json",dict(pr=17,history=[dict(stage="broad",reviewers={
                "codex":{"report":{"findings":[]}}, "claude":{"error":"timed out after 600 seconds"}})]))
            lines,counts = review_summary(area,17,None)
            self.assertEqual(counts["reviewer_failures"],["claude at broad: timed out after 600 seconds"])
            self.assertFalse(any(counts["listed"].values()))
            rows = compact_rows("a/b",2,17,{"id":55},lines)
            with patch("left_open.upsert") as update:
                write_rollup("a/b",1,None,rows)
            body = update.call_args.args[-1]
            self.assertIn("[review unavailable] claude at broad: timed out after 600 seconds",body)
            self.assertNotIn("<details>",body)
