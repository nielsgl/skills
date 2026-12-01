"""Report a ready PR after the exact reviewed candidate passes expected CI jobs."""
from pack import gh, need, read


def ci_status(s, c, pr, base=None):
    repo = s["repo"]
    workflow = c["ci"]["workflow"]
    runs = gh("api", "--method", "GET", f"repos/{repo}/actions/workflows/{workflow}/runs",
              "-f", "event=pull_request", "-f", f"head_sha={pr['headRefOid']}", "-f", "per_page=100")
    matched = [r for r in runs["workflow_runs"] if r["head_sha"] == pr["headRefOid"] and
               (not r["pull_requests"] or any(p["number"] == pr["number"] and p["base"]["ref"] == s["branch"] for p in r["pull_requests"]))]
    need(matched, "No matching pull-request CI run yet")
    latest = max(matched, key=lambda r: (r["run_number"], r["run_attempt"]))
    need(latest["pull_requests"], "Latest CI run has no PR association; cannot verify the candidate")
    need(latest["status"] == "completed" and latest["conclusion"] == "success",
         f"CI {latest['status']}/{latest['conclusion']}: {latest['html_url']}")
    if base is not None:
        need(any(p["number"] == pr["number"] and p["base"].get("sha") == base
                 and p.get("head", {}).get("sha") == pr["headRefOid"] for p in latest["pull_requests"]),
             "CI run does not identify this base and candidate; integrate the current base and rerun CI")
    pages = gh("api", "--paginate", "--slurp",
               f"repos/{repo}/actions/runs/{latest['id']}/attempts/{latest['run_attempt']}/jobs?per_page=100")
    jobs = [job for page in pages for job in page["jobs"]]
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


def blocker_handoff(review, pr):
    return dict(outcome="waiting_for_human", reason="Confirmed blocker remains after final check",
                pr=pr["url"], head=pr["headRefOid"], reviewed_head=review["reviewed_head"],
                checked_head=review["checked_head"], change_size=review["change_size"])


def finish(area, state, c, pr, opt):
    result = qualifying_review(area, state, pr)
    if result.get("remaining_blockers"):
        return blocker_handoff(result, pr)
    checks = ci_status(state, c, pr) if c["ci"]["workflow"] else "unconfigured"
    issue = gh("api", f"repos/{state['repo']}/issues/{opt.issue}")
    need(issue["state"] == "open", "Ticket no longer open")
    names = {label["name"] for label in issue["labels"]}
    human = c["labels"]["human"] in names
    # Refresh identity after waiting on GitHub. This stage has no merge side effects.
    from delivery import pr_info
    need(pr_info(state, opt.pr, opt.partial)["headRefOid"] == result["head"], "Candidate moved")
    return dict(outcome="waiting_for_human" if human else "ready_pr", pr=pr["url"], head=result["head"],
                ci=checks, issue=opt.issue, pack=state["revision"], reviewed_head=result["reviewed_head"],
                checked_head=result["checked_head"], change_size=result["change_size"])
