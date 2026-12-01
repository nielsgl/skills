from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory
import json

import test_config
from acceptance import REPLY, card, verify, remaining


class OwnerChatTest(TestCase):
    def test_scoped_interactive_replies(self):
        worker = "ba7872cd-864d-49e9-853d-5b126860169a"
        state = dict(worker=worker,repo="a/b")
        pr = dict(url="https://github.com/a/b/pull/9", headRefOid="a"*40)
        review = dict(reviewed_head=pr["headRefOid"],history=[dict(stage="disposition",
                      decisions={"x":dict(action="remaining", evidence="reproduced")}, findings={"x":dict(trigger="open",consequence="lost")})])
        prompt = card(pr, remaining(review))
        with TemporaryDirectory() as d, patch("acceptance.Path.home",return_value=Path(d)):
            binding = Path(d)/".config/ticket-workflow/chat-owners.json"
            binding.parent.mkdir(parents=True)
            binding.write_text(json.dumps({"a/b":"owner"}))
            for host in ("codex","claude"):
                if host == "codex":
                    folder = Path(d)/".codex/sessions/2026/12/01"
                    log = folder/f"rollout-date-{worker}.jsonl"
                    def event(kind, text, client=True):
                        item=dict(type=kind,id="reply",content=[dict(text=text)],phase="final_answer")
                        if client:
                            item["client_id"]="app"
                        return dict(type="event_msg",payload=dict(type="item_completed",thread_id=worker,item=item))
                    question = event("AgentMessage",prompt)
                    answer = event("UserMessage",REPLY)
                    fake = event("UserMessage",REPLY,False)
                else:
                    folder = Path(d)/".claude/projects/project"
                    log = folder/f"{worker}.jsonl"
                    question=dict(type="assistant",sessionId=worker,uuid="card",message=dict(content=[dict(type="text",text=prompt)]))
                    answer=dict(type="user",sessionId=worker,turnOrigin="human",uuid="reply",message=dict(content=REPLY))
                    fake=dict(answer,turnOrigin="sdk")
                folder.mkdir(parents=True)
                def write(*events):
                    log.write_text("".join(json.dumps(e)+"\n" for e in events))
                with patch.dict("os.environ",{"CODEX_THREAD_ID":worker if host=="codex" else "", "CLAUDE_SESSION_ID":worker}):
                    write(question,answer)
                    def check(head=pr["headRefOid"], ref="reply", owners=("owner",)):
                        return verify(state,owners,pr,review,head,ref)
                    self.assertEqual(check()["items"],remaining(review))
                    self.assertEqual(check(ref="latest")["ref"],"reply")
                    for invalid in [dict(ref="wrong"),dict(head="b"*40),dict(owners=["another"])]:
                        with self.assertRaises(ValueError):
                            check(**invalid)
                    decision = review["history"][0]["decisions"]["x"]
                    decision["evidence"] = "different handoff"
                    with self.assertRaises(ValueError):
                        check()
                    decision["evidence"] = "reproduced"
                    for events in [(answer,), (question,fake), (question,answer,fake)]:
                        write(*events)
                        with self.assertRaises(ValueError):
                            check()
