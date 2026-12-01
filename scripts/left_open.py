"""Publish ticket outcomes and maintain the parent issue's list of open items."""
from pathlib import Path
import re

from pack import gh, locked, need, read, run, save, storage

MARKER = "<!-- ticket-workflow:left-open -->"


def line(value):
    need(isinstance(value, str) and value.strip(), "Supply a nonempty suggestion and reason")
    return " ".join(value.split()).replace("<!--", "&lt;!--")


def disposition_line(finding, d):
    suggestion = d.get("suggestion") or f"Review concern: {finding['trigger']} → {finding['consequence']}"
    detail = f"{line(suggestion)} — {line(d['evidence'])}"
    if d.get("covering_issue"):
        detail += f" (criterion “{line(finding['criterion_quote'])}”; #{d['covering_issue']}: “{line(d['covering_criterion'])}”)"
    elif d.get("exclusion"):
        detail += f" ({line(d['exclusion'])})"
    original = f" (reviewer: {finding['original_level']})" if finding.get("original_level") else ""
    return f"[{finding.get('level', 'blocker')}]{original} {detail}"


def review_summary(area, pr, filename):
    cache = area / f"not-fixed-{pr}.json"
    source = Path(filename) if filename else cache
    suggestions = read(source) if filename or source.exists() else []
    need(isinstance(suggestions, list), "--not-fixed expects a JSON array")
    result = []
    counts = dict(fixed={"blocker":0,"minor":0}, listed={"blocker":0,"minor":0,"noted":0})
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
        for stage in record.get("history", []):
            if stage["stage"] != "disposition":
                continue
            for key, d in stage["decisions"].items():
                final[key] = (stage["findings"][key], d)
        for finding, d in final.values():
            level = finding.get("level", "blocker")
            if d["action"] == "await_evidence":
                continue
            if d["action"] == "fixed":
                counts["fixed"][level] += 1
                continue
            result.append(disposition_line(finding, d))
    lines = list(dict.fromkeys(result))
    for entry in lines:
        level = entry.split("]", 1)[0][1:]
        counts["listed"][level] += 1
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
            gh("api", "--method", "PATCH", f"repos/{repo}/issues/comments/{old['id']}", "-f", f"body={body}")
    else:
        gh("api", "--method", "POST", f"repos/{repo}/issues/{issue}/comments", "-f", f"body={body}")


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
        if lines:
            body.extend(["", "**Not fixed / unverified**", *[f"- {x}" for x in lines]])
        upsert(repo, issue, old, "\n".join(body))
    if parent:
        with locked(storage() / "parents" / f"{parent}.lock"):
            old = managed_comment(repo, parent, MARKER)
            prefix = row_prefix(repo, issue, pr)
            prior = old["body"].splitlines() if old else []
            rows = [r for r in prior if r.startswith("- ") and not r.startswith(prefix)]
            rows.extend(prefix + x for x in lines)
            write_rollup(repo, parent, old, rows)


def row_prefix(repo, issue, pr):
    root = f"https://github.com/{repo}"
    return f"- [#{issue}]({root}/issues/{issue}) · [PR #{pr}]({root}/pull/{pr}) — "


def write_rollup(repo, parent, old, rows):
    body = "\n".join([MARKER, "### Left open", "", *sorted(set(rows))])
    if rows or old:
        upsert(repo, parent, old, body)
    return sorted(set(rows))


def reconcile_parent(repo, parent, issues, unverified=()):
    # Independent clones can race on a GitHub comment. Rebuild from durable per-PR notes.
    with locked(storage() / "parents" / f"{parent}.lock"):
        rollups = managed_comments(repo, parent, MARKER)
        old = next(iter(rollups), None)
        login = gh("api", "user")["login"]
        rows = []
        for number in issues:
            for comment in comments(repo, number):
                if not trusted(comment, login):
                    continue
                lines = comment["body"].splitlines()
                match = lines and re.fullmatch(r"<!-- ticket-workflow:resolution PR (\d+) -->", lines[0])
                if match and "**Not fixed / unverified**" in lines:
                    start = lines.index("**Not fixed / unverified**") + 1
                    rows.extend(row_prefix(repo, number, match[1]) + x[2:] for x in lines[start:] if x.startswith("- "))
        for issue, pr in unverified:
            prefix = row_prefix(repo, issue, pr) + "Merged, unverified"
            if not any(row.startswith(prefix) for row in rows):
                rows.append(prefix + " — the runner could not match the landed commit to a verified finish.")
        result = write_rollup(repo, parent, old, rows)
        # Separate hosts can both create the initial rollup. Retire only duplicate
        # managed comments after the canonical copy contains all recovered rows.
        for duplicate in rollups[1:]:
            run("gh", "api", "--method", "DELETE", f"repos/{repo}/issues/comments/{duplicate['id']}")
        return result
