---
name: setup-project-workflow
description: Configure a GitHub project for the shared ticket workflow in Codex or Claude Code.
disable-model-invocation: true
---

Set `SKILL_DIR` to the skill directory reported by the host for this invocation. Run this check before reading or changing the project. On failure, return the install message and stop.

```sh
if skill=$(CDPATH= cd -P -- "$SKILL_DIR" && pwd -P); then
    pack=${skill%/skills/setup-project-workflow}
    if [ "$pack" != "$skill" ] && [ -x "$pack/scripts/workflow-config" ]; then
        printf '%s\n' "$pack"
        exit 0
    fi
fi
echo 'Install with `<pack>/scripts/install`.' >&2
exit 1
```

Run the pack’s `scripts/workflow-config planning-rules` in the project. Read the matches and linked instructions in context. If project policy requires confirmation before an explicitly invoked ready ticket starts, ask the owner to limit that rule to unscoped work and unresolved product decisions. Reconcile both the planning and delivery instructions during setup.

Read the project's tracker, triage guide, agent instructions, tests, CI and existing delivery procedure. Reuse Matt's planning setup. If the tracker is not GitHub Issues, explain the unsupported delivery route and leave it intact.

Write `.agents/workflow.toml` using [the config reference](references/config.md). Discover commands, branch names and labels. Ask together for unresolved reviewer/data-sharing permissions and publishing authority. Default to a ready PR. For authorized landing inspect protection and tracker closeout rules, record the base mode and checks, and walk through a human acceptance case. Preserve project requirements in existing docs and link them via project.rules or review.extra_rules. Preserve dependency rules. Explain missing CI or required tools honestly.

Use [the delivery guide](references/delivery.md) to identify project decisions, and [the ticket guide](references/tickets.md) for planning guidance missing from this repository. Link the published config, ticket guide and implement-ticket entry point from the agent instructions. Remove conflicting routing as part of the same setup edit. Keep the shared procedure in the pack.

At the project root, run the pack’s `scripts/workflow-config design-guide`. If created, fill the one-page `docs/agents/design.md` from existing product sources. Record the scale, reusable parts and a small set of approved screens. Reuse an existing design system by linking it. Only include approved pictures known to use invented data. Leave gaps explicit without delaying setup or tickets. Preserve an existing guide on reruns. For visual projects confirm publication authority once during configuration, test a declared screen and set the two roles in the triage table as applicable.

From the returned pack directory, use its scripts/workflow-config validate against the project file. Walk a normal issue and a human-review issue through the configured commands. Rerunning on the same decisions should yield no edits. Show the diff. Publish only when authorized.
