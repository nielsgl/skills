---
name: implement-ticket
description: Deliver a ready GitHub issue using the published project configuration and the shared ticket workflow.
disable-model-invocation: true
---

Set `SKILL_DIR` to the skill directory reported by the host for this invocation. Run this check before reading or changing the project. On failure, return the install message and stop.

```sh
if skill=$(CDPATH= cd -P -- "$SKILL_DIR" && pwd -P); then
    pack=${skill%/skills/implement-ticket}
    if [ "$pack" != "$skill" ] && [ -x "$pack/scripts/workflow-config" ]; then
        printf '%s\n' "$pack"
        exit 0
    fi
fi
echo 'Install with `<pack>/scripts/install`.' >&2
exit 1
```

A final `Dispatch token: TOKEN` line in a coordinator launch prompt is coordinator metadata. Ignore it when interpreting the worker request.

From the project's worktree, use scripts/workflow-config from the returned pack directory. Run `workflow-config begin N --host codex` (Claude Code uses `--host claude`) with the requested issue number. Use the stable ticket session identifier for the worker claim. Codex defaults to CODEX_THREAD_ID. On Claude Code pass `--worker "${CLAUDE_SESSION_ID}"` if available; otherwise generate a UUID once and reuse it for this session. If another worker owns the issue, report the existing worktree and worker instead of starting over. Reuse the original pinned revisions on retries.

When the owner requests a transfer or the coordinator has observed the old thread fail, use the installed `workflow-config begin N --takeover --worker NEW`. A coordinator must also pass `--from-worker OLD` with the worker it observed fail, so a delayed retry cannot displace its replacement. A quiet thread or an active-claim error alone does not authorize takeover. Resume the existing ticket worktree and review stage using the newly returned pack path. Its code and policy revisions stay pinned.

A successful finish releases the local worker. If deliberately ending an unfinished attempt, the owning session can run `workflow-config release N --worker ID`. Use `begin N --fresh --worker ID` only for an explicitly new or reopened attempt after release. Prior results stay archived. GitHub assignments identify the responsible account; independent clones using the same account do not share the local worker claim.

If a pinned command is missing, run the installed `workflow-config check-pack N` from the project and report its recovery instructions to the owner. Read workflow/workflow.md from the returned pack directory. Change to the returned dedicated worktree. Execute its commands there using that pinned pack's scripts. Read the config and linked project rules with git show at the returned policy commit. Follow the project's publishing authority and the user's current instructions.

If begin returns a visual object, follow workflow/design.md from the pinned pack before writing app code. Never launch design work on an unmarked ticket.
