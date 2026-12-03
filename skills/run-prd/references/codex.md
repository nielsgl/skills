# Codex coordinator

Start in the adopting project's **Local** environment in its primary checkout, with **Full access** selected. The runner checks the actual checkout and the coordinator's current turn settings. Check the first turn of each created worker separately; `next` records the effective access. Notify only when the host shows an actual waiting request. The optional owner-installed permission hook may handle individual requests. See [the upstream inheritance report](https://github.com/openai/codex/issues/58450).

Read `watch P` for the schedule ID. Use the Automations tool to find or create one heartbeat on this coordinator thread named `run-prd #P`, with `FREQ=MINUTELY;INTERVAL=5` and prompt “Run one short pass of $run-prd #P in this project.” Reuse the matching thread heartbeat after a restart. Save its ID with `watch P --schedule-id ID`. Pause it after three failed passes, reactivate on explicit continuation, and delete it on successful closeout. If the host cannot schedule it, report the limitation.

Use `list_projects` for the project's ID and its published default branch for the starting revision. For each launch call `create_thread` in that project with environment **worktree**, title `#N <title>` and the prompt below. For a queued clientThreadId or a recovered launch, list candidate threads in this project with the exact `#N ` title prefix. Read each candidate with `read_thread` and confirm its initial worker prompt ends with the exact line `Dispatch token: TOKEN`. Record only a unique confirmed thread with `started P --issue N --token TOKEN --thread ID --worktree PATH`. Omit the path until the host exposes it; the ticket record also supplies it.

Initial prompt (also for retries with no old claim):

    $implement-ticket #N
    Started by the run-prd coordinator for #P.
    Dispatch token: TOKEN

Retry prompt when the reservation includes from_worker OLD:

    $implement-ticket #N
    Your predecessor failed. You, the replacement worker, must run the installed scripts/workflow-config begin N --takeover --from-worker OLD --worker "$CODEX_THREAD_ID" before implementation. Continue from the returned worktree, pinned pack and review stage.
    Dispatch token: TOKEN

Substitute the actual issue, parent and recorded OLD identifier, and use the reservation token verbatim. If none or multiple match, leave the reservation pending and reconcile on the next pass. The coordinator never transfers the claim itself.

Use wait_threads with timeoutMs 0, at most eight IDs per snapshot. Keep each worker's host ID and cursor. Running means its turn is active; waiting means it ended with an owner question or approval request; finished means it completed its turn without a question; failed means the host confirmed a crash, lost session or failed turn. If ambiguous, inspect its last turn with read_thread. A missing snapshot alone does not establish failure.
