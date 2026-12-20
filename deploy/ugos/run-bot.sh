#!/bin/sh
# Run one bot as a throwaway container.   usage: run-bot.sh dca|balance
#
# Copy this file into the schwab-bots folder, next to repo/, schwab.env and data/
# (e.g. /volume1/docker/schwab-bots/run-bot.sh) and `chmod +x` it. The schedule
# (see deploy/README.md, "UGREEN NAS") calls it, so the schedule line stays short.
BASE="${SCHWAB_BASE:-$(cd "$(dirname "$0")" && pwd)}"
BOT="$1"
DOCKER="${DOCKER_BIN:-/usr/bin/docker}"

case "$BOT" in
  dca|balance) ;;
  *) echo "usage: $0 dca|balance" >&2; exit 2 ;;
esac

# Your settings: bots/<bot>/config.py in the repo clone. Check it exists here,
# because docker would otherwise silently create a DIRECTORY at a missing mount source.
CONFIG="$BASE/repo/bots/$BOT/config.py"
if [ ! -f "$CONFIG" ]; then
  echo "Missing $CONFIG. Copy config.py.example to config.py in that folder and edit it." >&2
  exit 1
fi

# Run as whoever owns the token folder, so the container can read and refresh the token.
RUN_AS="$(stat -c %u:%g "$BASE/data/tokens")" || exit 1
case "$RUN_AS" in
  0:*|*:0) echo "Refusing to run: $BASE/data/tokens is owned by root. Fix with: sudo chown -R <your-user> $BASE/data" >&2; exit 1 ;;
esac

exec "$DOCKER" run --rm --name "schwab-$BOT" \
  --user "$RUN_AS" \
  --cap-drop=all --security-opt=no-new-privileges \
  --read-only --tmpfs /tmp \
  --env-file "$BASE/schwab.env" \
  -v "$CONFIG:/app/bots/$BOT/config.py:ro" \
  -v "$BASE/data/tokens:/data/tokens" \
  -v "$BASE/data/logs:/data/logs" \
  schwab-bots:latest "$BOT"
