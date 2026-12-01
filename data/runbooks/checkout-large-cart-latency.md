---
title: Slow checkout for large carts (bulk_pricing_v2)
service: checkout
alert_types: [latency]
---

# Slow checkout for large carts

**Known issue.** `bulk_pricing_v2` prices carts with more than 50 line items. Under concurrent load it waits on a refresh of its pricing-rules cache, and p99 latency for large carts climbs above 5 seconds. That is enough to push the whole service's p99 over the alert threshold, even though ordinary carts are unaffected. The permanent fix is tracked in PAY-2231.

## Signs

- `checkout-latency-p99` fires.
- Slow requests are almost all carts with `cart_items` above 50. Smaller carts are within the normal range.
- No deploy or flag change lines up with the slowdown; `bulk_pricing_v2` has been on for weeks.
- The error rate is normal, apart from occasional timeouts on large carts.

## Fix

1. **Turn off `bulk_pricing_v2`:** action `toggle_feature_flag` with `service: checkout`, `flag: bulk_pricing_v2` and `enabled: false`.
2. Large carts fall back to v1 pricing, which is slower per request (about 900 ms) but steady under load.
3. **Verify** that p99 latency drops below 1,000 ms within 2–3 minutes.
4. Tell the payments team. The flag stays off until PAY-2231 ships.
