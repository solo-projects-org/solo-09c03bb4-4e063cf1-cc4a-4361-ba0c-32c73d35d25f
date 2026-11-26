#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "== health =="
curl -fsS "${BASE_URL}/health"
echo

for file in "${DIR}"/0{1,2,3,4}_*.json; do
  echo
  echo "== $(basename "$file") =="
  curl -fsS -X POST "${BASE_URL}/verify" \
    -H 'Content-Type: application/json' \
    --data @"$file" | python3 -m json.tool --no-ensure-ascii
done
