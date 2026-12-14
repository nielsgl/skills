"""Run a reviewer in its own session and capture output independently of its children."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
from uuid import uuid4


@contextmanager
def review_signals():
    """Let every provider clean up before the review command exits on a signal."""
    received = None

    def stop(signum, frame):
        nonlocal received
        received = signum

    previous = {}
    try:
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous[signum] = signal.signal(signum, stop)
        yield lambda: received is not None
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        if received is not None:
            raise SystemExit(128 + received)


@contextmanager
def cleanup_step(limits, operation):
    try:
        yield
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        limits.append(f"{operation}: {exc}")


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
                                 capture_output=True, text=True, check=True, timeout=5)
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
    info = subprocess.run(["ps", "eww", "-p", str(pid), "-o", "command="], capture_output=True, timeout=5)
    return marker.encode() in info.stdout.split()


def child_jobs(process, scratch, marker, existing_orphans, limits):
    jobs = {process.pid}
    with cleanup_step(limits, "inspect scratch jobs"):
        jobs.update(scratch_processes(scratch))
    tree = ""
    with cleanup_step(limits, "inspect reviewer process tree"):
        tree = subprocess.check_output(["ps", "-axo", "pid=,ppid=,pgid="], text=True, timeout=5)
    children = {}
    for row in tree.splitlines():
        pid, parent, group = map(int, row.split())
        children.setdefault(parent, []).append(pid)
        if group == process.pid or (parent == 1 and existing_orphans is not None and pid not in existing_orphans and orphan_has_marker(pid, marker)):
            jobs.add(pid)
    pending = list(jobs)
    while pending:
        for child in children.get(pending.pop(), []):
            if child not in jobs:
                jobs.add(child)
                pending.append(child)
    return jobs - {process.pid}


def stop_reviewer(process, scratch, marker, existing_orphans, limits):
    with cleanup_step(limits, "stop reviewer jobs"):
        for pid in child_jobs(process, scratch, marker, existing_orphans, limits):
            with cleanup_step(limits, f"stop job {pid}"):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    with cleanup_step(limits, "stop reviewer process group"):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    with cleanup_step(limits, "reap reviewer"):
        process.kill()
        process.wait(timeout=5)


def run_reviewer(args, *, input, timeout, scratch, stream_result, cleanup_limits=None, cancelled=None):
    if cleanup_limits is None:
        cleanup_limits = []
    with tempfile.TemporaryFile() as prompt, tempfile.TemporaryFile() as errors, tempfile.TemporaryDirectory() as logs:
        prompt.write(input.encode())
        prompt.seek(0)
        path = Path(logs) / "stdout"
        with path.open("wb") as writer, path.open("rb") as reader:
            token = uuid4().hex
            marker = "PACK_REVIEW_PROCESS=" + token
            existing_orphans = None
            with cleanup_step(cleanup_limits, "inspect processes before review"):
                parents = subprocess.check_output(["ps", "-axo", "pid=,ppid="], text=True, timeout=5)
                existing_orphans = {int(pid) for pid, parent in (row.split() for row in parents.splitlines()) if parent == "1"}
            if cancelled and cancelled():
                raise InterruptedError("Review interrupted")
            env = dict(os.environ, PACK_REVIEW_PROCESS=token)
            if args[0] == "claude":
                env.update(CLAUDE_CODE_TMPDIR=str(scratch), BASH_DEFAULT_TIMEOUT_MS="120000",
                           BASH_MAX_TIMEOUT_MS="180000", CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1")
            process = subprocess.Popen(args, stdin=prompt, stdout=writer, stderr=errors, start_new_session=True,
                                       env=env)
            deadline = time.monotonic() + timeout
            processed_bytes = 0
            pending = b""
            try:
                while True:
                    if cancelled and cancelled():
                        raise InterruptedError("Review interrupted")
                    exited = process.poll() is not None
                    expired = time.monotonic() >= deadline
                    if stream_result:
                        data = pending + reader.read()
                        lines = data.split(b"\n")
                        pending = lines.pop()
                        if (exited or expired) and pending:
                            lines.append(pending)
                        for line in lines:
                            processed_bytes += len(line) + 1
                            try:
                                event = json.loads(line)
                            except (ValueError, UnicodeDecodeError):
                                continue
                            if isinstance(event, dict) and event.get("type") == "result":
                                reader.seek(0)
                                stream = reader.read(processed_bytes).decode(errors="replace")
                                return subprocess.CompletedProcess(args, 0, stream, "")
                    if exited or expired:
                        errors.seek(0)
                        stdout = path.read_bytes().decode(errors="replace")
                        stderr = errors.read().decode(errors="replace")
                        if exited:
                            return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
                        raise subprocess.TimeoutExpired(args, timeout, stdout, stderr)
                    time.sleep(.1)
            finally:
                stop_reviewer(process, scratch, marker, existing_orphans, cleanup_limits)
