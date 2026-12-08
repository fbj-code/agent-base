#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../backend"
umask 077
# Fail early with actionable configuration errors; keep foreground lifecycle explicit.
python manage.py check
exec python -m uvicorn config.asgi:application --host 127.0.0.1 --port 8000 --workers 1 --lifespan on --timeout-graceful-shutdown 30
