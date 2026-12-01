---
title: Checkout service overview
service: checkout
alert_types: [error_rate, latency, saturation]
---

# Checkout service overview

Checkout turns a customer's cart into an order: it prices the cart, reserves stock and charges the payment. The payments team owns it.

## How it runs

- **Lambda function `checkout`.** Each deploy publishes a new version, and the `live` alias points at the version serving traffic. Moving the alias back to an earlier version takes effect within seconds (see `checkout-rollback`).
- **Feature flags** live in SSM Parameter Store under `/checkout/flags/<name>`. The function re-reads them every 30 seconds and logs a `flag_changed` event when a value changes (see `checkout-feature-flags`).
- **Concurrency.** No reserved concurrency is set normally. Daytime peak is about 40 concurrent executions outside sales.

## Dependencies

| Dependency | Used for | Owner | When it fails |
| :--- | :--- | :--- | :--- |
| Inventory API | Reserving stock, one batched call per order | Fulfillment team ([on-call rotation](https://oncall.example.internal/teams/fulfillment)) | Orders cannot complete. Inventory allows checkout 250 requests per second. |
| Payment processor | Charging the card | External vendor ([status page](https://status.payment-processor.example)) | Orders fail at payment. |
| Recommendations service | "You might also like" on the confirmation page, only while `recommendations_widget` is on | Discovery team | The confirmation page slows down; orders still complete. |

## Signals

**Metrics** (CloudWatch, high resolution): `error_rate`, `latency_p99`, `invocations`, `throttles`, `concurrent_executions`, plus `dependency_latency_p99` and `dependency_errors` for each dependency.

**Normal ranges:** error rate under 0.5%; p99 latency 400–700 ms; 20–60 invocations per second during the day and under 10 at night, outside sales.

**Alerts:**

| Source | Alert | Fires when |
| :--- | :--- | :--- |
| CloudWatch | `checkout-error-rate` | Error rate above 5% for 1 minute |
| CloudWatch | `checkout-latency-p99` | p99 latency above 1,500 ms for 2 minutes |
| CloudWatch | `checkout-throttles` | Any throttled invocations for 1 minute |
| Legacy monitor | `checkout-http-5xx`, `checkout-latency-p99` | See `legacy-monitor-checks` |

**Logs:** one JSON line per request with `request_id`, `version`, `flags` (the flags that were on for that request), `status`, `latency_ms` and `cart_items`. Failed requests add `error_type`, and `dependency` when a dependency caused the failure. Requests served by a newly started instance add `init_duration_ms`. Flag changes are logged as `event: flag_changed` with the flag name and the old and new values.
