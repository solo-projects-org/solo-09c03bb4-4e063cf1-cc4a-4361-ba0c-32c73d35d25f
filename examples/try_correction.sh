#!/usr/bin/env bash
# Demonstrate incremental segment reuse for referee corrections.
#
# Usage:
#   ./examples/try_correction.sh
#   BASE_URL=http://localhost:18080 ./examples/try_correction.sh
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

post_verify() {
  local title="$1" file="$2"
  local headers body
  headers="$(mktemp)"
  body="$(mktemp)"
  echo
  echo "== ${title} =="
  echo "   POST /verify  body=$(basename "$file")"
  curl -fsS -D "$headers" -o "$body" -X POST "${BASE_URL}/verify" \
    -H 'Content-Type: application/json' --data @"$file"

  grep -i '^X-\(Reconcile-Cache-Status\|Segments-\|Reused-Segments\|Recomputed-Segments\|Cache-Sequence\):' \
    "$headers" | sed 's/^/   /' | tr -d '\r'

  python3 - "$body" <<'PY'
import json, sys
r = json.load(open(sys.argv[1], encoding="utf-8"))
keys = ["status", "status_zh", "feasible_sequence_count",
        "feasible_finish_time_count", "finish_time_ms", "net_time_ms",
        "crossing_times_ms", "earliest_sequence", "latest_sequence"]
for k in keys:
    if k in r:
        print(f"   {k}: {r[k]}")
if "diagnostics" in r:
    print(f"   diagnostics: {r['diagnostics']}")
PY
  rm -f "$headers" "$body"
}

echo "== health =="
curl -fsS "${BASE_URL}/health"
echo

# Deterministic demo: start from an empty single-slot segment cache.
curl -fsS -X POST "${BASE_URL}/cache/reset" >/dev/null

post_verify "first full verification (segments 0-2, 2-4, 4-6)" \
  "${DIR}/06_correction_before.json"
post_verify "referee corrects lap 4: 40 -> 42 (only 2-4 and 4-6 recompute; 0-2 reused)" \
  "${DIR}/07_correction_after.json"

echo
echo "== GET /cache/status (retained segment set) =="
curl -fsS "${BASE_URL}/cache/status" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); e=d["entry"]; print("  runner:", e["runner_id"]); [print("  segment", s["span"], "dead_at:", s["first_unreachable_lap"]) for s in e["segments"]]'

curl -fsS -X POST "${BASE_URL}/cache/reset" >/dev/null

post_verify "early segment has no solution -> 待核 at lap 2 (later segments still cached)" \
  "${DIR}/08_pending_before.json"
post_verify "lap 2 corrected 25 -> 20 (0-2 and 2-4 recompute; unchanged 4-6 and 6-7 reused)" \
  "${DIR}/09_pending_after.json"

echo
echo "Done. Compare the second response with a cold call:"
echo "  curl -sS -X POST ${BASE_URL}/cache/reset >/dev/null"
echo "  curl -sS -X POST ${BASE_URL}/verify -H 'Content-Type: application/json' --data @${DIR}/07_correction_after.json | python3 -m json.tool"
