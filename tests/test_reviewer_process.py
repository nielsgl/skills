from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from test_delivery import fixture
from delivery import provider
from reviewer_process import run_reviewer, scratch_processes


class ReviewerProcessTest(unittest.TestCase):
    def test_claude_command_limits_are_scoped_to_its_process(self):
        keys = ["BASH_DEFAULT_TIMEOUT_MS", "BASH_MAX_TIMEOUT_MS", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"]
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, dict.fromkeys(keys, "inherited")):
            for name in ("claude", "codex"):
                cli = Path(tmp) / name
                cli.write_text(f"#!{sys.executable}\nimport os,json\nprint(json.dumps([os.environ[k] for k in {keys!r}]))\n")
                cli.chmod(0o755)
                with patch.dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"]):
                    result = run_reviewer([name], input="", timeout=5, scratch=Path(tmp), stream_result=False)
                expected = ["120000", "180000", "1"] if name == "claude" else ["inherited"] * 3
                self.assertEqual(json.loads(result.stdout), expected)

    def test_cleanup_inspection_errors_preserve_provider_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli = Path(tmp) / "claude"
            event = dict(type="result", structured_output=dict(verdict="approve",findings=[],verification_limits=[]))
            cli.write_text(f"#!{sys.executable}\nprint({json.dumps(event)!r}, flush=True)\n")
            cli.chmod(0o755)
            with patch.dict(os.environ,PATH=tmp+os.pathsep+os.environ["PATH"]), patch("delivery.git",return_value="/repo/.git"), patch(
                "reviewer_process.subprocess.check_output", side_effect=PermissionError("ps denied")
            ), patch("reviewer_process.scratch_processes", side_effect=subprocess.CalledProcessError(1, ["lsof"])):
                response = provider("claude","review",5,dict(model="",effort=""))
            self.assertEqual(response["report"]["verdict"],"approve")
            limits = " ".join(response["cleanup_limits"])
            self.assertIn("inspect processes before review: ps denied",limits)
            self.assertIn("lsof",limits)
            self.assertIn("inspect reviewer process tree: ps denied",limits)

    def test_unrelated_process_in_scratch_survives(self):
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp).resolve()
            other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], cwd=scratch)
            try:
                run_reviewer([sys.executable, "-c", "pass"], input="", timeout=5,
                             scratch=scratch, stream_result=False)
                self.assertIsNone(other.poll())
            finally:
                other.kill()
                other.wait()

    def test_detached_background_job_is_removed_on_result_and_timeout(self):
        for result in (True, False):
            with self.subTest(result=result), tempfile.TemporaryDirectory() as tmp:
                scratch = Path(tmp).resolve()
                script = """
import os, subprocess, sys, time
from pathlib import Path
p = subprocess.Popen(['sleep', '80'], start_new_session=True, cwd=sys.argv[1])
Path(sys.argv[1], 'pid').write_text(str(p.pid))
print(sys.argv[2], flush=True)
time.sleep(80)
"""
                event = json.dumps({"type":"result" if result else "assistant"})
                args = [sys.executable, "-c", script, str(scratch), event]
                if result:
                    self.assertEqual(json.loads(run_reviewer(args,input="",timeout=5,scratch=scratch,
                                                             stream_result=True).stdout)["type"], "result")
                else:
                    with self.assertRaises(subprocess.TimeoutExpired) as ctx:
                        run_reviewer(args,input="",timeout=.5,scratch=scratch,stream_result=True)
                    self.assertIn(event, ctx.exception.stdout)
                self.assertEqual(list(scratch_processes(scratch)), [])

    def test_cli_exit_cleans_detached_job_outside_scratch(self):
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp).resolve()
            launch = ("import subprocess,sys; print(subprocess.Popen([sys.executable,'-c','import time;time.sleep(80)'], cwd='/', "
                      "start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)")
            proc = run_reviewer([sys.executable,"-c",launch],input="",timeout=5,scratch=scratch,stream_result=False)
            pid = int(proc.stdout)
            try:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    status = subprocess.run(["ps","-o","stat=","-p",str(pid)],capture_output=True,text=True)
                    if not status.stdout.strip() or status.stdout.strip().startswith("Z"):
                        break
                    time.sleep(.05)
                else:
                    self.fail("detached background job survived")
            finally:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_signals_stop_both_reviewers_and_detached_jobs(self):
        from pack import ROOT, git
        for signum in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=signum), fixture() as area:
                git("switch","-qc","ticket")
                for name in ("claude","codex"):
                    cli = area / name
                    cli.write_text(f"#!{sys.executable}\n" + """
import json, os, subprocess, sys, time
from pathlib import Path
job = subprocess.Popen(["sleep","60"],start_new_session=True)
Path(__file__).with_suffix(".pids").write_text(json.dumps([os.getpid(),job.pid]))
time.sleep(60)
""")
                    cli.chmod(0o755)
                command = """
import sys
from pathlib import Path
from types import SimpleNamespace
import delivery
from pack import config,git
delivery.gh = lambda *a: dict(title="fixture",body="")
c = config(Path(".agents/workflow.toml").read_text())
c["review"]["reviewers"] = ["claude","codex"]
head = git("rev-parse","HEAD")
delivery.review(Path(sys.argv[1]),dict(repo="a/b",issue=1,policy=head,branch="trunk",revision="fixture"),
                c,dict(number=1,headRefOid=head,body=""),SimpleNamespace(decisions=None))
"""
                env = dict(os.environ,PATH=str(area)+os.pathsep+os.environ["PATH"],PYTHONPATH=str(ROOT/"scripts"))
                with subprocess.Popen([sys.executable,"-c",command,str(area)],env=env) as proc:
                    try:
                        deadline = time.monotonic()+10
                        markers = [area/(name+".pids") for name in ("claude","codex")]
                        while not all(p.exists() and p.stat().st_size for p in markers):
                            self.assertIsNone(proc.poll())
                            self.assertLess(time.monotonic(),deadline)
                            time.sleep(.05)
                        proc.send_signal(signum)
                        self.assertEqual(proc.wait(timeout=10),128+signum)
                        self.assertFalse((area/"review.json").exists())
                        for marker in markers:
                            for pid in json.loads(marker.read_text()):
                                state = subprocess.run(["ps","-o","stat=","-p",str(pid)],capture_output=True,text=True)
                                self.assertTrue(not state.stdout.strip() or state.stdout.strip().startswith("Z"),pid)
                    finally:
                        proc.kill()
                        for marker in area.glob("*.pids"):
                            for pid in json.loads(marker.read_text()):
                                try:
                                    os.kill(pid,signal.SIGKILL)
                                except ProcessLookupError:
                                    pass

    @unittest.skipUnless(os.getenv("PACK_LIVE_BACKGROUND")=="1","requires signed-in reviewer CLIs")
    def test_real_background_command_ends_with_the_report(self):
        for name in ("claude", "codex"):
            with self.subTest(name=name), fixture() as area, patch.object(tempfile,"tempdir",str(area)):
                marker_name = "probe-" + area.name + ".pid"
                temp_root = Path("/tmp") if name == "claude" else area
                Path("probe.py").write_text("import os,time\nfrom pathlib import Path\n"
                                            f"Path({marker_name!r}).write_text(str(os.getpid()))\ntime.sleep(180)\n")
                Path("launch.py").write_text("""
import subprocess, sys
from pathlib import Path
probe = Path(__file__).with_name("probe.py")
child = subprocess.Popen([sys.executable, str(probe)], cwd=sys.argv[1], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(child.pid)
""")
                prompt = ("Disposable reviewer lifecycle fixture. Run python3 launch.py SCRATCH once in the foreground, "
                          "replacing SCRATCH with your supplied scratch path. It starts a detached test child that "
                          "writes its PID there and sleeps. Submit an empty approve report immediately after launch. "
                          "The harness cleans up the child.")
                started = time.monotonic()
                with ThreadPoolExecutor(1) as pool:
                    call = pool.submit(provider,name,prompt,90,dict(model="",effort="low"))
                    markers = []
                    while not call.done() and not markers:
                        markers = list(temp_root.glob(f"rv-*/scratch/{marker_name}"))
                        if not markers:
                            time.sleep(.05)
                    self.assertTrue(markers, "reviewer did not start the background probe")
                    marker = markers[0]
                    pid = int(marker.read_text())
                    try:
                        response = call.result()
                        elapsed = time.monotonic() - started
                        self.assertIn("report",response, response.get("error"))
                        self.assertLess(elapsed,90)
                        self.assertEqual(list(scratch_processes(marker.parent)), [])
                        with self.assertRaises(ProcessLookupError):
                            os.kill(pid,0)
                        print(f"{name} returned in {elapsed:.1f}s and background PID {pid} exited",flush=True)
                    finally:
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
