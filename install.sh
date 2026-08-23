#!/data/data/com.termux/files/usr/bin/bash
# PlainCam - Termux Setup Script
set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo ""
echo "  ╔══════════════════════════════════════════╗"
echo "  ║          PlainCam  v2.0                  ║"
echo "  ║     Termux CCTV Streamer                ║"
echo "  ╚══════════════════════════════════════════╝"
echo ""

# Check running in Termux
if [ ! -d "/data/data/com.termux" ] && [ ! -f "$PREFIX/bin/pkg" ]; then
    echo -e "${RED}[!] This script must be run in Termux on Android.${NC}"
    echo "    It installs Termux packages (pkg install)."
    exit 1
fi

echo -e "${GREEN}[1/6]${NC} Updating package lists..."
pkg update -y

echo -e "${GREEN}[2/6]${NC} Installing core dependencies..."
pkg install -y python termux-api openssh ffmpeg

echo -e "${GREEN}[3/6]${NC} Installing cloudflared..."
if ! command -v cloudflared &>/dev/null; then
    if pkg install -y cloudflared 2>/dev/null; then
        echo -e "${GREEN}  ✓${NC} cloudflared installed from repo"
    else
        echo -e "${YELLOW}  Trying GitHub release...${NC}"
        ARCH=$(uname -m)
        case "$ARCH" in
            aarch64) CF_ARCH="arm64" ;;
            armv7l|armv8l) CF_ARCH="arm" ;;
            x86_64) CF_ARCH="amd64" ;;
            i686) CF_ARCH="386" ;;
            *) echo -e "${RED}  Unknown arch: $ARCH${NC}"; exit 1 ;;
        esac
        curl -sL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${CF_ARCH}" \
            -o "$PREFIX/bin/cloudflared"
        chmod +x "$PREFIX/bin/cloudflared"
        echo -e "${GREEN}  ✓${NC} cloudflared installed from GitHub"
    fi
else
    echo -e "${GREEN}  ✓${NC} cloudflared already installed"
fi

echo -e "${GREEN}[4/6]${NC} Checking camera support..."
if command -v ffmpeg &>/dev/null && ffmpeg -hide_banner -devices 2>/dev/null | grep -q android_camera; then
    echo -e "${GREEN}  ✓${NC} ffmpeg android_camera available (video mode)"
elif command -v termux-camera-photo &>/dev/null; then
    echo -e "${YELLOW}  ⚠${NC} termux-camera-photo available (MJPEG fallback mode)"
else
    echo -e "${RED}  [!] No camera source found.${NC}"
    echo "      Install termux-api: pkg install termux-api"
    echo "      Or try reinstalling ffmpeg: pkg reinstall ffmpeg"
fi

echo -e "${GREEN}[5/6]${NC} Granting storage permission..."
termux-setup-storage 2>/dev/null || true

echo -e "${GREEN}[6/6]${NC} Preparing config..."
DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -f "$DIR/config.ini" ]; then
    echo -e "${GREEN}  ✓${NC} config.ini already exists (left untouched)"
elif [ -f "$DIR/config.ini.example" ]; then
    cp "$DIR/config.ini.example" "$DIR/config.ini"
    echo -e "${GREEN}  ✓${NC} Created config.ini from config.ini.example"
else
    echo -e "${YELLOW}  ⚠${NC} No config.ini.example found — server will use built-in defaults"
fi
python3 "$DIR/notify.py" migrate 2>/dev/null || true

echo ""
echo -e "${GREEN}  ✓${NC} Setup complete!"
echo ""
echo "  Quick start:"
echo "    bash start.sh"
echo ""
echo "  Or directly:"
echo "    python server.py --port 8080"
echo ""
echo "  With internet access:"
echo "    python tunnel.py setup    (one-time)"
echo "    python server.py --port 8080 &"
echo "    python tunnel.py start"
echo ""
