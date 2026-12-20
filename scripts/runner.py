"""Plan and reconcile one PRD. Host workers receive durable launch reservations."""
from collections import Counter
import argparse
import json
import os
from pathlib import Path
import uuid

from pack import config, CONFIG, gh, git, locked, need, read, save, storage, require_ready, worktrees
from left_open import proposal_ids, reconcile_parent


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
        if worker.get("failed"):
            outcomes[k] = dict(outcome="failed", reason="worker failed after retry", thread=worker["thread"])
        elif worker and not worker.get("thread"):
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
            worker.update(previous=worker["thread"], previous_worktree=worker.pop("worktree", None) or (rec or {}).get("worktree"), from_worker=owner, thread=None,
                          attempt=2, token=uuid.uuid4().hex)
            starts.append(dict(issue=int(k), title=issue["title"], **worker))
            occupied.add(k)
        elif worker:
            if host == "waiting":
                occupied.add(k)
            if host == "failed":
                worker["failed"] = True
            outcomes[k] = dict(outcome={"waiting":"blocked", "failed":"failed"}.get(host, "unknown"),
                               reason=f"worker {host}; no verified finish", thread=worker["thread"])
        elif issue["state"] != "open":
            outcomes[k] = dict(outcome="unknown", reason="closed without verified finish")
    for k in state["workers"].keys() - issues.keys():
        outcomes[k] = dict(outcome="unknown", reason="ticket missing from tracker inventory")
    if sum(bool(w.get("failed")) for w in state["workers"].values()) >= 2:
        state["halted"] = True
    dependency_waits = {}
    for k in sorted(issues, key=int):
        if k in outcomes or k in occupied:
            continue
        issue = issues[k]
        tags = {x["name"] for x in issue["labels"]}
        count = (issue.get("issue_dependencies_summary") or {}).get("blocked_by")
        if type(count) is not int:
            outcomes[k] = dict(outcome="unknown", reason="missing dependency data")
            continue
        predecessors = set(state["before"].get(k, [])) - merged
        reason = None
        if state.get("halted"):
            reason = "batch halted after two tickets failed"
        elif labels["operator"] in tags or labels["ready"] not in tags:
            reason = "operator prerequisite or missing ready label"
        elif issue["assignees"] or (records.get(k) or {}).get("worker"):
            reason = "already assigned or claimed"
        elif count or predecessors:
            dependency_waits[k] = (count, predecessors)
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
        starts.append(dict(issue=int(k), title=issue["title"], **worker))
        occupied.add(k)
    # Keep a schedule for dependents of open handoffs, even when no worker occupies a slot.
    handoffs = {k for k, row in outcomes.items() if row["outcome"] in {"ready_pr", "waiting_for_human"}}
    waiting = False
    if handoffs and not occupied and not state.get("halted") and (state["max"] is None or len(state["workers"]) < state["max"]):
        for k, (count, predecessors) in dependency_waits.items():
            if handoffs.intersection(predecessors):
                waiting = True
                break
            if count:
                pages = gh("api", "--paginate", "--slurp", f"repos/{repo}/issues/{k}/dependencies/blocked_by?per_page=100")
                if any(str(dep["number"]) in handoffs and dep["state"] == "open" and
                       dep.get("html_url") == issues[str(dep["number"])]["html_url"] for page in pages for dep in page):
                    waiting = True
                    break
    return dict(start=starts, recover=recover, occupied=sorted(occupied), tickets=outcomes, done=not occupied and not waiting)


def codex_turn(thread, latest=False):
    if not thread:
        return None
    try:
        session_id = str(uuid.UUID(thread))
    except ValueError:
        return None
    sessions = Path(os.environ.get("CODEX_HOME", Path.home()/".codex")) / "sessions"
    for log in sessions.glob(f"*/*/*/rollout-*-{session_id}.jsonl"):
        result = None
        with log.open("rb") as stream:
            try:
                meta = json.loads(stream.readline())["payload"]
            except (KeyError, ValueError):
                return None
            for line in stream:
                if b'"turn_context"' not in line[:160]:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get("type") == "turn_context":
                    turn = record["payload"]
                    full = turn.get("sandbox_policy", {}).get("type") == "danger-full-access"
                    result = dict(origin=meta.get("cwd"), access="full" if full and turn.get("approval_policy") == "never" else "restricted")
                    if not latest:
                        break
        return result
    return None


def require_coordinator():
    primary = Path(worktrees()[0]["worktree"]).resolve()
    need(Path(git("rev-parse","--show-toplevel")).resolve() == primary,
         f"Start the Codex coordinator in the project's primary checkout: {primary}")
    turn = codex_turn(os.environ.get("CODEX_THREAD_ID"), latest=True)
    need(turn and turn.get("origin") and Path(turn["origin"]).resolve() == primary,
         f"Launch the coordinator chat in the primary checkout {primary}")
    need(turn["access"] == "full",
         "Start the Codex coordinator with Full access; its current turn must confirm that mode")


def main(args):
    p = argparse.ArgumentParser(prog="run-tickets")
    p.add_argument("command", choices=["inspect", "preflight", "next", "started", "threads", "watch", "closeout"])
    p.add_argument("parent", type=int)
    p.add_argument("--proposal", help="closeout proposal JSON file")
    p.add_argument("--new", action="store_true", help="begin another batch after closeout")
    p.add_argument("--host", choices=["codex","claude"], default="codex" if os.environ.get("CODEX_THREAD_ID") else "claude")
    p.add_argument("--schedule-id")
    p.add_argument("--pass-result", choices=["ok","failed","removed"])
    p.add_argument("--worktree", help="worker checkout reported by the host")
    p.add_argument("--order", help="JSON lists in landing order, e.g. [[4,5]]")
    p.add_argument("--parallel", type=int, default=2)
    p.add_argument("--max-tickets", type=int)
    p.add_argument("--issue", type=int)
    p.add_argument("--token")
    p.add_argument("--thread")
    p.add_argument("--statuses", default="{}", help="JSON object of thread IDs to host states")
    opt = p.parse_args(args)
    if opt.host == "codex" and opt.command in {"preflight", "next"}:
        require_coordinator()
    if opt.command == "preflight":
        from visual import preflight
        preflight(config(git("show", f"HEAD:{CONFIG}")), "HEAD")
        return {"host": opt.host, "ready": True}
    area = storage() / "prd" / str(opt.parent)
    path = area/"run.json"
    with locked(area/"lock"):
        state = read(path) if path.exists() else {}
        if opt.command == "threads":
            return state.get("workers", {})
        if opt.command == "watch":
            watch_path = area/"watch.json"
            watch = read(watch_path) if watch_path.exists() else dict(failures=0, schedule=None)
            if opt.schedule_id:
                watch["schedule"] = opt.schedule_id
            if opt.pass_result == "removed":
                watch.update(schedule=None, failures=0)
            elif opt.pass_result == "failed":
                watch["failures"] += 1
            elif opt.pass_result == "ok":
                watch["failures"] = 0
            save(watch_path, watch)
            return watch
        if opt.command == "started":
            worker = state["workers"][str(opt.issue)]
            need(opt.thread and worker["token"] == opt.token and worker["thread"] in (None, opt.thread),
                 "Launch reservation does not match")
            worker["thread"] = opt.thread
            if opt.worktree:
                worker["worktree"] = opt.worktree
            save(path, state)
            return worker
        watch_path = area/"watch.json"
        if opt.command == "next" and watch_path.exists():
            need(read(watch_path)["failures"] < 3, "Coordinator paused after three failed passes; resume explicitly")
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
                    if outcome == "waiting_for_human":
                        receipt = records[k].get("last_finish", {})
                        state["latest"][k].update(reason=receipt.get("reason", "Owner approval required"),
                                                 pending_checks=receipt.get("pending_checks", {}),
                                                 owner_prompt=receipt.get("owner_prompt"))
                    if outcome == "merged_unverified":
                        unverified.append((k, int(url.rsplit("/", 1)[1])))
                elif state["latest"].get(k, {}).get("pr"):
                    state["latest"][k] = dict(outcome="unknown", reason="previously reported PR no longer verifies")
                elif issue["state"] == "closed":
                    state["latest"][k] = dict(outcome="closed", reason=issue.get("state_reason") or "GitHub supplied no close reason")
            for k, row in state["latest"].items():
                worker = state["workers"].get(k, {})
                rec = records.get(k, {})
                receipt = rec.get("terminal") or rec.get("last_finish") or {}
                row["review_counts"] = receipt.get("review_counts")
                row.update(thread=worker.get("thread") or rec.get("worker"),
                           worktree=rec.get("worktree") or worker.get("worktree"))
                if worker.get("previous"):
                    row["previous_thread"] = worker["previous"]
                    row["previous_worktree"] = worker.get("previous_worktree")
            groups = read(Path(opt.proposal)) if opt.proposal else None
            left = reconcile_parent(repo, opt.parent, issues, unverified, groups)
            if groups is None and proposal_ids(left):
                if not state.get("closed_out") or state.get("left_open") != left:
                    state["closed_out"] = False
                    save(path, state)
                    return dict(proposal_needed=True, finding_ids=sorted(proposal_ids(left)), left_open=left)
                reconcile_parent(repo, opt.parent, issues, unverified, state["proposal"])
            if groups is not None:
                state["proposal"] = groups
            state["left_open"] = left
            state["closed_out"] = True
            save(path, state)
            batch = {k: row for k,row in state["latest"].items() if k in state["workers"]}
            earlier = Counter(row["outcome"] for k,row in state["latest"].items()
                              if k not in batch and (issues.get(k, {}).get("state") == "closed" or row.get("pr")))
            return dict(tickets=state["latest"], left_open=left, batch=batch, earlier=dict(earlier),
                        parent_url=f"https://github.com/{repo}/issues/{opt.parent}")
        if opt.new and state:
            need(state.get("closed_out"), "Close out the prior batch before starting another")
            save(area / f"previous-{uuid.uuid4().hex}.json", state)
            state = {}
        if not state:
            need(opt.parallel > 0 and (opt.max_tickets is None or opt.max_tickets > 0),
                 "Supply a positive parallel count and ticket limit")
            state = dict(repo=repo, parallel=opt.parallel,
                         max=opt.max_tickets, workers={})
        if opt.order is not None or not state.get("explicit_order_policy"):
            state["before"] = order(json.loads(opt.order or "[]"), issues)
            state["explicit_order_policy"] = True
        need(state["repo"] == repo, "Run belongs to another repository")
        statuses = json.loads(opt.statuses)
        need(isinstance(statuses, dict) and all(s in {"running","waiting","finished","failed"} for s in statuses.values()),
             "Unknown host status")
        result = reconcile(state, repo, labels, issues, statuses, records)
        events = []
        prior = state.get("latest", {})
        for k, row in result["tickets"].items():
            if k in state["workers"] and row != prior.get(k):
                events.append(f"#{k}: {row['outcome']} ({row.get('pr') or row.get('reason')})")
        for k, worker in state["workers"].items():
            tid = worker.get("thread")
            if opt.host == "codex" and tid and worker.get("checked_access") != tid:
                turn = codex_turn(tid)
                if turn:
                    worker["checked_access"] = tid
                    worker["access"] = turn["access"]
        if state.get("halted") and not state.get("reported_halt"):
            events.append("Two tickets failed after retry; this batch starts no new tickets")
            state["reported_halt"] = True
        result["events"] = events
        state["done"] = result["done"]
        state["latest"] = result["tickets"]
        save(path, state)
        return result
