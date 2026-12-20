#!/bin/sh
# Show which lines of your .env actually matter: the ones that differ
# from the defaults in .env.example (every default there is commented
# out), plus the ones that only repeat a default (safe to delete).
# Changes nothing; prints to the terminal (keys/passwords included).
#
#   sh scripts/env-diff.sh
set -u

# ---- config
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="${ENV_FILE:-$REPO_DIR/.env}"
EXAMPLE_FILE="${EXAMPLE_FILE:-$REPO_DIR/.env.example}"

[ -f "$ENV_FILE" ] || { echo "no $ENV_FILE" >&2; exit 1; }
[ -f "$EXAMPLE_FILE" ] || { echo "no $EXAMPLE_FILE" >&2; exit 1; }

keep="" unknown="" same=""
# Settings only (no comments/blanks); CRLF line ends tolerated.
while IFS= read -r line; do
    [ -n "$line" ] || continue
    name=${line%%=*}
    if ! grep -qE "^#?$name=" "$EXAMPLE_FILE"; then
        unknown="$unknown$line
"
    elif grep -qxF "#$line" "$EXAMPLE_FILE"; then
        same="$same$line
"
    else
        keep="$keep$line
"
    fi
done <<END_OF_SETTINGS
$(tr -d '\r' < "$ENV_FILE" | grep -E '^[A-Za-z_][A-Za-z0-9_]*=')
END_OF_SETTINGS

count() { printf '%s' "$1" | grep -c . ; }
echo "== keep: differs from the default ($(count "$keep")) =="
printf '%s' "$keep"
echo
echo "== unknown: not in .env.example, docker compose ignores it ($(count "$unknown")) =="
printf '%s' "$unknown"
echo
echo "== repeats the default, safe to delete ($(count "$same")) =="
printf '%s' "$same"
