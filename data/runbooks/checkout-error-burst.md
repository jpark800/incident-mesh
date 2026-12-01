---
title: Checkout error rate is high
service: checkout
alert_types: [error_rate]
---

# Checkout error rate is high

Use when `checkout-error-rate` fires in CloudWatch or `checkout-http-5xx` fires in the legacy monitor.

## 1. Sort the failures

Group failed requests in the logs by `error_type` and `dependency`.

- **`dependency` is set** (`DependencyTimeout`, `DependencyError`, `RateLimited`): the failure starts outside checkout.
  - `RateLimited` from inventory while `invocations` are well above normal: see `checkout-traffic-surge`.
  - Timeouts or errors from a dependency while traffic is normal: see `checkout-dependency-outage`.
- **No `dependency`** (for example `TypeError`, `ValidationError` or `PricingError`): the failure is in checkout's own code or configuration. Continue below.

## 2. Find what changed

List deploys from the last two hours, and search the logs for `flag_changed` events.

A change is the likely cause only when both of these hold:

1. The errors start within a few minutes after the change.
2. The failing requests carry the change: they run the new `version`, or the flag appears in their `flags`.

If failing requests are spread across versions, the deploy is not the cause, however recent it is. If failing requests are spread across flag states, the flag is not the cause. Blaming the latest change without this check has cost us before (INC-2026-0815).

## 3. Act

- **New version:** roll back (`checkout-rollback`).
- **Flag:** turn it off (`checkout-feature-flags`).
- **Nothing lines up:** don't guess. Follow "When evidence is thin" in `incident-process`.
