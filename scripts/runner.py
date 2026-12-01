"""Plan and reconcile one PRD. Host workers receive durable launch reservations."""
import argparse
import json
from pathlib import Path
import uuid

from pack import config, CONFIG, gh, git, locked, need, read, save, storage, require_ready, worktrees
from left_open import reconcile_parent


def inventory(parent):
    target = gh("repo", "view", "--json", "nameWithOwner,defaultBranchRef")
    repo, branch = target["nameWithOwner"], target["defaultBranchRef"]["name"]
    git("fetch", "--quiet", "origin", f"refs/heads/{branch}")
    policy = config(git("show", f"FETCH_HEAD:{CONFIG}"))
    need(policy["repo"].casefold() in {"", repo.casefold()} and policy["default_branch"] in {"", branch},
         "Project configuration disagrees with the tracker")
    pages = gh("api", "--paginate", "--slurp", f"repos/{repo}/issues/{parent}/sub_issues?per_page=100")
    return repo, policy["labels"], {str(i["number"]): i for page in pages for i in page}


def order(plan, issues):
    need(isinstance(plan, list) and all(type(group) is list and len(group) >= 2 for group in plan),
         "Supply ordered lists of overlapping ticket numbers, or []")
    before = {k: set() for k in issues}
    for group in plan:
        need(all(type(n) is int and str(n) in issues for n in group), "Order names an unknown ticket")
        for first, later in zip(group, group[1:]):
            before[str(later)].add(str(first))
    remaining = set(issues)
    while remaining:
        free = {k for k in remaining if not before[k] & remaining}
        need(free, "Overlapping ticket orders contain a cycle")
        remaining -= free
    return {k: sorted(v) for k, v in before.items()}


def verified(repo, issue, record):
    if not record or record["repo"] != repo or record["issue"] != issue["number"]:
        return None
    result = record.get("terminal") or record.get("last_finish")
    if not result or result.get("partial"):
        return None
    number = result.get("number") or result["pr"]
    if type(number) is not int:
        return None
    pr = gh("pr", "view", str(number), "--repo", repo, "--json",
            "state,isDraft,headRefOid,mergeCommit,url,closingIssuesReferences")
    links = pr["closingIssuesReferences"]
    if len(links) != 1 or links[0]["url"].casefold() != issue["html_url"].casefold():
        return None
    if pr["state"] == "MERGED" and issue["state"] == "closed":
        exact = result.get("merged") == pr["mergeCommit"]["oid"] and result.get("head") == pr["headRefOid"]
        return ("merged" if exact and result["outcome"] == "merged" else "merged_unverified", pr["url"])
    if (pr["state"] == "OPEN" and issue["state"] == "open" and not pr["isDraft"]
            and pr["headRefOid"] == result["head"] and result["outcome"] in {"ready_pr", "waiting_for_human"}):
        return result["outcome"], pr["url"]
    return None


def reconcile(state, repo, labels, issues, statuses, records):
    starts, recover, outcomes, occupied = [], [], {}, set()
    merged = set()
    for k, issue in issues.items():
        rec = records.get(k)
        confirmed = verified(repo, issue, rec)
        worker = state["workers"].get(k, {})
        host = statuses.get(worker.get("thread"))
        if confirmed:
            outcome, url = confirmed
            outcomes[k] = dict(outcome=outcome, pr=url)
            if outcome in {"merged", "merged_unverified"}:
                merged.add(k)
            continue
        if worker and not worker.get("thread"):
            recover.append(dict(issue=int(k), token=worker["token"]))
            occupied.add(k)
        elif worker and host in {None, "running"}:
            occupied.add(k)
        elif worker and host == "failed" and worker["attempt"] == 1 and issue["state"] == "open":
            try:
                require_ready(issue, {"labels":labels})
            except ValueError as exc:
                outcomes[k] = dict(outcome="unknown" if (issue.get("issue_dependencies_summary") or {}).get("blocked_by") is None
                                    else "blocked", reason=str(exc))
                continue
            owner = (rec or {}).get("worker")
            if owner and owner not in {worker["thread"], worker["token"]}:
                outcomes[k] = dict(outcome="unknown", reason="claim belongs to a different worker")
                continue
            worker.update(previous=worker["thread"], from_worker=owner, thread=None,
                          attempt=2, token=uuid.uuid4().hex)
            starts.append(dict(issue=int(k), **worker))
            occupied.add(k)
        elif worker:
            outcomes[k] = dict(outcome={"waiting":"blocked", "failed":"failed"}.get(host, "unknown"),
                               reason=f"worker {host}; no verified finish", thread=worker["thread"])
        elif issue["state"] != "open":
            outcomes[k] = dict(outcome="unknown", reason="closed without verified finish")
    for k in state["workers"].keys() - issues.keys():
        outcomes[k] = dict(outcome="unknown", reason="ticket missing from tracker inventory")
    for k in sorted(issues, key=int):
        if k in outcomes or k in occupied:
            continue
        issue = issues[k]
        tags = {x["name"] for x in issue["labels"]}
        count = (issue.get("issue_dependencies_summary") or {}).get("blocked_by")
        if k not in state["before"] or type(count) is not int:
            outcomes[k] = dict(outcome="unknown", reason="missing order assessment or dependency data")
            continue
        predecessors = set(state["before"][k]) - merged
        reason = None
        if labels["operator"] in tags or labels["ready"] not in tags:
            reason = "operator prerequisite or missing ready label"
        elif issue["assignees"] or (records.get(k) or {}).get("worker"):
            reason = "already assigned or claimed"
        elif count or predecessors:
            reasons = ([f"{count} open dependencies"] if count else [])
            if predecessors:
                reasons.append("awaiting " + ", ".join("#" + n for n in sorted(predecessors, key=int)))
            reason = "; ".join(reasons)
        elif len(occupied) >= state["parallel"] or (state["max"] is not None and len(state["workers"]) >= state["max"]):
            reason = "capacity or requested ticket limit"
        if reason:
            outcomes[k] = dict(outcome="blocked", reason=reason)
            continue
        worker = dict(token=uuid.uuid4().hex, thread=None, attempt=1)
        state["workers"][k] = worker
        starts.append(dict(issue=int(k), **worker))
        occupied.add(k)
    return dict(start=starts, recover=recover, occupied=sorted(occupied), tickets=outcomes, done=not occupied)


def archive_candidates(outcomes, workers, statuses, records):
    candidates = []
    for k, result in outcomes.items():
        worker = workers.get(k, {})
        if (result["outcome"] != "merged" or worker.get("archive_result")
                or statuses.get(worker.get("thread")) != "finished"):
            continue
        rec = records[k]
        path = Path(rec["worktree"])
        if rec.get("managed") or not path.is_dir():
            continue
        registered = worktrees()
        if path.resolve() not in {Path(e["worktree"]).resolve() for e in registered[1:]}:
            continue
        branch = git("-C", str(path), "branch", "--show-current")
        if (branch in {"", rec["ticket_branch"]} and git("-C", str(path), "rev-parse", "HEAD") == rec["terminal"]["head"]
                and not git("-C", str(path), "status", "--porcelain", "--untracked-files=all", "--ignored")):
            candidates.append(dict(issue=int(k), thread=worker["thread"], path=str(path)))
    return candidates


def main(args):
    p = argparse.ArgumentParser(prog="run-tickets")
    p.add_argument("command", choices=["inspect", "next", "started", "threads", "archived", "closeout"])
    p.add_argument("parent", type=int)
    p.add_argument("--new", action="store_true", help="begin another batch after closeout")
    p.add_argument("--archive-result", choices=["archived", "retained"])
    p.add_argument("--order", help="JSON lists in landing order, e.g. [[4,5]]")
    p.add_argument("--parallel", type=int, default=2)
    p.add_argument("--max-tickets", type=int)
    p.add_argument("--issue", type=int)
    p.add_argument("--token")
    p.add_argument("--thread")
    p.add_argument("--statuses", default="{}", help="JSON object of thread IDs to host states")
    opt = p.parse_args(args)
    area = storage() / "prd" / str(opt.parent)
    path = area/"run.json"
    with locked(area/"lock"):
        state = read(path) if path.exists() else {}
        if opt.command == "threads":
            return state.get("workers", {})
        if opt.command == "archived":
            worker = state["workers"][str(opt.issue)]
            need(opt.archive_result and opt.thread and worker["thread"] == opt.thread and
                 any(entry["issue"] == opt.issue for entry in state.get("archive", [])), "No matching archive request")
            worker["archive_result"] = opt.archive_result
            save(path, state)
            return worker
        if opt.command == "started":
            worker = state["workers"][str(opt.issue)]
            need(opt.thread and worker["token"] == opt.token and worker["thread"] in (None, opt.thread),
                 "Launch reservation does not match")
            worker["thread"] = opt.thread
            save(path, state)
            return worker
        repo, labels, issues = inventory(opt.parent)
        if opt.command == "inspect":
            return list(issues.values())
        records = {}
        for k in issues:
            record = storage()/k/"run.json"
            if record.exists():
                records[k] = read(record)
        if opt.command == "closeout":
            need(state and state.get("done"), "Run next and reconcile active workers before closeout")
            unverified = []
            for k, issue in issues.items():
                current = verified(repo, issue, records.get(k))
                if current:
                    outcome, url = current
                    state["latest"][k] = dict(outcome=outcome, pr=url)
                    if outcome == "merged_unverified":
                        unverified.append((k, int(url.rsplit("/", 1)[1])))
                elif state["latest"].get(k, {}).get("pr"):
                    state["latest"][k] = dict(outcome="unknown", reason="previously reported PR no longer verifies")
            left = reconcile_parent(repo, opt.parent, issues, unverified)
            state["closed_out"] = True
            save(path, state)
            return dict(tickets=state["latest"], left_open=left)
        if opt.new and state:
            need(state.get("closed_out"), "Close out the prior batch before starting another")
            save(area / f"previous-{uuid.uuid4().hex}.json", state)
            state = {}
        if not state:
            need(opt.order is not None and opt.parallel > 0 and (opt.max_tickets is None or opt.max_tickets > 0),
                 "Inspect the tickets first; supply --order, a positive parallel count and ticket limit")
            state = dict(before=order(json.loads(opt.order), issues), repo=repo, parallel=opt.parallel,
                         max=opt.max_tickets, workers={})
        need(state["repo"] == repo, "Run belongs to another repository")
        statuses = json.loads(opt.statuses)
        need(isinstance(statuses, dict) and all(s in {"running","waiting","finished","failed"} for s in statuses.values()),
             "Unknown host status")
        result = reconcile(state, repo, labels, issues, statuses, records)
        result["archive"] = archive_candidates(result["tickets"], state["workers"], statuses, records)
        state["archive"] = result["archive"]
        state["done"] = result["done"]
        state["latest"] = result["tickets"]
        save(path, state)
        return result
