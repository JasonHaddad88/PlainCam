# PlainCam Setup Guide

Step-by-step: turn a spare Android phone into a cat camera, then connect to it from another device. For feature details and troubleshooting beyond this walkthrough, see [README.md](README.md).

---

## What you need

- An Android phone (8+) to act as the camera — ideally one you can leave plugged in, pointed at the cat, permanently.
- That phone connected to WiFi.
- A second device (phone/laptop/browser) to view the stream from.

---

## 1. Install apps on the camera phone

All from **F-Droid**, not the Play Store (Termux on Play Store is outdated and broken):

1. [F-Droid](https://f-droid.org/) itself, if not already installed.
2. [Termux](https://f-droid.org/packages/com.termux/)
3. [Termux:API](https://f-droid.org/packages/com.termux.api/) — needed for the camera fallback mode, WiFi reconnect, and wake lock.
4. [Termux:Boot](https://f-droid.org/packages/com.termux.boot/) — needed for auto-start after a reboot/power cut.

Open **Termux:Boot once** after installing it (just open the app, nothing else to do) — Android requires this before it'll allow anything to run at boot.

---

## 2. Get PlainCam onto the phone

In Termux:

```bash
pkg install -y git
git clone https://github.com/JasonHaddad88/PlainCam.git ~/PlainCam
cd ~/PlainCam
```

(No internet on the phone yet, or repo not pushed? Copy the project folder onto the phone's storage another way — e.g. `termux-setup-storage` then copy into `/sdcard/`, then `cp -r /sdcard/PlainCam ~/PlainCam`.)

---

## 3. Install dependencies

```bash
bash install.sh
```

Installs Python, ffmpeg, termux-api, cloudflared, openssh, and grants storage access. Takes a couple of minutes.

---

## 4. Point the camera and do a local test

```bash
bash start.sh
# choose [1] Start (auto-detect mode)
```

It prints the phone's WiFi IP. On the **second device, same WiFi network**, open:

```
http://<phone-ip>:8080
```

You should see the live stream. Adjust the phone's physical position now, while you can see the feed. Press `Ctrl+C` in Termux to stop this test run.

---

## 5. Decide how you'll connect remotely

Two options, both handled by `wifi-watchdog.sh` automatically — set which one via `config.ini`:

```ini
[tunnel]
mode = auto   ; auto | permanent | temp | none
```

- **`auto` (default)** — uses a permanent tunnel if you've set one up, otherwise a temporary one automatically. Good default, skip to step 6.
- **`temp`** — a free Cloudflare Quick Tunnel. No account needed. **The URL changes every time the tunnel restarts** (i.e. every reboot/power cut). See step 7 to get emailed the new URL when that happens.
- **`permanent`** — a stable `https://cam.yourdomain.com` URL that never changes. Requires a Cloudflare account and a domain (a free one works — see [README](README.md#remote-access-internet)). Set it up once:

  ```bash
  python tunnel.py setup 8080
  ```

- **`none`** — local network only, no internet access to the stream.

---

## 6. (Optional) Email alerts — URL changes, low battery, low storage

Useful if you're using a temp tunnel and won't be physically near the phone after a reboot, or if it's not always plugged in.

```bash
python notify.py setup   # enter your email + a Gmail App Password
python notify.py test    # confirm it works
```

Off by default — skip this entirely if you don't need it. Once enabled, this
also covers battery and storage alerts (thresholds in `config.ini` under
`[health]`) automatically — no separate setup. See [README.md](README.md#getting-notified-when-the-temp-tunnel-url-changes) for the Gmail App Password steps.

---

## 7. Install as a boot service

This is what makes it survive a power cut unattended:

```bash
bash start.sh
# choose [6] Install autopilot as boot service (Termux:Boot)
```

This writes `~/.termux/boot/plaincam.sh`, which runs `wifi-watchdog.sh` on every boot. From now on, whenever the phone (re)boots — including after a power cut — it will automatically:

1. Wait for WiFi, retrying/toggling the radio until it connects.
2. Start the camera server.
3. Start the tunnel (per the mode you set in step 5).
4. Keep monitoring — reconnect WiFi if it drops, restart the server or tunnel if either dies.

**Test it before trusting it:** reboot the phone (or just kill its power for a few seconds) and confirm the stream comes back on its own after a minute or two.

---

## Connecting to the camera

### From the same WiFi network

```
http://<phone-ip>:8080
```

Find the IP via `bash start.sh` (shown at the top of the menu) or Android's WiFi settings.

### From anywhere (remote)

- **Permanent tunnel:** always `https://<your-subdomain>.<your-domain>` — bookmark it, done.
- **Temp tunnel:** the URL changes on each reboot. Get the current one via, in order of convenience:
  1. The email notification (if configured in step 6).
  2. `python tunnel.py status` in Termux, or `bash start.sh` → option **10**.
  3. The log: `cat ~/PlainCam/wifi-watchdog.log` or option **11** in `start.sh`.

### Endpoints once connected

| URL | What it shows |
|---|---|
| `/` | Full viewer page (stream, copyable URL, status, Hold-to-Talk if enabled) |
| `/stream` | Raw MJPEG stream (embeddable) |
| `/snapshot` | One still frame |
| `/health` | JSON status — mode, FPS, uptime |

If you enabled auth (`[auth] enabled = true` in `config.ini`), your browser will prompt for the username/password set there.

### Install it as an app

On the viewing device, open `/` in the browser and use "Add to Home Screen" /
"Install app". It's a PWA — launches full-screen, no URL bar. Best done from
a **permanent tunnel** or a static local IP, since installing from a temp
tunnel URL breaks once that URL changes on the next reboot.

### Talk to the cat

The viewer page has a **Hold to Talk** button — press, speak, release. Needs
mic permission, which browsers only grant over HTTPS or `localhost`, so this
works over a tunnel URL but may not over a plain `http://<lan-ip>`.

---

## Quick reference

| Task | Command |
|---|---|
| Interactive menu | `bash start.sh` |
| One-off local stream | `python server.py` |
| Full autopilot (manual run) | `bash wifi-watchdog.sh` |
| Check tunnel/server status | `python tunnel.py status` |
| Watch logs live | `tail -f wifi-watchdog.log` |
| Reinstall/update deps | `bash install.sh` |
