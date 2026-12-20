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

## Optional visual tickets

Declare the meaning and spelling once in the project's `docs/agents/triage-labels.md` table.

| Skill role | GitHub label | Meaning |
| --- | --- | --- |
| `visual` | `visual` | Changes what people see. Use the single-reference design workflow. |
| `visual-large` | `visual-large` | New or reworked screen. Compare three options. Implies visual. |

Projects may omit the large role. When both marks occur, the large role wins. The second column may use a different label. Declare the following in the project configuration together with that role.

```toml
[visual]
adapter = ".agents/captures.json"
mechanical = "viewport"
ui_paths = ["web/*", "styles/*"]
frontend_design = false
pr_artifacts = true
```

Set `pr_artifacts` to true only where publishing inspected invented pictures to the ticket PR is authorized. It defaults to false. Enable GitHub pull request artifacts and provide PR write access to the existing GitHub CLI.

Use a dedicated static build and **invented data only** throughout fixtures, captures and anything attached to a PR. Never load a personal profile, secrets or real account data. See [the adapter example](../../../tests/fixtures/captures.json). Declare the build directory, HTML entry, two widths, both themes, and normal and awkward states. Each fresh context receives the declared storage, UTC clock and `window.captureFixture` including pairing state. Keep `clock` as a fixed UTC instant ending in `Z`. Each state may declare an IANA `time_zone` such as `"Europe/Amsterdam"` for local dates, hours and daylight saving. Omission preserves UTC.

Set `"layout": "document"` on the adapter for an intentionally vertically scrolling screen. A state may override the adapter's layout. The default `"viewport"` keeps strict bounds. Document mode saves both the initial viewport and the full page without scrolling, clicking or changing the viewport. The checker allows reachable content below the fold and still checks horizontal overflow, clipped content, offscreen fixed elements and text overlap. The full page covers the outer document, not the contents of nested scroll regions or unloaded rows. Inspect both captures for invented data.

Stub GET responses by local path. Each state's optional `response_statuses` maps those same paths to integer HTTP statuses from 200 through 599. The default is 200. Keep bodies in `responses` so JSON properties such as `status` and `body` remain ordinary data. Use a null body for 204, 205 and 304. Only GET is supported. A state can contain these fields alongside its clock, pairing, storage and readiness selectors.

```json
{
  "time_zone": "Europe/Amsterdam",
  "responses": {"/schedule": {"status": "unavailable"}, "/account": {"status": "forbidden"}},
  "response_statuses": {"/schedule": 503, "/account": 403}
}
```

Set visible `ready` selectors that prove pairing and expected data actually rendered. Review the pictures for accidental personal content. Declaring the data origin cannot prove every pixel is safe.

The adapter is JSON, never a project command or URL. Node and Chrome or Chromium are optional host prerequisites for this mode. The pack serves build files inside a private browser pipe, denies unrecognised requests and tests the built-in viewport checker against clean and broken pages during preflight. Unknown adapter fields, missing fixture declarations and missing or invalid checks fail before a ticket is claimed. Report any existing project check that could fall back to a live target on unknown flags. Never use it to capture.

UI paths are repository-relative shell globs. Matching an unmarked ticket adds a note at closeout and cannot start design work. Enable frontend_design only when the project chooses the optional frontend-design skill.
