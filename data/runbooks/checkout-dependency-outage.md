---
title: Checkout dependency outage
service: checkout
alert_types: [error_rate, latency]
---

# Checkout dependency outage

## Signs

- Failing requests have `dependency: inventory` or `dependency: payment_processor`, with `DependencyTimeout` or `DependencyError`.
- `dependency_errors` or `dependency_latency_p99` is up for that dependency.
- Traffic is normal, and failures appear on every version and every combination of flags.

## What to do

Nothing in checkout fixes this. An order cannot complete without a stock reservation or a payment, and checkout has no fallback for either.

- **Don't roll back or change flags.** It won't help, and it makes the timeline harder to read (INC-2026-0319).
- **Bring in the owner:**
  - Inventory: the fulfillment team's [on-call rotation](https://oncall.example.internal/teams/fulfillment).
  - Payment processor: check the vendor's [status page](https://status.payment-processor.example) and ask the payments team to contact the vendor.
- **Keep the incident open and post updates.** Checkout recovers by itself when the dependency does. Confirm metrics stay normal for 10 minutes before closing.

The recommendations service is the exception: if it is slow, turn off `recommendations_widget` (`checkout-feature-flags`).
