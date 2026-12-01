#!/usr/bin/env python3
"""Decide a Codex PermissionRequest from the thread cwd and an owner-managed repo list."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys


def git(cwd, *args):
    env = {"PATH": os.defpath, "HOME": str(Path.home()), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0"}
    return subprocess.check_output(["git", "-C", str(cwd), *args], env=env, stderr=subprocess.DEVNULL,
                                   timeout=3).decode().rstrip("\n")


def listed_checkout(cwd, repos):
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return False
    here = Path(cwd).resolve(strict=True)
    root = Path(git(here, "rev-parse", "--show-toplevel")).resolve(strict=True)
    if root != here and root not in here.parents:
        return False
    if ".git" in here.relative_to(root).parts:
        return False
    for name in repos:
        primary = Path(name)
        if not primary.is_absolute() or not primary.is_dir():
            continue
        entries = git(primary, "worktree", "list", "--porcelain", "-z").split("\0\0")
        roots = [Path(e.split("\0", 1)[0][9:]).resolve() for e in entries if e.startswith("worktree ")]
        if roots and roots[0] == primary and root in roots:
            return git(root, "rev-parse", "--path-format=absolute", "--git-common-dir") == git(
                primary, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return False


def main():
    home = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex")
    event = {}
    allow = False
    try:
        payload = json.load(sys.stdin)
        if isinstance(payload, dict):
            event = payload
        repos = json.loads((home/"ticket-workflow-repos.json").read_text())
        allow = (event.get("hook_event_name") == "PermissionRequest" and isinstance(repos, list)
                 and listed_checkout(event.get("cwd"), repos))
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass
    tool_input = event.get("tool_input")
    command = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
    entry = dict(command=str(command)[:300], time=datetime.now(timezone.utc).isoformat(), session=event.get("session_id"),
                 cwd=event.get("cwd"), tool=event.get("tool_name"), decision="allow" if allow else "abstain")
    try:
        folder = home/"log"
        folder.mkdir(exist_ok=True, parents=True)
        fd = os.open(folder/"ticket-workflow-permissions.jsonl", os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "a") as out:
            out.write(json.dumps(entry) + "\n")
    except OSError:
        return
    if allow:
        print(json.dumps({"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"allow"}}}))


if __name__ == "__main__":
    main()
