#!/bin/bash
# IDC-POC — stop the full stack (reverse order). Data volumes are kept.
ROOT="$(cd "$(dirname "$0")" && pwd)"

echo "■ stopping monitoring..."
cd "$ROOT/monitoring" && docker compose down

echo "■ stopping ui..."
cd "$ROOT/ui" && docker compose down

echo "■ stopping agent..."
cd "$ROOT/agent" && docker compose down

echo "■ stopping database..."
cd "$ROOT/database" && docker compose down

echo ""
echo "✅ All stopped. Data is preserved (volumes kept)."
echo "   To wipe the database completely: cd database && docker compose down -v"
