---
name: setup-project-workflow
description: Configure a project's checked-in instructions for delivering GitHub issues with implement-ticket. Use when adopting or updating this ticket workflow.
---

# Set up project delivery

Work in the adopting repository. Read its agent instructions, tracker and triage guides, build manifests, CI workflows, and any review or landing scripts. Identify the GitHub repository and default branch from the remote. If the project uses another tracker, report that delivery currently supports GitHub Issues and preserve its planning setup.

1. Find the existing ticket workflow. Keep a working procedure in place. Use `docs/agents/workflow.md` as the entry point, linking to the existing procedure if it lives elsewhere. Reconcile conflicting instructions with the owner when the choice changes privileges or the finish line.
2. Use [the delivery guide](references/delivery.md) to fill only the gaps. Name the actual branch/worktree convention, permitted GitHub actions, relevant check commands, approved review method, human-acceptance signal and landing or PR handoff. For dependency changes, link the project’s policy or record its package manager, lockfile and update/check command from the repository. Preserve its version and release-age rules. For a project without packages, a line stating its tool prerequisites is sufficient. Verify commands against scripts, CI or manifests. Ask together for consequential choices the repository leaves open, such as permission to push a PR or send private code to a reviewer. Offer a ready PR as the default finish line. CI workflow names, installed CLIs and branch write access alone confer no merge or data-sharing authority.
3. Compare [the ticket-writing guide](references/tickets.md) with the project’s planning instructions. Preserve the existing tracker, labels, domain language and PRD format. Add only missing guidance to the existing ticket guide, or copy the guide to `docs/agents/tickets.md` if the project has none.
4. Add short pointers in the repository’s agent instructions for ticket implementation and ticket writing. Follow the existing AGENTS.md / CLAUDE.md linkage. Project documents must work from a fresh checkout without access to this skill's references.
5. Walk one representative ticket through the instructions on paper. Check every referenced local path, identify the evidence for its finish line and show the owner what a human-review ticket would do differently. Show the diff and the next invocation. Publish setup changes only when authorized. If rerunning setup finds the same decisions already documented, leave the files alone.
