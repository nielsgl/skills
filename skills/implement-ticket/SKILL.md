---
name: implement-ticket
description: Deliver one ready GitHub issue using a project's published ticket workflow. Invoke with an issue number in a configured repository.
---

# Implement a ticket

Start with the requested GitHub issue and the repository for the current checkout. Resolve the publishing remote and its default branch from GitHub or the remote’s advertised HEAD. Fetch that branch and read `docs/agents/workflow.md` from the fetched commit (for example, `git show FETCH_HEAD:docs/agents/workflow.md` immediately after the fetch). Read its linked policy documents at the same revision. If the entry point is missing, report that setup must be published before delivery can begin.

Follow that workflow through its documented finish line. An explicit invocation authorizes the actions the project assigns to that invocation, subject to the user's current instructions. Resume an existing ticket branch or PR when present. Use the project’s checks, reviewer and landing route. Report the actual result and any remaining human handoff.
