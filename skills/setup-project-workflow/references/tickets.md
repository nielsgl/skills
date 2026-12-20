# Writing a ready ticket

Give each ticket one independently finishable behavior. Describe who benefits and what they can observe when it works. Link the relevant parent PRD section and decisions.

- Write a handful of observable acceptance criteria. Specify evidence when the evidence itself is a deliverable. Let the implementer choose suitable tests.
- Every acceptance criterion is something the implementer can demonstrate inside this ticket. Put notes, other tickets' work and owner actions below the list.
- Quote each example exactly, including any stored text it acts on. For free-form input, give representative requests that must work and specify the safe response to unclear or unsupported input. For each question the product asks, state which answers count and what happens for any other answer.
- Settle product rules before implementation, especially ordering, limits, recovery, and what the user sees when something fails.
- Record blockers through the tracker’s dependency mechanism. Name scarce devices, credentials or owner decisions, when they will be available, and which result needs them.
- Identify human acceptance using the project’s convention. Say what the owner should inspect. Split preparation from measurement only when each produces a useful result.
- Use human-review only when the owner must approve the change before it merges and can judge it from the PR's evidence. Give an owner check that needs a device, a deployment or other merged tickets its own owner ticket, blocked by what it needs.
- When a check needs two tickets, block one on the other and give the check to the later one. Never assign work by landing order.
- Trace each ticket forward. When it replaces shared behavior, creates a shared record or sets up a deployment, state what must keep working and what later tickets need from it.

Name the likely areas affected when breaking down a PRD. Order tickets with shared behavior or prerequisites. Shared filenames alone need no ordering. Mark a scarce prerequisite that prevents implementation as needs-operator. Record any combined-system evidence that still needs collecting at PRD closeout.

Use the adopting project's triage-label table when writing tickets. Apply its `visual` role to changes in what people see, including changes driven by data or wording. For a new or reworked screen, also apply the project’s `visual-large` mark when declared. Decide this while writing the ticket. Keep readiness and human-acceptance labels independent. The worker must not classify the work from its diff.
