# Writing a ready ticket

Give each ticket one independently finishable behavior. Describe who benefits and what they can observe when it works. Link the relevant parent PRD section and decisions.

- Write a handful of observable acceptance criteria. Specify evidence when the evidence itself is a deliverable. Let the implementer choose suitable tests.
- For free-form input, give representative requests that must work and specify the safe response to unclear or unsupported input.
- Settle product rules before implementation, especially ordering, limits, recovery, and what the user sees when something fails.
- Record blockers through the tracker’s dependency mechanism. Name scarce devices, credentials or owner decisions, when they will be available, and which result needs them.
- Identify human acceptance using the project’s convention. Say what the owner should inspect. Split preparation from measurement only when each produces a useful result.

Name the likely areas affected when breaking down a PRD. Order tickets with shared behavior or prerequisites. Shared filenames alone need no ordering. Mark a scarce prerequisite that prevents implementation as needs-operator. Human acceptance after implementation uses the separate human-review label. Record any combined-system evidence that still needs collecting at PRD closeout.
