#!/usr/bin/env sh
# Start the invoice assistant: creates .venv on first run, installs requirements, starts the app.
set -e
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
if [ ! -d .venv ]; then
  "$PY" -m venv .venv
fi
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt
PORT="${PORT:-8000}"
echo "Invoice assistant: open http://127.0.0.1:$PORT  (Ctrl+C to stop)"
exec .venv/bin/python -m uvicorn --factory app.main:create_app --host 127.0.0.1 --port "$PORT"
