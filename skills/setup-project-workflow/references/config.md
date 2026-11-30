# Project settings

Write TOML using the real project values. Read project rules from the published default branch. The reviewer list authorizes sending this repository's ticket and code to those providers. Ask the owner before enabling a new provider. When CI is a future ticket, omit the whole ci table. Setup and review work immediately. The finish command reports an open PR with CI unconfigured. Keep both the workflow and job list absent until real jobs exist. Omit the fast command if the project only has individual checks; document and run those instead.

```toml
finish = "pr"
branch_prefix = "agent/issue-"
owners = ["github-login"]

[review]
reviewers = ["codex"]
required = "codex"
timeout = 600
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

Set optional model and effort independently under `[review.codex]` and `[review.claude]`, e.g. `effort = "high"`. Use model identifiers and effort levels supported by the selected local CLI. Unset values inherit that CLI's defaults. Each report records the requested settings.
