# Tomato Live | Independent implementation review

**Scope, 26 December 2026.** The supplied workspace had no Git checkout, source, migrations or pre-existing tests. This is a review of the new implementation delivered in this archive, using the four original assessment screenshots and the requested rubric. No baseline score or fixes to an unseen repository can be claimed. I wrote both the service and tests. This is a self-assessment, not an external grader result.

## Estimated score

| Area | Earned | Evidence and deductions |
|---|---:|---|
| API and auth | 8/10 | All screenshot paths exist, bearer roles, owner checks, validation and error shape tested. Bodies outside the specified hooks are design choices. No hidden-client run. |
| State and idempotency | 14/15 | Concurrent create, wrong role, payment gate, cancellation, terminal states, DB transition guard. Replays return current state rather than the original response bytes. |
| Location | 9/10 | Indexed latest point, exact distance, stale cutoff and repeated movement tested. No sustained city-scale ingest measurement. |
| Dispatch | 18/20 | Concurrent workers, capacity, expiry, competing accepts, rollback, redelivery, cancellation and local simulation. No long-duration multi-host or crash injection run. |
| Tracking and ETA | 12/15 | Real TCP SSE, pickup, moving ETA, reconnect, terminal close and disconnect tested. No traffic model, route detours or fan-out benchmark. |
| Payment | 9/10 | Exact raw-body verification, amount, stale signature, concurrent replay, second event. No independent provider test vector. |
| AI support | 4/10 | Grounded order and location functions with conservative delay signals and ownership tests. No model-driven tool calling or learned classifier. |
| Engineering | 6/10 | Executable tests, local startup, SQL migration, simulator and docs. No Docker runtime, clean dependency download, hosted deployment or public repository verification. |
| **Core** | **80/100** | Local evidence only. |

**Bonus estimate 14/30.** The screenshots give no per-feature split. Using 10 as a provisional maximum each, route grouping earns 5 for same-shop pairs with ordered stops, backlog-aware radius earns 5 for reaching a rider beyond 5 km, and in-process rate limiting earns 4 for returning 429. Route grouping is advisory, surge is a global queue threshold, and counters reset on restart. Tests exercise local endpoints. No points are assumed for public deployment, and an evaluator requiring hosted bonus features could award zero.

## Findings and regression records

These are observed development failures and review findings on the new code. Preventive checks are identified separately from reproduced failures.

| Severity and state | Source | Root cause and reproduction | Correction | Regression evidence |
|---|---|---|---|---|
| High, reproduced and fixed | app/001.sql, app/main.py | A second ping used a location UPSERT whose outer conflict policy interfered with replacing the existing spatial key. The first moving-rider run returned HTTP 500 with UNIQUE constraint failed on geo.k. | Update the existing R*Tree row on movement. Give locations a persistent integer key so the spatial identifier survives table rebuilds. | test_moving_index_and_nearest and moving HTTP simulations |
| High, preventive | app/main.py, app/001.sql | Concurrent clients can both miss a prior key if reads and inserts are separated. Submit 12 requests sharing actor and key. | Take the write lock before lookup, compare canonical payload, enforce unique customer/key. | test_duplicate_creation |
| Critical, preventive | app/dispatch.py, app/main.py, app/001.sql | Two workers could offer the same order or overbook one rider if availability were read outside the transaction. Race five ticks, then six accepts. | Count active and reserved slots under the writer lock, enforce partial unique indexes, conditional update and a capacity trigger. | test_parallel_workers_and_acceptance, test_stale_offer_cannot_displace_winner |
| High, preventive | app/main.py, app/dispatch.py | Worker delay could leave an expired offer visible. Advance time 31 seconds before worker retry, or age a ping by 60 seconds. | Check time after obtaining the writer lock. Check freshness at matching and acceptance. Re-offer to another candidate. | test_expiry_and_reoffer, test_offline_and_radius |
| High, preventive | app/main.py, app/001.sql | Concurrent cancellation and assignment could retain active load. Send both requests behind a barrier. | Serialize writes, void open offers and remove the job and assignment on cancellation. A prior successful acceptance remains historical. | test_cancel_accept_race, test_state_machine_and_capacity_release |
| High, preventive | app/001.sql, app/dispatch.py | Publishing work after commit could lose READY orders. Fail candidate lookup and redeliver a due job. | Store the job and history in the same commit. Retry via persisted due times. No Kafka producer or consumer exists, so Kafka delivery and offsets were not tested. | test_rollback_and_redelivery |
| Critical, preventive | app/security.py, app/main.py | Parsing before signing or deduplicating outside the transaction would admit altered bodies or duplicate effects. Append whitespace or send five identical valid events. | Verify timestamp and HMAC over raw bytes, compare exact cents and record unique receipt atomically. | test_payment_and_transitions, test_bad_money_and_items |
| High, preventive | app/tracking.py, app/main.py | An ID alone cannot establish ownership. Request another customer's order, stream and support answer. | Resolve the authenticated role and owner for each read. Restrict rider actions to their own ID. | test_contract_auth_and_config, test_support_and_rate_limit |
| Medium, preventive | app/tracking.py | A disconnected client could leave a polling task running. Close a live stream mid-order and reconnect with its cursor. | Use a cancellable response generator without detached subscriber tasks. Release each read transaction before yielding. | test_sse_and_disconnect |
| Medium, partial | app/tracking.py | A request can assert a false delivered status or demand an unsupported delay cause. | Render facts only from authorized functions and report uncertainty. A full AI implementation would add a constrained model tool interface and validate every claim against tool output. | test_support_and_rate_limit covers false status. Model behavior untested. |
| High, configuration boundary | app/security.py, run.py, compose.yaml | Running with the public mock secret or unrestricted actor provisioning would allow untrusted test activity. Remove JWT_SECRET or disable evaluation while keeping the test secret. | Fail startup on missing secrets and reject the assessment secret outside evaluation. Use isolated data, rotate both secrets and disable actor provisioning for non-evaluation use. | test_contract_auth_and_config, local launcher smoke test. Docker startup pending. |
| High, reproduced and fixed | app/store.py | During overlapping 200- and 300-order runs on separate databases a location request waited out the SQLite busy timeout and returned HTTP 500. SQLite lock retries did not guarantee fairness within the service. | Queue writer tickets before BEGIN IMMEDIATE and release in a finally block. This fairness guarantee is local to one process. | test_writer_pressure and overlapping HTTP benchmarks |

## Verification

- Clean source export, Python 3.12.16, SQLite 3.55.0 with R*Tree, preinstalled dependencies. Ran `python -m unittest discover -v` after the last fix. **17 passed in 7.742 s**. See evidence/tests.txt. Starlette emitted a deprecation warning for the httpx TestClient integration. The TCP stream test uses Uvicorn directly.
- Ran the supplied HTTP simulator twice in overlapping processes on separate fresh databases and ports. **200 delivered in 20.77 s** using the local launcher and **300 delivered in 14.45 s** using Uvicorn with access logs off. Each run created 100 riders with capacity two. Timings are samples, not a comparison. Both clients observed peak active load two. The 300-order database contained 300 taken offers for 300 distinct orders and zero queued jobs. Integrity check returned ok and foreign key check returned no violations. See evidence/simulations.txt.
- The client drives concurrent requests in phases, accepts offers in rounds, then delivers each round. Its time limit is 120 seconds. It does not reproduce the hidden evaluator's exact traffic distribution. Race tests separately vary simultaneous operations. No throughput extrapolation to 50,000 orders per day is justified.
- Local launcher, /health, /docs and Compose YAML parsing checked. Docker was unavailable. Container build, remote access, package-index availability and public repository creation date remain unverified. The screenshot requirement for a public GitHub URL remains outstanding.
- Run instructions, example bodies, environment variables and the supported cancellation policy are in README.md. The test webhook secret is public by design. Never reuse this configuration with sensitive data.
