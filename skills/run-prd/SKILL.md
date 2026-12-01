---
name: run-prd
description: Coordinate a GitHub parent issue’s tickets in isolated workers, verify their outcomes and report what remains.
disable-model-invocation: true
---

Set `SKILL_DIR` to the skill directory reported by the host for this invocation. Run this check before reading or changing the project. On failure, return the install message and stop.

```sh
if skill=$(CDPATH= cd -P -- "$SKILL_DIR" && pwd -P); then
    pack=${skill%/skills/run-prd}
    if [ "$pack" != "$skill" ] && [ -x "$pack/scripts/workflow-config" ]; then
        printf '%s\n' "$pack"
        exit 0
    fi
fi
echo 'Install with `<pack>/scripts/install`.' >&2
exit 1
```

Invoke with `$run-prd #P` or `/run-prd P`, optionally with `parallel K` and `max M`. A repeat invocation continues the recorded run. For an explicitly new batch after closeout, use next --new with its new order and limits. The coordinator may launch one worker per ticket and monitor it to completion. Workers handle their own review and finish.

1. From the adopting project's checkout run the installed pack's `scripts/run-tickets inspect P`. Read the child criteria, blockers and touched behavior. For tickets changing the same behavior, choose a landing order consistent with their dependencies. Shared filenames alone do not require ordering. For example, two ready tickets changing the same timer's state transitions belong in one ordered group.
2. Run `scripts/run-tickets next P --order '[[4,5]]'` with actual ticket numbers, or `[]` for independent tickets. Set `--parallel K` (default 2) and `--max-tickets M` on first launch. On Claude Code use one fresh session and worktree per ticket when supported; otherwise set parallel to 1 and invoke implement-ticket sequentially with a stable worker ID per reservation.
3. For each start reservation, launch a ticket worker in the same project in a host worktree from the default branch. On Codex use create_thread. Include the reservation token in its title and invoke `$implement-ticket #N`. Check the worker's actual access. For a retry, transfer the prior claim only after confirming the old worker failed; pass the returned from_worker to --from-worker. If it is empty, begin normally. Record each launch immediately with `started P --issue N --token TOKEN --thread ID`. On Claude Code without separate host sessions, record the reservation token as the sequential worker ID before invoking the ticket, and reuse that ID on resume. On recovery, look up the token in host history and attach the existing worker. Have a single coordinator dispatch for this parent. Reissue an unrecorded launch only after the previous dispatch definitively failed before creating a worker. If launch status cannot be established, report unknown.
4. Use `threads P` and the host's wait or session status to observe workers. Run `next P --statuses '{"ID":"finished"}'` with all known states (running, finished, waiting or failed). Repeat until done. A verified ready PR or human handoff frees a slot; GitHub blockers and behavior-order constraints still apply. Report missing access once. Leave worktrees with local work and all unfinished worktrees intact. For each returned archive entry, use the host archive action for that exact worker and path. Record `archived P --issue N --thread ID --archive-result archived`, or use `retained` if archiving fails or the host lacks that action. Report a retained checkout.
5. On done, run `closeout P`. Print each ticket's verified outcome and PR, the parent comment's left-open items and every remaining blocker or unknown. Compare the parent acceptance criteria with the delivered evidence. Name any missing combined-system check and its concrete deliverable. Leave follow-up ticket creation to the owner.
