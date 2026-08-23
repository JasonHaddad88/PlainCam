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
| **Temp tunnel** | No domain needed — `*.trycloudflare.com`, new URL each restart |
| **Email alerts** | Optional — get emailed when the temp-tunnel URL changes |
| **Battery/storage alerts** | Optional — get emailed if the phone's battery or free storage runs low |
| **Push-to-talk** | Hold a button in the browser, your voice plays through the phone's speaker |
| **Installable web app** | PWA — add the viewer to your home screen like a native app |
| **Auto-recovery** | ffmpeg auto-restarts if it crashes |
| **Watchdog mode** | `start.sh` auto-restarts the server on crash |
| **WiFi watchdog** | Reconnects WiFi + supervises server/tunnel — built for power-cut locations |
| **Web UI** | Stream, copyable URL, stall banner, health/config endpoints |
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

`config.ini` is **gitignored** — the repo ships `config.ini.example`, and
`install.sh` / `start.sh` copy it over on first run. That keeps your auth
password out of git. SMTP credentials aren't in this file at all; see
[email notifications](#getting-notified-when-the-temp-tunnel-url-changes).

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
password =              ; no default — server refuses to start with auth on and this empty

[motion]
enabled = false
threshold = 25
cooldown = 5
interval = 2.0          ; seconds between comparisons; each spawns an ffmpeg
capture_dir = /sdcard/DCIM/PlainCam/motion

[recording]
enabled = false
mode = motion           ; continuous | motion (motion needs [motion] enabled)
segment_duration = 300
output_dir = /sdcard/DCIM/PlainCam/recordings
max_segments = 0        ; 0 = keep everything; else prune oldest
motion_idle_stop = 30   ; stop recording after this long without motion

[audio]
enabled = false
bitrate = 128k

[talk]
enabled = false         ; push-to-talk; keep off unless [auth] is on

[tunnel]
mode = auto             ; auto | permanent | temp | none

[health]
battery_threshold = 15
storage_threshold_mb = 500
storage_path = /sdcard/DCIM/PlainCam
```

See [`config.ini.example`](config.ini.example) for the annotated version.

### Endpoints

| Endpoint | Description |
|---|---|
| `/` | HTML viewer with stream, copyable URL, navigation |
| `/stream` | MJPEG stream (embed in apps, img tags) |
| `/snapshot` | Single JPEG frame |
| `/health` | JSON status (mode, FPS, frames, motion count, uptime) |
| `/config` | JSON config (passwords masked) |
| `/motion` | Motion event count |
| `/hls/stream.m3u8` | HLS playlist (video mode) |
| `/hls/seg_*.ts` | HLS segments |
| `/talk` (POST) | Push-to-talk — upload a short audio clip, plays on the phone |
| `/manifest.json`, `/sw.js`, `/icon.svg` | PWA install assets |

## Installable Web App (PWA)

Open the viewer (`http://<phone-ip>:8080` or your tunnel URL) in Chrome/Edge/Safari
on your **viewing** device, then use the browser's "Add to Home Screen" /
"Install app" option. It launches full-screen without browser chrome, like a
native app — no more digging up the URL each time.

One caveat: the installed shortcut points at whatever URL you installed it
from. If you're using a **temp tunnel**, that URL changes on every reboot, so
the installed icon would go stale — install from a **permanent tunnel** URL
or your local network IP (if it's static) for something that stays working
long-term.

## Push-to-Talk

The viewer page has a **Hold to Talk** button. Press and hold, speak, release
— your voice is recorded in the browser (max 15s), uploaded, and played
through the phone's speaker via `termux-media-player` (installed as part of
`termux-api`). Good for telling the cat to get off the counter; not a live
call — each press is a short one-way voice clip, not continuous duplex audio.

**Off by default** — set `[talk] enabled = true` in `config.ini` to show the
button. It's opt-in because anyone who can open the URL can play audio in your
home through the phone's speaker; enable `[auth]` alongside it unless the URL
itself is your only secret. The server prints a warning if you turn talk on
without auth.

Beyond that, no setup needed past `termux-api` (already required by
`install.sh`). If the button says the mic isn't supported, your browser or
connection doesn't allow microphone access — mic access requires HTTPS (or
`localhost`), so this works over a tunnel URL or `http://localhost:8080` on
the phone itself, but may be blocked over a plain `http://<lan-ip>:8080` URL
depending on the browser.

## Battery & Storage Alerts

Same `notify.py` email setup as the temp-tunnel URL alerts (see below) also
covers:

- **Low battery** — alerts once when charge drops below `[health]
  battery_threshold` (default 15%) while not charging, and again next time it
  drops low after recovering.
- **Low storage** — alerts once when free space at `[health] storage_path`
  (default `/sdcard/DCIM/PlainCam`) drops below `[health]
  storage_threshold_mb` (default 500MB).

Checked automatically every 15 minutes by `wifi-watchdog.sh`, or on demand:

```bash
python healthcheck.py
```

Requires email to be set up (`python notify.py setup`, see below) — the checks
always run and print locally, but only email if notifications are configured.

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

### Getting notified when the temp-tunnel URL changes

A temp tunnel gets a brand new URL every time it (re)starts — normally only
at boot or if it crashes, not during ordinary operation. If you don't want a
Cloudflare account/domain, you can still get emailed the new URL whenever it
changes, so you're not stuck guessing after a reboot:

```bash
python notify.py setup   # interactive: SMTP user/app-password/recipient
python notify.py test    # send yourself a test email
```

Off by default. For Gmail, enable 2-Step Verification and create an
[App Password](https://myaccount.google.com/apppasswords) — regular account
passwords won't work over SMTP.

**Where the password lives:** `~/.config/plaincam/notify.ini` (mode 600),
*outside* the repo — never in `config.ini`, which is git-tracked history
waiting to happen. To avoid storing it at all, leave it blank during setup and
export `PLAINCAM_SMTP_PASSWORD` instead (e.g. from the boot script).

If you set this up before v2.1, run `python notify.py migrate` (or just
`install.sh`) to move the old `[notify]` block out of `config.ini`. If that
file was ever pushed, **rotate the app password** — git history keeps it.

## Unattended Operation / Power-Cut Recovery

If the phone lives somewhere with unreliable power, use **`wifi-watchdog.sh`**
instead of running `server.py`/`tunnel.py` directly. It's a supervisor that:

- Waits for WiFi at startup (retrying and toggling the radio until it connects) —
  important because after a power cut the phone and router may both be
  rebooting, and the router is often slower to come back up.
- Continuously checks connectivity and force-reconnects (WiFi radio off/on,
  which triggers Android to rejoin the saved network) if the WiFi link drops.
  It distinguishes *WiFi down* from *internet down*: if the phone is still
  associated but the ISP is out, it leaves the radio alone (cycling it would
  needlessly kill LAN access too) and only tries a reconnect after a long
  outage.
- Grabs a `termux-wake-lock` so Android's Doze/battery-saver doesn't kill the
  WiFi radio or suspend the process in the background.
- Starts a tunnel automatically per `[tunnel] mode` in `config.ini`: `auto`
  (default — permanent if configured, else a temp tunnel if `cloudflared` is
  installed, else none), `permanent`, `temp`, or `none`.
- Keeps `server.py` and the tunnel running — restarting either if it dies
  (which, for a temp tunnel, means a new URL — emailed to you if notifications
  are configured).
- **Verifies frames are actually flowing**, not just that the process is
  alive. It polls `/health`; if the camera stalls (ffmpeg wedged, camera
  handle lost) the stream would otherwise keep serving one frozen frame
  forever, so the server gets restarted.

```bash
bash wifi-watchdog.sh                       # defaults
bash wifi-watchdog.sh --mode mjpeg --port 8080  # extra args pass through to server.py
```

Logs go to `wifi-watchdog.log` (plus `server.log` / `tunnel.log` for the
processes it manages). From `start.sh`, option **5** runs this interactively,
and option **11** tails the log.

### Auto-start on Phone Boot

1. Install **[Termux:Boot](https://f-droid.org/packages/com.termux.boot/)** from F-Droid and open it once (Android requires this before it's allowed to run anything at boot).
2. Install **[Termux:API](https://f-droid.org/packages/com.termux.api/)** too — the watchdog needs it to toggle WiFi and hold a wake lock.
3. From `start.sh`, pick option **6 — "Install autopilot as boot service"**. It writes:

```bash
~/.termux/boot/plaincam.sh
```

containing:

```bash
#!/data/data/com.termux/files/usr/bin/bash
cd /path/to/PlainCam
bash wifi-watchdog.sh >> /path/to/PlainCam/boot.log 2>&1
```

4. Reboot (or simulate a power cut) — the watchdog waits for WiFi, then starts
   the camera server and a tunnel (temp, by default, if `cloudflared` is
   installed — see `[tunnel] mode` above). Any later WiFi drop or crash is
   recovered automatically without you touching the phone.

You can do this by hand instead of via the menu if you prefer — same script, same idea.

## Motion Detection

When enabled (`--motion` or `config.ini`), the server compares consecutive frames using ffmpeg's PSNR filter. When PSNR drops below the threshold (default 25), a snapshot is saved to the capture directory.

Each comparison spawns an ffmpeg process, so `interval` (default **2.0s**)
directly controls battery drain and heat on a phone that holds a wake lock
around the clock. Lower it only if you genuinely need sub-2s detection.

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

From `start.sh`, option 4 runs the server with auto-restart. If the server crashes for any reason, it restarts after 3 seconds. It does **not** handle WiFi drops — for that, use [`wifi-watchdog.sh`](#unattended-operation--power-cut-recovery) instead.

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
| WiFi doesn't reconnect after power cut | Install/open Termux:API app, grant location permission it requests (required for WiFi scan info on Android) |
| Watchdog can't toggle WiFi | Some Android versions restrict apps from toggling WiFi programmatically (Android 10+) — the watchdog still detects the drop and keeps retrying/restarting services, but you may need to check "Allow this app to control WiFi" or similar in system settings, or rely on the router recovering on its own after a power cut |
| "Hold to Talk" button greyed out / mic denied | Mic access needs HTTPS or `localhost` — use a tunnel URL, not a plain `http://<lan-ip>` |
| Talk clip doesn't play on the phone | `pkg install termux-api` if missing; check `server.log` for the `/talk` request/error |
| No battery/storage emails | Check `[notify] enabled = true` in `config.ini`, then `python notify.py test` |

## Files

| File | Purpose |
|---|---|
| `server.py` | Main streamer — H.264 HLS or MJPEG |
| `tunnel.py` | Cloudflare tunnel manager |
| `notify.py` | Optional email alerts (e.g. new temp-tunnel URL, low battery/storage) |
| `healthcheck.py` | Battery/storage checks, emails via notify.py when low |
| `wifi-watchdog.sh` | WiFi reconnect + process supervisor for unattended/power-cut resilience |
| `start.sh` | Interactive launcher with watchdog |
| `install.sh` | Termux dependency installer |
| `config.ini.example` | Template for `config.ini` (which is gitignored) |
