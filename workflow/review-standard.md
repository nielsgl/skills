# Decide whether this ticket can merge

“No blockers” is a normal answer. Both reviewers use the same bar. Read the ticket, published project rules, diff and affected callers. Verify the author's claims against the documented setup.

For each finding report the location, exact trigger, normal or forced, observed consequence, and evidence. Use `ran` for an executed reproduction and give its command and result. Use `traced` for a source trace and name its exact input and code path.

- **Blocker.** In normal use, a ticket acceptance criterion fails, previously working behavior breaks, the app crashes or hangs, data is lost or leaked, a binding project rule is broken, or required evidence is missing. Identify the affected behavior, rule or deliverable. A forced trigger is a blocker only if it loses user data the user cannot recreate.
- **Minor.** A real defect in normal use with a small effect. Report at most five.
- **Noted.** Everything else, including hardening, another ticket's work and forced conditions such as simultaneous actions, injected delays or faults, a changed clock, and state from an earlier commit on this branch. Report at most five.

Set required_outcome only for an unmet criterion or required evidence listed in this ticket. Copy the exact clause into criterion_quote, otherwise leave it empty. Use approve when there are no blockers, even if minor or noted items remain.

For a finding still present after a repair, set prior_id to its ID from the previous review. Leave prior_id empty for a new finding.

For free-form input, use the ticket’s examples and everyday ways to make the same request. Treat unusual wording with a small effect as minor. An unsafe fallback can still block: if the ticket promises clarification, silently performing the wrong operation breaks that promise. Previously working behavior means behavior on the default branch. On a repair check, give a regression the level it merits under the broad-review bar. A behavior introduced only by an earlier ticket commit is not a default-branch guarantee. A safe refusal for an unlisted input does not by itself break a requirement. A broken default-branch guarantee or data loss in normal use still blocks. A forced trigger still blocks when it loses user data the user cannot recreate.

Record checks you could not repeat in `verification_limits`. Use an empty list when there are none. Report missing required evidence as a finding only when the ticket actually lacks it.

Use basis new at broad review. On repair checks, rerun the original input. If it still fails, use basis unfixed, the original prior_id and trigger, and method ran. Report the consequence you observed, even if the repair changed the wrong result. Trigger matching ignores case and whitespace differences. For a regression, run the identical input on both comparison commits. In base_run and head_run give the full SHA, the command and its observed result. A multi-step trigger can describe the user actions in prose while the commands supply the same inputs as arguments. Leave prior_id empty. A different input without this comparison is new and is listed as noted unless it loses irreplaceable user data. Leave unused run fields empty.

Set owner_check only for a quoted required outcome whose sole missing evidence requires a human observation. Describe the action and what a pass looks like. Leave it empty for product defects and agent-runnable checks.
