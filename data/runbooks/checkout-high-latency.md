---
title: Checkout latency is high
service: checkout
alert_types: [latency]
---

# Checkout latency is high

Use when `checkout-latency-p99` fires in CloudWatch or the legacy monitor.

## 1. Look at the shape

- **A short spike that is already recovering, with `init_duration_ms` on slow requests:** newly started instances. See `checkout-transient-spikes`.
- **`invocations` well above normal:** see `checkout-traffic-surge`.
- **`dependency_latency_p99` up for one dependency:** the slowness comes from that dependency.
  - Recommendations service: turn off `recommendations_widget` (`checkout-feature-flags`). Orders don't need it.
  - Inventory or the payment processor: see `checkout-dependency-outage`.
- **More calls to a dependency, each at normal speed:** a code change is calling it too often. Check the version, below.

## 2. Find what the slow requests have in common

Compare slow requests (`latency_ms` above 1,500) with normal ones:

- **Version:** if only the new version is slow and the slowdown started just after the deploy, roll back (`checkout-rollback`).
- **Flags:** if slow requests carry a flag that was turned on just before the slowdown (`flag_changed` events), turn it off (`checkout-feature-flags`).
- **Cart size:** if slow requests are mostly carts with more than 50 line items and nothing changed recently, see `checkout-large-cart-latency`.

The rule from `checkout-error-burst` applies here too: a change is the cause only if the slowdown follows it and the slow requests carry it.

## 3. If nothing fits

Don't act on a guess. Follow "When evidence is thin" in `incident-process`.
