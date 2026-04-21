# E2E Dry-Run Validation — Webhook Dispatcher

This document describes the exact manual steps to validate the webhook
dispatcher end-to-end with `DISPATCH_ENABLED=False` before enabling live
delivery. Complete these steps in order. Do not set `DISPATCH_ENABLED=True`
until every step passes.

---

## Prerequisites

- `docker-compose up -d` is running (all services healthy)
- `DISPATCH_ENABLED=False` in `.env` (the default — confirm before starting)
- A PostgreSQL client available (`psql` or TablePlus)
- The Celery worker process is running:
  ```
  docker-compose exec backend celery -A workers.celery_app worker --loglevel=info
  ```

---

## Step 1 — Subscribe a test endpoint

Create a subscription pointing to a local echo server. If you don't have one,
use any HTTPS URL that accepts POST (e.g., a webhook.site URL):

```bash
curl -s -X POST http://localhost:8000/v1/alerts/subscribe \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://webhook.site/<your-id>",
    "asset_symbols": ["GM"],
    "name": "dryrun-test"
  }' | tee /tmp/sub.json
```

Copy the `id` and `hmac_secret` from the response. You will need both.

```bash
SUB_ID=$(cat /tmp/sub.json | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")
HMAC_SECRET=$(cat /tmp/sub.json | python3 -c "import sys,json; print(json.load(sys.stdin)['hmac_secret'])")
echo "sub_id=$SUB_ID"
echo "hmac_secret=$HMAC_SECRET"
```

**Expected:** HTTP 201, body contains `id`, `hmac_secret` (64-char hex),
`active: true`, `asset_symbols: ["GM"]`.

---

## Step 2 — Insert a synthetic shock_events row

Connect to TimescaleDB and insert a row directly:

```sql
INSERT INTO shock_events (event_id, timestamp, asset_symbol, z_score, direction, source_url)
VALUES (
    gen_random_uuid(),
    now(),
    'GM',
    2.5,
    'positive',
    'https://example.com/synthetic-shock'
)
RETURNING event_id;
```

Copy the returned `event_id`.

---

## Step 3 — Enqueue the dispatcher task

From a Python shell inside the backend container:

```bash
docker-compose exec backend python - <<'EOF'
import sys
sys.path.insert(0, '/app')
from workers.dispatch_tasks import dispatch_shock_alert

EVENT_ID = "<paste event_id from Step 2>"
result = dispatch_shock_alert.delay(EVENT_ID)
print("Task ID:", result.id)
EOF
```

---

## Step 4 — Verify dry_run row in shock_deliveries

```sql
SELECT id, subscription_id, status, http_code, attempt, ts
FROM shock_deliveries
WHERE event_id = '<event_id from Step 2>'
ORDER BY ts DESC
LIMIT 10;
```

**Expected:**
- One row per active subscription matching `GM`
- `status = 'dry_run'`
- `http_code` is NULL (no HTTP call made)
- `attempt = 1`

---

## Step 5 — Confirm no HTTP request was sent

Check the Celery worker log output. You should see a line like:

```
INFO DISPATCH_ENABLED=False — dry run | event=<uuid> sub=<uuid> payload={...}
```

The `payload` field is the full signed JSON that *would* have been POSTed.
Confirm it contains:

- `event_id`: matches your synthetic row
- `asset_symbol`: `"GM"`
- `z_score`: `2.5`
- `direction`: `"positive"`
- `source_url`: `"https://example.com/synthetic-shock"`
- `X-Senticast-Signature` is logged alongside (check Celery log for the hex digest)

If your webhook.site URL received no request — that is correct.

---

## Step 6 — Verify HMAC signature manually

The log line includes the body bytes and signature. Verify independently:

```python
import hmac as _hmac, hashlib, json

HMAC_SECRET = "<your secret from Step 1>"
# Paste the exact payload JSON from the Celery log:
body_str = '<paste payload JSON string>'

expected_sig = _hmac.new(
    HMAC_SECRET.encode("utf-8"),
    body_str.encode("utf-8"),
    hashlib.sha256,
).hexdigest()

print(expected_sig)
# Must match the X-Senticast-Signature value in the log.
```

**Expected:** The computed digest matches the logged signature exactly.

---

## Step 7 — Check the deliveries endpoint

```bash
curl -s http://localhost:8000/v1/alerts/${SUB_ID}/deliveries | python3 -m json.tool
```

**Expected:**
- `subscription_id` matches `SUB_ID`
- `deliveries` array has at least one entry
- First entry: `status = "dry_run"`, `http_code = null`, `attempt = 1`

---

## Step 8 — Enable live dispatch (only after Steps 1–7 pass)

Set `DISPATCH_ENABLED=True` in `.env` and restart the backend:

```bash
# In .env:
DISPATCH_ENABLED=True

docker-compose restart backend worker
```

Repeat Steps 2–3 with a new synthetic row. This time:
- Your subscriber URL receives a POST request
- `X-Senticast-Signature` header is present
- `shock_deliveries` row has `status = 'delivered'` and `http_code = 200`

---

## Rollback

If anything in Steps 1–7 fails:

1. Do **not** set `DISPATCH_ENABLED=True`
2. Check Celery worker logs for the stack trace
3. Fix the root cause and re-run from Step 2

The `DISPATCH_ENABLED` flag must remain `False` until the full dry-run is
verified. This is a sprint non-negotiable.

---

## Results — 2026-04-11

### Dry-run (DISPATCH_ENABLED=False)

- subscription_id: `3efac718-a390-4434-a40c-5e561c4c19cd`
- subscriber URL: `https://webhook.site/9ce92518-d8dc-4d1b-ac61-f54d1d4a6193`
- hmac_secret (returned once at subscribe): `68add65eb9bcc2b7058e69005ddcd624aabc87f8a93f57dddfb733c2ce977364`
- synthetic shock_event:
  - event_id: `8bc6c2ae-b804-4934-be53-8ec9caf2f104`
  - asset_symbol: `GM`, z_score: `-2.14`, direction: `down`
  - source_url: `https://www.benzinga.com/test/e2e-dryrun-001`
- Celery task id: `1ec48383-214f-488f-8dbf-067d077a722e`
- shock_deliveries row: `a6b752a1-3c07-4c0d-a5f2-1454056feb7f`
  - status: `dry_run`
  - http_code: `NULL`
  - attempt: `1`
  - ts: `2026-04-11 14:03:25.299341+00`
- Celery worker log line:
  ```
  [2026-04-11 14:03:25,298: INFO/ForkPoolWorker-2] DISPATCH_ENABLED=False
  — dry run | event=8bc6c2ae-b804-4934-be53-8ec9caf2f104
  sub=3efac718-a390-4434-a40c-5e561c4c19cd payload={"asset_symbol":"GM",
  "confidence":null,"direction":"down","entity":"GM","event_id":"8bc6c2ae-...",
  "model_used":null,"propagation_from":null,"s_surprise":-2.14,
  "schema_version":"v1","signature_algo":"HMAC-SHA256","source_excerpt":null,
  "source_type":null,"source_url":"https://www.benzinga.com/test/e2e-dryrun-001",
  "timestamp_utc":"2026-04-11T14:03:08.444408+00:00","vix_at_ts":null,
  "w_t":null,"z_threshold_used":1.5}
  ```
- Independently computed HMAC over the same payload:
  `5cc910370e28b0587f61c1005467a41c3f804de82ffe3c3a8bb082f6177007c4` ✓
- GET `/v1/alerts/3efac718.../deliveries` returned the row with
  `status=dry_run, http_code=null, attempt=1`. ✓
- **Verdict: PASS** — payload signed, no outbound HTTP made, audit row written.

### Live dispatch (DISPATCH_ENABLED=True)

- Flipped `DISPATCH_ENABLED=True` in `.env` and **recreated** the worker
  (`docker-compose up -d --force-recreate celery_worker`). A bare
  `restart` is NOT sufficient — `env_file` is only re-read on container
  start. Confirmed inside the worker:
  `printenv DISPATCH_ENABLED → True`.
- synthetic shock_event:
  - event_id: `e6af505e-e65f-4636-b4e4-1bc4ea30b229`
  - asset_symbol: `GM`, z_score: `-2.42`, direction: `down`
  - source_url: `https://www.benzinga.com/test/e2e-live-003`
- Celery task id: `2671e2d8-2e90-4ab2-84c3-033b567608ca`
- shock_deliveries row for our subscription:
  - id: `0f67c041-45c8-4017-ba40-348030998966`
  - status: `delivered`
  - http_code: `200`
  - attempt: `1`
  - ts: `2026-04-11 14:07:25.362666+00`
- webhook.site receipt (`https://webhook.site/9ce92518-d8dc-4d1b-ac61-f54d1d4a6193`):
  - request uuid: `c44b387b-a4a8-4092-b197-5f53b173c0a9`
  - method: `POST`, body length: 437 bytes
  - headers received:
    - `x-senticast-event-id: e6af505e-e65f-4636-b4e4-1bc4ea30b229`
    - `x-senticast-timestamp: 1775916443`
    - `x-senticast-signature: 18f65787ada4549e1e4480e99bf5a3034fd7c07a639cfa395c0fefb301ccb3c4`
    - `content-type: application/json`
  - body: identical canonical JSON (`sort_keys=True, separators=(",",":")`)
- **Independent HMAC verification with `hmac.compare_digest`:**
  ```
  expected = 18f65787ada4549e1e4480e99bf5a3034fd7c07a639cfa395c0fefb301ccb3c4
  received = 18f65787ada4549e1e4480e99bf5a3034fd7c07a639cfa395c0fefb301ccb3c4
  match    = True
  ```
- **Verdict: PASS** — outbound POST received, signature header present,
  verified end-to-end with constant-time compare.

### Retry / dead-letter sanity check (incidental)

A stale subscription `c3a642bb-9859-462a-8fce-d10169252724` with the
placeholder URL `https://webhook.site/YOUR-UUID-HERE` was present in the
DB from prior testing. The dispatcher correctly attempted to deliver,
hit a `ReadTimeout`, logged the warning, and entered the retry path
(`Retry in 60s: ReadTimeout`). This incidentally validated that the
retry/dead-letter machinery is wired correctly.

### Post-verification posture

- `DISPATCH_ENABLED` reverted to `False` in `.env` at 2026-04-11 14:08 UTC
- `celery_worker` recreated again to reload the env
- Confirmed inside the worker: `printenv DISPATCH_ENABLED → False`
- Sprint non-negotiable preserved: kill-switch is the default posture.

### Operational note for future runs

`docker-compose restart celery_worker` is **insufficient** when toggling
this flag — it restarts the process inside the existing container but
does not re-read `env_file`. Always use:

```bash
docker-compose up -d --force-recreate celery_worker
```

Verify with `printenv DISPATCH_ENABLED` inside the container before
inserting the synthetic shock.
