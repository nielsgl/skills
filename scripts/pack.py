"""Shared configuration and pinned execution for a GitHub ticket."""
import argparse
import contextlib
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ".agents/workflow.toml"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE, **kwargs).stdout.strip()


def git(*args):
    return run("git", *args)


def gh(*args):
    return json.loads(run("gh", *args))


def need(condition, message):
    if not condition:
        raise ValueError(message)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
        json.dump(value, temp, indent=2)
        temp.write("\n")
    os.replace(temp.name, path)


def read(path):
    return json.loads(path.read_text())


def storage():
    return Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")) / "ticket-workflow"


@contextlib.contextmanager
def locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


DEFAULTS = {
    "repo": "", "default_branch": "", "branch_prefix": "agent/issue-", "finish": "pr",
    "owners": [], "project": {"rules": ""},
    "labels": {"ready": "ready-for-agent", "human": "human-review", "operator": "needs-operator"},
    "checks": {"setup": [], "focused": "", "fast": "", "native": "", "native_paths": [], "app_smoke": ""},
    "review": {"reviewers": [], "required": "", "timeout": 600, "extra_rules": "",
               "claude": {"model": "", "effort": ""}, "codex": {"model": "", "effort": ""}},
    "ci": {"workflow": "", "required_checks": []},
    "landing": {"base": "compare", "local_checks": [], "resolution_comment": False},
}


def merge_defaults(raw, defaults, prefix=""):
    need(type(raw) is dict, f"{prefix} must be a table")
    need(not (raw.keys() - defaults.keys()), f"Unknown settings in {prefix or 'root'}: {raw.keys() - defaults.keys()}")
    result = {}
    for key, default in defaults.items():
        value = raw.get(key, default)
        name = prefix + key
        need(type(value) is type(default), f"Invalid type for {name}")
        if isinstance(default, dict):
            value = merge_defaults(value, default, name + ".")
        elif isinstance(default, list):
            need(all(type(v) is str and v.strip() for v in value), f"Expected strings in {name}")
        result[key] = value
    return result


def config(source):
    c = merge_defaults(tomllib.loads(source), DEFAULTS)
    r = c["review"]
    providers = r["reviewers"]
    need(providers and set(providers) <= {"claude", "codex"} and len(providers) == len(set(providers)),
         "Select one or both distinct review providers")
    need(r["required"] in providers and r["timeout"] > 0, "Select an enabled required reviewer and positive timeout")
    need(c["finish"] in {"pr", "land"}, "Choose finish=pr or land")
    need(c["landing"]["base"] in {"compare", "protected"}, "Choose compare or protected base verification")
    if c["finish"] == "land" and not c["ci"]["workflow"]:
        need(c["landing"]["local_checks"] or any(c["checks"][k].strip() for k in ("fast","focused","native","app_smoke")),
             "Landing requires CI or at least one configured local check")

    need(bool(c["ci"]["workflow"]) == bool(c["ci"]["required_checks"]),
         "Provide both the CI workflow and expected jobs, or leave both unset")
    need(not c["checks"]["native_paths"] or c["checks"]["native"], "Native path rules need a command")
    labels = list(c["labels"].values())
    need(all(labels) and len(set(labels)) == 3, "Use three distinct labels")
    for path in (c["project"]["rules"], r["extra_rules"]):
        need(not Path(path).is_absolute() and ".." not in Path(path).parts, "Rules must be repository-relative")
    return c


def require_ready(issue, c):
    need(issue.get("state") == "open" and "pull_request" not in issue, "Select an open GitHub issue")
    labels = {label["name"] for label in issue["labels"]}
    need(c["labels"]["operator"] not in labels, "Ticket needs an operator")
    need(c["labels"]["ready"] in labels, "Ticket has no ready label")
    count = (issue.get("issue_dependencies_summary") or {}).get("blocked_by")
    need(type(count) is int and count == 0, "Ticket dependencies are unknown or still open")


def claim(repo, number, issue):
    login = gh("api", "user")["login"]
    endpoint = f"repos/{repo}/issues/{number}"
    owners = {a["login"].casefold() for a in issue["assignees"]}
    need(not owners - {login.casefold()}, f"Issue already assigned to {', '.join(sorted(owners))}")
    if not owners:
        gh("api", "--method", "POST", endpoint + "/assignees", "-f", f"assignees[]={login}")
        owners = {a["login"].casefold() for a in gh("api", endpoint)["assignees"]}
        if owners != {login.casefold()}:
            if login.casefold() in owners:
                gh("api", "--method", "DELETE", endpoint + "/assignees", "-f", f"assignees[]={login}")
            raise ValueError("Could not acquire the issue claim exclusively")


def take_over(path, state, worker, expected):
    old_worker = state.get("worker")
    need(old_worker and not state.get("released"), "No active claim to take over; use begin")
    events = state.get("takeovers", [])
    if old_worker == worker:
        need(events and events[-1]["to"] == worker and expected in (None, events[-1]["from"]),
             "This worker already owns the claim; use begin")
        return state
    need(expected in (None, old_worker), "The observed worker no longer owns the claim")
    # Each worker uses a different pinned checkout. Even an older pack's ticket()
    # rejects its own path after transfer; review state stays in the shared parent.
    source = Path(state["pack"])
    new_pack = Path(tempfile.mkdtemp(prefix="pack-", dir=source.parent))
    try:
        git("clone", "--quiet", "--no-checkout", str(source), str(new_pack))
        git("-C", str(new_pack), "checkout", "--quiet", "--detach", state["revision"])
        event = {"from": old_worker, "to": worker, "at": datetime.now(timezone.utc).isoformat()}
        transferred = dict(state, pack=str(new_pack), worker=worker, takeovers=[*events, event])
        save(path, transferred)
    except Exception:
        shutil.rmtree(new_pack)
        raise
    return transferred


def planning_rules():
    """Surface likely approval gates for setup to reconcile in context."""
    matches = []
    for name in ("AGENTS.md", "CLAUDE.md"):
        path = Path(name)
        if path.is_file():
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if re.search(r"plan", line, re.I) and re.search(r"approv|confirm|sign.off", line, re.I):
                    matches.append(dict(file=name, line=n, text=line))
    return matches


def ticket_worktree(area, issue, prefix, base):
    path = area / "checkout"
    branch = f"{prefix}{issue}"
    git("check-ref-format", "--branch", branch)
    if path.exists():
        need(Path(git("-C", str(path), "rev-parse", "--show-toplevel")).resolve() == path.resolve()
             and git("-C", str(path), "branch", "--show-current") == branch,
             "Existing ticket checkout has a different identity")
    else:
        existing = git("branch", "--list", branch)
        if existing:
            git("worktree", "add", str(path), branch)
        else:
            remote = git("ls-remote", "--heads", "origin", f"refs/heads/{branch}")
            if remote:
                git("fetch", "--quiet", "origin", f"refs/heads/{branch}")
                base = git("rev-parse", "FETCH_HEAD")
            git("worktree", "add", "-b", branch, str(path), base)
    return str(path)


def begin(issue, worker, fresh=False, takeover=False, expected=None):
    need(not (fresh and takeover), "Choose either --fresh or --takeover")
    need(expected is None or takeover, "--from-worker requires --takeover")
    need(worker, "Supply --worker with a stable identifier for this ticket session")
    repo = gh("repo", "view", "--json", "nameWithOwner,defaultBranchRef")
    name, branch = repo["nameWithOwner"], repo["defaultBranchRef"]["name"]
    area = storage() / str(issue)
    path = area / "run.json"
    with locked(area / "lock"):
        previous = None
        need(not takeover or path.is_file(), "No active claim to take over; use begin")
        if path.exists():
            state = read(path)
            need(state["repo"] == name, "Existing run belongs to another repository")
            if takeover:
                return take_over(path, state, worker, expected)
            if fresh:
                need(not state.get("worker") and state.get("released"), "Release the active attempt before --fresh")
                previous = state
            else:
                need(state.get("worker") in (None, worker),
                     f"Already active in {state.get('worktree')} (worker {state.get('worker')})")
                resumed = dict(state, worker=worker, released=False)
                if resumed != state:
                    save(path, resumed)
                return resumed
        git("fetch", "--quiet", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        base = git("rev-parse", f"refs/remotes/origin/{branch}")
        c = config(git("show", f"{base}:{CONFIG}"))
        need(c["repo"].lower() in {"", name.lower()} and c["default_branch"] in {"", branch},
             "Project config disagrees with the GitHub repository or base")
        issue_data = gh("api", f"repos/{name}/issues/{issue}")
        require_ready(issue_data, c)
        attempt = Path(tempfile.mkdtemp(dir=area, prefix="attempt-")) if previous else area
        rev = git("-C", str(ROOT), "rev-parse", "HEAD")
        pack = attempt / "pack"
        if not pack.exists():
            git("clone", "--quiet", "--no-checkout", str(ROOT), str(pack))
        git("-C", str(pack), "checkout", "--quiet", "--detach", rev)
        for rules in (c["project"]["rules"], c["review"]["extra_rules"]):
            if rules:
                git("show", f"{base}:{rules}")
        state = dict(repo=name, branch=branch, issue=issue, policy=base, pack=str(pack), revision=rev)
        claim(name, issue, issue_data)
        state.update(worker=worker, released=False, worktree=ticket_worktree(area, issue, c["branch_prefix"], base))
        if previous:
            save(Path(previous["pack"]).parent / "archived-run.json", previous)
        save(path, state)
        return state


def ticket(issue):
    area = storage() / str(issue)
    s = read(area / "run.json")
    need(Path(s["pack"]).resolve() == ROOT and git("-C", str(ROOT), "rev-parse", "HEAD") == s["revision"]
         and not git("-C", str(ROOT), "status", "--porcelain"), "Run the clean pinned pack printed by begin")
    return Path(s["pack"]).parent, s, config(git("show", f"{s['policy']}:{CONFIG}"))


def main():
    entry, *args = sys.argv[1:]
    if entry == "workflow-config":
        parser = argparse.ArgumentParser()
        cmd = parser.add_subparsers(dest="cmd", required=True)
        cmd.add_parser("validate").add_argument("file", nargs="?", default=CONFIG)
        cmd.add_parser("planning-rules")
        start = cmd.add_parser("begin")
        mode = start.add_mutually_exclusive_group()
        mode.add_argument("--fresh", action="store_true")
        mode.add_argument("--takeover", action="store_true", help="transfer an existing active attempt")
        start.add_argument("--from-worker", help="only transfer if the observed worker still owns the claim")
        for command in (start, cmd.add_parser("release")):
            command.add_argument("issue", type=int)
            command.add_argument("--worker", default=os.environ.get("CODEX_THREAD_ID"))
        opt = parser.parse_args(args)
        if opt.cmd == "planning-rules":
            result = planning_rules()
        elif opt.cmd == "validate":
            result = config(Path(opt.file).read_text())
        elif opt.cmd == "begin":
            result = begin(opt.issue, opt.worker, opt.fresh, opt.takeover, opt.from_worker)
        else:
            area = storage() / str(opt.issue)
            with locked(area / "lock"):
                record = read(area / "run.json")
                need(opt.worker and record.get("worker") == opt.worker, "Only the owning worker can release its attempt")
                record.update(worker=None, released=True)
                save(area / "run.json", record)
                result = {"released": opt.issue}
    else:
        from delivery import dispatch
        result = dispatch(entry, args)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
