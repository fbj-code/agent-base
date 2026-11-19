#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../backend"
umask 077
exec python manage.py "$@"
