# Tomato Live

A single-host backend for restaurant dispatch. FastAPI serves HTTP and SSE. SQLite WAL stores orders, spatial data, payment receipts, status history and the work queue. A background thread processes durable jobs outside the HTTP handler. No external broker, API key or frontend required.

[Live API](https://tomato-live-lqkg.onrender.com) · [Swagger UI](https://tomato-live-lqkg.onrender.com/docs) · [Health](https://tomato-live-lqkg.onrender.com/health) · [OpenAPI](https://tomato-live-lqkg.onrender.com/openapi.json) · [Architecture](ARCHITECTURE.md)

The deployment is a disposable assessment instance. Allow time for a cold start. Use synthetic data only. Local SQLite data on this hosting plan can disappear after a restart, spin-down or redeploy.

## Test logins

Use fresh 24-hour bearer tokens. There are no shared usernames or passwords. In Swagger, expand **POST /api/eval/actors**, choose **Try it out**, paste this JSON and select **Execute**.

```json
{"riders":2,"restaurants":1,"customers":2,"near":{"lat":28.61,"lng":77.2},"rider_capacity":2}
```

Copy one token into **Authorize** without the Bearer prefix. For an HTTP client use the header `Authorization: Bearer <token>`. Switch tokens as you change roles. Keep the IDs from the same response.

| Role | Token source | Example action |
|---|---|---|
| Customer | customers[0].token | Create an order and subscribe to its stream. Use customers[1] to check isolation. |
| Restaurant | restaurants[0].token | Accept a paid order for restaurants[0].id and mark it ready. |
| Rider | riders[0].token | Ping using riders[0].id, poll offers and accept an offer issued to this rider. |
| Admin | Run `python run.py --admin` on the server using the same DB and environment | Inspect orders locally. The public test hook never provisions admins. |

## Feature status

| Area | Status | What to expect |
|---|---|---|
| API and auth | Implemented | JWT roles, validation, ownership checks and Swagger. |
| Orders | Implemented | Payment-gated transitions, idempotent creation and cancellation before pickup. |
| Location | Implemented | R*Tree search with a 60-second freshness cutoff. |
| Dispatch | Implemented | Background worker, 30-second offers, retry and capacity checks. |
| Tracking | Implemented | SSE status replay, latest location and approximate ETA. |
| Payment | Implemented for mock provider | Signed raw-body verification and replay rejection. |
| AI support | Partial | Deterministic status answers and delay signals. No LLM or model tool-calling integration. |
| Extras | Implemented with limits | Advisory stop pairs, backlog-based radius and per-process rate limits. |

Local verification included 19 passing tests. The Windows simulator reported 300 deliveries with 100 riders in 8.92 seconds and a peak active load of two. This is a local sample. The original audit and evidence directory describe earlier runs before the Windows connection fix.

## Environment

[.env.example](.env.example) contains public test configuration. The launcher generates a private JWT signing key on first use. Never commit .env, actor tokens or a database. The Render blueprint generates its own key.

| Variable | Setting |
|---|---|
| JWT_SECRET | At least 32 random bytes. Use a different key per deployment. |
| EVAL_ENABLED | Set to 1 to enable the assessment hook. |
| WEBHOOK_SECRET | Use the brief's public fixture in evaluation mode only. |
| DB_PATH | Optional. Defaults to tomato.db locally and /data/tomato.db in Docker. |

## Run in evaluation mode

Use Python 3.12 with SQLite R*Tree and SQLite 3.38 or later. Run from the extracted project directory.

    python -m venv .venv
    source .venv/bin/activate
    python -m pip install -r requirements.txt
    python run.py

On Windows PowerShell activate with `.\.venv\Scripts\Activate.ps1`. Open http://127.0.0.1:8000/docs for Swagger or http://127.0.0.1:8000/health for readiness. The launcher creates .env once with a fresh JWT secret, local assessment flag and the public assessment webhook secret. Shell variables take precedence. The default file is tomato.db. Use an empty local database for each independent benchmark.

In a second terminal with the same environment activated, run one of the following.

    python -m unittest discover -v
    python run.py --simulate 200
    python run.py --simulate 300

The tests use temporary databases. Simulations **write to the running server**, create 100 riders and issue signed payments. Use an isolated instance. simulate.py is also a complete HTTP client example. To run it against another isolated server export WEBHOOK_SECRET and supply --url and --orders. Do not use Python optimization flags, which disable simulator assertions.

### Docker Compose

    python run.py --init
    docker compose up --build
    docker compose exec api python -m unittest discover -v
    docker compose exec api python simulate.py --orders 300

The container uses /data/tomato.db in a named volume. Keep DB_PATH unset in .env for Compose. The host port binds to loopback. Use one process and a local filesystem. A fresh installation and the Docker image build require access to the Python package index.

## Contract and walkthrough

The screenshots specify route names and test hook JSON. The example below defines the additional fields chosen where the screenshots leave bodies open. All actor requests use `Authorization: Bearer <token>`. IDs are opaque strings. Errors follow `{"error":{"code":409,"message":"..."}}`.

1. POST /api/eval/actors without authentication, with `{"riders":2,"customers":1,"restaurants":1,"near":{"lat":28.61,"lng":77.2},"rider_capacity":2}`. Read riders, customers and restaurants arrays containing id and token, plus capacity for riders. Restaurants start at near. Riders become online only after a ping.
2. As each rider POST /api/riders/{id}/location with `{"lat":28.611,"lng":77.2}` every five seconds.
3. As customer POST /api/orders with header `Idempotency-Key: lunch-1` and body `{"restaurant_id":"SHOP_ID","delivery_location":{"lat":28.62,"lng":77.21},"items":[{"name":"Tea","quantity":2,"price":15.25}]}`. Alternatively supply total instead of items. Use major currency units with up to two decimals. The server stores integer minor units. A retry returns the current order with the same ID and HTTP 201. Reusing the key for a different payload returns 409. Prices are mock inputs.
4. POST /api/payments/webhook with `{"id":"evt1","type":"payment.succeeded","data":{"order_id":"ORDER_ID","amount":30.50}}`. See simulate.signed for the exact bytes and X-Signature generation. Sign the decimal Unix timestamp, a dot, and the original body with HMAC-SHA256. Allow ±300 seconds. A duplicate event or second payment returns 409. Payment unlocks restaurant acceptance.
5. As the owning restaurant POST /api/orders/{id}/status with `{"status":"ACCEPTED"}` and then READY. The worker selects a rider asynchronously.
6. As rider GET /api/riders/{id}/offers. For each entry in offers use offer_id to POST /api/riders/{id}/offers/{offerId}/accept with no body. GET /api/riders/{id}/route groups nearby same-shop stops. As the assigned rider post PICKED_UP and then DELIVERED on the order status route. Owner customer, restaurant or admin may CANCEL via status CANCELLED until pickup. Cancellation clears the active assignment even if acceptance committed first.
7. Owner customer GET /api/orders/{id} or stream GET /api/orders/{id}/track with curl -N and the bearer header. The first default message is a snapshot. Named status events carry durable changes, followed by updated default snapshots. Reconnect with Last-Event-ID for status replay. Latest coordinates are sampled every 500 ms. The stream ends on delivery, cancellation, disconnect or token expiration. Browser clients need a streaming fetch implementation that sends authorization headers.
8. As customer POST /api/support/ask with `{"order_id":"ORDER_ID","question":"Why is it late?"}`. Inspect answer, delay_reason and order. A deterministic handler calls authorized order and tracking functions. No language model is invoked. Signals describe current blockers, not a verified cause of lateness.

### Operational boundaries

- Run `python run.py --admin` against the same local DB and secrets for a 24-hour admin token. Treat stdout as sensitive. For a deployed evaluator set EVAL_ENABLED=1, WEBHOOK_SECRET=whsec_aiopen_r2_test and a unique JWT_SECRET of at least 32 random bytes. Launch `python -m uvicorn app.main:app --host 0.0.0.0 --port 8000` with those variables exported. Use a disposable assessment environment only. Disable the hook and replace both secrets outside evaluation. The service does not implement user registration or production payment settlement.
- Each READY transition inserts one durable job. Workers take a write transaction before reading due jobs, expire old offers and reserve capacity in the same transaction. Acceptance rechecks the deadline, ownership, freshness and workload inside a write transaction. The partial unique indexes prevent duplicate open or taken offers. An uncommitted transaction rolls back on connection failure. Durable state replaces Kafka publication.
- The spatial index prefilters candidates. Haversine distance ranks fresh riders within 5 km, expanding to 8 km when at least ten jobs are due. Previously untried riders go first, then least recently attempted after a five-second cooldown. A compatible batch breaks exact distance ties. Route suggestions pair two orders within 1 km sharing restaurant and pickup state. ETA assumes 20 km/h plus two minutes before pickup, without traffic or extra stops.
- SQLite serializes writes. The benchmark measures one machine. At higher ping rates partition by city and benchmark a separate spatial store with atomic per-rider reservations. SSE polling cost grows with connections. Rate limits are in-process fixed windows per minute (1,800 per actor, 60 support requests per actor, 60 actor batches per client IP). No distributed limiter.

## AI usage log

| Task | AI assistance | Verification and limits |
|---|---|---|
| Requirements | OpenAI ChatGPT / Codex read the supplied screenshots and identified the mandatory paths, payment format and scoring criteria. | The walkthrough identifies request formats chosen where the brief was silent. |
| Implementation | Codex generated the FastAPI service, schema, worker, SSE tracking, payment handler, support rules, tests and simulator. | Automated tests and local simulation exercised the implementation. The author of the generated code also generated the tests. |
| Debugging | Codex used simulator failures and Windows tracebacks to revise spatial updates, writer scheduling and connection cleanup. | The user reran 19 tests and the 300-order simulation successfully on Windows. |
| Deployment and documentation | Codex prepared the Docker and Render configuration, audit, README and architecture diagrams. | The user pushed the project and deployed it. Local timings are not hosted performance guarantees. |

Development assistance is separate from runtime behavior. The support endpoint calls the Python functions `lookup` and `snapshot`. It does not send order data to an AI provider.
