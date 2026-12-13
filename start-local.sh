#!/bin/bash
# Start Vibe Connect on this Mac (backend :8001 + website :5173) and open the admin page.
# Safe to run twice: anything already running is left alone. Logs go to ~/Library/Logs/vibeconnect/.
# Stop everything with:  ./start-local.sh stop
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"
LOGS="$HOME/Library/Logs/vibeconnect"
URL="http://localhost:5173/admin"
export PATH="/usr/local/bin:/opt/homebrew/bin:$PATH"
mkdir -p "$LOGS"

running() { lsof -ti "tcp:$1" -sTCP:LISTEN >/dev/null 2>&1; }

if [ "$1" = "preview" ]; then
  # The published copy, as Vercel will serve it: read-only snapshot + built website, no admin. Port 8002.
  SNAP="$ROOT/build/vercel/vibeconnect.db"
  [ -f "$SNAP" ] || { echo "No bundle yet. Run: .venv/bin/python backend/scripts/publish.py"; exit 1; }
  if ! running 8002; then
    # Keys come from .env here (on Vercel: project settings); never printed.
    (cd "$ROOT/build/vercel" && set -a && . "$ROOT/.env" && set +a && READ_ONLY=true DATABASE_URL="sqlite:///$SNAP" \
      nohup "$ROOT/.venv/bin/uvicorn" app.main:app --port 8002 >"$LOGS/preview.log" 2>&1 &)
    for _ in $(seq 1 20); do running 8002 && break; sleep 1; done
  fi
  open "http://localhost:8002" && echo "Published copy: http://localhost:8002  (stop: ./start-local.sh stop)"
  exit 0
fi

if [ "$1" = "stop" ]; then
  for port in 8001 5173 8002; do
    pids=$(lsof -ti "tcp:$port" -sTCP:LISTEN || true)
    [ -n "$pids" ] && kill $pids && echo "Stopped :$port"
  done
  exit 0
fi

if running 8001; then echo "Backend already running"; else
  echo "Starting backend..."
  (cd "$ROOT/backend" && nohup "$ROOT/.venv/bin/uvicorn" app.main:app --port 8001 >"$LOGS/backend.log" 2>&1 &)
fi
if running 5173; then echo "Website already running"; else
  echo "Starting website..."
  (cd "$ROOT/frontend" && VITE_API_TARGET=http://127.0.0.1:8001 nohup npm run dev >"$LOGS/frontend.log" 2>&1 &)
fi

for _ in $(seq 1 30); do running 8001 && running 5173 && break; sleep 1; done
if running 8001 && running 5173; then
  open "$URL"
  echo "Open: $URL   (logs: $LOGS)"
else
  echo "Something did not start. See $LOGS/backend.log and $LOGS/frontend.log"; exit 1
fi
