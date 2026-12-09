#!/bin/sh
set -eu

role=${TESDA_RUNTIME_COMPONENT:-web}
bind_address=${TESDA_BIND_ADDRESS:-0.0.0.0}
port=${TESDA_PORT:-8080}

mkdir -p "$HOME" "${XDG_CACHE_HOME:-$HOME/.cache}"

case "$role" in
  web)
    exec uvicorn launcher.main:app --host "$bind_address" --port "$port" \
      --proxy-headers --forwarded-allow-ips="${TESDA_TRUSTED_PROXY_IPS:-127.0.0.1}" \
      --limit-concurrency="${TESDA_WEB_MAX_CONCURRENCY:-8}"
    ;;
  worker)
    exec python -m saas.worker
    ;;
  *)
    echo "Unsupported TESDA runtime component" >&2
    exit 64
    ;;
esac
