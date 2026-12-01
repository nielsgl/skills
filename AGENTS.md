# Working on the ticket workflow skills

This repository owns portable Codex skills for GitHub ticket delivery. Keep project commands, acceptance labels, reviewer permissions, and merge authority in the adopting repository. Existing project skills and Matt Pocock’s skills are independent references. Make shared changes here.

Write maintained code, documentation and commit messages in English. Keep each skill self-contained after installation. Put instructions for contributors here, installation and usage in README.md, and instructions for running a skill in its SKILL.md.

## Commits

Make small, atomic commits. Each commit covers one logical change and includes the tests or documentation needed to use it. Split unrelated changes before staging.

Use Conventional Commits with a scope and a Unicode gitmoji for every commit. Write the subject in English, in the imperative, starting with a lowercase word and ending without a period.

```text
<type>(<scope>): <gitmoji> <subject>
```

For example, `feat(installer): ✨ link workflow skills into the user directory`.

## Dependencies

The installer uses POSIX shell and system utilities. Prefer those for installer changes. When adding a dependency, explain which operation needs it, discover compatible releases from the upstream source and select one published at least seven days ago, and document the prerequisite in the README. Use the ecosystem’s package manager to manage the manifest and lockfile if one is introduced. Apply the age rule to this pack. Adopting repositories keep their own dependency policies. Keep optional project tools out of the pack’s installation requirements.

## Verification

For skill edits, run the skill-creator frontmatter validator on each changed skill and exercise the affected decision in a disposable project. For installer edits, run it twice with an empty temporary destination and once with a conflicting entry. Verify unrelated entries survive. Keep tests away from live tickets and remotes unless the user requests a real trial.

Both skills require the host-specific frontmatter field `disable-model-invocation: true`. The skill-creator validator rejects that field. Validate its boolean value directly, then run the common frontmatter validator on a temporary copy with only that field removed. Preserve the field in the installed skills.
