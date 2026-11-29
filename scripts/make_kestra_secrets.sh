#!/usr/bin/env bash
# Writes the base64 SECRET_* values Kestra needs into .env, taken from the
# plain values already in .env (KAGGLE_USERNAME, KAGGLE_KEY, POSTGRES_PASSWORD).
# Kestra's secret() function only reads base64-encoded SECRET_<NAME> variables,
# and they are read at startup: run `docker compose up -d --force-recreate kestra`
# after changing them. Run from the repository root:  ./scripts/make_kestra_secrets.sh
set -euo pipefail

ENV_FILE="${1:-.env}"
[ -f "$ENV_FILE" ] || { echo "ERROR: $ENV_FILE not found (copy .env.example first)" >&2; exit 1; }

get() { grep -E "^$1=" "$ENV_FILE" | tail -n1 | cut -d= -f2- || true; }
b64() { printf %s "$1" | openssl base64 -A; }

set_var() {  # set_var NAME VALUE  (replace the line if present, else append)
  local name="$1" value="$2" tmp
  tmp="$(mktemp)"
  grep -vE "^${name}=" "$ENV_FILE" > "$tmp" || true
  printf '%s=%s\n' "$name" "$value" >> "$tmp"
  cat "$tmp" > "$ENV_FILE"
  rm -f "$tmp"
}

for pair in "KAGGLE_USERNAME:SECRET_KAGGLE_USERNAME" \
            "KAGGLE_KEY:SECRET_KAGGLE_KEY" \
            "POSTGRES_PASSWORD:SECRET_POSTGRES_PASSWORD"; do
  plain="${pair%%:*}"; secret="${pair##*:}"
  value="$(get "$plain")"
  if [ -z "$value" ]; then
    echo "ERROR: $plain is empty in $ENV_FILE; fill it in first." >&2
    exit 1
  fi
  set_var "$secret" "$(b64 "$value")"
  echo "wrote $secret"
done
