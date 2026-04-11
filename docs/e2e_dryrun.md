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
