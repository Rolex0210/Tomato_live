# Tomato Live

A single-host backend for restaurant dispatch. FastAPI serves HTTP and SSE. SQLite WAL stores orders, spatial data, payment receipts, status history and the work queue. A background thread processes durable jobs outside the HTTP handler. No external broker, API key or frontend required.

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
- The assessment also asks for a newly created public GitHub repository and live deployment. Neither is included in a local ZIP. Exclude .env, databases and tokens from publication.
