---
title: Checkout traffic surge
service: checkout
alert_types: [error_rate, saturation]
---

# Checkout traffic surge

## Signs

- `invocations` at three times normal or more, usually during a sale or a campaign.
- `concurrent_executions` climbing.
- Failed requests show `error_type: RateLimited` with `dependency: inventory`. Inventory allows checkout 250 requests per second.

**Surge or inventory outage?** In a surge, traffic is up and inventory answers with rate limits. In an outage, traffic is normal and inventory times out or returns errors; see `checkout-dependency-outage`.

## Steps

1. **Cap checkout's concurrency** so inventory stays under its limit: action `set_concurrency` with `service: checkout` and `reserved: 140`. At about 0.6 seconds per request, 140 concurrent executions keep checkout near 230 requests per second.
2. **Expect throttling.** Requests above the cap are throttled immediately and retried by the app, instead of failing partway through an order. `checkout-throttles` will fire; that is the cap working.
3. **Verify** that `RateLimited` errors stop and the error rate drops below 1% within a few minutes.
4. **Remove the cap** when traffic is back to normal: action `set_concurrency` with `service: checkout` and `reserved: null`.
