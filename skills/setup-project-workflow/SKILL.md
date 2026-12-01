---
name: setup-project-workflow
description: Configure a GitHub project for the shared ticket workflow in Codex or Claude Code.
disable-model-invocation: true
---

First, set `SKILL_DIR` to this invocation's installed skill directory, preserving the host's discovery path before symlink resolution. The default directory is `~/.agents/skills/setup-project-workflow` for Codex or `~/.claude/skills/setup-project-workflow` for Claude Code. For a custom installation use its selected entry. Run this check before reading or changing the project. On failure, return the install message and stop.

```sh
if [ -L "$SKILL_DIR" ] && skill=$(CDPATH= cd -P -- "$SKILL_DIR" && pwd -P); then
    pack=${skill%/skills/setup-project-workflow}
    if [ "$pack" != "$skill" ] && [ -x "$pack/scripts/workflow-config" ]; then
        printf '%s\n' "$pack"
        exit 0
    fi
fi
echo 'Install with `<pack>/scripts/install`.' >&2
exit 1
```

Read the project's tracker, triage guide, agent instructions, tests, CI and existing delivery procedure. Reuse Matt's planning setup. If the tracker is not GitHub Issues, explain the unsupported delivery route and leave it intact.

Write `.agents/workflow.toml` using [the config reference](references/config.md). Discover commands, branch names and labels. Ask together for unresolved reviewer/data-sharing permissions and publishing authority. Default to a ready PR. Preserve project requirements in existing docs and link them via project.rules or review.extra_rules. Preserve dependency rules. Explain missing CI or required tools honestly.

Use [the delivery guide](references/delivery.md) to identify project decisions, and [the ticket guide](references/tickets.md) for planning guidance missing from this repository. Link the published config, ticket guide and implement-ticket entry point from the agent instructions. Remove conflicting routing as part of the same setup edit. Keep the shared procedure in the pack.

From the returned pack directory, use its scripts/workflow-config validate against the project file. Walk a normal issue and a human-review issue through the configured commands. Rerunning on the same decisions should yield no edits. Show the diff. Publish only when authorized.
