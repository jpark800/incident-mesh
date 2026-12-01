---
title: Checkout feature flags
service: checkout
alert_types: [error_rate, latency]
---

# Checkout feature flags

Flags are stored in SSM Parameter Store under `/checkout/flags/<name>`. Checkout re-reads them every 30 seconds and logs `event: flag_changed` when a value changes. During a rollout a flag can be on for a percentage of requests, so each request's log line lists the flags that were on for it in `flags`.

## Flags

| Flag | What it does | Safe to turn off during an incident? |
| :--- | :--- | :--- |
| `new_pricing_engine` | New price calculation | Yes. Pricing falls back to the legacy engine. |
| `express_checkout` | One-click checkout path | Yes. Customers use the standard flow. |
| `recommendations_widget` | Calls the recommendations service for the confirmation page | Yes. The widget is hidden. |
| `bulk_pricing_v2` | Pricing for carts with more than 50 line items | Yes. Large carts use v1 pricing. See `checkout-large-cart-latency`. |

## Turning a flag off

1. Action `toggle_feature_flag` with `service: checkout`, `flag: <name>` and `enabled: false`.
2. Within about 30 seconds the logs show a `flag_changed` event, and new requests stop listing the flag.
3. Verify that the error rate or latency returns to normal within 2–3 minutes.
4. Tell the payments team. They decide when to turn it back on.

Never turn a flag on during an incident.
