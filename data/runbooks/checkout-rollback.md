---
title: Roll back a checkout deploy
service: checkout
alert_types: [error_rate, latency]
---

# Roll back a checkout deploy

## When to roll back

All of these hold:

- Errors or latency started within a few minutes after a deploy.
- The failing or slow requests run the new `version`.
- The failures don't come from a dependency: failing requests have no `dependency` field.

Don't roll back when failures come from a dependency, when failing requests run several versions, or when the deploy went out more than 30 minutes before the problem with normal metrics in between. A rollback during the March inventory outage cost 15 minutes and fixed nothing (INC-2026-0319).

## Steps

1. **Find the previous version:** the version `live` pointed to before the deploy, from the deploy history.
2. **Roll back:** action `rollback_deploy` with `service: checkout` and `to_version: <previous version>`. The alias moves within seconds.
3. **Verify:** error rate and p99 latency return to normal ranges within 2–3 minutes, and new requests in the logs show the previous `version`.
4. **Hold deploys:** tell the payments team to hold further deploys. Keep the bad version published so it can be investigated.

## If it doesn't help

No recovery after 5 minutes means the deploy probably wasn't the cause. Go back to `checkout-error-burst` or `checkout-high-latency`. Returning to the newer version later is a normal deploy, not an incident action.
