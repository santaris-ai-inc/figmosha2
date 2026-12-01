#!/usr/bin/env bash
# Start (or restart) the bridge (Figmosha server) in the background — macOS / Linux / WSL.
#
#   bash start-bridge.sh           # start, or restart if it is already running
#   bash start-bridge.sh --stop    # stop it
#   bash start-bridge.sh --install     # also start it at every login (launchd / systemd --user)
#   bash start-bridge.sh --uninstall   # remove that;  --status shows both
#
# Runs inside a detached tmux session when tmux is installed (attach to watch it),
# otherwise as a plain background process. macOS has no tmux out of the box, so
# that fallback is what most Macs get. Log: /tmp/figmosha-bridge.log
#
# Python: ./venv/bin/python if the venv exists, else $FIGMOSHA_PYTHON, else
# python3 (macOS has no `python` command). Port: $FIGMOSHA_PORT, default 8787.
set -u
cd "$(dirname "$0")"

SESSION="figmosha-bridge"
PORT="${FIGMOSHA_PORT:-8787}"
LOG="/tmp/figmosha-bridge.log"
PIDFILE="/tmp/figmosha-bridge-$PORT.pid"

if [ -x ./venv/bin/python ]; then
    PY=./venv/bin/python
elif [ -n "${FIGMOSHA_PYTHON:-}" ]; then
    PY="$FIGMOSHA_PYTHON"
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    PY=python
fi

up() { curl -sf "http://127.0.0.1:$PORT/status" >/dev/null 2>&1; }
# Anything at all listening on the port — a bridge, or some other program.
taken() { (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; }

stop() {
    local was=1
    if command -v tmux >/dev/null 2>&1 && tmux has-session -t "$SESSION" 2>/dev/null; then
        tmux kill-session -t "$SESSION"; was=0
    fi
    if [ -f "$PIDFILE" ]; then
        kill "$(cat "$PIDFILE")" 2>/dev/null && was=0
        rm -f "$PIDFILE"
    fi
    # Wait for the port to free up, so a restart doesn't race the old process.
    for _ in $(seq 1 30); do taken || break; sleep 0.1; done
    if taken; then
        if up; then
            echo "[start-bridge] a bridge not started by this script is serving port $PORT."
        else
            echo "[start-bridge] port $PORT is taken by another program."
        fi
        echo "[start-bridge] see what it is:  lsof -i tcp:$PORT     stop it:  lsof -ti tcp:$PORT | xargs kill"
        echo "[start-bridge] or use another port:  FIGMOSHA_PORT=8788 bash start-bridge.sh"
        exit 1
    fi
    return $was
}

# ---- start at login (--install / --uninstall / --status) -------------------
LABEL="com.figmosha.bridge"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
UNIT_NAME="figmosha-bridge.service"
UNIT="$HOME/.config/systemd/user/$UNIT_NAME"
DRY="${FIGMOSHA_DRY_RUN:-}"   # hidden: print what would be written and run, change nothing

# Absolute interpreter path: a login service does not start in this directory.
abs_py() {
    case "$PY" in
        /*) printf '%s' "$PY" ;;
        ./*) printf '%s' "$PWD/${PY#./}" ;;
        *) command -v "$PY" 2>/dev/null || printf '%s' "$PY" ;;
    esac
}
xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

# macOS needs launchctl, Linux needs a systemd user session.
service_kind() {
    if [ "$(uname -s)" = "Darwin" ] && command -v launchctl >/dev/null 2>&1; then
        echo launchd
    elif command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
        echo systemd
    elif [ -n "$DRY" ] && [ "$(uname -s)" = "Darwin" ]; then
        echo launchd
    else
        echo none
    fi
}
installed() { [ -f "$PLIST" ] || [ -f "$UNIT" ]; }

# Run a command, or only print it under FIGMOSHA_DRY_RUN.
run() {
    if [ -n "$DRY" ]; then echo "[dry-run] $*"; else "$@"; fi
}

make_plist() {
    cat <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$(xml "$(abs_py)")</string>
        <string>-u</string>
        <string>$(xml "$PWD/bridge.py")</string>
        <string>--port</string>
        <string>$PORT</string>
    </array>
    <key>WorkingDirectory</key><string>$(xml "$PWD")</string>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>StandardOutPath</key><string>$LOG</string>
    <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PL
}

make_unit() {
    cat <<UN
[Unit]
Description=Figmosha bridge

[Service]
WorkingDirectory=$PWD
ExecStart="$(abs_py)" -u "$PWD/bridge.py" --port $PORT
Restart=on-failure
StandardOutput=append:$LOG
StandardError=append:$LOG

[Install]
WantedBy=default.target
UN
}

wait_up() {
    for i in $(seq 1 100); do
        if up; then
            echo "[start-bridge] up on 127.0.0.1:$PORT after $((i * 100))ms"
            echo "[start-bridge] now run the plugin: Figma > Plugins > Development > Figmosha"
            return 0
        fi
        sleep 0.1
    done
    echo "[start-bridge] FAILED to start within 10s. Log ($LOG):"
    cat "$LOG" 2>/dev/null
    return 1
}

UID_N="$(id -u)"
launchd_load() {
    run launchctl bootstrap "gui/$UID_N" "$PLIST" 2>/dev/null || run launchctl load -w "$PLIST"
}
launchd_unload() {
    run launchctl bootout "gui/$UID_N/$LABEL" 2>/dev/null || run launchctl unload "$PLIST" 2>/dev/null || true
}

do_install() {
    local kind; kind="$(service_kind)"
    if [ "$kind" = none ]; then
        echo "[start-bridge] cannot install: no launchctl (macOS) and no systemd user session (Linux)."
        echo "[start-bridge] start it by hand instead:  bash start-bridge.sh"
        exit 1
    fi
    if [ -z "$DRY" ] && ! "$PY" -c "import aiohttp" 2>/dev/null; then
        echo "[start-bridge] $PY cannot import aiohttp. Set up the venv first:"
        echo "    python3 -m venv venv && ./venv/bin/pip install -r requirements.txt"
        exit 1
    fi
    # Already installed (a re-install, say after moving the checkout): take the service down first,
    # else its bridge holds the port and stop() below takes it for a stranger and exits.
    if [ "$kind" = launchd ] && [ -f "$PLIST" ]; then launchd_unload
    elif [ "$kind" = systemd ] && [ -f "$UNIT" ]; then run systemctl --user stop "$UNIT_NAME" || true; fi
    if [ -z "$DRY" ]; then   # the service's bridge takes a moment to exit
        for _ in $(seq 1 25); do taken || break; sleep 0.2; done
    fi
    # Hand the port over: stop a bridge this script started (exits if something else holds it).
    if [ -n "$DRY" ]; then echo "[dry-run] (would stop a bridge started by this script)"; else stop || true; fi
    if [ "$kind" = launchd ]; then
        if [ -n "$DRY" ]; then
            echo "[dry-run] write $PLIST:"; make_plist
        else
            mkdir -p "$(dirname "$PLIST")"; make_plist >"$PLIST"
        fi
        launchd_unload   # idempotent: drop an older copy before loading
        launchd_load
    else
        if [ -n "$DRY" ]; then
            echo "[dry-run] write $UNIT:"; make_unit
        else
            mkdir -p "$(dirname "$UNIT")"; make_unit >"$UNIT"
        fi
        run systemctl --user daemon-reload
        run systemctl --user enable --now "$UNIT_NAME"
        run systemctl --user restart "$UNIT_NAME"
    fi
    [ -n "$DRY" ] && { echo "[dry-run] (would wait for http://127.0.0.1:$PORT/status)"; exit 0; }
    wait_up || exit 1
    echo "[start-bridge] installed: the bridge now starts at login. Remove with: bash start-bridge.sh --uninstall"
    exit 0
}

do_uninstall() {
    if [ -f "$PLIST" ]; then
        launchd_unload
        run rm -f "$PLIST"
        echo "[start-bridge] removed $PLIST"
    fi
    if [ -f "$UNIT" ]; then
        run systemctl --user disable --now "$UNIT_NAME" || true
        run rm -f "$UNIT"
        run systemctl --user daemon-reload || true
        echo "[start-bridge] removed $UNIT"
    fi
    installed || [ -n "$DRY" ] || echo "[start-bridge] login service is not installed (nothing else to do)"
    exit 0
}

do_status() {
    if [ -f "$PLIST" ]; then echo "[start-bridge] login service: installed ($PLIST)"
    elif [ -f "$UNIT" ]; then echo "[start-bridge] login service: installed ($UNIT)"
    else echo "[start-bridge] login service: not installed (bash start-bridge.sh --install)"; fi
    if up; then echo "[start-bridge] bridge: answering on http://localhost:$PORT/status"
    else echo "[start-bridge] bridge: not answering on http://localhost:$PORT/status"; fi
    exit 0
}

case "${1:-}" in
    --install) do_install ;;
    --uninstall) do_uninstall ;;
    --status) do_status ;;
esac

# Installed: the login service owns the process. Restart/stop through it, never start a second copy.
if installed; then
    kind="$(service_kind)"
    if [ "${1:-}" = "--stop" ]; then
        if [ "$kind" = launchd ]; then launchd_unload; else run systemctl --user stop "$UNIT_NAME"; fi
        echo "[start-bridge] stopped for this session. The login service starts it again at next login;"
        echo "[start-bridge] to remove that: bash start-bridge.sh --uninstall"
        exit 0
    fi
    if [ "$kind" = launchd ]; then
        run launchctl kickstart -k "gui/$UID_N/$LABEL" 2>/dev/null || { launchd_load; }
    else
        run systemctl --user restart "$UNIT_NAME"
    fi
    [ -n "$DRY" ] && exit 0
    wait_up && exit 0 || exit 1
fi

if [ "${1:-}" = "--stop" ]; then
    stop && echo "[start-bridge] stopped" || echo "[start-bridge] was not running"
    exit 0
fi

stop || true   # silent, unless the port is held by something else (then it exits)

if ! "$PY" -c "import aiohttp" 2>/dev/null; then
    echo "[start-bridge] $PY cannot import aiohttp. Set up the venv first:"
    echo "    python3 -m venv venv && ./venv/bin/pip install -r requirements.txt"
    exit 1
fi

# -u: without it Python block-buffers stdout into the log, and plugin
# connect/disconnect events stay invisible exactly when you need them.
if command -v tmux >/dev/null 2>&1; then
    tmux new-session -d -s "$SESSION" "$PY -u bridge.py --port $PORT 2>&1 | tee $LOG"
    how="tmux session '$SESSION' — watch: tmux attach -t $SESSION"
else
    nohup "$PY" -u bridge.py --port "$PORT" >"$LOG" 2>&1 &
    echo $! >"$PIDFILE"
    how="background process $(cat "$PIDFILE") — watch: tail -f $LOG"
fi

# First start of Python + aiohttp can take a few seconds on a cold Mac.
for i in $(seq 1 100); do
    if up; then
        echo "[start-bridge] up on 127.0.0.1:$PORT after $((i * 100))ms ($how)"
        echo "[start-bridge] stop with: bash start-bridge.sh --stop"
        echo "[start-bridge] now run the plugin: Figma > Plugins > Development > Figmosha"
        exit 0
    fi
    sleep 0.1
done

echo "[start-bridge] FAILED to start within 10s. Log ($LOG):"
cat "$LOG"
exit 1
