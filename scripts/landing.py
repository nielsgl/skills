"""Squash a qualified candidate and reconcile interrupted closeout."""
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote

from delivery import pr_info
from finish import ci_status, qualifying_review
from pack import git, gh, need, read, run, save


def tip(s):
    branch = quote(s["branch"], safe="")
    return gh("api", f"repos/{s['repo']}/branches/{branch}")["commit"]["sha"]


def check_policy(s, c):
    default = gh("api", f"repos/{s['repo']}")["default_branch"]
    need(default == s["branch"], "The default branch changed; inspect the project policy")
    if c["landing"]["base"] == "protected":
        branch = quote(default, safe="")
        protection = gh("api", f"repos/{s['repo']}/branches/{branch}/protection")
        checks = protection.get("required_status_checks") or {}
        need(checks.get("strict") and (checks.get("checks") or checks.get("contexts")) and
             protection.get("enforce_admins", {}).get("enabled"),
             "Cannot confirm enforced strict checks. Reconcile the published landing mode")


def issue_data(s):
    return gh("api", f"repos/{s['repo']}/issues/{s['issue']}")


def approved(s, c, pr, ref):
    owners = {name.casefold() for name in c["owners"]}
    latest = {}
    pages = gh("api", "--paginate", "--slurp", f"repos/{s['repo']}/pulls/{pr['number']}/reviews?per_page=100")
    for page in pages:
        for review in page:
            if review["state"] in {"APPROVED", "DISMISSED", "CHANGES_REQUESTED"}:
                latest[review["user"]["login"].casefold()] = review
    if any(v["state"] == "APPROVED" and v["commit_id"] == pr["headRefOid"]
           for name, v in latest.items() if name in owners):
        return True
    # The host integration is installed by the operator outside every ticket checkout.
    # It must resolve the original user message, its identity and the question it answered.
    verifier = Path.home() / ".config/ticket-workflow/verify-chat-approval"
    if not ref or not verifier.is_file():
        return False
    reply = json.loads(run(str(verifier), s["repo"], str(pr["number"]), pr["headRefOid"], ref,
                           cwd=verifier.parent, stdin=subprocess.DEVNULL))
    return (reply.get("approved") is True and reply.get("ref") == ref and reply.get("repo") == s["repo"]
            and reply.get("pr") == pr["number"] and reply.get("head") == pr["headRefOid"]
            and reply.get("login", "").casefold() in owners)


def permission(s, c, pr, ref):
    issue = issue_data(s)
    need(issue["state"] == "open", "Ticket is no longer open")
    count = (issue.get("issue_dependencies_summary") or {}).get("blocked_by")
    need(type(count) is int and count == 0, "Ticket blockers are open or unknown")
    human = c["labels"]["human"] in {label["name"] for label in issue["labels"]}
    return not human or approved(s, c, pr, ref)


def observed_checks(s, c, pr, base):
    if c["ci"]["workflow"]:
        return {"ci": ci_status(s, c, pr, base)}
    commands = c["landing"]["local_checks"] or [
        c["checks"][name] for name in ("focused", "fast", "native", "app_smoke") if c["checks"][name].strip()
    ]
    need(commands, "No local checks configured; cannot land")
    for command in dict.fromkeys(commands):
        need(git("rev-parse", "HEAD") == pr["headRefOid"] and not git("status", "--porcelain"),
             "Local check requires a clean candidate")
        subprocess.run(["sh", "-ec", command], stdout=sys.stderr, check=True)
    need(git("rev-parse", "HEAD") == pr["headRefOid"] and not git("status", "--porcelain"),
         "Local checks changed the candidate")
    return {"local": commands}


def resolution_note(s, pr, proof, merged_sha):
    marker = f"<!-- ticket-workflow {pr['number']} {proof['head']} -->"
    endpoint = f"repos/{s['repo']}/issues/{s['issue']}/comments"
    login = gh("api", "user")["login"]
    pages = gh("api", "--paginate", "--slurp", endpoint + "?per_page=100")
    if not any(marker in c["body"] and c["user"]["login"] == login for page in pages for c in page):
        body = f"Completed by {pr['url']} ({merged_sha}). Checked head: {proof['head']}. Checks: {proof['checks']}.\n\n{marker}"
        gh("api", "--method", "POST", endpoint, "-f", f"body={body}")


def closeout(s, pr, proof):
    need(proof and proof["repo"] == s["repo"] and proof["issue"] == s["issue"]
         and proof["pr"] == pr["number"] and proof["head"] == pr["headRefOid"], "Merged PR lacks matching landing proof")
    links = pr["closingIssuesReferences"]
    need(pr["baseRefName"] == s["branch"] and len(links) == 1 and links[0]["number"] == s["issue"]
         and links[0]["url"].lower().endswith(f"/{s['repo']}/issues/{s['issue']}".lower()),
         "Merged PR no longer identifies this ticket and base; inspect before closeout")
    sha = pr["mergeCommit"]["oid"]
    commit = gh("api", f"repos/{s['repo']}/git/commits/{sha}")
    need(commit["tree"]["sha"] == proof["tree"] and [p["sha"] for p in commit["parents"]] == [proof["base"]],
         f"PR merged at {sha} with an untested combination; inspect the landed tree before closeout")
    if proof["resolution_comment"]:
        resolution_note(s, pr, proof, sha)
    issue = issue_data(s)
    if issue["state"] != "closed":
        run("gh", "issue", "close", str(s["issue"]), "--repo", s["repo"])
        need(issue_data(s)["state"] == "closed", "Issue closeout not yet confirmed")
    return dict(outcome="merged", merged=sha, url=pr["url"], **proof)


def view(s, number):
    return gh("pr", "view", str(number), "--repo", s["repo"], "--json",
              "number,state,url,headRefOid,mergeCommit,closingIssuesReferences,baseRefName")


def land(area, s, c, opt):
    record = area / f"land-{opt.pr}.json"
    current = view(s, opt.pr)
    if current["state"] == "MERGED":
        return closeout(s, current, read(record) if record.exists() else None)
    pr = pr_info(s, opt.pr, False)
    review = qualifying_review(area, s, pr)
    head = pr["headRefOid"]
    check_policy(s, c)
    waiting = dict(outcome="waiting_for_human", pr=pr["url"], head=head)
    if not permission(s, c, pr, opt.approval_ref):
        return waiting
    base = tip(s)
    git("fetch", "--quiet", "origin", f"refs/heads/{s['branch']}")
    need(git("rev-parse", "FETCH_HEAD") == base and git("merge-base", head, base) == base,
         "Base moved; integrate the current default branch, push and qualify the updated candidate")
    checks = observed_checks(s, c, pr, base)
    proof = dict(repo=s["repo"], issue=s["issue"], pr=opt.pr, head=head, tree=git("rev-parse", head+"^{tree}"),
                 base=base, checks=checks, resolution_comment=c["landing"]["resolution_comment"],
                 reviewed_head=review["reviewed_head"],
                 checked_head=review["checked_head"], change_size=review["change_size"])
    need(pr_info(s, opt.pr, False)["headRefOid"] == head, "PR changed during checks")
    if not permission(s, c, pr, opt.approval_ref):
        return waiting
    need(tip(s) == base, "Base moved during checks; integrate, push and retry")
    save(record, proof)
    run("gh", "pr", "merge", str(opt.pr), "--repo", s["repo"], "--squash", "--match-head-commit", head)
    current = view(s, opt.pr)
    need(current["state"] == "MERGED", "Merge not confirmed; rerun landing to reconcile")
    return closeout(s, current, proof)
