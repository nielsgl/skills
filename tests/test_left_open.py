from unittest import TestCase
from unittest.mock import patch

from test_delivery import fixture
from pack import save
from left_open import review_summary, publish, reconcile_parent


class TrackerTest(TestCase):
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
            self.assertIn("Show elapsed time",result[1])
            self.assertIn("#4",result[1])
            self.assertIn("Current type meets the design",result[0])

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
