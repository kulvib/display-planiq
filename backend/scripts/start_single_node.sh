#!/usr/bin/env bash
# Single-node Display: peer-auth Unix socket, no PostgreSQL TCP port, one app worker.
set -Eeuo pipefail

MOUNT=/var/data/clientflow-release-artifacts
PGDATA="$MOUNT/postgres/data"
SOCKET_DIR=/run/display-postgres
APP_USER=display_app
# Use the same immutable source imports for root, peer and API workers.
# The API runs from backend/, not the repository root like the CLI.
export PYTHONPATH="/opt/display:/opt/display/backend"
DATABASE_NAME=display
ARTIFACT_DIR="$MOUNT/store"
APP_PID=""
PG_STARTED=0

shutdown() {
  local code=$?
  trap - EXIT TERM INT
  if [[ -n "$APP_PID" ]] && kill -0 "$APP_PID" 2>/dev/null; then
    kill -TERM "$APP_PID" 2>/dev/null || true
    wait "$APP_PID" 2>/dev/null || true
  fi
  if [[ "$PG_STARTED" -eq 1 ]]; then
    gosu postgres pg_ctl -D "$PGDATA" -m fast -w stop || true
  fi
  exit "$code"
}
trap shutdown EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

if [[ "$(id -u)" != 0 ]]; then
  echo 'single-node startup requires root to initialize volume ownership' >&2
  exit 1
fi
if [[ ! -d "$MOUNT" || -L "$MOUNT" ]]; then
  echo "Persistent Render mount missing or unsafe: $MOUNT" >&2
  exit 1
fi

# Distinct from the short-lived artifact-store flock. The mount directory
# inode is the single-node runtime/maintenance lock, held by this entrypoint
# until the API and PostgreSQL have shut down. Never unlink a lock file or
# replace the mount to bypass a busy runtime. Legacy publication tools do
# not acquire this fence and are not authorized rotation executors.
exec 9<"$MOUNT"
if ! flock --exclusive --nonblock 9; then
  echo 'DISPLAY_RUNTIME_FENCE=BUSY' >&2
  exit 1
fi
# Presence alone is a stop, even if the journal is malformed or a dangling
# symlink. No automatic cleanup, rollback, migration or registry cutover.
ROTATION_JOURNAL="$MOUNT/.clientflow-rotation-pending.json"
ROTATION_MODE="$(python /opt/display/scripts/clientflow_rotation_startup.py --preflight 9)"
if [[ "$ROTATION_MODE" == ordinary ]]; then
  if [[ -e "$ROTATION_JOURNAL" || -L "$ROTATION_JOURNAL" ]]; then
    echo 'DISPLAY_RUNTIME_FENCE=PENDING_ROTATION' >&2
    exit 1
  fi
elif [[ "$ROTATION_MODE" != rotation && "$ROTATION_MODE" != correction && "$ROTATION_MODE" != correction-restore && "$ROTATION_MODE" != fleet-successor && "$ROTATION_MODE" != fleet-successor-restore ]]; then
  echo 'DISPLAY_RUNTIME_FENCE=UNKNOWN_ROTATION_MODE' >&2
  exit 1
fi
echo 'DISPLAY_RUNTIME_FENCE=HELD'

install -d -m 0755 "$MOUNT/postgres"
install -d -m 0700 -o postgres -g postgres "$PGDATA"
install -d -m 0770 -o postgres -g display_app "$SOCKET_DIR"
install -d -m 0755 -o display_app -g display_app "$ARTIFACT_DIR"
install -d -m 0700 -o display_app -g display_app /tmp/display-hls

# No accidental connection to Neon, even when Render retains an old secret.
export DATABASE_URL="postgresql:///$DATABASE_NAME?host=$SOCKET_DIR"
export HLS_BASE_DIR=/tmp/display-hls
export ENVIRONMENT="${ENVIRONMENT:-production}"

# Render terminates HTTPS at its edge and forwards HTTP to this container.
# Correct URL scheme only for the pinned canonical Host, without trusting
# arbitrary X-Forwarded-* headers or setting forwarded-allow-ips="*".
export DISPLAY_PUBLIC_HTTPS_HOST="${DISPLAY_PUBLIC_HTTPS_HOST:-api.display.planiq.dk}"

fresh_cluster=0
if [[ "$ROTATION_MODE" != ordinary && ! -f "$PGDATA/PG_VERSION" ]]; then
  echo 'DISPLAY_RUNTIME_FENCE=ROTATION_REQUIRES_EXISTING_DATABASE' >&2
  exit 1
fi
if [[ ! -f "$PGDATA/PG_VERSION" ]]; then
  # Never reset an apparently existing/corrupt cluster silently.
  if [[ -n "$(ls -A "$PGDATA")" ]]; then
    echo 'PGDATA not empty and PG_VERSION missing; refusing destructive initialization' >&2
    exit 1
  fi
  gosu postgres initdb -D "$PGDATA" --encoding=UTF8 --locale=C.UTF-8 \
    --auth-local=peer --auth-host=scram-sha-256 --username=postgres >/dev/null
  fresh_cluster=1
fi

# No TCP listener: only postgres and display_app can access the socket.
gosu postgres pg_ctl -D "$PGDATA" -w -o \
  "-c listen_addresses='' -c unix_socket_directories=$SOCKET_DIR -c unix_socket_group=display_app -c unix_socket_permissions=0770 -c shared_buffers=32MB -c work_mem=2MB -c max_connections=32" \
  start
PG_STARTED=1

if [[ "$fresh_cluster" -eq 1 ]]; then
  gosu postgres psql -X -v ON_ERROR_STOP=1 -h "$SOCKET_DIR" -d postgres \
    -c 'CREATE ROLE display_app LOGIN'
  gosu postgres psql -X -v ON_ERROR_STOP=1 -h "$SOCKET_DIR" -d postgres \
    -c 'CREATE DATABASE display OWNER display_app'
  echo 'Initialized empty local PostgreSQL cluster'
  export MIGRATION_ALLOW_EMPTY_DATABASE=true
else
  # An existing cluster must never be silently treated as disposable.
  export MIGRATION_ALLOW_EMPTY_DATABASE=false
fi

# Rotation must finish under the inherited mount fence before migrations
# or any API worker. Historical reviews retain their original contract.
unset DISPLAY_RUNTIME_CLOSED_CORRECTION_PROOF
if [[ "$ROTATION_MODE" == rotation ]]; then
  python /opt/display/scripts/clientflow_rotation_startup.py --execute 9
  if [[ -e "$ROTATION_JOURNAL" || -L "$ROTATION_JOURNAL" ]]; then
    echo 'DISPLAY_RUNTIME_FENCE=PENDING_ROTATION' >&2
    exit 1
  fi
fi

if [[ "$ROTATION_MODE" == correction || "$ROTATION_MODE" == correction-restore ]]; then
  correction_status="$(python /opt/display/scripts/clientflow_rotation_startup.py --execute 9)"
  printf '%s\n' "$correction_status"
  if [[ -e "$ROTATION_JOURNAL" || -L "$ROTATION_JOURNAL" ]]; then
    echo 'DISPLAY_RUNTIME_FENCE=PENDING_CORRECTION' >&2
    exit 1
  fi
  if [[ "$ROTATION_MODE" == correction && "$correction_status" == "DISPLAY_CLOSED_CORRECTION=COMPLETE" ]]; then
    export DISPLAY_RUNTIME_CLOSED_CORRECTION_PROOF="08feda652ea665a5ab50cbe4b4709e3aba674b57210e63aaca2434ecf7be2b2b"
  elif [[ "$ROTATION_MODE" != correction-restore || "$correction_status" != "DISPLAY_CLOSED_CORRECTION=RESTORED" ]]; then
    echo 'DISPLAY_RUNTIME_FENCE=CORRECTION_PROOF_MISSING' >&2
    exit 1
  fi
fi

# The generic proof is emitted only after the root/peer durable transaction.
# Never use a configured proof or permit a pending journal to reach the API.
unset DISPLAY_RUNTIME_FLEET_SUCCESSOR_PROOF
if [[ "$ROTATION_MODE" == fleet-successor || "$ROTATION_MODE" == fleet-successor-restore ]]; then
  fleet_status="$(python /opt/display/scripts/clientflow_rotation_startup.py --execute 9)"
  printf '%s\n' "$fleet_status"
  if [[ -e "$ROTATION_JOURNAL" || -L "$ROTATION_JOURNAL" ]]; then
    echo 'DISPLAY_RUNTIME_FENCE=PENDING_FLEET_SUCCESSOR' >&2
    exit 1
  fi
  if [[ "$ROTATION_MODE" == fleet-successor && "$fleet_status" =~ ^DISPLAY_FLEET_SUCCESSOR=COMPLETE:([a-f0-9]{64})$ ]]; then
    export DISPLAY_RUNTIME_FLEET_SUCCESSOR_PROOF="${BASH_REMATCH[1]}"
  elif [[ "$ROTATION_MODE" == fleet-successor-restore && "$fleet_status" =~ ^DISPLAY_FLEET_SUCCESSOR=RESTORED:([a-f0-9]{64})$ ]]; then
    # Restoring the previous binding grants no new order authority.
    :
  else
    echo 'DISPLAY_RUNTIME_FENCE=FLEET_SUCCESSOR_PROOF_MISSING' >&2
    exit 1
  fi
fi

# Exact completed artifact-only rotations may retire their redundant copies
# automatically. The executor checks fresh archive bytes, the latest
# authenticated successor survey and the locked authority independently.
# This process-local proof is never taken from Render configuration.
# The root coordinator verifies the actual durable retirement completion.
unset DISPLAY_RUNTIME_MACHINE_INSTALL_RETIREMENT_PROOF
if [[ "$fresh_cluster" -eq 0 && "$ROTATION_MODE" != correction && "$ROTATION_MODE" != correction-restore && "$ROTATION_MODE" != fleet-successor && "$ROTATION_MODE" != fleet-successor-restore ]]; then
  retirement_status="$(python /opt/display/scripts/clientflow_rotation_startup.py --retire-if-ready 9)"
  if [[ -n "$retirement_status" ]]; then
    printf '%s\n' "$retirement_status"
  fi
  if [[ "$retirement_status" == "DISPLAY_NEXT_RETIREMENT=COMPLETE" ]]; then
    export DISPLAY_RUNTIME_MACHINE_INSTALL_RETIREMENT_PROOF="c9bec64661df14cc3ec43efba2e81b475f78e066b8036a1168c7107f7ac06622"
  fi
fi

cd /opt/display/backend
# Migrations require the persistent volume; Render preDeploy cannot see it.
gosu "$APP_USER" python scripts/run_migrations.py
unset MIGRATION_ALLOW_EMPTY_DATABASE

# Keep the existing production launch exactly as-is when no pilot is requested.
if [ -n "${CLIENTFLOW_LIVESTREAM_WSS_PILOT_CLIENT_ID:-}" ]; then
  gosu "$APP_USER" python -m service1.livestream_pilot_server &
else
  gosu "$APP_USER" python -m uvicorn service1.main:app \
    --host 0.0.0.0 --port "${PORT:-10000}" --workers 1 --log-level info &
fi
APP_PID=$!
wait "$APP_PID"
