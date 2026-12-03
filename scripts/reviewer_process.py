"""Run a reviewer in its own session and capture output independently of its children."""
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
from uuid import uuid4


def scratch_processes(scratch):
    """Include background jobs that detached before the CLI returned."""
    prefix = str(scratch) + "/"
    if Path("/proc/self/cwd").exists():
        for entry in Path("/proc").iterdir():
            if entry.name.isdecimal():
                try:
                    cwd = os.readlink(entry / "cwd")
                except OSError:
                    continue
                if cwd == str(scratch) or cwd.startswith(prefix):
                    yield int(entry.name)
    else:
        listing = subprocess.run(["lsof", "-nP", "-a", "-u", str(os.getuid()), "-d", "cwd", "-Fpn"],
                                 capture_output=True, text=True, check=True)
        for field in listing.stdout.splitlines():
            if field.startswith("p"):
                pid = int(field[1:])
            elif field.startswith("n") and (field[1:] == str(scratch) or field[1:].startswith(prefix)):
                yield pid


def orphan_has_marker(pid, marker):
    # A CLI can exit before a detached job does, even if the job left scratch.
    # Inspect only new orphans; never log a process environment.
    if Path("/proc/self/environ").exists():
        try:
            return marker.encode() in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            return False
    info = subprocess.run(["ps", "eww", "-p", str(pid), "-o", "command="], capture_output=True)
    return marker.encode() in info.stdout.split()


def child_jobs(process, scratch, marker, existing_orphans):
    tree = subprocess.check_output(["ps", "-axo", "pid=,ppid=,pgid="], text=True)
    jobs = {process.pid, *scratch_processes(scratch)}
    children = {}
    for row in tree.splitlines():
        pid, parent, group = map(int, row.split())
        children.setdefault(parent, []).append(pid)
        if group == process.pid or (parent == 1 and pid not in existing_orphans and orphan_has_marker(pid, marker)):
            jobs.add(pid)
    pending = list(jobs)
    while pending:
        for child in children.get(pending.pop(), []):
            if child not in jobs:
                jobs.add(child)
                pending.append(child)
    return jobs - {process.pid}


def stop_reviewer(process, scratch, marker, existing_orphans):
    try:
        for pid in child_jobs(process, scratch, marker, existing_orphans):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()



def run_reviewer(args, *, input, timeout, scratch, stream_result):
    with tempfile.TemporaryFile() as prompt, tempfile.TemporaryFile() as errors, tempfile.TemporaryDirectory() as logs:
        prompt.write(input.encode())
        prompt.seek(0)
        path = Path(logs) / "stdout"
        with path.open("wb") as writer, path.open("rb") as reader:
            token = uuid4().hex
            marker = "PACK_REVIEW_PROCESS=" + token
            parents = subprocess.check_output(["ps", "-axo", "pid=,ppid="], text=True)
            existing_orphans = {int(pid) for pid, parent in (row.split() for row in parents.splitlines()) if parent == "1"}
            process = subprocess.Popen(args, stdin=prompt, stdout=writer, stderr=errors, start_new_session=True,
                                       env=dict(os.environ, PACK_REVIEW_PROCESS=token))
            deadline = time.monotonic() + timeout
            pending = b""
            try:
                while True:
                    exited = process.poll() is not None
                    expired = time.monotonic() >= deadline
                    if stream_result:
                        data = pending + reader.read()
                        lines = data.split(b"\n")
                        pending = lines.pop()
                        if (exited or expired) and pending:
                            lines.append(pending)
                        for line in lines:
                            try:
                                event = json.loads(line)
                            except (ValueError, UnicodeDecodeError):
                                continue
                            if isinstance(event, dict) and event.get("type") == "result":
                                return subprocess.CompletedProcess(args, 0, line.decode(), "")
                    if exited or expired:
                        errors.seek(0)
                        stdout = path.read_bytes().decode(errors="replace")
                        stderr = errors.read().decode(errors="replace")
                        if exited:
                            return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
                        raise subprocess.TimeoutExpired(args, timeout, stdout, stderr)
                    time.sleep(.1)
            finally:
                stop_reviewer(process, scratch, marker, existing_orphans)
