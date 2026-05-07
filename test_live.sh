#!/bin/bash
# Quick end-to-end test against the running server
# Usage: bash test_live.sh [SERVER_URL]

BASE=${1:-http://localhost:8000}
REPO="https://github.com/tiangolo/fastapi"  # small, well-known

echo "=== Codebase Investigator Live Test ==="
echo "Server: $BASE"
echo "Repo: $REPO"
echo

# 1. Load repo
echo "--- 1. Load repo ---"
LOAD=$(curl -sf -X POST "$BASE/api/repos" \
  -H 'Content-Type: application/json' \
  -d "{\"github_url\": \"$REPO\"}")
echo "$LOAD"
SESSION_ID=$(echo "$LOAD" | python3 -c "import json,sys; print(json.load(sys.stdin)['session_id'])")
echo "Session ID: $SESSION_ID"
echo

# 2. Poll for ready
echo "--- 2. Polling status ---"
for i in $(seq 1 30); do
  STATUS=$(curl -sf "$BASE/api/repos/$SESSION_ID")
  STATE=$(echo "$STATUS" | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])")
  echo "  [$i] $STATE"
  if [ "$STATE" = "ready" ]; then
    echo "$STATUS" | python3 -c "import json,sys; d=json.load(sys.stdin); print(f'  Repo: {d[\"repo_name\"]}, Stack: {d[\"detected_stack\"]}, Files: {d[\"file_count\"]}')"
    break
  elif [ "$STATE" = "error" ]; then
    echo "ERROR: $(echo "$STATUS" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("error",""))')"
    exit 1
  fi
  sleep 3
done
echo

# 3. Ask a question (SSE)
echo "--- 3. Asking question (streaming SSE) ---"
QUESTION="How does routing work in this project? Point me to the key files."

echo "Q: $QUESTION"
echo
AUDIT_JSON=""
curl -sN -X POST "$BASE/api/repos/$SESSION_ID/ask" \
  -H 'Content-Type: application/json' \
  -d "{\"question\": \"$QUESTION\"}" | while IFS= read -r line; do
  if [[ "$line" == data:* ]]; then
    JSON="${line#data: }"
    TYPE=$(echo "$JSON" | python3 -c "import json,sys; print(json.load(sys.stdin).get('type',''))" 2>/dev/null)
    case "$TYPE" in
      tool_call)
        NAME=$(echo "$JSON" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d.get('name',''))")
        echo "  [TOOL] $NAME"
        ;;
      answer_chunk)
        # print inline without newline
        TEXT=$(echo "$JSON" | python3 -c "import json,sys; print(json.load(sys.stdin).get('text',''), end='')")
        printf "%s" "$TEXT"
        ;;
      answer_done)
        echo
        echo
        ;;
      auditing)
        echo "  [AUDITING...]"
        ;;
      audit)
        echo "$JSON" | python3 -c "
import json, sys
d = json.load(sys.stdin)['data']
print(f'  TRUST: {d[\"trust_level\"].upper()}')
print(f'  ASSESSMENT: {d[\"overall_assessment\"]}')
if d['issues']:
    print(f'  ISSUES ({len(d[\"issues\"])}):', ', '.join(i[\"severity\"] for i in d['issues']))
if d['verified_citations']:
    for c in d['verified_citations']:
        print(f'    [{c[\"status\"]}] {c[\"file\"]}')
"
        ;;
      done)
        echo "  [DONE]"
        ;;
    esac
  fi
done

echo
echo "--- 4. Cleanup ---"
curl -sf -X DELETE "$BASE/api/repos/$SESSION_ID" > /dev/null && echo "Session deleted."
