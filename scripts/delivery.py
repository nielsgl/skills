"""Ticket review, repair scope and handoff commands."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import tempfile
from pack import ROOT, gh, git, locked, need, read, run, save, storage, ticket

FINDING = {"type": "object", "additionalProperties": False,
           "properties": {k: {"type": "string"} for k in ("location", "trigger", "consequence")},
           "required": ["location", "trigger", "consequence"]}
SCHEMA = {"type": "object", "additionalProperties": False,
          "properties": {"verdict": {"enum": ["approve", "changes_required"], "type": "string"},
                         "must_fix": {"type": "array", "items": FINDING},
                         "should_fix": {"type": "array", "items": {"type": "string"}}},
          "required": ["verdict", "must_fix", "should_fix"]}


def legacy_approval(text):
    return bool(re.fullmatch(r"(?:LGTM|\*\*LGTM\*\*)", text.strip()))


def validate(report):
    need(type(report) is dict and set(report) == set(SCHEMA["required"]), "Malformed review report")
    must, should = report["must_fix"], report["should_fix"]
    need(type(must) is list and type(should) is list and all(type(item) is str for item in should),
         "Invalid findings")
    for item in must:
        need(type(item) is dict and set(item) == set(FINDING["required"]) and
             all(isinstance(v, str) and v.strip() for v in item.values()), "Incomplete material finding")
    need(report["verdict"] == ("changes_required" if must else "approve"), "Contradictory verdict")
    return report


def provider(name, prompt, timeout, settings):
    with tempfile.TemporaryDirectory() as directory:
        schema = Path(directory) / "schema.json"
        output = Path(directory) / "result.json"
        schema.write_text(json.dumps(SCHEMA))
        if name == "codex":
            args = ["codex", "exec", "--ephemeral", "-s", "read-only", "-c", "memories.use_memories=false",
                    "-c", "memories.generate_memories=false", "--output-schema", str(schema),
                    "--output-last-message", str(output), "-"]
        else:
            args = ["claude", "-p", "--no-session-persistence", "--strict-mcp-config",
                    "--permission-mode", "dontAsk", "--tools", "Read,Grep,Glob", "--allowedTools", "Read,Grep,Glob",
                    "--output-format", "json", "--json-schema", json.dumps(SCHEMA)]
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
            proc = subprocess.run(args, input=prompt, capture_output=True, text=True, timeout=timeout)
            raw = output.read_text() if output.exists() else proc.stdout
            need(proc.returncode == 0, proc.stderr[-2000:] or f"{name} exited {proc.returncode}")
            parsed = json.loads(raw)
            report = parsed if name == "codex" else parsed["structured_output"]
            return {"report": validate(report)}
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            return {"error": str(exc), "output": raw}


def pr_info(s, number, partial):
    pr = gh("pr", "view", str(number), "--repo", s["repo"], "--json",
            "number,url,state,isDraft,headRefOid,headRepositoryOwner,isCrossRepository,baseRefName,body,closingIssuesReferences")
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


def prose_edit(start, head):
    """Conservatively skip a reviewer only for edits to existing prose documents."""
    changes = git("diff", "--name-status", "--no-renames", start, head).splitlines()
    for change in changes:
        kind, path = change.split("\t", 1)
        if kind != "M" or Path(path).suffix.lower() not in {".md", ".rst", ".txt"}:
            return False
        if path.startswith((".github/", "scripts/", "tests/")):
            return False
    return bool(changes)


def assess(ids, filename):
    decisions = read(Path(filename)) if filename else {}
    need(type(decisions) is dict and set(decisions) == set(ids), "Supply one disposition per material finding")
    for record in decisions.values():
        need(isinstance(record, dict) and record.get("action") in {"fixed", "not_confirmed"} and
             isinstance(record.get("evidence"), str) and record["evidence"].strip(), "Explain each disposition")
    return decisions


def review(area, s, c, pr, opt):
    path = area / "review.json"
    old = read(path) if path.exists() else {}
    head = pr["headRefOid"]
    need(not old or old["pr"] == pr["number"], "Existing review belongs to another PR")
    stage = old.get("next", "broad")
    if stage == "done" and head == old["head"]:
        return old
    late_change = stage == "done"
    if late_change:
        stage = "late"
    need(stage != "blocked", "Final review left a material unresolved finding; report the decision")
    if opt.decisions is None and old.get("head") == head and old.get("pending"):
        return old
    decisions = assess(old.get("pending", {}), opt.decisions)
    fixed = any(r["action"] == "fixed" for r in decisions.values())
    if stage == "adjudicate":
        need(not fixed, "A material final finding remains; report it to the owner")
    if old and not late_change:
        need((old["head"] != head) == fixed, "A fixed finding needs a new commit; an unrelated change cannot qualify")
        if not fixed:
            stage = "done"
        if stage == "final" and opt.nonbehavioral and prose_edit(old["head"], head):
            need(opt.nonbehavioral.strip(), "Explain why the change has no behavioral effect")
            stage = "done"
    result = dict(old, repo=s["repo"], issue=s["issue"], revision=s["revision"], policy=s["policy"],
                  pr=pr["number"], head=head, next="done", pending={})
    history = result.setdefault("history", [])
    if stage == "done":
        history.append(dict(stage="disposition", head=head, decisions=decisions, reason=opt.nonbehavioral))
        save(path, result)
        return result
    upstream = f"refs/remotes/origin/{s['branch']}"
    git("fetch", "--quiet", "origin", f"+refs/heads/{s['branch']}:{upstream}")
    context = gh("issue", "view", str(s["issue"]), "--repo", s["repo"], "--json", "title,body")
    if stage == "broad":
        base = git("merge-base", head, f"refs/remotes/origin/{s['branch']}")
        diff = git("diff", "--no-ext-diff", base, head)
    else:
        base = old["head"]
        diff = repair_diff(base, head, upstream)
        if late_change and not diff:
            history.append(dict(stage="carry_forward", base=base, head=head, reason="No ticket delta"))
            save(path, result)
            return result
    standard = (ROOT / "workflow/review-standard.md").read_text()
    for rules in dict.fromkeys([c["project"]["rules"], c["review"]["extra_rules"]]):
        if rules:
            standard += "\n" + git("show", f"{s['policy']}:{rules}")
    scope = "Review all material defects." if stage == "broad" else "Review only these repairs and affected callers."
    prompt = (f"{standard}\n{scope}\nBase {base}, head {head}. Issue: {json.dumps(context)}\n"
              f"Prior findings: {json.dumps(old.get('pending', {}))}\nDispositions: {json.dumps(decisions)}\n"
              f"Diff:\n{diff}\nAuthor's claims — verify, don't trust:\n{pr['body']}\n")
    required = c["review"]["required"]
    names = [required] if stage in {"final", "late", "late_verify"} else c["review"]["reviewers"]
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        futures = {}
        for name in names:
            role = "Trace promised behavior from entry point through real boundaries."
            if name == required:
                role = "Hunt material defects and regressions." + (" " + role if len(names) == 1 else "")
            futures[name] = pool.submit(provider, name, prompt + role, c["review"]["timeout"], c["review"][name])
        reports = {name: future.result() for name, future in futures.items()}
    for name, response in reports.items():
        response["settings"] = {key: value or "CLI default" for key, value in c["review"][name].items()}
    save(area / f"{stage}-{head}-reports.json", reports)
    need("report" in reports[required], f"Required reviewer unavailable; inspect {stage}-{head}-reports.json")
    pending = {f"{name}-{i}": item for name, response in reports.items()
               for i, item in enumerate(response.get("report", {}).get("must_fix", []), 1)}
    history.append(dict(stage=stage, base=base, head=head, decisions=decisions, reviewers=reports))
    result.update(pending=pending, next={"broad": "repair", "repair": "final", "final": "adjudicate",
                                         "late": "late_verify", "late_verify": "adjudicate"}[stage]
                  if pending else "done")
    save(path, result)
    return result


def dispatch(entry, args):
    parser = argparse.ArgumentParser(prog=entry)
    parser.add_argument("pr", type=int)
    parser.add_argument("--issue", required=True, type=int)
    parser.add_argument("--partial", action="store_true")
    parser.add_argument("--decisions")
    parser.add_argument("--nonbehavioral", help="why the post-repair edit affects only documentation/comments")
    opt = parser.parse_args(args)
    shared = storage() / str(opt.issue)
    with locked(shared / "lock"):
        area, state, c = ticket(opt.issue)
        pr = pr_info(state, opt.pr, opt.partial)
        if entry == "review":
            return review(area, state, c, pr, opt)
        from finish import finish
        result = finish(area, state, c, pr, opt)
        state.update(worker=None, released=True)
        save(shared / "run.json", state)
        return result
