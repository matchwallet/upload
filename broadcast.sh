#!/bin/bash
# ─────────────────────────────────────────────────────────────
# broadcast.sh — Send a custom message to all admins via bot
# Usage:  ./broadcast.sh "Your message here"
# ─────────────────────────────────────────────────────────────

BOT_TOKEN="8857765450:AAFVKhIO-wQWos3x1HFNtWhpUjqggv7j8ps"
ADMINS_DB="admins.db"

# ── Check message argument ────────────────────────────────────
if [ -z "$1" ]; then
    echo "Usage: ./broadcast.sh \"Your message here\""
    echo "Example: ./broadcast.sh \"Server will restart at 10pm\""
    exit 1
fi

MESSAGE="$1"

# ── Check DB exists ───────────────────────────────────────────
if [ ! -f "$ADMINS_DB" ]; then
    echo "❌ admins.db not found. Run this from the bots/ directory."
    exit 1
fi

# ── Get all admin user IDs from DB ────────────────────────────
USER_IDS=$(sqlite3 "$ADMINS_DB" "SELECT user_id FROM admins;")

if [ -z "$USER_IDS" ]; then
    echo "⚠️  No admins found in database."
    exit 0
fi

# ── Send message to each admin ────────────────────────────────
SUCCESS=0
FAILED=0

echo ""
echo "📢 Broadcasting message..."
echo "─────────────────────────────────────────────"

for USER_ID in $USER_IDS; do
    RESPONSE=$(curl -s -X POST "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" \
        --data-urlencode "chat_id=${USER_ID}" \
        --data-urlencode "text=${MESSAGE}" \
        --data-urlencode "parse_mode=HTML")

    OK=$(echo "$RESPONSE" | python3 -c "import sys,json; print(json.load(sys.stdin).get('ok','false'))" 2>/dev/null)

    if [ "$OK" = "True" ]; then
        echo "  ✅ Sent to: $USER_ID"
        SUCCESS=$((SUCCESS + 1))
    else
        ERROR=$(echo "$RESPONSE" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('description','unknown error'))" 2>/dev/null)
        echo "  ❌ Failed: $USER_ID  ($ERROR)"
        FAILED=$((FAILED + 1))
    fi
done

echo "─────────────────────────────────────────────"
echo "  ✅ Sent: $SUCCESS  |  ❌ Failed: $FAILED"
echo ""
