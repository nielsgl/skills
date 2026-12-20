# Ticket workflow skills

Deliver a ready GitHub issue from Codex or Claude Code using the same repository-owned policy and independent review tools.

## Install and use

Clone this repository and run `./scripts/install`. It links skills into both `~/.agents/skills` and `~/.claude/skills`. Pass a destination to install for just one host. To uninstall these links run `./scripts/install --uninstall`. Keep the checkout in place.

1. In the adopting project, use Matt Pocock's planning setup for tracker, labels and domain conventions.
2. Invoke `$setup-project-workflow` in Codex or `/setup-project-workflow` in Claude Code. Review and publish the resulting project config and agent instructions.
3. Invoke `$implement-ticket #123` or `/implement-ticket 123` in the project. Use the PR and check links from the final handoff.

The pack needs Git, authenticated GitHub CLI, and Python 3.11+ (a locally installed uv-managed Python also works). Review needs the configured, signed-in Codex or Claude Code CLI. Only select providers approved to receive this project's code. Project checks and restrictive permissions remain project-owned.

[Configuration](skills/setup-project-workflow/references/config.md) · [Delivery procedure](workflow/workflow.md) · [Review standard](workflow/review-standard.md) · [Ticket writing](skills/setup-project-workflow/references/tickets.md) · [Contributor instructions](AGENTS.md)

## Verification

Run `python3 -m unittest discover -s tests` with Python 3.11 or later. Local fixtures simulate GitHub and provider responses. Set `PACK_LIVE_SANDBOX=1` to check Claude’s sandboxed shell, scratch writes and loopback access. Set `PACK_LIVE_BACKGROUND=1` to exercise background-job cleanup with both signed-in reviewers. Set `PACK_LIVE_PARALLEL=1` to exercise overlapping tickets with Claude. They do not certify a repository's live CI or permissions.

Projects can adopt the pack before CI exists. Omit the CI table during setup and record the checks you can run locally. Delivery reports `ready_pr` or `waiting_for_human` with `ci: unconfigured` after applicable local checks and review. Add the real workflow and expected job names when the CI ticket lands.

Each Claude review starts a fresh named session. In `review.json`, the Claude entry for each review stage holds its `session_id`, `session_name` and the CLI’s per-model `model_usage`. To inspect its transcript, run `claude --resume <session_id>` from the review worktree. Claude Code’s local transcript retention applies.

Use `scripts/finish` for the configured finish. Automatic landing is opt-in. The pinned `scripts/land` also handles full land-mode tickets. Use the local fixtures for changes to merge, reconciliation and cleanup behavior.

Start a ticket in a host-created worktree when available. The pack resumes an existing ticket checkout or attaches the ticket branch to the host worktree. Starting in the primary checkout creates a separate worktree under `.ticket-worktrees/`. Run records stay under the Git common directory. A verified merge removes a clean pack-created checkout, including ignored files, and its merged branch. Use `landing.keep` to preserve a checkout containing specific ignored paths. The host manages its own worktrees. A released ticket reopened with `begin N --fresh` starts a new branch at the fetched default branch.

To continue an abandoned active session on this checkout, ask the new thread to take over the issue. The installed `scripts/workflow-config begin N --takeover --worker NEW` transfers the existing attempt and records the previous worker, replacement and time. Use the returned pack path for later review and finish commands.

Use `$run-prd #P` or `/run-prd P` in the adopting project to coordinate a parent issue's tickets. The runner persists launch reservations across restarts, uses GitHub blockers and optional owner-supplied ordering, and prints the parent’s maintained left-open list at closeout. Ticket resolution notes let closeout rebuild that list after concurrent updates. The pack creates no follow-up issues.

### Optional Codex permission hook

The standard installer only links skills. To enable automatic permission decisions, the owner runs the following separate command with the **complete list of trusted primary checkouts**:

```sh
./scripts/install-permission-hook /path/to/primary-checkout
```

Review the registered command in Codex's `/hooks` interface and trust it yourself. The installer copies a content-addressed hook into the user Codex directory, updates `ticket-workflow-repos.json`, and preserves other entries in `hooks.json`. To stop using it, remove its PermissionRequest entry. An empty repo list in the JSON file makes it abstain everywhere. Rerun the separate installer and review the command again when upgrading.

The hook allows permission requests originating in an explicitly listed repository’s primary or registered linked checkout, across tools and commands. The list identifies trusted working directories; an approved command can act outside them. Decisions and the first 300 characters of the requested command are recorded in `log/ticket-workflow-permissions.jsonl` under the user Codex directory. Other directories get no hook output. Matching Codex hooks run concurrently: any deny wins, otherwise an allow approves, and all abstaining leaves the normal prompt. [Codex hooks](https://developers.openai.com/codex/hooks)

### Accept a blocker handoff in a personal chat

On a single-owner machine, bind the repository to your GitHub owner login in `~/.config/ticket-workflow/chat-owners.json`. Add one entry per repository. For example:

```json
{"organization/project": "owner-login"}
```

This trusts the local OS account and its host transcripts. Use it only with personal profiles. The login must also be a published project owner. The worker shows the exact PR, SHA and outstanding findings. Reply yes to accept and merge, or fix when the card offers one more repair. Either accepts any letter case and an optional final period. The handoff can also authorize one repair of the listed blockers. That check requires a report from every configured reviewer. The helper records the reply ID and accepted items and runs the normal landing checks. Codex requires a client-originated reply in the claimed chat. Claude requires a human-originated reply in the claimed session with CLAUDE_SESSION_ID available. Missing or unsupported host evidence leaves the handoff open. A separate human-review requirement still applies.

Repair checks distinguish a rerun of an original finding from a regression demonstrated on both commits. New variants appear in the parent summary with their original reviewer level. Ticket resolution comments retain the complete evidence.

For human-review labels, projects that allow transcript-verified approval can publish `chat_approval = true` under `[landing]`. A blocker acceptance, an operator observation and an ordinary approval are distinct decisions. The worker can request one explicit combined reply for a successful operator check and approval of the same head.

## Visual skills

Use `$design` or `/design` for one complete standalone reference or three compared options for a larger screen. Use `$design-review` or `/design-review` for a single advisory critique of the built screen. Both require explicit invocation. A project may declare frontend-design for the initial reference. No third-party design skill is required.

See [project declarations](skills/setup-project-workflow/references/config.md#optional-visual-tickets) and [the ticket procedure](workflow/design.md). Run `scripts/workflow-config validate` from the adopting project before enablement. Set `PACK_CAPTURE_TEST=1` to exercise real isolated browser checks in the disposable test suite. Evidence stays local unless the project enables `visual.pr_artifacts`. The pack then uses `gh api` and the [GitHub PR artifacts API](https://github.com/github/pr-artifacts-getting-started/blob/main/recipes/github.mjs) to update one self-contained HTML report tied to the candidate commit. This requires PR write access. No CLI extension or Actions upload is needed.
