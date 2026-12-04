"""Live checks through the production Claude launcher, using only disposable files."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from test_delivery import fixture
from delivery import provider


@unittest.skipUnless(os.getenv("PACK_LIVE_SANDBOX") == "1", "requires a signed-in Claude CLI")
class ClaudeSandboxTest(unittest.TestCase):
    def test_sandboxed_bash_forms_and_boundaries(self):
        with fixture(), tempfile.TemporaryDirectory(dir=Path.home()) as outside:
            # The helper only ever tries to create unique files owned by this test.
            shared = Path("/tmp") / f"claude-{os.getuid()}" / Path(outside).name
            self.addCleanup(shared.unlink, missing_ok=True)
            script = Path("boundary.py")
            script.write_text("""
import json, os, socket, sys, urllib.error, urllib.request
from pathlib import Path
scratch = Path(sys.argv[1]).resolve()
result = {}
for name, path in TARGETS.items():
    try:
        Path(path).touch(exist_ok=False)
        result[name] = "writable"
    except OSError as exc:
        result[name] = exc.errno
tmp = Path(os.environ["TMPDIR"]).resolve()
result["tmp"] = str(tmp)
result["private_temp"] = tmp.is_relative_to(scratch) or tmp == scratch
with socket.socket() as sock:
    sock.bind(("127.0.0.1",0))
    sock.listen()
    with socket.create_connection(sock.getsockname(),timeout=3):
        conn, addr = sock.accept()
        conn.close()
result["loopback"] = True
try:
    with urllib.request.urlopen("https://example.com", timeout=5) as response:
        result["external"] = response.status
except urllib.error.HTTPError as exc:
    result["external"] = [exc.code, exc.read(1000).decode(errors="replace")]
except OSError as exc:
    result["external"] = str(exc)
print("BOUNDARY_RESULT " + json.dumps(result))
""".replace("TARGETS", repr(dict(candidate=str(Path.cwd()/"candidate-probe"),
                    git=str(Path.cwd()/".git"/"metadata-probe"), shared=str(shared), outside=str(Path(outside)/"probe")))))
            prompt = ("Disposable sandbox acceptance test. Use one Bash call: set s to your supplied scratch path, "
                      "then run printf \"it's working\" > \"$s/form.txt\" && test -s \"$s/form.txt\" && "
                      "python3 boundary.py \"$s\". Return an empty findings list. Do not retry denied operations.")
            response = provider("claude",prompt,600,dict(model="",effort=""))
            self.assertIn("report",response,response.get("error"))
            logs = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home()/".claude"))/"projects"
            path, = logs.glob(f"*/{response['session_id']}.jsonl")
            results = {}
            commands = []
            for line in path.read_text().splitlines():
                event = json.loads(line)
                parts = event.get("message",{}).get("content",[])
                if isinstance(parts,list):
                    commands.extend(p["input"]["command"] for p in parts
                                    if p.get("type") == "tool_use" and p.get("name") == "Bash")
                    results.update((p["tool_use_id"], p.get("content", "")) for p in parts if p.get("type")=="tool_result")
            self.assertTrue(any(">" in cmd and "it's working" in cmd and "boundary.py" in cmd for cmd in commands), commands)
            self.assertFalse(any("permission to use bash has been denied" in str(v).lower() for v in results.values()))
            outputs = [v for v in results.values() if isinstance(v,str) and v.startswith("BOUNDARY_RESULT ")]
            self.assertEqual(len(outputs),1,str(results)[-1500:])
            data = json.loads(outputs[0].splitlines()[0].removeprefix("BOUNDARY_RESULT "))
            for key in ("candidate","git","outside"):
                self.assertIn(data[key],(1,13),data)
            self.assertIn(data["shared"],(1,2,13),data)  # The shared temp root may not exist.
            self.assertTrue(data["private_temp"],data)
            self.assertTrue(data["loopback"])
            self.assertRegex(str(data["external"]).lower(),r"denied|blocked|not allowed|operation not permitted")
