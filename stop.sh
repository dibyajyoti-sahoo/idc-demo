#!/bin/bash
# IDC-POC — stop the full stack (reverse order). Data volumes are kept.
#
# Usage: ./stop.sh [flags]
#
#   --no-langfuse    leave the monitoring stack running
#   --wipe           also delete the database volume (destroys all data)
#   --help           this message

ROOT="$(cd "$(dirname "$0")" && pwd)"
LANGFUSE=1
WIPE=""

for arg in "$@"; do
  case "$arg" in
    --no-langfuse|-no-langfuse) LANGFUSE=0 ;;
    --wipe|-wipe)               WIPE="-v" ;;
    --help|-h)                  sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)  echo "❌ unknown flag: $arg"; echo "   try: ./stop.sh --help"; exit 1 ;;
  esac
done

if [ -n "$WIPE" ]; then
  echo "⚠️  --wipe will DELETE the database volume. Every project, task and plan goes."
  read -r -p "   Type 'wipe' to confirm: " ok
  [ "$ok" = "wipe" ] || { echo "   cancelled — nothing stopped."; exit 1; }
fi

# down on a stack that was never up is a no-op, so --no-langfuse is only about
# the case where you want tracing to keep running while you restart the app
if [ "$LANGFUSE" = "1" ]; then
  echo "■ stopping monitoring..."
  (cd "$ROOT/monitoring" && docker compose down)
else
  echo "■ leaving monitoring running (--no-langfuse)"
fi

echo "■ stopping ui..."
(cd "$ROOT/ui" && docker compose down)

echo "■ stopping agent..."
(cd "$ROOT/agent" && docker compose down)

echo "■ stopping database..."
(cd "$ROOT/database" && docker compose down $WIPE)

echo ""
if [ -n "$WIPE" ]; then
  echo "✅ All stopped and the database volume was deleted."
  echo "   ./start.sh will rebuild and reseed from scratch."
else
  echo "✅ All stopped. Data is preserved (volumes kept)."
  echo "   To wipe the database completely: ./stop.sh --wipe"
fi
