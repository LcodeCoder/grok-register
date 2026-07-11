#!/usr/bin/env bash
set -euo pipefail

export DISPLAY="${DISPLAY:-:99}"
export HOME="${HOME:-/root}"

DATA_DIR="${DATA_DIR:-/app/data}"
mkdir -p "$DATA_DIR" /app/cpa_auths /app/screenshots /tmp/.X11-unix
chmod 1777 /tmp/.X11-unix

# Prefer mounted runtime config; fall back to baked example
if [[ -f "$DATA_DIR/config.json" ]]; then
  ln -sfn "$DATA_DIR/config.json" /app/config.json
elif [[ -f /app/config.json ]]; then
  :
elif [[ -f /app/config.example.json ]]; then
  cp /app/config.example.json /app/config.json
fi

# Keep accounts next to data volume when present
if [[ -f "$DATA_DIR/accounts_cli.txt" ]]; then
  ln -sfn "$DATA_DIR/accounts_cli.txt" /app/accounts_cli.txt
elif [[ ! -e /app/accounts_cli.txt ]]; then
  touch "$DATA_DIR/accounts_cli.txt"
  ln -sfn "$DATA_DIR/accounts_cli.txt" /app/accounts_cli.txt
fi

# Clean stale X lock
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99 2>/dev/null || true

echo "[entrypoint] starting Xvfb on $DISPLAY"
Xvfb "$DISPLAY" -screen 0 "${SCREEN_WIDTH:-1440}x${SCREEN_HEIGHT:-900}x24" -ac +extension GLX +render -noreset &
sleep 1

echo "[entrypoint] starting openbox"
openbox >/tmp/openbox.log 2>&1 &

echo "[entrypoint] starting x11vnc"
x11vnc -display "$DISPLAY" -forever -shared -rfbport 5900 -nopw -xkb -listen 0.0.0.0 \
  -ncache 10 -ncache_cr -o /tmp/x11vnc.log >/tmp/x11vnc.out 2>&1 &

echo "[entrypoint] starting noVNC on :6080"
websockify --web=/usr/share/novnc/ 0.0.0.0:6080 localhost:5900 >/tmp/websockify.log 2>&1 &

# Give services a moment
sleep 1

MODE="${APP_MODE:-gui}"
cd /app

case "$MODE" in
  gui)
    echo "[entrypoint] launching Grok Register GUI"
    exec python -u grok_register_ttk.py
    ;;
  cli)
    echo "[entrypoint] launching CLI: $*"
    if [[ $# -eq 0 ]]; then
      exec python -u register_cli.py --count 1 --threads 1
    else
      exec python -u register_cli.py "$@"
    fi
    ;;
  shell)
    exec bash
    ;;
  *)
    echo "[entrypoint] unknown APP_MODE=$MODE, falling back to gui"
    exec python -u grok_register_ttk.py
    ;;
esac
