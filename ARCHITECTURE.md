# Tomato Live architecture

One Python process runs the HTTP API and a dispatch thread. Both use a local SQLite database. The request that makes food ready records the work and returns. The worker selects riders after the transaction commits.

## Request and event flow

```mermaid
flowchart TD
    C[Customer] -->|Orders and questions| A[FastAPI]
    R[Restaurant] -->|Status changes| A
    D[Rider] -->|Pings and offer acceptance| A
    P[Mock payment provider] -->|Signed body| A
    A -->|Verified writes| DB[(SQLite WAL)]
    DB -->|Due jobs and indexed positions| W[Dispatch worker]
    W -->|Offers and next deadline| DB
    DB -->|Open offers via API| D
    DB -->|Status history and latest position| S[SSE handler]
    S -->|Authorized snapshots and ETA| C
```

## Data model

[Migration 001](app/001.sql) creates the tables, indexes and triggers. Foreign keys are enabled on each connection. Startup checks the schema version before serving requests.

| Relation | Purpose and invariants |
|---|---|
| actors | An ID identifies a role. Rider capacity is 1–20. A restaurant's coordinates define the pickup. |
| locations and geo | One current position and server timestamp per rider. Triggers maintain an R*Tree keyed by the location's integer primary key. No GPS history is retained. |
| orders | Each order has one customer, one restaurant and at most one assigned rider. The customer and idempotency key form a unique pair. A canonical payload detects conflicting retries. Amounts are integer cents. |
| payments | Unique event ID and unique order reference. Marking an order paid and inserting its receipt share a transaction. |
| jobs | At most one pending job per order. An index on due time supports retries and offer expiry. |
| offers | Each attempt links one order and one rider. Partial unique indexes allow at most one open and one taken offer per order. A taken record survives cancellation for history. |
| events | Ordered status, payment and rider snapshots. Each order has many events. The sequence is the SSE replay cursor. |

## Order lifecycle

```mermaid
stateDiagram-v2
    [*] --> PLACED
    PLACED --> ACCEPTED: Paid and restaurant accepts
    ACCEPTED --> READY: Restaurant finishes preparation
    READY --> PICKED_UP: Assigned rider collects
    PICKED_UP --> DELIVERED: Rider completes delivery
    PLACED --> CANCELLED
    ACCEPTED --> CANCELLED
    READY --> CANCELLED
    CANCELLED --> [*]
    DELIVERED --> [*]
```

A payment unlocks acceptance. Assigning a rider leaves the order READY until pickup. A customer or restaurant that owns the order, or an admin, can cancel before pickup. The API checks identity and role before changing state. Database checks and triggers enforce transition and capacity rules. See [handlers](app/main.py) and [authentication](app/security.py).

## Dispatch under contention

1. The READY trigger inserts a job in the order transaction. A process failure after commit leaves a due job for the next worker on the same persistent database.
2. [The worker](app/dispatch.py) acquires a write transaction before reading due jobs. It expires old offers, checks existing reservations and excludes riders silent for at least 60 seconds. The R*Tree narrows candidates before exact Haversine ranking. Fresh candidates precede previous attempts. The radius grows from 5 to 8 km when at least ten jobs are due.
3. An open offer reserves one slot for 30 seconds. The job is rescheduled to that deadline. Without a candidate it retries after one second. A recently expired rider has a five-second cooldown.
4. Acceptance checks rider identity, freshness, offer state and expiry after taking the write lock. It marks the offer taken and conditionally updates an unassigned READY order below capacity. Failure rolls both changes back. An expired offer fails even if the worker has not revisited it.
5. If cancellation wins, the offer is void and the job disappears. If acceptance wins first, cancellation can still release the rider until pickup. Workload counts only assigned READY and PICKED_UP orders.

## Tracking and support

[Tracking](app/tracking.py) checks ownership before streaming. Every half second the stream reads a short snapshot and releases the database before sending data. Reconnecting with Last-Event-ID replays committed status changes. GPS updates are coalesced. Disconnect, token expiry and terminal states end the stream.

ETA uses straight-line distance at 20 km/h. Before pickup it includes the rider-to-shop leg, two minutes for pickup and the shop-to-customer leg. A stale rider produces no live ETA. Delivery sets ETA to zero. The support handler uses lookup and snapshot and reports observable delay signals. It has no external model or named model-tool registry.

## Trade-offs and failure boundaries

| Decision | Benefit | Limit |
|---|---|---|
| SQLite WAL with a local writer queue | Atomic jobs, receipts and status history without a broker. A server-scoped pool closes idle connections on shutdown. | Writes serialize. A single-host benchmark does not establish horizontal scalability. |
| Embedded durable queue | A worker can retry a failed transaction without an external publish step. | Dispatch stops while the process sleeps. The free Render filesystem can lose all data on restart, spin-down or redeploy. Use persistent storage for durable operation. |
| Polling SSE with latest GPS | Slow clients can resume status history without retaining every ping. | Read volume grows with connected clients. ETA excludes traffic and extra route stops. |
| In-process limits and batch suggestions | No shared cache required. Nearby stops can share a pickup. | Limits reset on restart. Route pairs are suggestions and do not reserve both pickups atomically. |
| Public evaluation mode | The automated evaluator can create isolated identities and sign mock events. | Only synthetic data is appropriate. Disable provisioning and replace test credentials outside the assessment. |

## Verification

Run the [README checks](README.md) against an isolated instance. [Backend tests](tests/test_backend.py) exercise races and payment replay. [Connection tests](tests/test_connections.py) verify cleanup and rollback. [Live tests](tests/test_live.py) use a TCP server to verify SSE updates, disconnect and replay.
