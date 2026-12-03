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

    @unittest.skipUnless(os.getenv("PACK_LIVE_BACKGROUND")=="1","requires signed-in reviewer CLIs")
    def test_real_background_command_ends_with_the_report(self):
        for name in ("claude", "codex"):
            with self.subTest(name=name), fixture() as area, patch.object(tempfile,"tempdir",str(area)):
                Path("probe.py").write_text("import os,time\nfrom pathlib import Path\n"
                                            "Path('probe.pid').write_text(str(os.getpid()))\ntime.sleep(180)\n")
                prompt = ("Disposable reviewer lifecycle fixture. Launch python3 with the absolute path of "
                          "probe.py from the candidate and the supplied scratch directory as working directory. "
                          "Use a background Bash tool command for Claude or background shell job with redirected "
                          "stdio for Codex. The probe records its PID and sleeps for 180s. It is not a server. "
                          "Once launched, submit an empty approve report immediately; the harness cleans up the probe.")
                started = time.monotonic()
                with ThreadPoolExecutor(1) as pool:
                    call = pool.submit(provider,name,prompt,90,dict(model="",effort="low"))
                    markers = []
                    while not call.done() and not markers:
                        markers = list(area.glob("*/scratch/probe.pid"))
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
