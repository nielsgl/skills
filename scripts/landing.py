"""Squash a qualified candidate and reconcile interrupted closeout."""
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote

from delivery import only_upstream_merges, pr_info
from finish import ci_status, qualifying_review, blocker_handoff, repair_available, owner_evidence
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


def permission(s, c, pr, ref, chat=None):
    issue = issue_data(s)
    need(issue["state"] == "open", "Ticket is no longer open")
    count = (issue.get("issue_dependencies_summary") or {}).get("blocked_by")
    need(type(count) is int and count == 0, "Ticket blockers are open or unknown")
    human = c["labels"]["human"] in {label["name"] for label in issue["labels"]}
    return not human or bool(chat and c["landing"]["chat_approval"] and chat["head"] == pr["headRefOid"]) or approved(s, c, pr, ref)


def observed_checks(s, c, pr, base, failure_path):
    if c["ci"]["workflow"]:
        return {"ci": ci_status(s, c, pr, base, failure_path)}
    failure_path.unlink(missing_ok=True)
    commands = c["landing"]["local_checks"] or [
        c["checks"][name] for name in ("fast", "native", "app_smoke") if c["checks"][name].strip()
    ]
    need(commands, "No local checks configured; cannot land")
    for command in dict.fromkeys(commands):
        need(git("rev-parse", "HEAD") == pr["headRefOid"] and not git("status", "--porcelain"),
             "Local check requires a clean candidate")
        try:
            subprocess.run(["sh", "-ec", command], stdout=sys.stderr, check=True)
        except subprocess.CalledProcessError as exc:
            save(failure_path, dict(pr=pr["number"], head=pr["headRefOid"], checks=[command], exit_code=exc.returncode))
            raise
    need(git("rev-parse", "HEAD") == pr["headRefOid"] and not git("status", "--porcelain"),
         "Local checks changed the candidate")
    return {"local": commands}


def delete_remote_branch(remote, branch, head):
    ref = f"refs/heads/{branch}"
    git("check-ref-format", ref)
    auth = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"] if remote.startswith("https://github.com/") else []
    advertised = git(*auth, "ls-remote", "--refs", remote, ref)
    if not advertised:
        return "already absent"
    if advertised.split() != [head, ref]:
        return "retained: branch moved"
    git(*auth, "push", f"--force-with-lease={ref}:{head}", remote, f":{ref}")
    return "deleted"


def closeout(s, pr, proof, resolution_comment=False, lines=(), acceptance=None):
    links = pr["closingIssuesReferences"]
    need(pr["baseRefName"] == s["branch"] and len(links) == 1 and links[0]["number"] == s["issue"]
         and links[0]["url"].lower().endswith(f"/{s['repo']}/issues/{s['issue']}".lower()),
         "Merged PR no longer identifies this ticket and base; inspect before closeout")
    sha = pr["mergeCommit"]["oid"]
    result = dict(outcome="merged_unverified", merged=sha, url=pr["url"], pr=pr["number"], head=pr["headRefOid"],
                  reason="No matching landing record for the merged candidate; checks on the landed tree are unverified.")
    if proof and all(proof[k] == v for k, v in
                     dict(repo=s["repo"], issue=s["issue"], pr=pr["number"], head=pr["headRefOid"]).items()):
        commit = gh("api", f"repos/{s['repo']}/git/commits/{sha}")
        if commit["tree"]["sha"] == proof["tree"] and [p["sha"] for p in commit["parents"]] == [proof["base"]]:
            result = dict(outcome="merged", merged=sha, url=pr["url"], **proof)
        else:
            result["reason"] = "The merged tree or parent differs from the checked combination."
    if acceptance and acceptance["head"] == pr["headRefOid"] and "acceptance" not in result:
        landed_tree = gh("api", f"repos/{s['repo']}/git/commits/{sha}")["tree"]["sha"]
        if landed_tree == git("rev-parse", acceptance["head"] + "^{tree}"):
            result["acceptance"] = acceptance
    issue = issue_data(s)
    lines = list(lines)
    accepted = result.get("acceptance")
    if accepted:
        for key, description in sorted(accepted["items"].items()):
            if description in lines:
                lines.remove(description)
            lines.append(f"Accepted by owner {accepted['owner']} at {accepted['head']} ({accepted['ref']}) — {key}: {description}")
    if result["outcome"] == "merged_unverified":
        lines.append("Merged, unverified — " + result["reason"])
    if resolution_comment or lines or s.get("reported_open") or issue.get("parent_issue_url"):
        from left_open import publish
        detail = ""
        if resolution_comment:
            detail = f"Completed by {pr['url']} ({sha}). "
            if result["outcome"] == "merged":
                checks = result["checks"]
                detail += f"Checked head: {result['head']}. Checks: " + (checks.get("ci") or ", ".join(checks["local"]))
            else:
                detail += result["reason"]
        publish(s, issue.get("parent_issue_url"), pr["number"], pr["url"], lines, detail)
    if result["outcome"] == "merged" and s.get("ticket_branch"):
        branch = s["ticket_branch"]
        if pr.get("headRefName") == branch and branch != s["branch"] and not pr["isCrossRepository"]:
            result["remote_branch"] = delete_remote_branch(f"https://github.com/{s['repo']}.git", branch, result["head"])
    if issue["state"] != "closed":
        run("gh", "issue", "close", str(s["issue"]), "--repo", s["repo"])
        need(issue_data(s)["state"] == "closed", "Issue closeout not yet confirmed")
    return result


def view(s, number):
    return gh("pr", "view", str(number), "--repo", s["repo"], "--json",
              "number,state,url,headRefOid,headRefName,isCrossRepository,mergeCommit,closingIssuesReferences,baseRefName")


def carries_acceptance(review, accepted, upstream, reviewers):
    """Trace qualified integration steps backwards to the owner's accepted head."""
    head = review["head"]
    if accepted not in git("rev-list", "--first-parent", head).splitlines():
        return False
    if not only_upstream_merges(accepted, head, upstream):
        return False
    cursor = head
    for entry in reversed(review["history"]):
        if entry["stage"] == "disposition":
            continue
        if entry["head"] != cursor:
            return False
        if entry["stage"] == "landing_check":
            reports = entry["reviewers"]
            if any(reports.get(name, {}).get("report", {}).get("verdict") != "approve" for name in reviewers):
                return False
        elif entry["stage"] != "carry_forward":
            return False
        cursor = entry["base"]
        if cursor == accepted:
            return True
    return False


def land(area, s, c, opt):
    record = area / f"land-{opt.pr}.json"
    current = view(s, opt.pr)
    if current["state"] == "MERGED":
        from acceptance import remaining, verify
        proof = read(record) if record.exists() else None
        path = area / "review.json"
        review = read(path) if path.exists() else {}
        receipt = review.get("blocker_acceptance")
        accept_head = getattr(opt, "accept_blockers", None)
        if accept_head and not (proof and proof.get("acceptance", {}).get("head") == accept_head and proof["head"] == current["headRefOid"]):
            review = qualifying_review(area, s, current)
            receipt = verify(s, c["owners"], current, review, accept_head, opt.approval_ref, repair=repair_available(review, c))
            review["blocker_acceptance"] = receipt
            save(path, review)
        if receipt and (review.get("pr") != current["number"] or review.get("checked_head") != receipt["head"]
                        or receipt["items"] != {k: v["detail"] for k, v in remaining(review).items()}):
            receipt = None
        return closeout(s, current, proof, c["landing"]["resolution_comment"],
                        getattr(opt, "left_open", ()), acceptance=receipt)
    pr = pr_info(s, opt.pr, False)
    review = qualifying_review(area, s, pr)
    if s.get("visual"):
        from visual import check
        check(s)
    from acceptance import remaining, verify
    acceptance = review.get("blocker_acceptance")
    items = remaining(review)
    accept_head = getattr(opt, "accept_blockers", None)
    approval_ref = opt.approval_ref
    if acceptance and acceptance["head"] == accept_head and accept_head != pr["headRefOid"]:
        # A retry may repeat the original invocation. Its reply was for blockers only.
        accept_head = approval_ref = None
    if acceptance and acceptance["items"] != {key: item["detail"] for key,item in items.items()}:
        acceptance = None
    if acceptance and acceptance["head"] != pr["headRefOid"]:
        git("fetch", "--quiet", "origin", f"refs/heads/{s['branch']}")
        if not carries_acceptance(review, acceptance["head"], git("rev-parse", "FETCH_HEAD"), c["review"]["reviewers"]):
            acceptance = None
    if accept_head:
        need(review.get("remaining_blockers"), "No blocker handoff to accept")
        acceptance = verify(s, c["owners"], pr, review, accept_head, approval_ref, repair=repair_available(review, c))
        review["blocker_acceptance"] = acceptance
        save(area / "review.json", review)
    elif review.get("remaining_blockers") and not acceptance:
        return blocker_handoff(review, pr, c, accept=True)
    from acceptance import APPROVE, OBSERVED, approval_prompt, chat_reply
    waiting = owner_evidence(area,s,c,pr,review,opt)
    if waiting:
        return waiting
    chat = None
    observation = review.get("owner_observation", {})
    if observation.get("head") == pr["headRefOid"] and observation.get("reply") == f"{OBSERVED} {APPROVE}":
        chat = observation
    head = pr["headRefOid"]
    check_policy(s, c)
    waiting = dict(outcome="waiting_for_human", pr=pr["url"], head=head)
    native_reply = approval_ref == "latest" and c["landing"]["chat_approval"]
    permission_ref = None if accept_head or native_reply else approval_ref
    if not permission(s, c, pr, permission_ref, chat):
        if not c["landing"]["chat_approval"]:
            return waiting
        waiting["owner_prompt"] = approval_prompt(pr)
        if not approval_ref or accept_head:
            return waiting
        chat = chat_reply(s, c["owners"], pr, waiting["owner_prompt"], {APPROVE}, approval_ref)
    base = tip(s)
    git("fetch", "--quiet", "origin", f"refs/heads/{s['branch']}")
    need(git("rev-parse", "FETCH_HEAD") == base and git("merge-base", head, base) == base,
         "Base moved; integrate the current default branch, push and qualify the updated candidate")
    checks = observed_checks(s, c, pr, base, area / "failed-required-check.json")
    proof = dict(repo=s["repo"], issue=s["issue"], pr=opt.pr, head=head, tree=git("rev-parse", head+"^{tree}"),
                 base=base, checks=checks, resolution_comment=c["landing"]["resolution_comment"],
                 reviewed_head=review["reviewed_head"],
                 checked_head=review["checked_head"], change_size=review["change_size"])
    need(pr_info(s, opt.pr, False)["headRefOid"] == head, "PR changed during checks")
    if review.get("owner_checks"):
        owner_evidence(area,s,c,pr_info(s,opt.pr,False),review,opt)
    if chat and chat.get("reply") == APPROVE:
        chat = chat_reply(s,c["owners"],pr,approval_prompt(pr),{APPROVE},chat["ref"])
    if not permission(s, c, pr, permission_ref, chat):
        return waiting
    if chat:
        proof["human_approval"] = chat
    if observation:
        proof["owner_observation"] = observation
    need(tip(s) == base, "Base moved during checks; integrate, push and retry")
    if acceptance:
        if acceptance["head"] != head:
            need(only_upstream_merges(acceptance["head"], head, base), "Default branch changed; retry finish")
        proof.update(accepted_head=acceptance["head"], landed_head=head)
        proof["acceptance"] = verify(s, c["owners"], pr, review, accept_head, approval_ref, repair=repair_available(review, c)) if accept_head else acceptance
    save(record, proof)
    run("gh", "pr", "merge", str(opt.pr), "--repo", s["repo"], "--squash", "--match-head-commit", head)
    current = view(s, opt.pr)
    need(current["state"] == "MERGED", "Merge not confirmed; rerun landing to reconcile")
    return closeout(s, current, proof, c["landing"]["resolution_comment"], getattr(opt, "left_open", ()))
