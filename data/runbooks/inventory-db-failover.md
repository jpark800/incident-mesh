---
title: Inventory database failover
service: inventory
alert_types: [latency, error_rate]
---

# Inventory database failover

For the fulfillment team's on-call. Inventory runs on a primary database with a standby in another availability zone.

## Signs

- Inventory p99 latency above 2 seconds, and connection errors in inventory's logs.
- The database's event history shows a failover.

## Steps

1. Confirm that the failover finished and the new primary accepts writes.
2. If connection errors continue for more than 2 minutes after the failover, restart inventory's connection pool.
3. Expect callers such as checkout to see timeouts during the failover. They recover once inventory does and need no action of their own.
