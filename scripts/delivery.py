"""Ticket review, repair scope and handoff commands."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
import json
from pathlib import Path
import re
import subprocess
import tempfile
from pack import ROOT, gh, git, locked, need, read, run, save, storage, ticket, worktrees

FINDING = {"type": "object", "additionalProperties": False,
           "properties": {k: {"type": "string"} for k in ("location", "trigger", "consequence", "criterion_quote")},
           "required": ["location", "trigger", "consequence"]}
FINDING["properties"]["required_outcome"] = {"type": "boolean"}
FINDING["required"].extend(["required_outcome", "criterion_quote"])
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
             type(item["required_outcome"]) is bool and type(item["criterion_quote"]) is str and
             bool(item["criterion_quote"].strip()) == item["required_outcome"] and
             all(isinstance(item[k], str) and item[k].strip() for k in ("location", "trigger", "consequence")), "Incomplete material finding")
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


def tests_or_prose(start, head):
    paths = git("diff", "--name-only", "-z", "--no-renames", start, head).strip("\0").split("\0")
    for name in paths:
        path = Path(name)
        test_path = any(part.lower() in {"test", "tests", "__tests__"} or part.endswith("Tests")
                        for part in path.parts[:-1]) or re.search(r"(^test_|[._](test|spec)\.)", path.name)
        if not test_path and path.suffix.lower() not in {".md", ".rst"}:
            return False
    return True


def qualify(path, result, reviewed, change_size=None):
    result.update(next="done", reviewed_head=reviewed, checked_head=result["head"],
                  change_size=change_size or git("diff", "--shortstat", reviewed, result["head"]) or "0 files changed")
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


def assess(ids, filename, state=None):
    decisions = read(Path(filename)) if filename else {}
    need(type(decisions) is dict and set(decisions) == set(ids), "Supply one disposition per material finding")
    for key, record in decisions.items():
        need(isinstance(record, dict) and record.get("action") in {"fixed", "not_confirmed", "out_of_scope"} and
             isinstance(record.get("evidence"), str) and record["evidence"].strip(), "Explain each disposition")
        if record["action"] == "fixed":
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


def review(area, s, c, pr, opt):
    path = area / "review.json"
    old = read(path) if path.exists() else {}
    head = pr["headRefOid"]
    need(not old or old["pr"] == pr["number"], "Existing review belongs to another PR")
    stage = old.get("next", "broad")
    if stage == "done" and head == old["head"]:
        return old
    if opt.decisions is None and old.get("head") == head and old.get("pending"):
        return old
    decisions = assess(old.get("pending", {}), opt.decisions, s)
    fixed = any(r["action"] == "fixed" for r in decisions.values())
    mechanism = getattr(opt, "mechanism", None)
    if mechanism:
        need(stage == "after_repair" and fixed and mechanism.strip() and mechanism in pr["body"],
             "Describe the new mechanism in the PR and use --mechanism after the repair check")
    result = dict(old, repo=s["repo"], issue=s["issue"], revision=s["revision"], policy=s["policy"],
                  pr=pr["number"], head=head, pending={})
    history = result.setdefault("history", [])
    late_change = stage == "done"
    if late_change:
        stage = "late"
    elif old:
        need(not fixed or old["head"] != head, "Fixed findings need a changed head")
        if fixed:
            need(getattr(opt, "checks", "").strip(), "Record affected checks run on the final head via --checks")
            need(git("merge-base", old["head"], head) == old["head"], "Reviewed history was rewritten")
        history.append(dict(stage="disposition", head=head, findings=old["pending"], decisions=decisions, checks=getattr(opt,"checks","")))
        if not fixed and head != old["head"]:
            late_change = True
            stage = "late"
        elif fixed and stage == "after_broad" and not tests_or_prose(old["head"], head):
            stage = "repair"
        elif mechanism:
            stage = "mechanism"
        else:
            return qualify(path, result, old["reviewed_head"])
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
            return qualify(path, result, old.get("reviewed_head", old["head"]), old.get("change_size", "0 files changed"))
    standard = (ROOT / "workflow/review-standard.md").read_text()
    for rules in dict.fromkeys([c["project"]["rules"], c["review"]["extra_rules"]]):
        if rules:
            standard += "\n" + git("show", f"{s['policy']}:{rules}")
    scope = {
        "broad": "Review all material defects.",
        "repair": "Only report a listed finding left unfixed or a problem introduced by the repair, including "
                  "its callers. A missing path that reaches the broken rule and still fails counts as unfixed. "
                  "Report nothing else.",
        "mechanism": f"Check only the new mechanism ({mechanism}) and direct regressions.",
        "late": "Check only the later change and its direct effects.",
    }[stage]
    prompt = (f"{standard}\n{scope}\nBase {base}, head {head}. Issue: {json.dumps(context)}\n"
              f"Prior findings: {json.dumps(old.get('pending', {}))}\nDispositions: {json.dumps(decisions)}\n"
              f"Diff:\n{diff}\nAuthor's claims — verify, don't trust:\n{pr['body']}\n")
    required = c["review"]["required"]
    names = [required] if stage in {"mechanism", "late"} else c["review"]["reviewers"]
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        futures = {}
        for name in names:
            role = "Trace promised behavior from entry point through real boundaries."
            if name == required:
                role = "Hunt material defects and regressions." + (" " + role if len(names) == 1 else "")
            futures[name] = pool.submit(provider, name, prompt + (role if stage == "broad" else ""), c["review"]["timeout"], c["review"][name])
        reports = {name: future.result() for name, future in futures.items()}
    for name, response in reports.items():
        for finding in response.get("report", {}).get("must_fix", []):
            if finding["required_outcome"] and not quotes_requirement(context["body"], finding["criterion_quote"]):
                # Preserve the defect for triage without giving an unsupported quote extra authority.
                finding["required_outcome"] = False
        response["settings"] = {key: value or "CLI default" for key, value in c["review"][name].items()}
    save(area / f"{stage}-{head}-reports.json", reports)
    need("report" in reports[required], f"Required reviewer unavailable; inspect {stage}-{head}-reports.json")
    pending = {f"{name}-{i}": item for name, response in reports.items()
               for i, item in enumerate(response.get("report", {}).get("must_fix", []), 1)}
    history.append(dict(stage=stage, base=base, head=head, decisions=decisions, reviewers=reports))
    result.update(pending=pending, reviewed_head=head, next={"broad":"after_broad", "repair":"after_repair",
                                                          "mechanism":"settle", "late":"settle"}[stage])
    result.pop("checked_head", None)
    result.pop("change_size", None)
    if not pending:
        return qualify(path, result, head)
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
    parser.add_argument("--approval-ref", help="trusted host reference to the owner reply approving this candidate")
    parser.add_argument("--not-fixed", help="JSON file of remaining suggestions and reasons")
    parser.add_argument("--partial", action="store_true")
    parser.add_argument("--decisions")
    parser.add_argument("--mechanism", help="new mechanism introduced after the repair check")
    parser.add_argument("--checks", default="", help="affected checks run on this repair head")
    opt = parser.parse_args(args)
    shared = storage() / str(opt.issue)
    with locked(shared / "lock"):
        area, state, c = ticket(opt.issue)
        if entry != "review" and state.get("terminal"):
            need(opt.pr == state["terminal"]["pr"], "Terminal record belongs to a different PR")
            return state["terminal"]
        need(Path(git("rev-parse", "--show-toplevel")).resolve() == Path(state["worktree"]).resolve(),
             "Use the dedicated ticket worktree returned by begin")
        if entry == "review":
            return review(area, state, c, pr_info(state, opt.pr, opt.partial), opt)
        from left_open import items, publish
        opt.left_open = items(area, opt.pr, opt.not_fixed)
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
        state["last_finish"] = dict(result, number=opt.pr, partial=opt.partial)
        if result["outcome"] == "waiting_for_human" and c["finish"] == "land":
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
