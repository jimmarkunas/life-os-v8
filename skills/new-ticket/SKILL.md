---
name: new-ticket
description: Asks the LOS8 ticket check before any new Jira ticket. Use before creating an Epic, Task, Sub-task or Bug in project LOS8.
---

# New LOS8 ticket

1. Reuse first. Search LOS8, open and Done, for the same step or result. If a ticket owns it, add a checklist step or a comment there and stop.
2. Ask the check, through the Buzz gateway: `buzz_read`, operation `jira_ticket`, argument `proposed`, a JSON text with `type`, `summary`, `description`, `parent`, `components` (list) and `fix_versions` (list). Send no `ticket` argument.
3. Copy its answer. On `allow`, create exactly what you asked about and put the answer's `code` in your report. On a refusal, do not create: use the ticket in `reuse`, or fix what `say` names and ask again. Look at `similar` before you create.
4. If the check cannot answer, do not create. Say that the check is unavailable.

A Task's description needs these two lines, each on its own:

    Approval: Jim, <where and when>: "<his words>"
    New ticket because: <independent result | production bug | safety boundary | separate owner at the same time>. <one sentence>

Never write an approval Jim did not give. A Bug needs an `Evidence:` line instead. A Sub-task needs the separate-owner reason and names both agents.
