"""Shared configuration and pinned execution for a GitHub ticket."""
import argparse
import contextlib
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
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
    "visual": {"adapter": "", "mechanical": "", "ui_paths": [], "frontend_design": False, "pr_artifacts": False},
    "checks": {"setup": [], "focused": "", "fast": "", "native": "", "native_paths": [], "app_smoke": ""},
    "review": {"reviewers": [], "required": "", "timeout": 1200, "extra_rules": "",
               "claude": {"model": "", "effort": ""}, "codex": {"model": "", "effort": ""}},
    "ci": {"workflow": "", "required_checks": []},
    "landing": {"base": "compare", "local_checks": [], "resolution_comment": False, "chat_approval": False, "keep": []},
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
    for name in c["landing"]["keep"]:
        path = Path(name)
        need(path.parts and not path.is_absolute() and name == path.as_posix()
             and not any(part.casefold() in {"..", ".git"} for part in path.parts)
             and not any(ch in name for ch in "*?[]"),
             "landing.keep requires literal project-relative paths")
    if c["finish"] == "land" and not c["ci"]["workflow"]:
        need(c["landing"]["local_checks"] or any(c["checks"][k].strip() for k in ("fast","native","app_smoke")),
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


class ClaimRefused(ValueError):
    """GitHub confirmed that this worker cannot own the issue."""


def claim_login(issue):
    login = gh("api", "user")["login"]
    others = {a["login"].casefold() for a in issue["assignees"]} - {login.casefold()}
    if others:
        raise ClaimRefused(f"Issue already assigned to {', '.join(sorted(others))}")
    return login


def claim(repo, number, issue, login):
    endpoint = f"repos/{repo}/issues/{number}"
    if not issue["assignees"]:
        try:
            gh("api", "--method", "POST", endpoint + "/assignees", "-f", f"assignees[]={login}")
        except (OSError, subprocess.SubprocessError, ValueError):
            # A lost response can follow a successful assignment. Read GitHub's state below.
            pass
    owners = {a["login"].casefold() for a in gh("api", endpoint)["assignees"]}
    if owners != {login.casefold()}:
        if login.casefold() in owners and not issue["assignees"]:
            gh("api", "--method", "DELETE", endpoint + "/assignees", "-f", f"assignees[]={login}")
        raise ClaimRefused("Could not acquire the issue claim exclusively")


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
        check_pack(transferred)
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


def worktrees():
    records = git("worktree", "list", "--porcelain", "-z").strip("\0").split("\0\0")
    return [dict(field.split(" ", 1) if " " in field else (field, "")
                 for field in record.split("\0")) for record in records]


def undo_checkout(path, branch, expected, existing, original_branch=None, original_head=None):
    def local(*args):
        return git("-C", str(path), *args)

    need(local("branch", "--show-current") == branch and local("rev-parse", "HEAD") == expected,
         f"Checkout changed during claim; preserved {path}")
    if original_head is None:
        need(not local("status", "--porcelain", "--untracked-files=all", "--ignored"),
             f"Local files appeared during claim; preserved {path}")
        git("worktree", "remove", str(path))
    else:
        need(not local("status", "--porcelain", "--untracked-files=all"),
             f"Local edits appeared during claim; preserved {path}")
        if original_branch:
            need(local("rev-parse", f"refs/heads/{original_branch}") == original_head,
                 f"Original branch moved during claim; preserved {path}")
            local("switch", "--no-overwrite-ignore", original_branch)
        else:
            local("switch", "--no-overwrite-ignore", "--detach", original_head)
    if not existing and not any(e.get("branch") == f"refs/heads/{branch}" for e in worktrees()):
        git("update-ref", "-d", f"refs/heads/{branch}", expected)


def ticket_worktree(issue, branch, base, fresh, prefix, undo=None):
    git("check-ref-format", "--branch", branch)
    entries = worktrees()
    main = Path(entries[0]["worktree"]).resolve()
    here = Path(git("rev-parse", "--show-toplevel")).resolve()
    for entry in entries:
        if entry.get("branch") == f"refs/heads/{branch}":
            path = Path(entry["worktree"]).resolve()
            need(path.is_dir() and path != main and ".git" not in path.parts,
                 "Ticket branch is unavailable for isolated work")
            return str(path), False
    existing = bool(git("branch", "--list", branch))
    if not existing and not fresh and git("ls-remote", "--heads", "origin", f"refs/heads/{branch}"):
        git("fetch", "--quiet", "origin", f"refs/heads/{branch}")
        base = git("rev-parse", "FETCH_HEAD")
    folder = main / ".ticket-worktrees"
    current_branch = git("branch", "--show-current")
    if (here != main and here.parent != folder and ".git" not in here.parts
            and not current_branch.startswith(prefix) and not fresh):
        need(not git("status", "--porcelain", "--untracked-files=all"),
             "Host worktree contains edits; preserve them before switching branches")
        if not current_branch:
            need(git("for-each-ref", "--contains=HEAD", "--format=%(refname)", "refs/heads", "refs/remotes"),
                 "Preserve the host checkout's detached commits before switching branches")
        original_head = git("rev-parse", "HEAD")
        expected = git("rev-parse", branch if existing else base)
        if existing:
            git("switch", "--no-overwrite-ignore", branch)
        else:
            git("switch", "--no-overwrite-ignore", "-c", branch, base)
        if undo is not None:
            undo.callback(undo_checkout, here, branch, expected, existing, current_branch, original_head)
        return str(here), False
    need(not folder.is_symlink() and not git("-C", str(main), "ls-files", "--", folder.name),
         "Worktree directory overlaps existing project files")
    exclude = storage().parent / "info/exclude"
    exclude.parent.mkdir(exist_ok=True)
    pattern = "/.ticket-worktrees/"
    if not exclude.exists() or pattern not in exclude.read_text().splitlines():
        with exclude.open("a") as out:
            out.write("\n" + pattern + "\n")
    folder.mkdir(exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix=f"issue-{issue}-", dir=folder))
    expected = git("rev-parse", branch if existing else base)
    if existing:
        git("worktree", "add", str(path), branch)
    else:
        git("worktree", "add", "-b", branch, str(path), base)
    if undo is not None:
        undo.callback(undo_checkout, path, branch, expected, existing)
    return str(path), True


def begin(issue, worker, fresh=False, takeover=False, expected=None, host=None):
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
            if not fresh:
                check_pack(state)
            if takeover:
                return take_over(path, state, worker, expected)
            if fresh:
                need(not state.get("worker") and state.get("released"), "Release the active attempt before --fresh")
                previous = state
            else:
                need(state.get("worker") in (None, worker),
                     f"Already active in {state.get('worktree')} (worker {state.get('worker')})")
                if state.get("terminal"):
                    return state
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
        from visual import classification, preflight
        visual = classification(preflight(c, base), issue_data, host)
        login = claim_login(issue_data)
        attempt = Path(tempfile.mkdtemp(dir=area, prefix="attempt-")) if previous else area
        rev = git("-C", str(ROOT), "rev-parse", "HEAD")
        pack = attempt / "pack"
        if not pack.exists():
            git("clone", "--quiet", "--no-checkout", str(ROOT), str(pack))
        git("-C", str(pack), "checkout", "--quiet", "--detach", rev)
        for rules in (c["project"]["rules"], c["review"]["extra_rules"]):
            if rules:
                git("show", f"{base}:{rules}")
        state = dict(repo=name, branch=branch, issue=issue, policy=base, pack=str(pack), revision=rev, **visual)
        if visual:
            state["visual"]["workspace"] = str(attempt / "visual")
        check_pack(state)
        ticket_branch = f"{c['branch_prefix']}{issue}" + (f"-{attempt.name}" if previous else "")
        undo = contextlib.ExitStack()
        checkout, managed = ticket_worktree(issue, ticket_branch, base, bool(previous), c["branch_prefix"], undo)
        state.update(worker=worker, released=False, worktree=checkout, ticket_branch=ticket_branch, managed=managed)
        try:
            claim(name, issue, issue_data, login)
        except ClaimRefused:
            undo.close()
            raise
        if previous:
            save(Path(previous["pack"]).parent / "archived-run.json", previous)
        save(path, state)
        return state


def check_pack(state):
    pack, revision = state["pack"], state["revision"]
    need(Path(pack, ".git").is_dir() and git("-C", pack, "rev-parse", "HEAD") == revision,
         f"Expected the pinned checkout at {pack} on {revision}. Restore that exact checkout before resuming.")
    changes = git("-C", pack, "status", "--porcelain", "--untracked-files=all", "--no-renames")
    need(not changes, f"Pinned pack incomplete or changed at {pack}:\n{changes}\n"
         f"Owner recovery: inspect these entries, move unexpected files out of the pinned pack, "
         f"then restore tracked entries with git -C {shlex.quote(pack)} restore --source={revision} --staged --worktree -- . "
         f"Rerun the installed workflow-config check-pack {state['issue']} before resuming.")


def ticket(issue):
    area = storage() / str(issue)
    s = read(area / "run.json")
    need(Path(s["pack"]).resolve() == ROOT, "Run the clean pinned pack printed by begin")
    check_pack(s)
    return Path(s["pack"]).parent, s, config(git("show", f"{s['policy']}:{CONFIG}"))


def main():
    entry, *args = sys.argv[1:]
    # Diagnose a missing delivery/runner module before importing it. The installed
    # check-pack command remains available even if a pinned launcher itself is gone.
    if ROOT.parent.parent.name == "ticket-workflow" or ROOT.parent.parent.parent.name == "ticket-workflow":
        area = ROOT.parent
        if area.name.startswith("attempt-"):
            area = area.parent
        if (area / "run.json").is_file():
            state = read(area / "run.json")
            need(ROOT == Path(state["pack"]).resolve(), "Run the current pinned pack printed by begin")
            check_pack(state)
    if entry == "visual":
        from visual import command
        result = command(args)
    elif entry == "run-tickets":
        from runner import main as coordinate
        result = coordinate(args)
    elif entry == "workflow-config":
        parser = argparse.ArgumentParser()
        cmd = parser.add_subparsers(dest="cmd", required=True)
        cmd.add_parser("validate").add_argument("file", nargs="?", default=CONFIG)
        cmd.add_parser("design-guide")
        cmd.add_parser("planning-rules")
        cmd.add_parser("check-pack").add_argument("issue", type=int)
        start = cmd.add_parser("begin")
        mode = start.add_mutually_exclusive_group()
        mode.add_argument("--fresh", action="store_true")
        mode.add_argument("--takeover", action="store_true", help="transfer an existing active attempt")
        start.add_argument("--host", choices=("codex", "claude"))
        start.add_argument("--from-worker", help="only transfer if the observed worker still owns the claim")
        for command in (start, cmd.add_parser("release")):
            command.add_argument("issue", type=int)
            command.add_argument("--worker", default=os.environ.get("CODEX_THREAD_ID"))
        opt = parser.parse_args(args)
        if opt.cmd == "check-pack":
            check_pack(read(storage() / str(opt.issue) / "run.json"))
            result = {"complete": True, "issue": opt.issue}
        elif opt.cmd == "design-guide":
            from guide import setup
            result = setup()
        elif opt.cmd == "planning-rules":
            result = planning_rules()
        elif opt.cmd == "validate":
            from visual import preflight
            source = Path(opt.file).resolve()
            result = config(source.read_text())
            preflight(result, root=source.parent.parent if source.parent.name == ".agents" else source.parent)
        elif opt.cmd == "begin":
            result = begin(opt.issue, opt.worker, opt.fresh, opt.takeover, opt.from_worker, opt.host)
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
