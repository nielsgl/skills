---
name: implement-ticket
description: Deliver a ready GitHub issue using the published project configuration and the shared ticket workflow.
---

From the project's worktree, resolve the installation symlink for this SKILL.md. Use scripts/workflow-config from the checkout two directories above the skill directory. Run `workflow-config begin N` with the requested issue number. An existing issue run resumes with its original revisions.

Read workflow/workflow.md from the returned pack directory. Execute its commands from the project checkout using that pinned pack's scripts. Read the config and linked project rules with git show at the returned policy commit. Follow the project's publishing authority and the user's current instructions.
