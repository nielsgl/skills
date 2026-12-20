"""Report a ready PR after the exact reviewed candidate passes expected CI jobs."""
import time

from pack import gh, need, read, save


def ci_status(s, c, pr, base=None, failure_path=None):
    if failure_path:
        failure_path.unlink(missing_ok=True)
    repo = s["repo"]
    workflow = c["ci"]["workflow"]
    endpoint = f"repos/{repo}/actions/workflows/{workflow}/runs"
    query = ("api", "--method", "GET", endpoint, "-f", "per_page=100")
    for attempt in range(11):
        runs = gh(*query, "-f", "event=pull_request", "-f", f"head_sha={pr['headRefOid']}")["workflow_runs"]
        if not runs:
            runs = gh(*query)["workflow_runs"]
        matched = [r for r in runs if r["event"] == "pull_request" and r["head_sha"] == pr["headRefOid"] and
                   (not r["pull_requests"] or any(p["number"] == pr["number"] and p["base"]["ref"] == s["branch"]
                                                  for p in r["pull_requests"]))]
        if matched:
            break
        if attempt < 10:
            time.sleep(30)
    need(matched, "No matching pull-request CI run after five minutes")
    latest = max(matched, key=lambda r: (r["run_number"], r["run_attempt"]))
    need(latest["pull_requests"], "Latest CI run has no PR association; cannot verify the candidate")
    need(latest["status"] == "completed",
         f"CI {latest['status']}/{latest['conclusion']}: {latest['html_url']}")
    if base is not None:
        need(any(p["number"] == pr["number"] and p["base"]["ref"] == s["branch"] and p["base"].get("sha") == base
                 and p.get("head", {}).get("sha") == pr["headRefOid"] for p in latest["pull_requests"]),
             "CI run does not identify this base and candidate; integrate the current base and rerun CI")
    pages = gh("api", "--paginate", "--slurp",
               f"repos/{repo}/actions/runs/{latest['id']}/attempts/{latest['run_attempt']}/jobs?per_page=100")
    jobs = [job for page in pages for job in page["jobs"]]
    failed = [j["name"] for j in jobs if j["name"] in c["ci"]["required_checks"]
              and j["status"] == "completed" and j["conclusion"] in {"failure", "timed_out"}]
    if failure_path and failed:
        save(failure_path, dict(pr=pr["number"], head=pr["headRefOid"], checks=failed, run=latest["html_url"]))
    need(latest["conclusion"] == "success", f"CI {latest['status']}/{latest['conclusion']}: {latest['html_url']}")
    for name in c["ci"]["required_checks"]:
        matches = [j for j in jobs if j["name"] == name]
        need(matches and all(j["status"] == "completed" and j["conclusion"] == "success" for j in matches),
             f"Missing or unsuccessful required job {name} on {latest['html_url']}")
    return latest["html_url"]


def qualifying_review(area, state, pr):
    result = read(area / "review.json")
    need(result["pr"] == pr["number"] and result["repo"] == state["repo"] and result["head"] == pr["headRefOid"]
         and result["revision"] == state["revision"] and result["policy"] == state["policy"]
         and result.get("checked_head") == pr["headRefOid"] and result["next"] == "done", "Current PR head lacks a completed qualifying review")
    from delivery import integration_only
    seen = result.get("reviewed_head")
    head = pr["headRefOid"]
    last = next((entry for entry in reversed(result.get("history", [])) if "reviewers" in entry), {})
    need(seen and last.get("head") == seen and (seen == head or (result.get("carry_base") and integration_only(seen, head, result["carry_base"]))),
         "Final commit was not seen by the last review")
    return result


def repair_available(review, c):
    return not review.get("owner_repair") and bool(c.get("review", {}).get("reviewers"))


def blocker_handoff(review, pr, c, accept=False):
    from acceptance import card, remaining
    result = dict(outcome="waiting_for_human", reason="Confirmed blocker remains after final check",
                pr=pr["url"], head=pr["headRefOid"], reviewed_head=review["reviewed_head"],
                checked_head=review["checked_head"], change_size=review["change_size"])
    repair = repair_available(review, c)
    if remaining(review) and (accept or repair):
        result["owner_prompt"] = card(pr, remaining(review), repair=repair, accept=accept)
    return result


def finish(area, state, c, pr, opt):
    result = qualifying_review(area, state, pr)
    if state.get("visual"):
        from visual import check
        check(state)
    if result.get("remaining_blockers"):
        return blocker_handoff(result, pr, c)
    waiting = owner_evidence(area,state,c,pr,result,opt)
    if waiting:
        return waiting
    checks = ci_status(state, c, pr, pr["baseRefOid"], area / "failed-required-check.json") if c["ci"]["workflow"] else "unconfigured"
    issue = gh("api", f"repos/{state['repo']}/issues/{opt.issue}")
    need(issue["state"] == "open", "Ticket no longer open")
    names = {label["name"] for label in issue["labels"]}
    human = c["labels"]["human"] in names
    # Refresh identity after waiting on GitHub. This stage has no merge side effects.
    from delivery import pr_info
    refreshed = pr_info(state, opt.pr, opt.partial)
    need(refreshed["headRefOid"] == result["head"], "Candidate moved")
    if c["ci"]["workflow"]:
        need(refreshed["baseRefOid"] == pr["baseRefOid"], "CI base moved during verification")
    return dict(outcome="waiting_for_human" if human else "ready_pr", pr=pr["url"], head=result["head"],
                ci=checks, issue=opt.issue, pack=state["revision"], reviewed_head=result["reviewed_head"],
                checked_head=result["checked_head"], change_size=result["change_size"])


def owner_evidence(area, state, c, pr, review, opt):
    """Keep operator evidence pinned to the exact tree and PR body on every finish."""
    from acceptance import APPROVE, OBSERVED, evidence_prompt, chat_reply
    from pack import save
    checks = review.get("owner_checks", {})
    if not checks:
        return None
    human = c["labels"]["human"] in {v["name"] for v in gh("api", f"repos/{state['repo']}/issues/{state['issue']}")["labels"]}
    offer_merge = human and c["landing"]["chat_approval"] and c["finish"] == "land" and not opt.partial
    prompt = evidence_prompt(pr, checks, offer_merge)
    receipt = review.get("owner_observation", {})
    if receipt.get("head") != pr["headRefOid"] or receipt.get("checks") != checks:
        ref = getattr(opt, "observation_ref", None)
        if not ref:
            return dict(outcome="waiting_for_human", reason="Operator evidence required", pr=pr["url"],
                        head=pr["headRefOid"], pending_checks=checks, owner_prompt=prompt)
        replies = {OBSERVED}
        if offer_merge:
            replies.add(f"{OBSERVED} {APPROVE}")
        if ref.startswith("https://"):
            import re
            match = re.fullmatch(re.escape(pr["url"]) + r"#issuecomment-(\d+)", ref)
            need(match, "Use a source comment on this PR")
            note = gh("api", f"repos/{state['repo']}/issues/comments/{match[1]}")
            need(note["html_url"] == ref and note["user"]["login"].casefold() in {v.casefold() for v in c["owners"]},
                 "Observation must come from a configured owner on this PR")
            expected = "\n".join([pr["headRefOid"], *sorted(set(checks.values())), OBSERVED])
            need(note["body"].strip() == expected, "Owner comment must confirm these checks on this head")
            receipt = dict(owner=note["user"]["login"], head=pr["headRefOid"], ref=ref, reply=OBSERVED)
        else:
            receipt = chat_reply(state, c["owners"], pr, prompt, replies, ref)
        receipt["checks"] = dict(checks)
    need(all(check in pr["body"] for check in checks.values()) and receipt["reply"] in pr["body"] and receipt["ref"] in pr["body"],
         "Record the operator checks, owner reply and source message ID in the PR body")
    review["owner_observation"] = receipt
    save(area / "review.json", review)
    return None
