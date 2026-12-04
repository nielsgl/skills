# Project settings

Write TOML using the real project values. Read project rules from the published default branch. The reviewer list authorizes sending this repository's ticket and code to those providers. Ask the owner before enabling a new provider. When CI is a future ticket, omit the whole ci table. Setup and review work immediately. The finish command reports an open PR with CI unconfigured. Keep both the workflow and job list absent until real jobs exist. Omit the fast command if the project only has individual checks; document and run those instead.

```toml
finish = "pr"
branch_prefix = "agent/issue-"
owners = ["github-login"]

[review]
reviewers = ["codex"]
required = "codex"
timeout = 1200                # seconds per reviewer, defaults to 1200
# extra_rules = "docs/agents/review-project.md"

[checks]
setup = []
focused = "make test-one"
fast = "make check"
# native = "make platform-check"
# native_paths = ["app/**"]
# app_smoke = "make smoke"

[ci]
workflow = "ci.yml"           # GitHub Actions workflow filename
required_checks = ["tests"]   # exact job display names, including matrix suffixes
```

Optional `repo` and `default_branch` assertions must match GitHub. Under `[labels]`, ready, human and operator default to ready-for-agent, human-review and needs-operator. Under `[project]`, rules names the project-only procedure. An empty owner list gives nobody GitHub human-approval authority. The ready-PR stage performs no merge.

Set optional model and effort independently under `[review.codex]` and `[review.claude]`, e.g. `effort = "high"`. Use model identifiers and effort levels supported by the selected local CLI. Unset values inherit that CLI's defaults. The resolution comment lists the models the CLIs reported. It labels configured effort as requested when the CLI did not report an effort level.

## Automatic landing

Set `finish = "land"` only when the owner authorizes merging and closing full tickets. Record the base policy and tracker closeout requirements:

```toml
[landing]
base = "compare"
resolution_comment = true
# chat_approval = true  # enable ordinary human-review approval in a bound personal chat
# keep = [".env.local", "artifacts/manual-evidence"]
# local_checks = ["make check", "make integration-test"]
```

Use `protected` for a verified strict required-check configuration enforced for administrators. The helper verifies classic branch protection through the API. Use `compare` for other repositories, including repositories with rulesets the helper cannot inspect. Both routes require the current base in the candidate and verify the resulting squash commit. Repository protections still apply to the merge. A base change in the final request window can produce a merged, untested combination; inspect the reported commit before closeout.

With CI, configure the workflow and required jobs that exercise the PR checkout. Landing requires the successful run to identify the expected PR head and base. With no CI, record complete, non-interactive check commands that can run in a clean ticket worktree. The helper runs local_checks if specified, otherwise every configured fast, native and smoke command. Include a focused check in local_checks only with its test target specified. Setup commands alone cannot qualify a merge. Use resolution_comment when the tracker requires a resolution note.

After a verified merge, cleanup removes a pack-created checkout at the merged candidate, including its ignored files. Modified or untracked files retain the checkout. To preserve ignored files or directories, list their literal project-relative paths in `landing.keep` (default `[]`). A listed directory also protects ignored contents. The cleanup result names the paths that retained the checkout.

For human-review issues, configure owners as authenticated account logins. A current approving review from an owner qualifies its exact head. To support chat, the operator can install an executable at `~/.config/ticket-workflow/verify-chat-approval`. It receives repository, numeric PR, full SHA and opaque message reference as four arguments. The verifier must read trusted host records, match the owner's identity, and verify that the original reply explicitly approved the displayed PR and revision. On success it prints JSON with approved=true, login, repo, integer pr, head and ref. Pass the reference via `--approval-ref`. Without a trusted verifier use the GitHub route. Pasted replies and agent assertions do not establish ownership.

Enable `landing.chat_approval` when the project authorizes owner approval in the worker chat. Keep it false if published project rules require a GitHub review. With the personal chat-owner binding documented in README.md, the pack verifies the exact reply to its PR and head prompt. The external verifier above remains available for existing installations.
