"""Publish ticket outcomes and maintain the parent issue's list of open items."""
from pathlib import Path
import re

from pack import gh, locked, need, read, run, save, storage

MARKER = "<!-- ticket-workflow:left-open -->"


def line(value):
    need(isinstance(value, str) and value.strip(), "Supply a nonempty suggestion and reason")
    return " ".join(value.split()).replace("<!--", "&lt;!--")


def disposition_line(finding, d, finding_id=None):
    suggestion = d.get("suggestion") or f"Review concern: {finding['trigger']} → {finding['consequence']}"
    if d.get("suggestion"):
        suggestion = f"Review concern: {finding['trigger']} → {suggestion}"
    detail = f"{line(suggestion)} — {line(d['evidence'])}"
    if d["action"] == "remaining":
        for proof in finding.get("stop_reports", []):
            detail += f" Merge gate ({line(proof['reason'])}): {line(proof['run'])}"
    if d["action"] == "preexisting":
        if "base_run" in d:
            detail += f" Base replay: {line(d['base_run'])}"
        else:
            detail += f" Ticket replay: {line(d['ticket_run'])}. Earlier default replay: {line(d['earlier_default_run'])}"
    if d.get("covering_issue"):
        detail += f" (criterion “{line(finding['criterion_quote'])}”; #{d['covering_issue']}: “{line(d['covering_criterion'])}”)"
    elif d.get("exclusion"):
        detail += f" ({line(d['exclusion'])})"
    original = f" (reviewer: {finding['original_level']})" if finding.get("original_level") and finding["original_level"] != finding.get("level") else ""
    if finding.get("scope_lowered") and finding["original_level"] == "blocker":
        original = " (scope-lowered reviewer blocker)"
    tag = f" <!-- finding {finding_id} -->" if finding_id else ""
    return f"[{finding.get('level', 'blocker')}]{original} {detail}{tag}"


def missing_reports(stage, reports):
    return [f"{name} at {stage}: {line(response.get('error') or 'No report returned')[:240]}"
            for name, response in reports.items() if "report" not in response]


def review_summary(area, pr, filename, notes=()):
    cache = area / f"not-fixed-{pr}.json"
    source = Path(filename) if filename else cache
    suggestions = read(source) if filename or source.exists() else []
    need(isinstance(suggestions, list), "--not-fixed expects a JSON array")
    result = list(notes)
    counts = dict(reviewer_failures=[], scope_lowered_blockers={}, fixed={"blocker":0,"minor":0}, listed={"blocker":0,"minor":0,"noted":0})
    for item in suggestions:
        need(isinstance(item, dict), "Each suggestion needs a reason")
        level = item.get("level", "noted")
        need(level == "noted", "Record reviewer findings through their dispositions")
        result.append(f"[{level}] {line(item.get('suggestion'))} — {line(item.get('reason'))}")
    if filename:
        save(cache, suggestions)
    review = area / "review.json"
    if review.exists():
        record = read(review)
        need(record["pr"] == pr, "Review belongs to another PR")
        final = {}
        lowered = counts["scope_lowered_blockers"]
        for stage in record.get("history", []):
            counts["reviewer_failures"].extend(missing_reports(stage["stage"], stage.get("reviewers", {})))
            for name, response in stage.get("reviewers", {}).items():
                n = sum(1 for f in response.get("report", {}).get("findings", [])
                        if f.get("scope_lowered") and f.get("original_level") == "blocker")
                if n:
                    lowered[name] = lowered.get(name, 0) + n
            if stage["stage"] != "disposition":
                continue
            for key, d in stage["decisions"].items():
                final[key] = (stage["findings"][key], d)
        for key, (finding, d) in final.items():
            level = finding.get("level", "blocker")
            if d["action"] == "await_evidence":
                continue
            if d["action"] == "fixed":
                if level in counts["fixed"]:
                    counts["fixed"][level] += 1
                continue
            if d["action"] == "preexisting" and finding["original_level"] == "blocker":
                for reviewer in finding["blocker_reviewers"]:
                    lowered[reviewer] = lowered.get(reviewer, 0) + 1
            result.append(disposition_line(finding, d, key))
    lines = list(dict.fromkeys(result))
    for entry in lines:
        level = entry.split("]", 1)[0][1:]
        counts["listed"][level] += 1
    lines.extend(f"[review unavailable] {failure}" for failure in counts["reviewer_failures"])
    lines.sort(key=item_priority)
    return lines, counts


def comments(repo, issue):
    pages = gh("api", "--paginate", "--slurp", f"repos/{repo}/issues/{issue}/comments?per_page=100")
    return [c for page in pages for c in page]


def trusted(comment, login):
    return (comment["user"]["login"].casefold() == login.casefold()
            or comment.get("author_association") in {"OWNER", "MEMBER", "COLLABORATOR"})


def managed_comments(repo, issue, marker):
    matches = [c for c in comments(repo, issue) if c["body"].splitlines()[:1] == [marker]]
    if not matches:
        return []
    login = gh("api", "user")["login"]
    return sorted((c for c in matches if trusted(c, login)), key=lambda c: c["id"])


def managed_comment(repo, issue, marker):
    return next(iter(managed_comments(repo, issue, marker)), None)


def upsert(repo, issue, old, body):
    if old:
        if old["body"] != body:
            return gh("api", "--method", "PATCH", f"repos/{repo}/issues/comments/{old['id']}", "-f", f"body={body}")
        return old
    else:
        return gh("api", "--method", "POST", f"repos/{repo}/issues/{issue}/comments", "-f", f"body={body}")


def reviewer_line(state, pr):
    if not state.get("pack"):
        return ""
    path = Path(state["pack"]).parent / "review.json"
    if not path.exists():
        return ""
    record = read(path)
    if record.get("pr") != pr:
        return ""
    identities = {}
    for entry in record.get("history", []):
        for name, response in entry.get("reviewers", {}).items():
            settings = response.get("settings", {})
            models = ", ".join(response.get("observed_models", [])) or "unreported"
            effort = response.get("observed_effort")
            if not effort:
                effort = f"{settings['effort']} requested" if settings.get("effort") else "unreported"
            identities.setdefault(name, {})[f"{models} (effort {effort})"] = None
    reviewers = [f"{name}: {' / '.join(values)}" for name, values in sorted(identities.items())]
    return "Reviewers: " + "; ".join(reviewers) if reviewers else ""


def publish(s, parent_url, pr, url, lines, detail=""):
    repo, issue = s["repo"], s["issue"]
    parent = None
    if parent_url:
        match = re.fullmatch(r"https://api.github.com/repos/" + re.escape(repo) + r"/issues/(\d+)", parent_url, re.I)
        need(match, "Cannot identify the parent issue in this repository")
        parent = int(match[1])
    marker = f"<!-- ticket-workflow:resolution PR {pr} -->"
    old = managed_comment(repo, issue, marker)
    if old or lines or detail:
        body = [marker, detail or f"Tracked in {url}."]
        identity = reviewer_line(s, pr)
        if identity:
            body.append(identity)
        if lines:
            lines = sorted(lines, key=item_priority)
            body.extend(["", "**Not fixed / unverified**", *[f"- {x}" for x in lines]])
        resolution = upsert(repo, issue, old, "\n".join(body)) or old
    if parent:
        with locked(storage() / "parents" / f"{parent}.lock"):
            old = managed_comment(repo, parent, MARKER)
            prefix = row_prefix(repo, issue, pr)
            prior = old["body"].splitlines() if old else []
            rows = [r for r in prior if r.startswith("- ") and not r.startswith(prefix)]
            rows.extend(compact_rows(repo, issue, pr, resolution, lines) if lines else [])
            write_rollup(repo, parent, old, rows)


def row_prefix(repo, issue, pr):
    root = f"https://github.com/{repo}"
    return f"- [#{issue}]({root}/issues/{issue}) · [PR #{pr}]({root}/pull/{pr}) — "


def compact_rows(repo, issue, pr, comment, lines):
    url = f"https://github.com/{repo}/issues/{issue}#issuecomment-{comment['id']}"
    grouped = {}
    for index, value in enumerate(sorted(lines, key=item_priority), 1):
        accepted = value.startswith("Accepted by owner ")
        text = value.split(" — ", 1)[-1] if accepted else value
        level = re.search(r"\[(blocker|minor|noted|review unavailable)\]", text)
        label = level[1] if level else ("unverified" if value.startswith("Merged, unverified") else "noted")
        summary = text[level.end():].strip() if level else text
        trigger = summary.partition("Review concern: ")[2].partition(" → ")[0]
        summary = summary.removeprefix("Review concern: ").split(" — ", 1)[0]
        if len(summary) > 110:
            summary = summary[:109].rstrip() + "…"
        status = "accepted by owner · " if accepted else ""
        key = ("trigger", " ".join(trigger.casefold().split())) if trigger else ("item", value)
        row = f"{row_prefix(repo,issue,pr)}[{label}] {status}{summary}"
        tag = re.search(r" <!-- finding ([\w-]+) -->$", value)
        ref = f"#{issue}/{tag[1]}" if tag else f"#{issue}/pr-{pr}-item-{index}"
        row = row.partition(" <!-- finding ")[0]
        if key in grouped:
            grouped[key][1].append(str(index))
            grouped[key][2].append(ref)
        else:
            grouped[key] = (row, [str(index)], [ref])
    for row, indices, refs in grouped.values():
        yield f"{row} {', '.join(refs)} [Details {', '.join(indices)}]({url})"


def item_priority(value):
    if value.startswith("Accepted by owner "):
        return 0
    levels = ("[blocker]", "[unverified]", "[review unavailable]", "[minor]", "[noted] (scope-lowered reviewer blocker)", "[noted]")
    return next((i for i, label in enumerate(levels) if value.startswith(label)), len(levels))


def proposal_ids(rows, levels=("blocker", "minor")):
    ids = set()
    for row in rows:
        item = row.partition(" — ")[2].partition(" [Details")[0]
        if item.startswith(tuple(f"[{level}] " for level in levels)):
            refs = re.search(r"(?: #\d+/[\w-]+(?:,|$))+$", item)
            if refs:
                ids.update(re.findall(r"#\d+/[\w-]+", refs[0]))
    return ids


def proposal_lines(groups, expected, optional):
    need(isinstance(groups,list), "Supply an array of proposed causes")
    seen, causes, lines = set(), set(), []
    for group in groups:
        cause = line(group["cause"])
        ids = group["ids"]
        need(isinstance(ids,list) and ids and all(isinstance(i,str) for i in ids), "List finding IDs for every cause")
        need(cause.casefold() not in causes and not seen.intersection(ids) and len(ids)==len(set(ids)),
             "Use each cause and finding ID once")
        action = group["action"]
        need(action in {"draft","leave"}, "Choose draft or leave")
        lines.append(f"* **{cause}** ({', '.join(ids)}) — {action}: {line(group['next_step'])}")
        seen.update(ids)
        causes.add(cause.casefold())
    need(expected <= seen <= expected | optional, "Proposal IDs must cover every blocker and minor and may include current notes")
    return lines


def write_rollup(repo, parent, old, rows, proposal=None):
    rows = sorted(set(rows), key=lambda row: (item_priority(row.partition(" — ")[2]), row))
    visible = []
    notes = {}
    for row in rows:
        ticket, _, item = row.partition(" — ")
        if item.startswith("[noted]") and not item.startswith("[noted] (scope-lowered reviewer blocker)"):
            issue = ticket.split("]", 1)[0].removeprefix("- [")
            notes.setdefault(issue, []).append(row)
        else:
            visible.append(row)
    for issue, group in notes.items():
        visible.extend(["", "<details>", f"<summary>{issue} · {len(group)} notes</summary>", "", *group, "", "</details>"])
    heading = "### Proposed next steps"
    top = []
    if proposal is not None:
        top = proposal_lines(proposal, proposal_ids(rows), proposal_ids(rows, ("noted",)))
    elif old and heading in old["body"].splitlines() and {r for r in old["body"].splitlines() if r.startswith("- ")} == set(rows):
        top = old["body"].partition(heading+"\n")[2].partition("### Left open")[0].strip().splitlines()
    body = "\n".join([MARKER, *([heading, *top, ""] if top else []), "### Left open", "", *visible])
    if rows or old:
        upsert(repo, parent, old, body)
    return rows


def reconcile_parent(repo, parent, issues, unverified=(), proposal=None):
    # Independent clones can race on a GitHub comment. Rebuild from durable per-PR notes.
    with locked(storage() / "parents" / f"{parent}.lock"):
        rollups = managed_comments(repo, parent, MARKER)
        old = next(iter(rollups), None)
        login = gh("api", "user")["login"]
        rows = []
        for number in issues:
            run_record = storage() / str(number) / "run.json"
            if run_record.exists():
                pinned = read(run_record).get("pack")
                failure_file = Path(pinned).parent / "review-unavailable.json" if pinned else None
                if failure_file and failure_file.exists():
                    missed = read(failure_file)
                    rows.extend(row_prefix(repo, number, missed["pr"]) + "[review unavailable] " + detail
                                for detail in missed["failures"])
            for comment in comments(repo, number):
                if not trusted(comment, login):
                    continue
                lines = comment["body"].splitlines()
                match = lines and re.fullmatch(r"<!-- ticket-workflow:resolution PR (\d+) -->", lines[0])
                if match and "**Not fixed / unverified**" in lines:
                    start = lines.index("**Not fixed / unverified**") + 1
                    rows.extend(compact_rows(repo, number, match[1], comment, [x[2:] for x in lines[start:] if x.startswith("- ")]))
        for issue, pr in unverified:
            prefix = row_prefix(repo, issue, pr) + "[unverified]"
            if not any(row.startswith(prefix) for row in rows):
                rows.append(prefix + " — the runner could not match the landed commit to a verified finish.")
        result = write_rollup(repo, parent, old, rows, proposal)
        # Separate hosts can both create the initial rollup. Retire only duplicate
        # managed comments after the canonical copy contains all recovered rows.
        for duplicate in rollups[1:]:
            run("gh", "api", "--method", "DELETE", f"repos/{repo}/issues/comments/{duplicate['id']}")
        return result
