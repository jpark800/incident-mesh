---
title: Incident process
service: "*"
alert_types: [error_rate, latency, saturation]
---

# Incident process

Applies to every service.

## Roles

The person paged is the incident commander. They own the incident until it closes: they acknowledge it, bring in the team that owns the affected service (its rotation is linked on the incident), approve or reject proposed actions, and post updates.

## Choosing an action

- Prefer actions that can be undone within seconds: rolling back a deploy, turning a flag off, capping concurrency.
- During an incident, never deploy new code, turn a flag on, or change a dependency's configuration.
- Each approval covers one exact change. If the plan changes, propose and approve the new action.

## When evidence is thin

Sometimes logs are delayed or missing, or nothing lines up with the start of the problem.

- Work from metrics and the change history.
- Act only if a single change lines up with the start of the problem to within a minute or two, nothing else changed, and dependency metrics are normal. INC-2026-1004 is an example: logs were delayed, but a deploy matched the start of the errors to the minute, and rolling it back fixed them.
- Otherwise, don't act. Say what is known and what isn't, bring in the owning team, and keep investigating as more data arrives. A wrong action makes the incident longer and harder to read.

## Closing

Close only after the service has stayed within normal ranges for 10 minutes. Record the cause, the action taken and anything the next on-call engineer should know.
