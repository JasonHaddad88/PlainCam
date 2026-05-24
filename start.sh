#!/data/data/com.termux/files/usr/bin/bash
# PlainCam - Interactive Launcher
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

check_env() {
    local ok=true
    [ ! -f "$PREFIX/bin/python" ] && echo -e "${RED}[!] Python not installed${NC}" && ok=false
    if ! command -v termux-camera-photo &>/dev/null && \
       ! (command -v ffmpeg &>/dev/null && ffmpeg -hide_banner -devices 2>/dev/null | grep -q android_camera); then
        echo -e "${YELLOW}[!] No camera source found${NC} (pkg install ffmpeg or termux-api)"
    fi
    command -v termux-wifi-connectioninfo &>/dev/null && {
        local ip=$(termux-wifi-connectioninfo 2>/dev/null | python3 -c "import sys,json; print(json.load(sys.stdin).get('ip',''))" 2>/dev/null)
        [ -n "$ip" ] && echo -e "${GREEN}[*] WiFi IP: $ip${NC}"
    }
    $ok
}

banner() {
    clear
    echo ""
    echo "  ╔══════════════════════════════════════════╗"
    echo "  ║          PlainCam  v2.0                  ║"
    echo "  ║     Termux CCTV Streamer                ║"
    echo "  ╚══════════════════════════════════════════╝"
    echo ""
}

run_with_watchdog() {
    local cmd="$*"
    echo -e "${GREEN}[*] Watchdog active${NC} — will restart on crash. Press Ctrl+C to stop."
    echo ""
    while true; do
        echo -e "${CYAN}[$(date +%H:%M:%S)]${NC} Starting..."
        eval "$cmd" || true
        local rc=$?
        if [ $rc -eq 130 ] || [ $rc -eq 2 ]; then
            echo -e "${YELLOW}  Stopped by user.${NC}"
            break
        fi
        echo -e "${YELLOW}[!] Process exited (code $rc), restarting in 3s...${NC}"
        sleep 3
    done
}

show_menu() {
    banner
    check_env
    echo ""
    echo "  ── Stream ──"
    echo "  [1] Start (auto-detect mode)"
    echo "  [2] Start (video mode - H.264 HLS)"
    echo "  [3] Start (MJPEG mode)"
    echo "  [4] Start with watchdog (auto-restart on crash)"
    echo "  ── Remote Access ──"
    echo "  [5] Start server + Cloudflare tunnel"
    echo "  [6] Setup permanent Cloudflare tunnel"
    echo "  [7] Temporary tunnel (trycloudflare)"
    echo "  ── Tools ──"
    echo "  [8] Show status / health"
    echo "  [9] Install / update dependencies"
    echo "  [0] Quit"
    echo ""
    read -p "  Select [0-9]: " choice
    echo ""

    case "$choice" in
        1) python server.py ;;
        2) python server.py --mode video ;;
        3) python server.py --mode mjpeg ;;
        4)
            echo "  Options? (e.g., --mode video --bitrate 2M or leave blank)"
            read -p "  Extra args: " extra
            run_with_watchdog "python server.py $extra"
            ;;
        5)
            python server.py --port 8080 &
            SERVER_PID=$!
            sleep 3
            python tunnel.py start
            kill $SERVER_PID 2>/dev/null
            ;;
        6) python tunnel.py setup 8080; read -p "  Press Enter..." ;;
        7) python tunnel.py temp 8080; read -p "  Press Enter..." ;;
        8)
            if command -v curl &>/dev/null; then
                curl -s http://127.0.0.1:8080/health 2>/dev/null | python3 -m json.tool 2>/dev/null || \
                    echo -e "${RED}  Server not running on port 8080${NC}"
            else
                echo "  Install curl: pkg install curl"
            fi
            read -p "  Press Enter..."
            ;;
        9) bash install.sh; read -p "  Press Enter..." ;;
        0) echo "  Bye!"; exit 0 ;;
        *) echo "  Invalid choice."; sleep 1 ;;
    esac
}

while true; do
    show_menu
done
