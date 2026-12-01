# Decisions to record in the project workflow

Write the commands and conventions an implementer can actually use in this repository. Link to existing rules wherever possible.

- **Start.** Identify the ticket, parent requirements, blockers, and any existing branch or PR. Resume existing work when present. Name the base branch, worktree convention, and what invoking the skill authorizes (scoped commits, push, PR, and optionally merge and closure).
- **Implement and verify.** Deliver the ticket's observable behavior. Cover important failure modes with focused tests. Name the fast check and the rule for selecting any integration, platform or hardware check. Confirm the intended tests executed. For measurement tickets, record the required environment and result.
- **Review.** Use the pack’s shared three-level bar, one broad review and up to two scoped repair checks. Record actual verification and the last reviewed head.
- **Deliver.** Use the repository's publishing conventions. For human acceptance, record the project’s label or equivalent signal, evidence, destination and approval boundary. Hand off with the PR and whatever the owner needs to judge the change. Otherwise follow the authorized finish line. Record whether the owner authorizes landing. Verify the base policy, expected checks, human approval and issue closeout route using the config reference.
- **Stop.** Fix in-scope failures autonomously. For a persistent external blocker or a product decision the ticket cannot answer, report the specific blocker and evidence. Finish with the PR, actual checks, and merged revision or outstanding handoff. Close issues according to the tracker’s existing rules.
