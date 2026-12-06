import unittest
import test_config
from delivery import assess, legacy_approval, validate
class ReviewTest(unittest.TestCase):
    def test_verdict(self):
        valid = dict(verdict="approve", verification_limits=["Browser unavailable"], findings=[])
        self.assertEqual(validate(valid)["verdict"], "approve")
        self.assertEqual(validate(valid)["verification_limits"], ["Browser unavailable"])
        self.assertEqual(validate(valid)["findings"], [])
        self.assertEqual(validate(dict(valid,verdict="changes_required"))["verdict"],"approve")
        for value in ("LGTM", dict(valid, findings=[{}])):
            with self.assertRaises(ValueError):
                validate(value)
    def test_final_gate_uses_observed_effect_and_exact_input(self):
        from delivery import stops_merge, STOP_REASONS
        from test_delivery import FINDING
        for reason in STOP_REASONS:
            finding = dict(FINDING, level="minor", required_outcome=True, stop_reason=reason,
                           stop_run="run the check → observed result",input_case="unlisted_free_form")
            self.assertEqual(stops_merge(finding),reason in {"data_destroyed","data_exposed","crash_or_hang"})
            self.assertFalse(stops_merge(dict(finding,trigger_type="forced")))
            self.assertFalse(stops_merge(dict(finding,stop_run="")))
            report = validate(dict(verdict="approve",findings=[dict(finding,criterion_quote="named example")],verification_limits=[]))
            self.assertFalse(report["findings"][0]["required_outcome"])

    def test_traced_stops_and_forced_irrecoverable_loss(self):
        from delivery import stops_merge
        from test_delivery import FINDING
        for reason in ("binding_rule", "missing_evidence", "data_destroyed"):
            self.assertTrue(stops_merge(dict(FINDING, method="traced", stop_reason=reason)))
        forced = dict(FINDING, method="traced", trigger_type="forced", stop_reason="data_destroyed")
        self.assertTrue(stops_merge(dict(forced, irrecoverable_data_loss=True)))
        self.assertFalse(stops_merge(dict(forced, irrecoverable_data_loss=False)))
        self.assertFalse(stops_merge(dict(forced, irrecoverable_data_loss=True, stop_reason="data_exposed")))

    def test_missing_stop_evidence_preserves_the_review(self):
        from test_delivery import FINDING
        report = validate(dict(verdict="changes_required", verification_limits=[],
                               findings=[dict(FINDING, stop_reason="binding_rule", stop_run="  "), FINDING]))
        unsupported, supported = report["findings"]
        self.assertEqual((unsupported["stop_reason"], unsupported["unsupported_stop_reason"]), ("none", "binding_rule"))
        self.assertEqual((unsupported["level"], supported["stop_reason"]), ("blocker", FINDING["stop_reason"]))
        self.assertEqual(report["verdict"], "changes_required")

    def test_confirmed_criterion_is_retained_when_reviewers_report_the_same_failure(self):
        from delivery import combine_reports
        from test_delivery import FINDING
        ordinary = dict(FINDING, stop_reason="none", stop_run="")
        criterion = dict(ordinary, required_outcome=True, criterion_quote="Save the input")
        for first, second in ((ordinary, criterion), (criterion, ordinary)):
            reports = {name: {"report": {"findings": [item]}}
                       for name, item in (("codex", first), ("claude", second))}
            merged, = combine_reports("late", reports, {}).values()
            self.assertTrue(merged["required_outcome"])
            self.assertEqual(merged["criterion_quote"], criterion["criterion_quote"])

    def test_compatibility(self):
        self.assertTrue(legacy_approval("**LGTM**"))
        self.assertFalse(legacy_approval("example: LGTM"))
    def test_missing_disposition(self):
        with self.assertRaises(ValueError):
            assess(["claude-1"], None)

    def test_required_outcomes_cannot_be_excluded(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as temp:
            path = Path(temp)/"choices.json"
            path.write_text(json.dumps({"item":{"action":"out_of_scope","exclusion":"another ticket",
                                                 "evidence":"inspected acceptance criteria"}}))
            with self.assertRaisesRegex(ValueError,"Required ticket outcomes"):
                assess({"item":{"required_outcome":True}},path)

class ProviderOptionsTest(unittest.TestCase):
    def test_model_and_effort(self):
        from delivery import provider
        from unittest.mock import patch
        for name in ["codex", "claude"]:
            with self.subTest(provider=name), patch("delivery.git",return_value="/fixture/.git"), patch("delivery.run_reviewer", side_effect=OSError("offline")) as cli:
                provider(name, "prompt", 30, {"model":"example-model","effort":"high"})
                args = cli.call_args.args[0]
                self.assertEqual(args[args.index("--model")+1], "example-model")
                self.assertIn('model_reasoning_effort="high"' if name == "codex" else "--effort", args)
                if name == "claude":
                    import json
                    from pathlib import Path
                    self.assertIn("Bash", args[args.index("--tools")+1].split(","))
                    self.assertIn("Bash", args[args.index("--allowedTools")+1].split(","))
                    config = json.loads(args[args.index("--settings")+1])["sandbox"]
                    self.assertTrue(config["enabled"] and config["failIfUnavailable"] and config["autoAllowBashIfSandboxed"])
                    self.assertFalse(config["allowUnsandboxedCommands"])
                    self.assertIn(str(Path.cwd().resolve()),config["filesystem"]["denyWrite"])
                    self.assertIn("/fixture/.git",config["filesystem"]["denyWrite"])

    def test_claude_reads_structured_result_from_verbose_event_stream(self):
        from delivery import provider
        import json
        from subprocess import CompletedProcess
        from unittest.mock import patch
        report = dict(verdict="approve",findings=[],verification_limits=[])
        events = [dict(type="assistant",message={"content":"inspecting changes"}),
                  dict(type="result",structured_output=report,modelUsage={"observed":{"inputTokens":23,"outputTokens":7}})]
        stream = "\n".join(json.dumps(event) for event in events)
        with patch("delivery.git",return_value="/repo/.git"), patch("delivery.run_reviewer",
                  return_value=CompletedProcess([],0,stdout=stream,stderr="")) as cli:
            result = provider("claude","review",30,{"model":"","effort":""})
        args = cli.call_args.args[0]
        self.assertIn("--verbose",args)
        self.assertEqual(args[args.index("--output-format")+1],"stream-json")
        from uuid import UUID
        self.assertEqual(str(UUID(result["session_id"])),args[args.index("--session-id")+1])
        self.assertEqual(result["session_name"],args[args.index("--name")+1])
        self.assertFalse({"--continue","--resume","--no-session-persistence"}.intersection(args))
        self.assertFalse(json.loads(args[args.index("--settings")+1])["autoMemoryEnabled"])
        self.assertEqual(result["model_usage"],events[-1]["modelUsage"])
        self.assertEqual(result["observed_models"],["observed"])
        self.assertEqual(result["report"]["verdict"],"approve")

    def test_timeout_keeps_partial_streams_and_result(self):
        from delivery import provider
        from pathlib import Path
        from subprocess import TimeoutExpired
        from unittest.mock import patch
        def expire(args, **kwargs):
            Path(args[args.index("--output-last-message")+1]).write_text("partial message")
            raise TimeoutExpired(args, 30, output=b"partial stdout", stderr=b"partial stderr")
        with patch("delivery.run_reviewer", side_effect=expire):
            result = provider("codex", "review", 30, {"model":"", "effort":""})
        self.assertEqual(result["stdout"], "partial stdout")
        self.assertEqual(result["stderr"], "partial stderr")
        self.assertEqual(result["output"], "partial message")

    def test_models_survive_failed_and_timed_out_reviews(self):
        import json
        from subprocess import CompletedProcess, TimeoutExpired
        from unittest.mock import patch
        from delivery import provider
        init = json.dumps(dict(type="system", subtype="init", model="initial"))
        message = json.dumps(dict(type="assistant", message=dict(model="observed")))
        for name, stdout, stderr, expected in (
                ("claude", init, "", "initial"),
                ("claude", init + "\n" + message + '\n{"truncated', "", "observed"),
                ("codex", "", "model: observed\nreasoning effort: medium\n", "observed")):
            for timeout in (True, False):
                with self.subTest(name=name, expected=expected, timeout=timeout), patch("delivery.git", return_value="/repo/.git"), patch("delivery.run_reviewer") as cli:
                    if timeout:
                        cli.side_effect = TimeoutExpired([], 2, output=stdout.encode(), stderr=stderr.encode())
                    else:
                        cli.return_value = CompletedProcess([], 1, stdout=stdout, stderr=stderr)
                    result = provider(name, "review", 2, {"model":"requested", "effort":"high"})
                    self.assertIn("error", result)
                    self.assertEqual(result["observed_models"], [expected])
                    if name == "codex":
                        self.assertEqual(result["observed_effort"], "medium")

    def test_claude_effort_comes_from_the_review_session(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from delivery import reviewer_identity
        with TemporaryDirectory() as d, patch.dict("os.environ", CLAUDE_CONFIG_DIR=d):
            project = Path(d)/"projects"/"fixture"
            project.mkdir(parents=True)
            events = [dict(type="api-request", sessionId="id", params={"output_config":{"effort":"high"}}),
                      dict(type="assistant", sessionId="id", effort="high"),
                      dict(type="assistant", sessionId="other", effort="low"),
                      dict(type="assistant", sessionId="id", isSidechain=True, effort="low")]
            (project/"id.jsonl").write_text("\n".join(map(json.dumps, events)))
            self.assertEqual(reviewer_identity("claude", "", "", "id")["observed_effort"], "high")

    def test_sandbox_startup_failures_are_reported_without_retry(self):
        from delivery import provider
        from subprocess import CompletedProcess
        from unittest.mock import patch
        for message in ("Linux sandbox dependency unavailable", "Nested sandbox could not start"):
            failure = CompletedProcess([], 1, stdout="", stderr=message)
            with self.subTest(message=message), patch("delivery.git", return_value="/repo/.git"), patch(
                "delivery.run_reviewer", return_value=failure
            ) as cli:
                response = provider("claude", "Review", 10, {"model":"", "effort":""})
                self.assertIn(message, response["error"])
                self.assertNotIn("report", response)
                cli.assert_called_once()

class CriterionTest(unittest.TestCase):
    def test_quote_must_be_in_the_tickets_own_criteria(self):
        from delivery import quotes_requirement
        body = "## What to build\nFuture: play a sound\n## Acceptance criteria\n- Show a timer\n## Evidence to close\n- Attach a screenshot"
        self.assertFalse(quotes_requirement(body, "play a sound"))
        self.assertTrue(quotes_requirement(body, "Show a timer"))
        self.assertTrue(quotes_requirement(body, "Attach a screenshot"))

    def test_scope_transfer_needs_an_open_issue_and_its_criterion(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from pack import save
        finding = dict(required_outcome=True, criterion_quote="Show elapsed time")
        decision = dict(action="out_of_scope", evidence="Sound belongs to alerts", covering_issue=4,
                        covering_criterion="Play an alert")
        with TemporaryDirectory() as temp:
            path = Path(temp)/"dispositions"
            save(path, {"item": decision})
            for state, body, valid in [("open","- Play an alert",True), ("closed","Play an alert",False),
                                       ("open","Other requirement",False)]:
                with patch("delivery.gh", return_value=dict(state=state, body=body)):
                    if valid:
                        self.assertEqual(assess({"item":finding},path,dict(repo="a/b", issue=3))["item"], decision)
                    else:
                        with self.assertRaises(ValueError):
                            assess({"item":finding},path,dict(repo="a/b", issue=3))

class LevelTest(unittest.TestCase):
    def test_forced_trigger_and_caps(self):
        from test_delivery import FINDING
        findings = [dict(FINDING, level="minor", location=str(i)) for i in range(7)]
        findings += [dict(FINDING, level="blocker", trigger_type="forced", location=str(i)) for i in range(8)]
        result = validate(dict(verdict="changes_required",verification_limits=[],findings=findings))
        self.assertEqual(result["verdict"], "approve")
        self.assertEqual(result["dropped"], {"minor":2,"noted":3})
        self.assertEqual([f["location"] for f in result["findings"]],list("01234")*2)
        self.assertTrue(all(f["original_level"]=="blocker" for f in result["findings"][5:]))
        loss = dict(FINDING,level="minor",trigger_type="forced",irrecoverable_data_loss=True)
        result = validate(dict(verdict="approve",verification_limits=[],findings=[loss]))
        self.assertEqual(result["verdict"],"changes_required")
        self.assertEqual(result["findings"][0]["level"],"blocker")

class RepairBasisTest(unittest.TestCase):
    def test_original_input_still_fails_with_a_different_result(self):
        from delivery import scope_report
        from test_delivery import FINDING
        prior = {"broad-1": dict(FINDING, trigger="Add two minutes", consequence="adds two seconds")}
        finding = dict(FINDING, basis="unfixed", prior_id="broad-1", method="ran",
                       trigger="  ADD\ttwo\nminutes  ", consequence="adds nothing")
        for overrides, verdict in [({}, "changes_required"), ({"prior_id": "missing"}, "approve"),
                                   ({"method": "traced"}, "approve"), ({"trigger": "Add ten minutes"}, "approve")]:
            with self.subTest(overrides=overrides):
                report = {"verdict":"changes_required", "findings": [dict(finding, **overrides)]}
                scope_report(report, prior, "aaa", "bbb")
                self.assertEqual(report["verdict"], verdict)
                if verdict == "changes_required":
                    result, = report["findings"]
                    self.assertEqual((result["basis"], result["prior_id"], result["consequence"]),
                                     ("unfixed", "broad-1", "adds nothing"))

    def test_timer_variants_and_same_input_regression(self):
        from delivery import scope_report, combine_reports
        from test_delivery import FINDING
        old = dict(FINDING,trigger="or maybe ten",consequence="starts timer")
        prior = {"broad-1":old}
        findings = [dict(old, basis="unfixed", prior_id="broad-1", trigger="or maybe ten instead"),
                    dict(old, basis="unfixed", prior_id="broad-1"),
                    dict(old, basis="regression", prior_id="broad-1", trigger="two or three eggs",
                         base_run="aaa: two or three eggs → started seven minutes",head_run="bbb: two or three eggs → no timer"),
                    dict(old, basis="new",irrecoverable_data_loss=True,trigger="lost source file")]
        report = {"verdict":"changes_required", "findings":findings}
        scope_report(report, prior, "aaa","bbb")
        combined = combine_reports("check2",{"codex":{"report":report}},prior)
        self.assertEqual(combined["check2-codex-1"]["original_level"],"blocker")
        self.assertEqual(combined["check2-codex-1"]["level"],"noted")
        self.assertEqual(combined["broad-1"]["trigger"],"or maybe ten")
        self.assertEqual(combined["check2-codex-3"]["level"],"blocker")
        self.assertEqual(combined["check2-codex-4"]["level"],"blocker")

    def test_command_evidence_for_a_three_step_trigger(self):
        from delivery import scope_report, validate
        from test_delivery import FINDING
        trigger = 'Open a cart. Add A. Then save it.'
        base, head = "1" * 40, "2" * 40
        command = "cart open add:A save"
        before = f"{base}: {command} → saved"
        for base_run, head_run, level in [
            (before, f"{head}: {command} → empty", "blocker"),
            (before, f"{head}: {command} → saved", "noted"),
            (before, "cart → empty", "noted"),
            ("cart → saved", f"{head}: {command} → empty", "noted"),
            (base, head, "noted"),
            (before, f"{head}: `{command}`", "noted"),
            (f"{base}: {command} →", f"{head}: {command} → empty", "noted"),
        ]:
            with self.subTest(head_run=head_run, base_run=base_run):
                finding = dict(FINDING, basis="regression", trigger=trigger, base_run=base_run, head_run=head_run)
                report = validate(dict(verdict="changes_required", verification_limits=[], findings=[finding]))
                scope_report(report, {}, base, head)
                item, = report["findings"]
                self.assertEqual((item["original_basis"], item["original_level"]), ("regression","blocker"))
                self.assertEqual(item["level"], level)
                self.assertEqual(report["original_verdict"], "changes_required")
                self.assertEqual(report["verdict"], "approve" if level == "noted" else "changes_required")

    def test_same_symptom_on_two_references_retains_both_replays_for_triage(self):
        from delivery import combine_reports, scope_report
        from test_delivery import FINDING
        reports = {}
        for reviewer, sha in (("codex","aaa"),("claude","ccc")):
            finding = dict(FINDING, basis="regression", base_run=f"{sha} run → ok", head_run="bbb run → failed")
            report = dict(verdict="changes_required",findings=[finding])
            scope_report(report, {}, "aaa", "bbb", merged_default="ccc", earlier_default="ddd")
            reports[reviewer] = dict(report=report)
        combined = combine_reports("check2",reports,{})
        self.assertEqual({f["base_run_sha"] for f in combined.values()}, {"aaa","ccc"})
