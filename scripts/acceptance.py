"""Verify an explicit release in the personal worker chat that showed the handoff."""
import json
import os
from pathlib import Path
from uuid import UUID

from pack import need
from left_open import disposition_line

REPLY = "Merge this commit with those findings accepted."


def remaining(review):
    items = {}
    for entry in review["history"]:
        if entry.get("stage") == "disposition":
            for key, decision in entry["decisions"].items():
                if decision["action"] == "remaining":
                    finding = entry["findings"][key]
                    items[key] = disposition_line(finding, decision)
                else:
                    items.pop(key, None)
    return items


def card(pr, items):
    lines = [f"Accept the following blockers and merge {pr['url']} at {pr['headRefOid']}?"]
    lines.extend(f"- {key}: {items[key]}" for key in sorted(items))
    return "\n".join([*lines, "", f"To accept all of them, reply: {REPLY}"])


def host_messages(log, host, worker):
    for line in log:
        event = json.loads(line)
        if host == "codex":
            if event.get("type") == "session_meta":
                need(event["payload"]["id"] == worker, "Wrong Codex session")
            if event.get("type") != "event_msg" or event["payload"].get("type") != "item_completed":
                continue
            if event["payload"].get("thread_id") != worker:
                continue
            item = event["payload"].get("item", {})
            kind = item.get("type")
            if kind == "UserMessage" or kind == "AgentMessage" and item.get("phase") == "final_answer":
                content = item.get("content", [])
                message = content[0].get("text") if len(content) == 1 else None
                human = kind == "UserMessage" and bool(item.get("client_id"))
                yield kind == "AgentMessage", item.get("id"), message, human
        elif event.get("sessionId") == worker and not event.get("isSidechain"):
            if event.get("type") == "assistant":
                for part in event["message"]["content"]:
                    if part["type"] == "text":
                        yield True, event["uuid"], part["text"], False
            elif event.get("type") == "user":
                content = event["message"]["content"]
                if isinstance(content, list) and len(content) == 1 and content[0].get("type") == "text":
                    content = content[0]["text"]
                if isinstance(content, str) or event.get("turnOrigin") == "human":
                    yield False, event["uuid"], content, event.get("turnOrigin") == "human" and not event.get("isMeta")


def verify(state, owners, pr, review, head, ref):
    need(head == pr["headRefOid"] == review["reviewed_head"], "Acceptance requires the exact reviewed head")
    worker = state.get("worker")
    need(worker and str(UUID(worker)) == worker, "Acceptance requires the original worker session")
    items = remaining(review)
    need(items, "No confirmed blockers to accept")
    binding = Path.home()/".config/ticket-workflow/chat-owners.json"
    need(binding.is_file(), "Bind this personal chat profile to its owner as described in README.md")
    login = json.loads(binding.read_text()).get(state["repo"])
    need(isinstance(login, str) and login, "The repository has no personal chat owner binding")
    need(login.casefold() in {v.casefold() for v in owners}, "Chat profile is not a configured project owner")
    if os.environ.get("CODEX_THREAD_ID") == worker:
        host = "codex"
        root = Path.home()/".codex/sessions"
        logs = list(root.glob(f"*/*/*/rollout-*-{worker}.jsonl"))
    else:
        host = "claude"
        need(os.environ.get("CLAUDE_SESSION_ID") == worker, "Run acceptance in the claimed worker chat")
        logs = list((Path.home()/".claude/projects").glob(f"*/{worker}.jsonl"))
    need(len(logs) == 1, "Cannot identify one local worker transcript")
    previous = None
    authorized_ref = None
    with logs[0].open() as stream:
        for assistant, message_id, message, human in host_messages(stream, host, worker):
            if not assistant:
                matches = human and previous == card(pr, items) and ref in {message_id, "latest"} and message == REPLY
                authorized_ref = message_id if matches else None
            previous = message if assistant else None
    need(authorized_ref, "Expected the owner's explicit reply to the current blocker handoff in this worker chat")
    return dict(owner=login, head=head, worker=worker, ref=authorized_ref, items=items)
