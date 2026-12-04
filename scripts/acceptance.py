"""Verify an explicit release in the personal worker chat that showed the handoff."""
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID

from pack import need
from left_open import disposition_line

REPLY = "yes"
REPAIR = "fix"


def remaining(review):
    items = {}
    for entry in review["history"]:
        if entry.get("stage") == "disposition":
            for key, decision in entry["decisions"].items():
                if decision["action"] == "remaining":
                    finding = entry["findings"][key]
                    reasons = sorted({proof["reason"] for proof in finding.get("stop_reports", [])})
                    if not reasons and finding.get("stop_reason"):
                        reasons = [finding["stop_reason"]]
                    items[key] = dict(reasons=reasons, trigger=finding["trigger"], consequence=finding["consequence"],
                                      detail=disposition_line(finding, decision, key))
                else:
                    items.pop(key, None)
    return items


def short(value, limit):
    value = " ".join(value.split())
    return value if len(value) <= limit else value[:limit - 1].rstrip() + "…"


def card(pr, items, *, repair=True, accept=True):
    # Bind approval to the complete text even when the visible summaries are clipped.
    digest = hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()[:16]
    lines = [f"Choose how to resolve the following blockers ({digest}) on {pr['url']} at {pr['headRefOid']}?"]
    for key, item in sorted(items.items()):
        reasons = ", ".join(item.get("reasons", [])) or "reason unrecorded"
        lines.append(f"- {short(key, 36)} [{reasons}]: {short(item['trigger'], 80)} → {short(item['consequence'], 80)}")
    if accept:
        lines.extend(["", f"To accept all of them and merge, reply: {REPLY}"])
    if repair:
        lines.extend(["", f"To authorize one repair and one check, reply: {REPAIR}"])
    return "\n".join(lines)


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


def verify(state, owners, pr, review, head, ref, *, reply=REPLY, repair=True, accept=True):
    need(head == pr["headRefOid"] == review["checked_head"], "Acceptance requires the exact reviewed head")
    items = remaining(review)
    need(items, "No confirmed blockers to accept")
    receipt = chat_reply(state, owners, pr, card(pr, items, repair=repair, accept=accept), {reply}, ref)
    receipt["items"] = {key: item["detail"] for key, item in items.items()}
    return receipt


APPROVE = "I approve merging this commit."
OBSERVED = "I performed the listed checks and observed every expected result."


def approval_prompt(pr):
    return f"Approve merging {pr['url']} at {pr['headRefOid']}?\nReply: {APPROVE}"


def evidence_prompt(pr, checks, offer_merge):
    lines = [f"Verify {pr['url']} at {pr['headRefOid']}:"]
    lines.extend(f"- {check}" for check in sorted(set(checks.values())))
    lines.append(f"If every result matches, reply: {OBSERVED}")
    if offer_merge:
        lines.append(f"To also approve merging this commit, reply: {OBSERVED} {APPROVE}")
    lines.append("Otherwise describe what happened.")
    return "\n".join(lines)


def chat_reply(state, owners, pr, prompt, replies, ref):
    worker = state.get("worker")
    need(worker and str(UUID(worker)) == worker, "Approval requires the original worker session")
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
                has_prompt = isinstance(previous, str) and ("\n" + previous.rstrip()).endswith("\n" + prompt)
                if isinstance(message, str):
                    message = message.strip()
                    if replies <= {REPLY, REPAIR}:
                        message = message.removesuffix(".").lower()
                matches = human and has_prompt and ref in {message_id, "latest"} and isinstance(message, str) and message in replies
                authorized_ref = (message_id, message) if matches else None
            previous = message if assistant else None
    need(authorized_ref, "Expected the owner's explicit reply to the current blocker handoff in this worker chat")
    return dict(owner=login, head=pr["headRefOid"], worker=worker, ref=authorized_ref[0], reply=authorized_ref[1])
