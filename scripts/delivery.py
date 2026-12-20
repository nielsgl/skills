"""Ticket review, repair scope and handoff commands."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
import json
from pathlib import Path
import re
import subprocess
import tempfile
from uuid import uuid4
from reviewer_process import review_signals, run_reviewer
from pack import ROOT, gh, git, locked, need, read, run, save, storage, ticket, worktrees

LEVELS = ("blocker", "minor", "noted")
FIELDS = {k: {"type":"string"} for k in ("location","trigger","consequence","evidence","criterion_quote","prior_id","base_run","head_run","owner_check")}
for key, choices in {"basis":["new","unfixed","regression"], "level":LEVELS, "trigger_type":["normal","forced"], "method":["ran","traced"]}.items():
    FIELDS[key] = {"type":"string", "enum":list(choices)}
STOP_REASONS = ("none", "listed_check", "default_branch", "data_destroyed", "data_exposed", "crash_or_hang", "binding_rule", "missing_evidence")
FIELDS["stop_reason"] = {"type":"string", "enum":list(STOP_REASONS)}
FIELDS["stop_run"] = {"type":"string"}
FIELDS["input_case"] = {"type":"string", "enum":["listed_free_form","unlisted_free_form","other_variation","other"]}
FIELDS["required_outcome"] = {"type":"boolean"}
FIELDS["irrecoverable_data_loss"] = {"type":"boolean"}
FINDING = {"type":"object","additionalProperties":False,"properties":FIELDS,"required":list(FIELDS)}
SCHEMA = {"type":"object","additionalProperties":False,
          "properties":{"verdict":{"type":"string","enum":["approve","changes_required"]},
                        "findings":{"type":"array","items":FINDING},
                        "verification_limits":{"type":"array","items":{"type":"string"}}},
          "required":["verdict","findings","verification_limits"]}


def legacy_approval(text):
    return bool(re.fullmatch(r"(?:LGTM|\*\*LGTM\*\*)", text.strip()))


def validate(report):
    need(type(report) is dict and set(report) == set(SCHEMA["required"]), "Malformed review report")
    findings = report["findings"]
    need(isinstance(findings, list), "Expected a findings list")
    limits = report["verification_limits"]
    need(isinstance(limits, list) and all(isinstance(v,str) and v.strip() for v in limits), "Invalid verification limits")
    kept = []
    counts = {"minor": 0, "noted": 0}
    for item in findings:
        need(isinstance(item, dict) and set(item) == set(FIELDS), "Incomplete finding")
        for key, spec in FIELDS.items():
            value = item[key]
            if spec["type"] == "boolean":
                need(type(value) is bool, f"Expected a boolean for {key}")
            else:
                need(isinstance(value, str) and (value.strip() or key in {"criterion_quote","prior_id","base_run","head_run","owner_check","stop_run"})
                     and value in spec.get("enum", [value]), f"Invalid {key}")
        item = dict(item, original_level=item["level"], original_basis=item["basis"])
        item["required_outcome"] = item["required_outcome"] and bool(item["criterion_quote"].strip())
        if item["input_case"] in {"unlisted_free_form", "other_variation"}:
            item["required_outcome"] = False
        if item["stop_reason"] != "none" and not item["stop_run"].strip():
            item["unsupported_stop_reason"] = item["stop_reason"]
            item["stop_reason"] = "none"
        level = item["level"]
        if item["trigger_type"] == "forced":
            level = "blocker" if item["irrecoverable_data_loss"] else "noted"
        if level != item["level"]:
            item["level"] = level
        if level in counts:
            counts[level] += 1
            if counts[level] > 5:
                continue
        kept.append(item)
    verdict = "changes_required" if any(f["level"] == "blocker" for f in kept) else "approve"
    return dict(verdict=verdict, original_verdict=report["verdict"], findings=kept, verification_limits=limits,
                dropped={level: max(0, count - 5) for level, count in counts.items()})



def claude_session_effort(session_id):
    projects = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "projects"
    efforts = {}
    try:
        log = next(projects.glob(f"*/{session_id}.jsonl"), None)
        if log:
            with log.open() as transcript:
                for line in transcript:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if event.get("sessionId") != session_id or event.get("isSidechain"):
                        continue
                    if event.get("type") == "assistant":
                        effort = event.get("effort")
                    elif event.get("type") == "api-request":
                        effort = event.get("params", {}).get("output_config", {}).get("effort")
                    else:
                        continue
                    if isinstance(effort, str) and effort:
                        efforts[effort] = None
    except (OSError, UnicodeError):
        pass  # An unreadable transcript must not cost a completed review.
    return ", ".join(efforts)


def reviewer_identity(name, stdout, stderr, session_id):
    if name == "codex":
        model = re.search(r"(?m)^model:[ \t]*(\S+)", stderr)
        effort = re.search(r"(?m)^reasoning effort:[ \t]*(\S+)", stderr)
        return dict(observed_models=[model[1]] if model else [], observed_effort=effort[1] if effort else "")

    models = {}
    initial_model = effort = ""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue  # Timeouts can truncate the last event.
        if not isinstance(event, dict):
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            initial_model = event.get("model", "")
            effort = event.get("effortLevel") or event.get("effort") or ""
        elif event.get("type") == "assistant":
            model = event.get("message", {}).get("model")
            if model and model != "<synthetic>":
                models[model] = None
        elif event.get("type") == "result":
            models.update(dict.fromkeys(event.get("modelUsage") or {}))
    return dict(observed_models=list(models) or ([initial_model] if initial_model else []), observed_effort=claude_session_effort(session_id) or effort)


def provider(name, prompt, timeout, settings, cancelled=None, session_name="Claude review"):
    # Claude falls back to a shared writable temp directory when its path is long.
    temp_root = "/tmp" if name == "claude" else None
    with tempfile.TemporaryDirectory(dir=temp_root, prefix="rv-") as directory:
        schema = Path(directory) / "schema.json"
        output = Path(directory) / "result.json"
        schema.write_text(json.dumps(SCHEMA))
        scratch = (Path(directory) / "scratch").resolve()
        scratch.mkdir()
        prompt += (f"\nUse {scratch} for temporary files, build output or a disposable copy of the "
                   "candidate. Network access is limited to this machine. Install dependencies from the local cache in offline mode. "
                   "Every command must finish within 3 minutes. If a command hits a sandbox limit or reaches 3 minutes, "
                   "stop it, don't retry it unchanged, and record the unfinished check in verification_limits. "
                   "Stop any server you start before submitting your report. Your report ends the review. Bind test servers only to 127.0.0.1. Record any verification limits.")
        cleanup_limits = []
        metadata = {"cleanup_limits": cleanup_limits}
        if name == "codex":
            args = ["codex", "exec", "--ephemeral", "--color", "never",
                    "-c", 'default_permissions="pack-review"',
                    "-c", 'permissions.pack-review.extends=":read-only"',
                    "-c", f'permissions.pack-review.filesystem={{ {json.dumps(str(scratch))} = "write" }}',
                    "--enable", "network_proxy",
                    "-c", 'permissions.pack-review.network={ enabled=true, mode="limited", allow_local_binding=true, domains={"127.0.0.1"="allow","localhost"="allow"} }',
                    "-c", f"shell_environment_policy.set.TMPDIR={json.dumps(str(scratch))}",
                    "-c", 'approval_policy="never"', "-c", "memories.use_memories=false",
                    "-c", "memories.generate_memories=false", "--output-schema", str(schema),
                    "--output-last-message", str(output), "-"]
        else:
            try:
                common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
            except (OSError, subprocess.SubprocessError) as exc:
                return {"error": f"Cannot locate Git metadata for the reviewer sandbox: {exc}"}
            sandbox = dict(enabled=True, autoAllowBashIfSandboxed=True, allowUnsandboxedCommands=False,
                           failIfUnavailable=True, network=dict(allowLocalBinding=True, allowedDomains=["localhost","127.0.0.1"]),
                           filesystem=dict(allowWrite=[str(scratch)], denyWrite=[str(Path.cwd().resolve()), str(common)]))
            metadata.update(session_id=str(uuid4()), session_name=session_name)
            args = ["claude", "-p", "--session-id", metadata["session_id"], "--name", session_name, "--strict-mcp-config",
                    "--setting-sources", "", "--settings", json.dumps({"sandbox":sandbox, "autoMemoryEnabled":False}),
                    "--permission-mode", "dontAsk", "--tools", "Read,Grep,Glob,Bash", "--allowedTools", "Read,Grep,Glob,Bash",
                    "--verbose", "--output-format", "stream-json", "--include-partial-messages", "--json-schema", json.dumps(SCHEMA)]
        options = []
        if settings["model"]:
            options.extend(["--model", settings["model"]])
        if settings["effort"]:
            if name == "claude":
                options.extend(["--effort", settings["effort"]])
            else:
                options.extend(["-c", "model_reasoning_effort=" + json.dumps(settings["effort"])])
        args[2:2] = options
        raw = ""
        try:
            proc = run_reviewer(args, input=prompt, timeout=timeout, scratch=scratch, stream_result=name == "claude", cleanup_limits=cleanup_limits, cancelled=cancelled)
            metadata.update(reviewer_identity(name, proc.stdout, proc.stderr, metadata.get("session_id")))
            raw = output.read_text() if output.exists() else proc.stdout
            need(proc.returncode == 0, proc.stderr[-2000:] or f"{name} exited {proc.returncode}")
            if name == "codex":
                report = json.loads(raw)
            else:
                # The launcher stops the stream at the first result.
                last = raw.rstrip().rsplit("\n", 1)[-1]
                result = json.loads(last) if last else {}
                need(isinstance(result, dict) and result.get("type") == "result", "Claude stream ended without a result event")
                need(result.get("session_id", metadata["session_id"]) == metadata["session_id"], "Claude result belongs to a different session")
                metadata["model_usage"] = result.get("modelUsage", {})
                need(not result.get("is_error"), "Claude result event reported an error")
                report = result["structured_output"]
            return {**metadata, "report": validate(report)}
        except subprocess.TimeoutExpired as exc:
            def captured(value):
                return value.decode(errors="replace") if isinstance(value, bytes) else value or ""
            metadata.update(reviewer_identity(name, captured(exc.stdout), captured(exc.stderr), metadata.get("session_id")))
            return {**metadata, "error": f"{name} timed out after {timeout} seconds", "stdout": captured(exc.stdout),
                    "stderr": captured(exc.stderr), "output": output.read_text(errors="replace") if output.exists() else ""}
        except (OSError, ValueError, KeyError) as exc:
            return {**metadata, "error": str(exc), "output": raw}


def pr_info(s, number, partial):
    pr = gh("pr", "view", str(number), "--repo", s["repo"], "--json",
            "number,url,state,isDraft,headRefOid,headRefName,baseRefOid,headRepositoryOwner,isCrossRepository,baseRefName,body,closingIssuesReferences")
    need(pr["state"] == "OPEN" and not pr["isDraft"] and not pr["isCrossRepository"]
         and pr["baseRefName"] == s["branch"], "Expected open, ready, same-repository PR to default branch")
    links = pr["closingIssuesReferences"]
    if partial:
        need(not links and re.search(rf"(?im)^Refs #{s['issue']}\s*$", pr["body"]), "Partial PR must reference only")
    else:
        need(len(links) == 1 and links[0]["number"] == s["issue"] and
             links[0]["url"].lower().endswith(f"/{s['repo']}/issues/{s['issue']}".lower()), "Wrong closing issue")
    need(not git("status", "--porcelain") and git("rev-parse", "HEAD") == pr["headRefOid"],
         "Commit and push the exact candidate, then use its clean worktree")
    return pr


def repair_diff(start, head, upstream):
    chain = git("rev-list", "--first-parent", head).splitlines()
    need(start in chain, "Repair history was rewritten; original reviewed head must be on the first-parent chain")
    patches = []
    for sha in reversed(chain[:chain.index(start)]):
        parents = git("show", "-s", "--format=%P", sha).split()
        need(len(parents) <= 2, "Cannot isolate an octopus merge")
        if len(parents) == 2 and git("merge-base", parents[1], upstream) != parents[1]:
            # A topic merge imports actual ticket changes through its second parent.
            patches.append(git("diff", "--no-ext-diff", parents[0], sha))
            continue
        mode = ["--remerge-diff"] if len(parents) == 2 else []
        patches.append(git("show", "--format=", "--no-ext-diff", *mode, sha))
    return "\n".join(filter(None, patches))


def only_upstream_merges(start, head, upstream):
    """Every commit after review must be a plain integration of the published base."""
    commits = git("rev-list", "--first-parent", f"{start}..{head}").splitlines()
    for commit in commits:
        parents = git("show", "-s", "--format=%P", commit).split()
        if len(parents) != 2 or git("merge-base", parents[1], upstream) != parents[1]:
            return False
    return bool(commits)


def integration_only(start, head, upstream):
    return only_upstream_merges(start, head, upstream) and not repair_diff(start, head, upstream)


def qualify(path, result):
    result.update(next="done", checked_head=result["head"], change_size="0 files changed")
    save(path, result)
    return result


def quotes_requirement(body, quote):
    """Use acceptance/evidence sections when the project gives its issue that structure."""
    if not isinstance(quote, str) or not quote.strip():
        return False
    sections = []
    level = None
    for line in body.splitlines():
        heading = re.match(r"^(#{1,6})\s+(.+)", line)
        if heading:
            depth = len(heading[1])
            if level is not None and depth <= level:
                level = None
            if re.search(r"\b(acceptance|evidence|definition of done|required outcomes?)\b", heading[2], re.I):
                level = depth
                sections.append([])
                continue
        if level is not None:
            sections[-1].append(line)
    candidates = ["\n".join(section) for section in sections] or [body]
    return any(quote in candidate for candidate in candidates)


def matching_replay(replay, sha, original, original_sha):
    """Compare the observed results when replaying the same input on another commit."""
    if not isinstance(replay, str) or not sha or not original_sha:
        return False
    command, separator, result = replay.partition(" → ")
    if not separator or not result.strip() or sha not in command or not re.search(r"\w", command.replace(sha, "")):
        return False
    original_command, separator, original_result = original.partition(" → ")
    if separator:
        return original_sha in original_command and result.strip() == original_result.strip()
    # For free-form reviewer evidence, insert the result boundary in the same transcript.
    return masked_run(command + " " + result, sha) == masked_run(original, original_sha)


def assess(ids, filename, state=None, review_entry=None, *, incidental=False):
    decisions = read(Path(filename)) if filename else {}
    need(type(decisions) is dict and set(decisions) == set(ids), "Supply one disposition per material finding")
    for key, record in decisions.items():
        need(isinstance(record, dict) and record.get("action") in {"fixed", "not_confirmed", "out_of_scope", "listed", "remaining", "await_evidence", "preexisting"} and
             isinstance(record.get("evidence"), str) and record["evidence"].strip(), "Explain each disposition")
        level = ids[key].get("level", "blocker")
        need(record["action"] != "listed" or level != "blocker", "Confirm or decline each blocker")
        need(record["action"] != "remaining" or level == "blocker", "Only blockers can require handoff")
        if record["action"] == "preexisting":
            need(ids[key].get("basis") == "regression" and not ids[key]["irrecoverable_data_loss"],
                 "Only a claimed regression without irrecoverable loss can be reclassified")
            entry = review_entry or {}
            ticket = entry.get("regression_reference", entry.get("base"))
            reference = ids[key].get("base_run_sha", ticket)
            if "base_run" in record:
                need(reference and isinstance(record["base_run"], str) and masked_run(record["base_run"], reference),
                     "Supply the author's base run with the reviewer's base SHA, command and observed failure")
            else:
                earlier = entry.get("earlier_default")
                need(earlier and ids[key].get("base_run_sha") and reference == entry.get("merged_default") and reference != earlier
                     and matching_replay(record.get("ticket_run"), ticket, ids[key]["head_run"], entry["head"])
                     and matching_replay(record.get("earlier_default_run"), earlier, ids[key]["base_run"], reference),
                     "Supply both replays: the head failure on T and the reviewed D result on E, with SHA, command and result")
        if record["action"] == "await_evidence":
            need(level == "blocker" and ids[key].get("required_outcome") and ids[key].get("criterion_quote"),
                 "Operator evidence must address a quoted ticket requirement")
        if record["action"] == "fixed":
            need(incidental or level != "noted", "Noted findings must be listed")
            need(isinstance(record.get("rule"), str) and record["rule"].strip()
                 and isinstance(record.get("paths"), list) and record["paths"]
                 and all(isinstance(p, str) and p.strip() for p in record["paths"]),
                 "Name the broken rule and the coverage of each affected path")
        if record["action"] == "out_of_scope":
            if ids[key].get("required_outcome"):
                number = record.get("covering_issue")
                quote = record.get("covering_criterion")
                need(state and type(number) is int and number > 0 and number != state["issue"]
                     and isinstance(quote, str) and quote.strip(), "Required ticket outcomes need a covering open issue and criterion")
                other = gh("api", f"repos/{state['repo']}/issues/{number}")
                need(other["state"] == "open" and "pull_request" not in other and quotes_requirement(other["body"], quote),
                     "Covering criterion must quote the named open issue")
            else:
                need(record.get("exclusion"), "Name the excluding rule or ticket")
    return decisions


def masked_run(evidence, sha, other_sha=None):
    """Leave commands and free-form results comparable across checkouts."""
    if sha not in evidence:
        return ""
    text = evidence.replace(sha, "")
    if other_sha:
        text = text.replace(other_sha, "")
    text = " ".join(text.split())
    # A quoted command alone or an empty result after an arrow is not an observation.
    if re.fullmatch(r"[\s:–-]*`[^`]+`[\s.]*", text) or text.endswith(("→", "->", "=>")):
        return ""
    return text if re.search(r"\w", text) else ""


def scope_report(report, prior, base, head, fixed_inputs=(), merged_default=None, earlier_default=None):
    report.setdefault("original_verdict", report["verdict"])
    references = (base, merged_default) if earlier_default and earlier_default != merged_default else (base,)
    kept = []
    noted = 0
    for f in report["findings"]:
        f.setdefault("original_basis", f["basis"])
        f.setdefault("original_level", f["level"])
        previous = prior.get(f.get("prior_id"))
        unfixed = (f.get("basis") == "unfixed" and f["method"] == "ran" and previous is not None
                   and f["trigger"].casefold().split() == previous["trigger"].casefold().split())
        regression = False
        if f["basis"] == "regression" and f["method"] == "ran":
            for reference in dict.fromkeys(references):
                if not reference or reference == head:
                    continue
                before = masked_run(f.get("base_run", ""), reference, head)
                after = masked_run(f.get("head_run", ""), head, reference)
                if before and after and before != after:
                    f["base_run_sha"] = reference
                    regression = True
                    break
        if unfixed and f["prior_id"] in fixed_inputs:
            f["level"] = min(f["level"], fixed_inputs[f["prior_id"]]["level"], key=LEVELS.index)
        if not unfixed:
            f["prior_id"] = ""
            if not regression:
                f["basis"] = "new"
                if f["level"] != "noted" and not f["irrecoverable_data_loss"]:
                    f["scope_lowered"] = True
                    f["level"] = "noted"
        if f["level"] == "noted" and not (f.get("scope_lowered") and f["original_level"] == "blocker"):
            noted += 1
            if noted > 5:
                dropped = report.setdefault("dropped", {})
                dropped["noted"] = dropped.get("noted", 0) + 1
                continue
        kept.append(f)
    report["findings"] = kept
    report["verdict"] = "changes_required" if any(f["level"] == "blocker" for f in kept) else "approve"


def stops_merge(finding):
    reason = finding["stop_reason"]
    if not finding["stop_run"].strip():
        return False
    if finding["trigger_type"] == "forced":
        return reason == "data_destroyed" and finding["irrecoverable_data_loss"]
    if finding["input_case"] == "unlisted_free_form":
        return reason in {"data_destroyed", "data_exposed", "crash_or_hang"}
    if finding["input_case"] == "other_variation" and reason == "listed_check":
        return False
    return reason in STOP_REASONS and reason != "none"


def combine_reports(stage, reports, prior):
    """Keep the original finding ID on a failed fix; preserve each provider's raw report."""
    def signature(f):
        description = tuple(f[k].strip().casefold() for k in ("location","trigger","consequence"))
        # Disproving a regression on one reference does not disprove it on the other.
        return description, f.get("base_run_sha")
    known = {}
    combined = {}
    blocker_reviewers = {}
    stop_reports = {}
    required_findings = {}
    for name, response in reports.items():
        for i, finding in enumerate(response.get("report", {}).get("findings", []), 1):
            key = finding.get("prior_id")
            if key not in prior:
                key = known.get(signature(finding), f"{stage}-{name}-{i}")
            known[signature(finding)] = key
            if finding["level"] == "blocker":
                blocker_reviewers.setdefault(key, set()).add(name)
                if finding["required_outcome"] and finding["stop_reason"] == "none":
                    required_findings[key] = finding
            if stops_merge(finding):
                stop_reports.setdefault(key, []).append(dict(reviewer=name, reason=finding["stop_reason"], run=finding["stop_run"]))
            previous = combined.get(key)
            if (previous is None or LEVELS.index(finding["level"]) < LEVELS.index(previous["level"])
                    or (finding["level"] == previous["level"] == "noted" and finding.get("scope_lowered")
                        and finding["original_level"] == "blocker")):
                combined[key] = finding
    for key, finding in required_findings.items():
        if not stop_reports.get(key) and not combined[key]["required_outcome"]:
            combined[key] = finding
    for key, reviewers in blocker_reviewers.items():
        combined[key] = dict(combined[key], blocker_reviewers=sorted(reviewers))
    for key, evidence in stop_reports.items():
        combined[key] = dict(combined[key], stop_reports=evidence)
    return combined


def review(area, s, c, pr, opt):
    path = area / "review.json"
    old = read(path) if path.exists() else {}
    head = pr["headRefOid"]
    need(not old or old["pr"] == pr["number"], "Existing review belongs to another PR")
    changed = bool(old and head != old["head"])
    authorized = old.get("next") in {"auto_repair", "owner_repair"}
    resolved_file = getattr(opt, "resolved", None)
    if resolved_file:
        need(changed, "Record resolved findings with the changed candidate submitted for review")
    if authorized and not changed and (opt.decisions is None or old["next"] == "auto_repair"):
        return old
    if authorized:
        need(changed and opt.decisions and opt.checks.strip(), "Commit the authorized repair and supply its dispositions and checks")
    if old and not changed and (old["next"] == "done" or opt.decisions is None):
        return old
    pending = old.get("pending", {})
    last_review = next((h for h in reversed(old.get("history", [])) if "reviewers" in h), {})
    decisions = assess(pending, opt.decisions, s, last_review)
    pending = dict(pending)
    for key, decision in decisions.items():
        if decision["action"] == "preexisting":
            finding = pending[key]
            pending[key] = dict(finding, original_basis=finding.get("original_basis", finding["basis"]),
                                original_level=finding.get("original_level", finding["level"]),
                                basis="new", level="noted", scope_lowered=True)

    fixed = any(d["action"] == "fixed" for d in decisions.values())
    remaining = any(d["action"] == "remaining" for d in decisions.values())
    cause = getattr(opt, "cause", None)
    final = old.get("look") in {"check2", "late", "landing_check", "auto_check", "owner_check"}
    need(not fixed or (changed and (not final or authorized)), "A fix needs a changed commit before the final check")
    need(not remaining or final, "Fix confirmed blockers before the final check")
    for key, decision in decisions.items():
        if final and decision["action"] in {"remaining", "listed"}:
            finding = pending[key]
            if (decision["action"] == "remaining" and finding["required_outcome"] and finding["stop_reason"] == "none"
                    and not finding.get("stop_reports") and finding["input_case"] not in {"unlisted_free_form", "other_variation"}):
                finding = pending[key] = dict(finding, stop_reason="listed_check", inferred_stop_reason=True,
                                              stop_run=decision["evidence"])
            stop = finding.get("stop_reports") or finding.get("inferred_stop_reason") or stops_merge(finding)
            decisions[key] = dict(decision, action="remaining" if stop else "listed")
    remaining = any(d["action"] == "remaining" for d in decisions.values())
    result = dict(old, repo=s["repo"], issue=s["issue"], revision=s["revision"], policy=s["policy"],
                  pr=pr["number"], head=head, pending={})
    history = result.setdefault("history", [])
    if decisions:
        history.append(dict(stage="disposition", head=head, findings=pending, decisions=decisions))
    for key, decision in decisions.items():
        if decision["action"] == "await_evidence":
            result.setdefault("owner_checks", {})[key] = pending[key]["criterion_quote"] + " — " + decision["evidence"]
    if remaining:
        result["remaining_blockers"] = True
    if authorized:
        need(all(d["action"] == "fixed" for d in decisions.values()), "Repair the authorized blockers before the extra check")
    if remaining and old.get("look") in {"check2", "late", "landing_check"} and not old.get("auto_repair") and not old.get("owner_repair"):
        need(not changed, "Confirm stop findings on the final checked head before editing")
        result.update(next="auto_repair", auto_repair=head, remaining_blockers=False, pending={
            key: pending[key] for key, d in decisions.items() if d["action"] == "remaining"
        })
        result.pop("checked_head", None)
        save(path, result)
        return result
    if old and not changed:
        return qualify(path, result)
    upstream = f"refs/remotes/origin/{s['branch']}"
    git("fetch", "--quiet", "origin", f"+refs/heads/{s['branch']}:{upstream}")
    upstream = git("rev-parse", upstream)
    merged_default = git("merge-base", head, upstream)
    if old:
        base = old["head"]
        diff = repair_diff(base, head, upstream)
        if not diff and integration_only(base, head, upstream):
            need(not fixed and not resolved_file, "An upstream-only integration is not a ticket fix")
            result["carry_base"] = upstream
            history.append(dict(stage="carry_forward", base=base, head=head))
            return qualify(path, result)
        if authorized:
            stage = "auto_check" if old["next"] == "auto_repair" else "owner_check"
            result["remaining_blockers"] = False
        elif final:
            need(old["look"] not in {"landing_check","owner_check"} and cause and
                 not any(entry["stage"] == "landing_check" for entry in history), "No ticket edits after the final check without an unused landing repair")
            need(opt.checks.strip(), "Give the failed check or conflict and the new check results via --checks")
            if cause == "conflict-resolution":
                need(only_upstream_merges(base, head, upstream), "Expected a default-branch merge resolution")
            if cause == "failed-required-check":
                failure_path = area / "failed-required-check.json"
                failure = read(failure_path) if failure_path.exists() else {}
                need(failure.get("head") == old.get("head") and failure.get("pr") == pr["number"] and failure.get("checks"),
                     "A configured check must have failed on the previously reviewed head; run finish on that head before editing")
            stage = "landing_check"
        elif fixed:
            need(getattr(opt, "checks", "").strip(), "Record affected checks via --checks")
            stage = "check1" if old["look"] == "broad" else "check2"
        else:
            stage = "late"
    else:
        stage = "broad"
        base = merged_default
        diff = git("diff", "--no-ext-diff", base, head)
    regression_reference = base
    prior = dict(pending)
    fixed_inputs = {}
    if stage in {"check1", "check2", "auto_check", "owner_check"}:
        regression_reference = next((entry["head"] for entry in history if entry["stage"] == "broad"), None)
        need(regression_reference, "Cannot identify the commit examined by broad review")
        for entry in history:
            if entry["stage"] == "disposition":
                for key, decision in entry["decisions"].items():
                    if decision["action"] == "fixed":
                        fixed_inputs[key] = entry["findings"][key]
        prior.update(fixed_inputs)
    resolved = {}
    if resolved_file:
        listed = {}
        for entry in history:
            if entry["stage"] == "disposition":
                for key, decision in entry["decisions"].items():
                    if decision["action"] == "listed":
                        listed[key] = entry["findings"][key]
                    else:
                        listed.pop(key, None)
        claims = read(Path(resolved_file))
        need(isinstance(claims, dict) and claims and claims.keys() <= listed.keys(),
             "Use the original IDs of currently listed findings")
        resolved = {key: listed[key] for key in claims}
        assess(resolved, resolved_file, incidental=True)
        need(all(d["action"] == "fixed" for d in claims.values()), "Record only demonstrated fixes via --resolved")
        fixed_inputs.update(resolved)
        prior.update(resolved)
    earlier_default = git("merge-base", regression_reference, upstream)
    default_advanced = merged_default != earlier_default
    default_rule = "D is eligible only for a result gained since E." if default_advanced else "D equals E; use T alone."
    context = gh("issue", "view", str(s["issue"]), "--repo", s["repo"], "--json", "title,body")
    standard = (ROOT / "workflow/review-standard.md").read_text()
    for rules in dict.fromkeys([c["project"]["rules"], c["review"]["extra_rules"]]):
        if rules:
            standard += "\n" + git("show", f"{s['policy']}:{rules}")
    if c.get("visual", {}).get("adapter"):
        standard += ("\nThis is the engineering review. Never stop processes by name or pattern. "
                     "Use only owned PIDs and isolated targets. Report unsafe live fallbacks. ")
        if s.get("visual"):
            standard += ("The pack handles captures and layout checks separately. Picture advice is optional. "
                         "Do not repeat it or require design approval. Keep functional checks independent.\n")
        else:
            standard += ("This ticket is unmarked. UI globs only inform closeout. Do not start design steps, "
                         "request pictures or treat a missing mark as a review finding.\n")
    scope = ("Decide whether this ticket can merge." if stage == "broad" else
             "Inspect only the delta since the previous review. A repair can block for an original finding left unfixed "
             "or a demonstrated regression caused by this delta. Mark other discoveries new; retain the irrecoverable-loss exception.")
    if stage == "landing_check":
        scope += f" Landing repair: {cause}. Worker evidence: {opt.checks}"
    prompt = (f"{standard}\n{scope}\nStage {stage}. Diff base {base}. Ticket regression reference (T) {regression_reference}. Head {head}. Merged default branch {merged_default} (D). Earlier default branch {earlier_default} (E). Current default-branch tip {upstream}. {default_rule} Issue: {json.dumps(context)}\n"
              f"Earlier fixed inputs: {json.dumps({k: f['trigger'] for k, f in fixed_inputs.items()})}\nPrior findings: {json.dumps(pending)}\nDispositions: {json.dumps(decisions)}\n"
              f"Diff:\n{diff}\nAuthor's claims — verify, don't trust:\n{pr['body']}\n")
    if resolved:
        prompt += f"Verify these previously listed inputs on the changed candidate. Report any that still fail by their original ID. Findings: {json.dumps(resolved)}. Fix evidence: {json.dumps(claims)}\n"
    required = c["review"]["required"]
    names = c["review"]["reviewers"]
    with review_signals() as cancelled, ThreadPoolExecutor(max_workers=len(names)) as pool:
        futures = {name:pool.submit(provider, name, prompt, c["review"]["timeout"], c["review"][name], cancelled,
                                     f"{s['repo']} #{s['issue']} · {stage} · {name}") for name in names}
        reports = {name: future.result() for name, future in futures.items()}
    disputed_fixes = {f.get("prior_id") for response in reports.values()
                      for f in response.get("report", {}).get("findings", []) if f["basis"] == "unfixed"}
    for name, response in reports.items():
        if stage != "broad" and "report" in response:
            scope_report(response["report"], prior, regression_reference, head, fixed_inputs, merged_default, earlier_default)
        for finding in response.get("report", {}).get("findings", []):
            if finding.get("stop_reason") == "default_branch" and not all(
                sha in finding["stop_run"] for sha in (upstream, head)
            ):
                finding["unsupported_stop_reason"] = finding["stop_reason"]
                finding["stop_reason"] = "none"
            if finding["required_outcome"] and not quotes_requirement(context["body"], finding["criterion_quote"]):
                # Preserve the defect for triage without giving an unsupported quote extra authority.
                finding["required_outcome"] = False
        response["settings"] = dict(c["review"][name], model=", ".join(response.get("observed_models", [])) or "unreported")
    if any("error" in response for response in reports.values()):
        attempt = f"{stage}-{head}-failed-{uuid4().hex}.json"
        save(area / attempt, reports)
        for response in reports.values():
            if "error" in response:
                response["failed_attempt"] = attempt
                for field in ("stdout", "stderr", "output"):
                    response.pop(field, None)
    save(area / f"{stage}-{head}-reports.json", reports)
    unavailable = area / "review-unavailable.json"
    if "report" not in reports[required] or ((resolved or stage in {"auto_check", "owner_check"}) and any("report" not in r for r in reports.values())):
        from left_open import missing_reports
        failures = missing_reports(stage, reports)
        save(unavailable, dict(pr=pr["number"], failures=failures))
        raise ValueError(f"Required reviewer unavailable: {'; '.join(failures)}. Inspect {stage}-{head}-reports.json")
    unavailable.unlink(missing_ok=True)
    pending = combine_reports(stage, reports, prior)
    entry = dict(stage=stage, base=base, regression_reference=regression_reference, merged_default=merged_default, earlier_default=earlier_default, head=head, decisions=decisions, reviewers=reports)
    if stage == "landing_check":
        entry.update(cause=cause, checks=opt.checks)
    history.append(entry)
    if resolved:
        verified = {key: claims[key] for key in resolved if key not in pending and key not in disputed_fixes}
        if verified:
            history.append(dict(stage="disposition", head=head, findings={key: resolved[key] for key in verified}, decisions=verified))
    result.update(pending={}, reviewed_head=head, look=stage, next="triage")
    for field in ("checked_head", "carry_base", "change_size"):
        result.pop(field, None)
    noted = {k:f for k,f in pending.items() if f["level"] == "noted"}
    if noted:
        history.append(dict(stage="disposition", head=head, findings=noted,
                            decisions={k:dict(action="listed", evidence=f"{f['trigger_type']} trigger, {f['method']}: {f['evidence']}") for k,f in noted.items()}))
    owner_checks = result.setdefault("owner_checks", {})
    for key, finding in pending.items():
        if finding.get("owner_check") and finding["required_outcome"] and finding["level"] == "blocker":
            owner_checks[key] = finding["criterion_quote"] + " — " + finding["owner_check"]
    result["pending"] = {k:f for k,f in pending.items() if k not in noted and k not in owner_checks}
    if not result["pending"]:
        return qualify(path, result)
    save(path, result)
    return result


def cleanup(state, head, keep=()):
    if not state.get("managed"):
        return "Checkout retained for its host"
    path = Path(state["worktree"]).resolve()
    entries = worktrees()
    main = Path(entries[0]["worktree"]).resolve()
    branch = state["ticket_branch"]
    ref = f"refs/heads/{branch}"
    if path.parent != main / ".ticket-worktrees" or branch == state["branch"]:
        return "Checkout retained: ownership could not be verified"
    if not any(Path(e["worktree"]).resolve() == path and e.get("branch") == ref for e in entries):
        return "Checkout retained: branch or registration changed"
    if git("-C", str(path), "rev-parse", "HEAD") != head:
        return "Checkout retained: local commits differ from the merged candidate"
    status = subprocess.check_output(["git", "-C", str(path), "status", "--porcelain=v1", "-z",
                                      "--no-renames", "--untracked-files=normal", "--ignore-submodules=none"])
    retained = [os.fsdecode(record[3:]) for record in status.split(b"\0") if record]
    for name in keep:
        # Git can report the ignored parent even when the requested child is absent.
        if os.path.lexists(path / name):
            matches = git("-C", str(path), "--literal-pathspecs", "status", "--porcelain=v1", "-z",
                          "--ignored=matching", "--untracked-files=normal", "--no-renames", "--", name)
            if any(record.startswith("!! ") for record in matches.split("\0")):
                retained.append(name)
    if retained:
        return "Checkout retained: " + ", ".join(repr(name) for name in retained)
    os.chdir(main)
    git("worktree", "remove", str(path))
    if any(e.get("branch") == ref for e in worktrees()):
        return "Removed checkout; retained branch in another worktree"
    git("update-ref", "-d", ref, head)
    return "Removed clean pack-created checkout and merged local branch"


def dispatch(entry, args):
    parser = argparse.ArgumentParser(prog=entry)
    parser.add_argument("pr", type=int)
    parser.add_argument("--issue", required=True, type=int)
    parser.add_argument("--observation-ref", help="worker-chat reply confirming the recorded operator check")
    parser.add_argument("--authorize-repair", metavar="FULL_SHA")
    parser.add_argument("--accept-blockers", metavar="FULL_SHA", help="accept the specific confirmed blockers in the owner reply")
    parser.add_argument("--approval-ref", help="trusted host reference to the owner reply approving this candidate")
    parser.add_argument("--not-fixed", help="JSON file of remaining suggestions and reasons")
    parser.add_argument("--partial", action="store_true")
    parser.add_argument("--decisions")
    parser.add_argument("--resolved", help="fixed dispositions for previously listed IDs addressed by this reviewed change")
    parser.add_argument("--cause", choices=("conflict-resolution", "failed-required-check"))
    parser.add_argument("--checks", default="", help="affected checks run on this repair head")
    opt = parser.parse_args(args)
    shared = storage() / str(opt.issue)
    with locked(shared / "lock"):
        area, state, c = ticket(opt.issue)
        if opt.accept_blockers:
            need(entry in {"finish","land"} and c["finish"] == "land" and not opt.partial and opt.approval_ref,
                 "Blocker acceptance requires a full land-mode ticket and an owner reply reference")
        if entry != "review" and state.get("terminal"):
            need(opt.pr == state["terminal"]["pr"], "Terminal record belongs to a different PR")
            return state["terminal"]
        need(Path(git("rev-parse", "--show-toplevel")).resolve() == Path(state["worktree"]).resolve(),
             "Use the dedicated ticket worktree returned by begin")
        if opt.authorize_repair:
            from acceptance import REPAIR, verify
            from finish import qualifying_review, repair_available
            need(entry == "review" and opt.approval_ref and not state.get("terminal"), "Authorize repair in the active worker chat")
            pr = pr_info(state, opt.pr, opt.partial)
            record = qualifying_review(area, state, pr)
            need(record.get("remaining_blockers") and repair_available(record, c), "No available owner repair")
            record["owner_repair"] = verify(state, c["owners"], pr, record, opt.authorize_repair,
                                            opt.approval_ref, reply=REPAIR, accept=c["finish"] == "land" and not opt.partial)
            pending = {}
            for entry_record in record["history"]:
                if entry_record["stage"] == "disposition":
                    for key, decision in entry_record["decisions"].items():
                        if decision["action"] == "remaining":
                            pending[key] = entry_record["findings"][key]
                        else:
                            pending.pop(key, None)
            record.update(next="owner_repair", pending=pending, remaining_blockers=False)
            record.pop("blocker_acceptance", None)
            save(area / "review.json", record)
            return record
        if entry == "review":
            pr = pr_info(state, opt.pr, opt.partial)
            if state.get("visual"):
                from visual import check, picture
                picture(state, c)
                check(state)
                if c["visual"]["pr_artifacts"]:
                    from evidence import publish as publish_evidence
                    publish_evidence(state, pr)
            return review(area, state, c, pr, opt)
        from left_open import review_summary, publish
        from visual import unmarked_note
        notes = unmarked_note(state, c, "HEAD")
        if state.get("visual"):
            from visual import open_notes
            notes.extend(open_notes(state))
            if c["visual"]["pr_artifacts"]:
                receipt = Path(state["visual"]["workspace"]) / "publication.json"
                sent = read(receipt) if receipt.exists() else {}
                if not (sent.get("published") and sent["head"] == git("rev-parse","HEAD") and sent["number"] == opt.pr):
                    notes.append("[noted] Screen comparison missing on this PR head. Check local evidence and artifact access.")
        opt.left_open, counts = review_summary(area, opt.pr, opt.not_fixed, notes)
        if entry == "land" or c["finish"] == "land" and not opt.partial:
            from landing import land
            need(c["finish"] == "land" and not opt.partial, "Landing requires finish=land and a complete ticket")
            result = land(area, state, c, opt)
        else:
            from finish import finish
            from landing import view, closeout
            current = view(state, opt.pr) if not opt.partial else None
            if current and current["state"] == "MERGED":
                result = closeout(state, current, None, c["landing"]["resolution_comment"], opt.left_open)
            else:
                result = finish(area, state, c, pr_info(state, opt.pr, opt.partial), opt)
        if result["outcome"] in {"ready_pr", "waiting_for_human"} and (opt.left_open or state.get("reported_open")):
            issue = gh("api", f"repos/{state['repo']}/issues/{opt.issue}")
            publish(state, issue.get("parent_issue_url"), opt.pr, result["pr"], opt.left_open)
        state["reported_open"] = bool(opt.left_open)
        result["reviewer_failures"] = counts["reviewer_failures"]
        result["review_counts"] = counts
        if counts["scope_lowered_blockers"]:
            result["scope_summary"] = [
                f"{reviewer}: {count} reviewer blocker{'s' if count != 1 else ''} listed under the scope rule."
                for reviewer, count in sorted(counts["scope_lowered_blockers"].items())
            ]
        result["not_fixed"] = opt.left_open
        state["last_finish"] = dict(result, number=opt.pr, partial=opt.partial)
        if result["outcome"] == "waiting_for_human" and (c["finish"] == "land" or result.get("pending_checks") or result.get("owner_prompt")):
            save(shared / "run.json", state)
            return result
        state.update(worker=None, released=True)
        if result["outcome"] in {"merged", "merged_unverified"}:
            state["terminal"] = result
        save(shared / "run.json", state)
        if result["outcome"] == "merged":
            try:
                result["cleanup"] = cleanup(state, result["head"], c["landing"]["keep"])
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                result["cleanup"] = f"Cleanup incomplete: {exc}"
            save(shared / "run.json", state)
        return result
