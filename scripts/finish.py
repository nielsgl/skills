"""Report a ready PR after the exact reviewed candidate passes expected CI jobs."""
from pack import gh, need, read


def ci_status(s, c, pr):
    repo = s["repo"]
    workflow = c["ci"]["workflow"]
    runs = gh("api", "--method", "GET", f"repos/{repo}/actions/workflows/{workflow}/runs",
              "-f", "event=pull_request", "-f", f"head_sha={pr['headRefOid']}", "-f", "per_page=100")
    matched = [r for r in runs["workflow_runs"] if r["head_sha"] == pr["headRefOid"] and
               any(p["number"] == pr["number"] and p["base"]["ref"] == s["branch"] for p in r["pull_requests"])]
    need(matched, "No matching pull-request CI run yet")
    latest = max(matched, key=lambda r: (r["run_number"], r["run_attempt"]))
    need(latest["status"] == "completed" and latest["conclusion"] == "success",
         f"CI {latest['status']}/{latest['conclusion']}: {latest['html_url']}")
    pages = gh("api", "--paginate", "--slurp",
               f"repos/{repo}/actions/runs/{latest['id']}/attempts/{latest['run_attempt']}/jobs?per_page=100")
    jobs = [job for page in pages for job in page["jobs"]]
    for name in c["ci"]["required_checks"]:
        matches = [j for j in jobs if j["name"] == name]
        need(matches and all(j["status"] == "completed" and j["conclusion"] == "success" for j in matches),
             f"Missing or unsuccessful required job {name} on {latest['html_url']}")
    return latest["html_url"]


def finish(area, state, c, pr, opt):
    result = read(area / "review.json")
    need(result["pr"] == pr["number"] and result["repo"] == state["repo"] and result["head"] == pr["headRefOid"]
         and result["revision"] == state["revision"] and result["policy"] == state["policy"]
         and result["next"] == "done", "Current PR head lacks a completed qualifying review")
    if not c["ci"]["workflow"]:
        return dict(outcome="blocked", handoff="open_pr", pr=pr["url"], head=result["head"],
                    ci="unconfigured", reason="Local checks only; automatic landing unavailable")
    checks = ci_status(state, c, pr)
    issue = gh("api", f"repos/{state['repo']}/issues/{opt.issue}")
    need(issue["state"] == "open", "Ticket no longer open")
    names = {label["name"] for label in issue["labels"]}
    human = c["labels"]["human"] in names
    # Refresh identity after waiting on GitHub. This stage has no merge side effects.
    from delivery import pr_info
    need(pr_info(state, opt.pr, opt.partial)["headRefOid"] == result["head"], "Candidate moved")
    return dict(outcome="waiting_for_human" if human else "ready_pr", pr=pr["url"], head=result["head"],
                ci=checks, issue=opt.issue, pack=state["revision"])
