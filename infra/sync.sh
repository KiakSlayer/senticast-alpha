#!/usr/bin/env bash
# Senticast Phase 1 — incremental code sync + restart
#
# Pushes local backend/ code to the server and restarts changed services.
# Run from the repo root on your local machine:
#
#   export SENTICAST_SERVER=root@<SERVER_IP>
#   export SENTICAST_DOMAIN=senticast.xyz
#   bash infra/sync.sh
#
# Does NOT re-provision OS dependencies — use deploy.sh for that.

set -euo pipefail

# ─── Validate inputs ──────────────────────────────────────────────────────────
if [[ -z "${SENTICAST_SERVER:-}" ]]; then
  echo "ERROR: SENTICAST_SERVER is not set. Example:"
  echo "  export SENTICAST_SERVER=root@1.2.3.4"
  exit 1
fi

if [[ -z "${SENTICAST_DOMAIN:-}" ]]; then
  echo "ERROR: SENTICAST_DOMAIN is not set. Example:"
  echo "  export SENTICAST_DOMAIN=senticast.xyz"
  exit 1
fi

REMOTE_DIR="/opt/senticast"

echo "=== Senticast sync → ${SENTICAST_SERVER} ==="

# ─── Step 1: Rsync backend/ code ─────────────────────────────────────────────
echo ""
echo "--- Syncing backend/ ---"

# Exclude .env (never synced — must be on server already)
# Exclude Python cache, local outputs, dev data, venv
rsync -avz --delete \
  --exclude '.env' \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude '*.pyo' \
  --exclude '.git' \
  --exclude 'outputs/' \
  --exclude 'data/' \
  --exclude '.venv' \
  --exclude '*.egg-info' \
  backend/ "${SENTICAST_SERVER}:${REMOTE_DIR}/backend/"

# ─── Step 2: Restart API + Celery worker ─────────────────────────────────────
echo ""
echo "--- Restarting api + celery_worker ---"

# Use --force-recreate so any .env changes (e.g. DISPATCH_ENABLED) are picked up.
# Stateful services (timescaledb, mongodb, redis) are left running.
ssh "${SENTICAST_SERVER}" \
  "cd ${REMOTE_DIR}/backend && docker compose up -d --build --force-recreate api celery_worker"

# ─── Step 3: Smoke test ───────────────────────────────────────────────────────
echo ""
echo "--- Waiting 10s for restart ---"
sleep 10

echo ""
echo "--- Smoke test ---"

if ssh "${SENTICAST_SERVER}" "curl -sf http://localhost:8000/healthz > /dev/null"; then
  echo "PASS  API healthy"
else
  echo "FAIL  API not responding — check: ssh ${SENTICAST_SERVER} 'docker compose -f ${REMOTE_DIR}/backend/docker-compose.yml logs api'"
  exit 1
fi

echo ""
echo "=== Sync complete ==="
echo "    https://${SENTICAST_DOMAIN}/v1/assets/GM/sentiment"
echo "    https://${SENTICAST_DOMAIN}/docs"
