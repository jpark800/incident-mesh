---
title: Short checkout latency spikes
service: checkout
alert_types: [latency]
---

# Short checkout latency spikes

After a quiet period or a sudden rise in traffic, Lambda starts new instances of checkout. Each one takes 1–2 seconds to initialize, so the first requests it serves are slow.

## Signs

- p99 latency jumps for 1–5 minutes and is already coming down.
- Slow requests have `init_duration_ms` in their log lines.
- No rise in errors, no deploy or flag change in the window, and traffic within normal ranges.

## What to do

No action. Watch for 10 minutes. If latency stays high after that, or errors rise, treat it as high latency (`checkout-high-latency`).
