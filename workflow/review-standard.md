# Decide whether this ticket can merge

“No blockers” is a normal answer. Both reviewers use the same bar. Read the ticket, published project rules, diff and affected callers. Verify the author's claims against the documented setup.

For each finding report the location, exact trigger, normal or forced, observed consequence, and evidence. Use `ran` for an executed reproduction and give its command and result. Use `traced` for a source trace and name its exact input and code path.

- **Blocker.** In normal use, a ticket acceptance criterion fails, previously working behavior breaks, the app crashes or hangs, data is lost or leaked, a binding project rule is broken, or required evidence is missing. Identify the affected behavior, rule or deliverable. A forced trigger is a blocker only if it loses user data the user cannot recreate. Apply the same severity bar on repair checks.
- **Minor.** A real defect in normal use with a small effect. Report at most five.
- **Noted.** Everything else, including hardening, another ticket's work and forced conditions such as simultaneous actions, injected delays or faults, a changed clock, and state from an earlier commit on this branch. Report at most five.

Set required_outcome only for an unmet criterion or required evidence listed in this ticket. Copy the exact clause into criterion_quote, otherwise leave it empty. Use approve when there are no blockers, even if minor or noted items remain.

For a finding still present after a repair, set prior_id to its supplied finding ID. Leave prior_id empty for a new finding.

For free-form input, a changed result on the same input can establish a regression. Rate it by the ticket’s promise and the user-visible consequence, even on a repair check. A safe refusal for an unlisted input is minor when it costs the user a useful result the reference supplied. A refusal that also prevents a listed request or an everyday way of making that request from meeting its criterion is a blocker. An unintended action or incorrect saved state from everyday wording is a blocker. Treat unusual wording with a small effect as minor. An explicit requirement to leave uncertain input untouched still applies to unusual wording.

Record checks you could not repeat in `verification_limits`. Use an empty list when there are none. Report missing required evidence as a finding only when the ticket actually lacks it.

Use basis new at broad review. On repair checks, rerun the original input. If an earlier fixed input fails again, cite its supplied ID as unfixed. Use the stricter of its recorded level and the level warranted now. If it still fails, use basis unfixed, the original prior_id and trigger, and method ran. Report the consequence you observed, even if the repair changed the wrong result. Trigger matching ignores case and whitespace differences. For ticket behavior compare the ticket regression reference (T) with the head. For incoming default-branch work, compare the merged default commit (D) with the head only when D differs from the earlier default commit (E) and D produces a result E did not produce for that input. Run the input on E to check what changed before citing D. If D equals E, use T alone. For a D regression, record each run as `SHA command → observed result` so triage can compare the outcomes. Name the commit actually tested in base_run. For check1, check2 and owner_check the reference is the commit examined by broad review. List results unique to an intervening repair as new. For late and landing_check the ticket regression reference is the diff base. In base_run and head_run give the full SHA, the command and its observed result. A multi-step trigger can describe the user actions in prose while the commands supply the same inputs as arguments. Leave prior_id empty. A different input without this comparison is new and is listed as noted unless it loses irreplaceable user data. Leave unused run fields empty.

Set owner_check only for a quoted required outcome whose sole missing evidence requires a human observation. Describe the action and what a pass looks like. Leave it empty for product defects and agent-runnable checks.
