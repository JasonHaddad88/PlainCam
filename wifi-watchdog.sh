#!/data/data/com.termux/files/usr/bin/bash
# PlainCam - WiFi Watchdog & Process Supervisor
#
# Designed for phones left running unattended in spots with frequent power
# cuts. Waits for WiFi to come back after a reboot, keeps monitoring the
# connection, force-reconnects (via a radio toggle) when it drops, and keeps
# server.py / tunnel.py alive underneath it. Meant to be the single thing
# Termux:Boot launches on startup.
#
# Usage:
#   bash wifi-watchdog.sh [server args...]
#   bash wifi-watchdog.sh --port 8080 --mode mjpeg
#
# Tunnel behavior is controlled by [tunnel] mode in config.ini: auto (default
# — permanent if `tunnel.py setup` has been run, else a temp trycloudflare
# tunnel if cloudflared is installed, else none), permanent, temp, or none.

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

LOG="$DIR/wifi-watchdog.log"
TUNNEL_CONFIG="$HOME/.config/plaincam/tunnel.json"

CHECK_INTERVAL=15       # seconds between connectivity/process checks
WIFI_SETTLE_WAIT=8      # seconds to wait after re-enabling the WiFi radio
STALL_TOGGLE_AFTER=2    # consecutive failed checks before toggling WiFi
BOOT_TOGGLE_EVERY=60    # seconds between WiFi toggles while waiting at boot
HEALTH_CHECK_INTERVAL=900  # seconds between battery/storage checks (15 min)

SERVER_PID=""
TUNNEL_PID=""
SERVER_ARGS=("$@")

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG" >/dev/null
}

have_termux_api() {
    command -v termux-wifi-connectioninfo &>/dev/null
}

wifi_associated() {
    # If Termux:API isn't installed we can't check radio state — assume ok
    # and rely purely on the internet-reachability check below.
    have_termux_api || return 0
    local state
    state=$(termux-wifi-connectioninfo 2>/dev/null | python3 -c "
import sys, json
try:
    print(json.load(sys.stdin).get('supplicant_state',''))
except Exception:
    print('')
" 2>/dev/null)
    [ "$state" = "COMPLETED" ]
}

internet_reachable() {
    python3 - <<'PY' 2>/dev/null
import socket, sys
try:
    socket.setdefaulttimeout(5)
    socket.create_connection(("1.1.1.1", 443))
except Exception:
    sys.exit(1)
PY
}

network_up() {
    wifi_associated && internet_reachable
}

toggle_wifi() {
    if ! have_termux_api; then
        log "Termux:API not available — cannot toggle WiFi radio. Install termux-api (pkg install termux-api) and grant the Termux:API app."
        return
    fi
    log "Toggling WiFi radio to force reconnect..."
    termux-wifi-enable false &>/dev/null
    sleep 3
    termux-wifi-enable true &>/dev/null
    sleep "$WIFI_SETTLE_WAIT"
}

wait_for_network() {
    log "Waiting for network..."
    local waited=0
    while ! network_up; do
        sleep 5
        waited=$((waited + 5))
        if [ $((waited % BOOT_TOGGLE_EVERY)) -eq 0 ]; then
            log "Still waiting for network (${waited}s elapsed)."
            toggle_wifi
        fi
    done
    log "Network is up (after ${waited}s)."
}

alive() {
    [ -n "$1" ] && kill -0 "$1" 2>/dev/null
}

start_server() {
    log "Starting server.py ${SERVER_ARGS[*]}"
    nohup python server.py "${SERVER_ARGS[@]}" >> "$DIR/server.log" 2>&1 &
    SERVER_PID=$!
    disown
}

get_port() {
    local p="" i
    for ((i = 0; i < ${#SERVER_ARGS[@]}; i++)); do
        if [ "${SERVER_ARGS[$i]}" = "--port" ]; then
            p="${SERVER_ARGS[$((i + 1))]}"
            break
        fi
    done
    if [ -z "$p" ]; then
        p=$(python3 -c "
import configparser
cfg = configparser.ConfigParser()
cfg.read_dict({'server': {'port': '8080'}})
cfg.read('$DIR/config.ini')
print(cfg.get('server', 'port', fallback='8080'))
" 2>/dev/null)
    fi
    echo "${p:-8080}"
}

resolve_tunnel_mode() {
    local mode
    mode=$(python3 -c "
import configparser
cfg = configparser.ConfigParser()
cfg.read_dict({'tunnel': {'mode': 'auto'}})
cfg.read('$DIR/config.ini')
print(cfg.get('tunnel', 'mode', fallback='auto'))
" 2>/dev/null || echo auto)

    if [ "$mode" = "auto" ]; then
        if [ -f "$TUNNEL_CONFIG" ]; then
            mode=permanent
        elif command -v cloudflared &>/dev/null; then
            mode=temp
        else
            mode=none
        fi
    fi
    echo "$mode"
}

start_tunnel() {
    local port
    port=$(get_port)

    case "$TUNNEL_MODE" in
        permanent)
            if [ ! -f "$TUNNEL_CONFIG" ]; then
                log "tunnel mode=permanent but not set up yet (python tunnel.py setup) — skipping."
                return
            fi
            log "Starting tunnel.py (permanent)"
            nohup python tunnel.py start >> "$DIR/tunnel.log" 2>&1 &
            TUNNEL_PID=$!
            disown
            ;;
        temp)
            log "Starting tunnel.py (temporary, port $port — URL changes on restart)"
            nohup python tunnel.py temp "$port" >> "$DIR/tunnel.log" 2>&1 &
            TUNNEL_PID=$!
            disown
            ;;
        none) : ;;
        *) log "Unknown tunnel mode '$TUNNEL_MODE' — skipping." ;;
    esac
}

shutdown() {
    log "Watchdog stopping — terminating children."
    alive "$SERVER_PID" && kill "$SERVER_PID" 2>/dev/null
    alive "$TUNNEL_PID" && kill "$TUNNEL_PID" 2>/dev/null
    command -v termux-wake-unlock &>/dev/null && termux-wake-unlock
    exit 0
}
trap shutdown INT TERM

log "=== PlainCam watchdog started (pid $$) ==="
if command -v termux-wake-lock &>/dev/null; then
    termux-wake-lock
    log "Wake lock acquired — CPU/WiFi won't sleep while watchdog runs."
else
    log "termux-wake-lock not found (pkg install termux-api) — phone may deep-sleep and drop WiFi."
fi

TUNNEL_MODE=$(resolve_tunnel_mode)
log "Tunnel mode resolved to: $TUNNEL_MODE"

wait_for_network
start_server
start_tunnel

fail_count=0
last_health_check=0
while true; do
    sleep "$CHECK_INTERVAL"

    now=$(date +%s)
    if [ $((now - last_health_check)) -ge "$HEALTH_CHECK_INTERVAL" ]; then
        python healthcheck.py >> "$DIR/health.log" 2>&1
        last_health_check=$now
    fi

    if network_up; then
        fail_count=0
    else
        fail_count=$((fail_count + 1))
        log "Connectivity check failed ($fail_count consecutive)."
        if [ "$fail_count" -ge "$STALL_TOGGLE_AFTER" ]; then
            toggle_wifi
            fail_count=0
            wait_for_network
        fi
    fi

    if ! alive "$SERVER_PID"; then
        log "server.py is not running — restarting."
        start_server
    fi
    if [ "$TUNNEL_MODE" != "none" ] && ! alive "$TUNNEL_PID"; then
        log "tunnel.py is not running — restarting."
        start_tunnel
    fi
done
