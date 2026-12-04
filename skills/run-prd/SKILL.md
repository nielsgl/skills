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

Invoke with `$run-prd #P` or `/run-prd P`. Optional arguments are `parallel K`, `max M`, and an explicit `--order '[[N,M]]'` supplied by the owner. By default use GitHub blockers alone. Never infer or solicit an order. Workers handle integration conflicts through the ticket workflow's base-moved path.

The invocation authorizes scheduling this coordinator, launching and observing ticket workers, recording their handles, and maintaining the parent's left-open comment. Workers own their ticket actions. The coordinator must never message workers after launch, change their PRs or issues, merge, or touch, archive or delete their worktrees or threads.

Follow the [Codex host steps](references/codex.md) or [Claude Code host steps](references/claude.md). Use one coordinator per project and parent. Run commands below with the installed pack's `scripts/run-tickets` from the adopting project.

1. Run `preflight P --host HOST` before scheduling. Reconcile this coordinator's five-minute schedule as described in the host reference. For every pass, including the first, read `threads P`, take one nonblocking snapshot, then run `next P --host HOST --statuses JSON`. On the first pass only, pass requested limits and any owner-supplied order. Use `--new` only for an explicitly new batch after closeout.
2. Launch each `start` once. For `recover`, match the token in host history and record the existing worker. Reissue only when the old dispatch definitively failed before creating a worker. If its fate is unclear, record a failed pass. A failed worker gets one retry. Two permanent ticket failures stop new tickets for this batch. A verified human handoff or ready PR frees the slot; GitHub blockers still gate dependent tickets.
3. Record `watch P --pass-result ok` after the whole pass succeeds. On any pass failure, including a host launch, snapshot or closeout failure, record `watch P --pass-result failed` once. At three consecutive failures pause the schedule and report what prevented progress. On explicit continuation reactivate it and reset the streak. Keep each pass short and return between ticks.
4. Notify the owner only for an action they must take, a ticket outcome, a pause, or completion. Keep routine starts, retries, restricted access and recoverable errors in the run record. Report an actual waiting permission request once. On completion run `closeout P`. If it returns proposal_needed, read the linked resolution details and group the returned finding IDs by underlying cause across all child tickets. Cover every blocker and minor. Include a note when it helps explain a cause. Include defects demonstrated on the default branch at those levels. Check open tickets for ownership; if one already covers the cause, name it. For each cause supply one entry in a JSON array with cause, ids, action (draft or leave), and next_step (a short ticket draft with an observable finish line, or why to leave it). Run `closeout P --proposal FILE` to publish the proposal at the top of the existing parent comment. Only the owner creates tickets. After closeout succeeds, remove the schedule and record its removal. Report the tickets in `batch` with outcomes, PR links and owner actions. For a handoff, quote only the routes in the worker’s current owner_prompt and direct the owner to that worker thread. If no prompt exists, report the recorded reason. Summarize `earlier` in one line and link the parent for left-open items. The full closeout retains thread, worktree and finding counts for inspection.
