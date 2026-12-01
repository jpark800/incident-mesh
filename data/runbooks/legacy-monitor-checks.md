---
title: Legacy monitor checks for checkout
service: checkout
alert_types: [error_rate, latency]
---

# Legacy monitor checks for checkout

The legacy monitor probes checkout's public endpoint every 30 seconds, with a health request and a synthetic pricing request, and runs two checks on the results.

| Check | Fires when | Matching CloudWatch alarm |
| :--- | :--- | :--- |
| `checkout-http-5xx` | More than 2% of probes fail with a 5xx over 3 minutes | `checkout-error-rate` |
| `checkout-latency-p99` | p99 probe latency above 2,000 ms over 3 minutes | `checkout-latency-p99` |

- **It usually fires 20–60 seconds after the matching CloudWatch alarm** during a real problem, because it samples from outside. Both alerts belong to the same incident.
- **If it fires while CloudWatch stays normal, suspect the check first.** In October the health probe still targeted a path removed in v1.4.0 and reported failures with no customer impact (INC-2026-1021).
- **Supported actions:** acknowledge, resolve, silence and annotate.
