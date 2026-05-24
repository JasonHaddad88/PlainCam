# PlainCam

Turn your Android phone into a CCTV camera using Termux.  
Streams real H.264 video (or MJPEG) to any browser — accessible from anywhere via Cloudflare tunnel.

## Quick Start

```bash
bash install.sh        # one-time setup
bash start.sh          # interactive menu
# Or just:
python server.py       # auto-detect, stream on port 8080
```

Open `http://<phone-ip>:8080` in any browser on the same network.

---

## Features

| Feature | Description |
|---|---|
| **H.264 video** | Hardware-encoded via `h264_mediacodec` → HLS → browser (hls.js) |
| **MJPEG fallback** | ffmpeg pipe or termux-camera-photo for universal compatibility |
| **Audio** | Optional AAC audio in HLS stream |
| **Authentication** | Basic HTTP auth to protect your stream |
| **Motion detection** | Frame comparison via ffmpeg PSNR, saves snapshots on motion |
| **Recording** | Continuous or motion-triggered recording to storage |
| **Permanent tunnel** | Cloudflare tunnel = `https://cam.yourdomain.com` from anywhere |
| **Auto-recovery** | ffmpeg auto-restarts if it crashes |
| **Watchdog mode** | `start.sh` auto-restarts the server on crash |
| **Web UI** | QR code, stream info, health/config endpoints |
| **Config file** | All settings in `config.ini`, CLI flags override |

## Requirements

| Item | Notes |
|---|---|
| Android phone | Any Android 8+ |
| [Termux](https://f-droid.org/packages/com.termux/) | From F-Droid **(not Play Store)** |
| [Termux:API](https://f-droid.org/packages/com.termux.api/) | From F-Droid (for `--mode mjpeg` fallback) |

---

## Setup

```bash
bash install.sh
```

Installs: Python, ffmpeg, termux-api, cloudflared, openssh.  
Grants storage access.

## Usage

### Interactive menu

```bash
bash start.sh
```

Menu includes: start (auto/video/mjpeg), watchdog mode, tunnel management, health check.

### Direct CLI

```bash
python server.py
```

| Flag | Default | Description |
|---|---|---|
| `--port` | 8080 | HTTP port |
| `--camera` | 0 | `0` = back, `1` = front |
| `--fps` | 30 | Target FPS |
| `--mode` | auto | `auto`, `video`, or `mjpeg` |
| `--bitrate` | 1M | H.264 bitrate: `500K`, `1M`, `2M` |
| `--resolution` | 1920x1080 | Video resolution |
| `--auth` | — | Enable basic auth |
| `--motion` | — | Enable motion detection |
| `--record` | — | Enable recording |
| `--config` | config.ini | Config file path |

### Configuration file (`config.ini`)

All settings can be set in `config.ini`. CLI flags override config values.

```ini
[server]
port = 8080
camera_id = 0
mode = auto
fps = 30
bitrate = 1M
resolution = 1920x1080

[auth]
enabled = false
username = admin
password = plaincam

[motion]
enabled = false
threshold = 25
cooldown = 5
capture_dir = /sdcard/DCIM/PlainCam/motion

[recording]
enabled = false
mode = motion
segment_duration = 300
output_dir = /sdcard/DCIM/PlainCam/recordings

[audio]
enabled = false
bitrate = 128k
```

### Endpoints

| Endpoint | Description |
|---|---|
| `/` | HTML viewer with QR code, stream info, navigation |
| `/stream` | MJPEG stream (embed in apps, img tags) |
| `/snapshot` | Single JPEG frame |
| `/health` | JSON status (mode, FPS, frames, motion count, uptime) |
| `/config` | JSON config (passwords masked) |
| `/motion` | Motion event count |
| `/hls/stream.m3u8` | HLS playlist (video mode) |
| `/hls/seg_*.ts` | HLS segments |

## Remote Access (Internet)

### Permanent tunnel (requires a domain in Cloudflare)

```bash
python tunnel.py setup 8080    # one-time wizard
python server.py --port 8080 & # start server
python tunnel.py start          # start tunnel
```

Live at `https://<subdomain>.<your-domain>.com/`

No domain? Get a free one at [Freeddns](https://freedns.afraid.org/) or [Eu.org](https://nic.eu.org/).

### Temporary tunnel (no domain)

```bash
python tunnel.py temp 8080
```

Gives a `*.trycloudflare.com` URL. Changes each restart.

### Tunnel commands

```bash
python tunnel.py setup [port]   # One-time: login, create tunnel, DNS record
python tunnel.py start          # Start configured tunnel
python tunnel.py status         # Show tunnel + server status
python tunnel.py temp [port]    # Temporary trycloudflare tunnel
```

## Auto-start on Phone Boot

1. Install **[Termux:Boot](https://f-droid.org/packages/com.termux.boot/)** from F-Droid
2. Create boot script:

```bash
mkdir -p ~/.termux/boot/
cat > ~/.termux/boot/plaincam.sh << 'EOF'
#!/data/data/com.termux/files/usr/bin/bash
cd /path/to/PlainCam
python server.py --port 8080 &
python tunnel.py start &
EOF
chmod +x ~/.termux/boot/plaincam.sh
```

3. Reboot — camera + tunnel start automatically.

## Motion Detection

When enabled (`--motion` or `config.ini`), the server compares consecutive frames using ffmpeg's PSNR filter. When PSNR drops below the threshold (default 25), a snapshot is saved to the capture directory.

```
motion.enabled = true    # Enable
motion.threshold = 25     # Lower = more sensitive (15-35 typical)
motion.cooldown = 5       # Seconds between triggers
motion.capture_dir = ...  # Where motion snapshots are saved
```

## Recording

Record video continuously or only on motion:

```
recording.enabled = true
recording.mode = motion       # or "continuous"
recording.segment_duration = 300  # 5 min per file
recording.output_dir = ...
```

## Watchdog Mode

From `start.sh`, option 4 runs the server with auto-restart. If the server crashes for any reason, it restarts after 3 seconds.

```bash
bash start.sh
# Select option 4
```

Or manually:

```bash
while true; do python server.py; sleep 3; done
```

## Troubleshooting

| Problem | Fix |
|---|---|
| `ffmpeg android_camera not available` | `pkg install ffmpeg` or use `--mode mjpeg` |
| `termux-camera-photo: not found` | `pkg install termux-api` |
| `HLS failed to start` | Try `--mode mjpeg`. Close other camera apps. |
| `Permission denied` | `termux-setup-storage` |
| Camera doesn't switch | Use `--camera 1` or `camera_id = 1` in config |
| High latency | Lower `--bitrate` or `--fps` |
| Tunnel fails | `cloudflared tunnel login` manually |
| `Address already in use` | Change `--port` |
| Motion detection too sensitive | Increase `threshold` (25→35) |
| Motion detection too insensitive | Decrease `threshold` (25→15) |
| No motion snapshots saved | Check `capture_dir` exists and has write permission |

## Files

| File | Purpose |
|---|---|
| `server.py` | Main streamer — H.264 HLS or MJPEG |
| `tunnel.py` | Cloudflare tunnel manager |
| `start.sh` | Interactive launcher with watchdog |
| `install.sh` | Termux dependency installer |
| `config.ini` | All settings |
