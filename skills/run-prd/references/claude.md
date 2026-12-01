# Claude Code coordinator

Start in the adopting project's primary checkout. Keep the coordinator session running. Use CronList and `watch P` to reconcile the schedule, then CronCreate with `*/5 * * * *`, recurring, and prompt “Run one short pass of /run-prd P in this project.” Save its ID with `watch P --schedule-id ID`. These timers fire while the session is running and idle. To pause, CronDelete the task after the third failed pass and keep the streak in the run record. On explicit continuation create a replacement and reset the streak. At done CronDelete the matching task and clear the watch record. If scheduling is unavailable, report it. See [Claude Code session scheduling](https://code.claude.com/docs/en/scheduled-tasks).

Use the project's primary checkout with its default branch selected and synced to its published tip. For each reservation use a separate background session with an isolated worktree. Give it a fresh UUID as ID, title `#N <title> [TOKEN]` and the reservation token as its stable ticket-worker ID. Launch with `claude --bg --session-id UUID --worktree issue-N-TOKEN --name TITLE PROMPT`, quoting each argument. Use the host’s configured permissions. Record `started P --issue N --token TOKEN --thread UUID --worktree PATH` using the host-reported path when available. Run with parallel 1 on hosts limited to one independent session. If the host cannot launch an independent worker, report that capability once.

Initial prompt:

    /implement-ticket N
    Started by run-prd for #P. Use TOKEN as --worker for this attempt.

Retry prompt for a reservation containing from_worker OLD:

    /implement-ticket N
    Your predecessor failed. You, the replacement worker, must first run the installed scripts/workflow-config begin N --takeover --from-worker OLD --worker TOKEN. Resume its returned worktree, pinned pack and review stage. Use TOKEN as your worker ID.

Use the initial prompt when no old claim exists. Replace all placeholders with actual values. Snapshot with `claude agents --all --json`, matching the exact session ID or reservation token. Use `claude logs ID` to clarify the last result. Running means active work; waiting means a permission or owner question; finished means a completed turn with no question; failed means a confirmed crash or failed session. A missing list entry alone does not establish failure.
