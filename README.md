# Ticket workflow skills

Take a ready GitHub issue from implementation through review to the finish line its repository authorizes. Each project keeps its own workflow in Git so collaborators and agents on other machines can follow the same instructions.

## Install

From a checkout of this repository, run:

```sh
./scripts/install
```

This links both skills into `~/.agents/skills`. Keep the checkout in place. Updating it updates the linked skills. Rerunning the installer preserves other skills and reports name conflicts. On another machine, clone this repository and run the same command.

## Use in a project

1. Use Matt Pocock’s `$setup-matt-pocock-skills` to configure the issue tracker and planning conventions if you haven't already. Continue using his planning skills for PRDs and ticket breakdown.
2. Open the project in a new Codex thread and enter `$setup-project-workflow`. It reads the existing instructions and CI, records how to check, review and deliver a ticket, and links the ticket-writing guidance where planning agents can find it. Inspect and publish the setup changes to the project’s default branch before the first ticket.
3. In a fresh thread in that project, enter `$implement-ticket #123` with a ready issue number. The agent follows the published project workflow. A project can finish at a ready PR or opt into automatic landing through its own verified merge route. Tickets marked for human acceptance stay open for that handoff.

## Dependencies

Installation needs a POSIX shell and Git for the checkout. Delivery uses Codex, Git, a GitHub remote, and authenticated GitHub access with the permissions needed for the project’s chosen finish line. The project declares its own test tools, reviewer access and CI requirements during setup. Claude and native build tools are needed only when that project selects them. The pack adds no runtime packages.

[Setup skill](skills/setup-project-workflow/SKILL.md) · [Implementation skill](skills/implement-ticket/SKILL.md) · [Ticket-writing guide](skills/setup-project-workflow/references/tickets.md) · [Contributor instructions](AGENTS.md)
