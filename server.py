#!/usr/bin/env python3
"""
PlainCam - Termux CCTV Streamer
  --mode video : Real H.264 video via ffmpeg + HLS (smooth 30fps)
  --mode mjpeg : MJPEG stream via ffmpeg pipe or termux-camera-photo fallback
Features: config, auth, motion detection, recording, audio, PWA, push-to-talk
"""

import os, sys, time, json, re, shutil, subprocess, argparse, threading, socket
import tempfile, configparser, base64, hmac
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse
from socketserver import ThreadingMixIn

HERE = Path(__file__).parent
# Termux has no /tmp — always resolve the real temp dir (TMPDIR/$PREFIX/tmp).
TMP_ROOT = Path(tempfile.gettempdir())
HLS_DIR = TMP_ROOT / 'plaincam_hls'
TALK_DIR = TMP_ROOT / 'plaincam_talk'
MAX_TALK_BYTES = 5 * 1024 * 1024  # generous for a <=15s voice clip

# A frame older than this means the camera pipeline is stalled, not just slow.
STALE_FRAME_SECONDS = 15
HLS_JS_URL = 'https://cdn.jsdelivr.net/npm/hls.js@1.5.17/dist/hls.min.js'


# ── PWA assets ──

ICON_SVG = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192">
<rect width="192" height="192" rx="32" fill="#111111"/>
<rect x="66" y="46" width="60" height="20" rx="6" fill="#4fc3f7"/>
<circle cx="96" cy="102" r="46" fill="#4fc3f7"/>
<circle cx="96" cy="102" r="28" fill="#111111"/>
</svg>'''

MANIFEST_JSON = json.dumps({
    'name': 'PlainCam',
    'short_name': 'PlainCam',
    'start_url': '/',
    'display': 'standalone',
    'background_color': '#111111',
    'theme_color': '#111111',
    'icons': [{'src': '/icon.svg', 'sizes': 'any', 'type': 'image/svg+xml', 'purpose': 'any maskable'}],
})

# Cache the app shell (including hls.js) so the PWA still opens without
# internet. Live endpoints are never intercepted.
SERVICE_WORKER_JS = '''const CACHE = "plaincam-v2";
const SHELL = ["/", "/manifest.json", "/icon.svg", "%s"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => Promise.all(
    SHELL.map((u) => c.add(new Request(u, {mode: u.startsWith("http") ? "no-cors" : "same-origin"})).catch(() => {}))
  )));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(
    keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))
  )).then(() => self.clients.claim()));
});

const LIVE_PATHS = new Set(["/stream", "/snapshot", "/health", "/config", "/motion", "/talk"]);

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET") return;
  if (url.origin === self.location.origin &&
      (LIVE_PATHS.has(url.pathname) || url.pathname.startsWith("/hls/"))) {
    return; // never intercept live data
  }
  if (url.pathname === "/") {
    // Network-first for the page itself so config changes show up.
    e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
    return;
  }
  e.respondWith(caches.match(e.request).then((cached) => cached || fetch(e.request)));
});''' % HLS_JS_URL

PWA_HEAD = ('<link rel="manifest" href="/manifest.json">\n'
            '<meta name="theme-color" content="#111111">\n'
            '<link rel="icon" href="/icon.svg" type="image/svg+xml">\n'
            '<link rel="apple-touch-icon" href="/icon.svg">\n'
            '<script>if("serviceWorker" in navigator){navigator.serviceWorker.register("/sw.js");}</script>')


# ── Shared UI ──

BASE_CSS = '''*{margin:0;padding:0;box-sizing:border-box}
body{background:#111;color:#fff;font-family:-apple-system,sans-serif;display:flex;flex-direction:column;align-items:center;min-height:100vh;padding:12px}
video,img.live{width:100%;max-width:800px;border-radius:8px;background:#000}
.info{display:flex;flex-wrap:wrap;gap:12px;justify-content:center;margin:12px 0;font-size:13px;color:#aaa}
.info span{background:#222;padding:4px 10px;border-radius:4px}
.urlbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;justify-content:center;margin:4px 0 12px;max-width:100%}
.urlbar code{color:#4fc3f7;font-size:13px;word-break:break-all;background:#222;padding:6px 10px;border-radius:4px}
.urlbar button{background:#4fc3f7;color:#111;border:none;border-radius:4px;padding:6px 12px;font-size:12px;font-weight:600;cursor:pointer}
a{color:#4fc3f7}
.tools{display:flex;gap:8px;flex-wrap:wrap;justify-content:center;font-size:12px}
.tools a{background:#222;padding:4px 10px;border-radius:4px;text-decoration:none}
.tools a:hover{background:#333}
.stale{display:none;background:#f44336;color:#fff;padding:8px 14px;border-radius:6px;font-size:13px;margin:8px 0}
.talk-btn{margin-top:4px;padding:14px 28px;border-radius:999px;border:none;background:#4fc3f7;color:#111;font-size:15px;font-weight:600;cursor:pointer;user-select:none;touch-action:none}
.talk-btn.active{background:#f44336;color:#fff}
.talk-status{font-size:12px;color:#aaa;min-height:16px;margin-top:4px}'''

TALK_HTML = ('<button id="talk" class="talk-btn">\U0001F3A4 Hold to Talk</button>\n'
             '<div id="talkStatus" class="talk-status"></div>')

TALK_SCRIPT = '''(function(){
  var btn = document.getElementById("talk");
  var status = document.getElementById("talkStatus");
  if (!btn) return;
  if (!navigator.mediaDevices || !window.MediaRecorder) {
    btn.disabled = true;
    status.textContent = "Mic needs HTTPS (or localhost) and a modern browser";
    return;
  }
  var recorder, chunks, stream, maxTimer;

  function start(e) {
    e.preventDefault();
    if (recorder && recorder.state === "recording") return;
    navigator.mediaDevices.getUserMedia({audio: true}).then(function(s) {
      stream = s;
      chunks = [];
      recorder = new MediaRecorder(stream);
      recorder.ondataavailable = function(ev) { chunks.push(ev.data); };
      recorder.onstop = send;
      recorder.start();
      btn.classList.add("active");
      status.textContent = "Recording...";
      maxTimer = setTimeout(stop, 15000);
    }).catch(function() {
      status.textContent = "Mic access denied";
    });
  }

  function stop() {
    clearTimeout(maxTimer);
    if (recorder && recorder.state !== "inactive") recorder.stop();
    if (stream) stream.getTracks().forEach(function(t){ t.stop(); });
    btn.classList.remove("active");
  }

  function send() {
    if (!chunks.length) return;
    status.textContent = "Sending...";
    var blob = new Blob(chunks, {type: recorder.mimeType || "audio/webm"});
    fetch("/talk", {method: "POST", headers: {"Content-Type": blob.type}, body: blob})
      .then(function(r) { return r.json().then(function(d){ return {ok: r.ok, d: d}; }); })
      .then(function(res) { status.textContent = res.ok ? "Sent" : ("Error: " + (res.d.error || "")); })
      .catch(function() { status.textContent = "Failed to send"; });
    setTimeout(function(){ status.textContent = ""; }, 3000);
  }

  btn.addEventListener("mousedown", start);
  btn.addEventListener("touchstart", start);
  btn.addEventListener("mouseup", stop);
  btn.addEventListener("touchend", stop);
  btn.addEventListener("mouseleave", function(){ if (recorder && recorder.state === "recording") stop(); });
})();'''

# Surfaces a stalled camera in the UI instead of showing a frozen frame silently.
HEALTH_SCRIPT = '''(function(){
  var banner = document.getElementById("stale");
  if (!banner) return;
  function poll(){
    fetch("/health").then(function(r){ return r.json(); }).then(function(h){
      if (h.stale) {
        banner.style.display = "block";
        banner.textContent = "\\u26A0 Camera stalled \\u2014 last frame " +
          (h.last_frame_age === null ? "never" : Math.round(h.last_frame_age) + "s ago");
      } else {
        banner.style.display = "none";
      }
    }).catch(function(){});
  }
  poll();
  setInterval(poll, 10000);
})();'''

COPY_SCRIPT = '''(function(){
  var b = document.getElementById("copy");
  if (!b) return;
  b.addEventListener("click", function(){
    var url = document.getElementById("url").textContent;
    var done = function(){ b.textContent = "Copied"; setTimeout(function(){ b.textContent = "Copy"; }, 1500); };
    if (navigator.clipboard) { navigator.clipboard.writeText(url).then(done, done); }
    else { done(); }
  });
})();'''


# ── Config ──

def load_config(path=None):
    cfg = configparser.ConfigParser()
    cfg.read_dict({
        'server': {'port': '8080', 'camera_id': '0', 'mode': 'auto',
                   'fps': '30', 'bitrate': '1M', 'resolution': '1920x1080'},
        'auth': {'enabled': 'false', 'username': 'admin', 'password': ''},
        'motion': {'enabled': 'false', 'threshold': '25', 'cooldown': '5',
                   'interval': '2.0',
                   'capture_dir': '/sdcard/DCIM/PlainCam/motion'},
        'recording': {'enabled': 'false', 'mode': 'motion',
                      'segment_duration': '300', 'output_dir': '/sdcard/DCIM/PlainCam/recordings',
                      'max_segments': '0', 'motion_idle_stop': '30'},
        'audio': {'enabled': 'false', 'bitrate': '128k'},
        'talk': {'enabled': 'false'},
    })
    if path and Path(path).exists():
        cfg.read(path)
    return cfg


# ── Camera detection ──

def ffmpeg_has_camera():
    if not shutil.which('ffmpeg'):
        return False
    try:
        r = subprocess.run(['ffmpeg', '-hide_banner', '-devices'],
                           capture_output=True, text=True, timeout=10)
        return 'android_camera' in r.stdout
    except Exception:
        return False


def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(('10.254.254.254', 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return '127.0.0.1'


# ── MJPEG via ffmpeg pipe ──

class MJPEGCapture:
    """Reads MJPEG from ffmpeg. Self-heals: if ffmpeg dies the supervisor
    respawns it, so a crashed camera doesn't leave a frozen frame served
    forever."""

    def __init__(self, camera_id=0, fps=15, quality=3, resolution='1920x1080'):
        self.camera_id = camera_id
        self.fps = fps
        self.quality = quality
        self.resolution = resolution
        self.process = None
        self.running = False
        self._frame = None
        self._frame_ts = None
        self._lock = threading.Lock()
        self._thread = None
        self.frame_count = 0
        self.fps_actual = 0
        self.restarts = 0
        self._fps_t0 = time.time()
        self._restart_delay = 1

    def _reader(self, process):
        buf = bytearray()
        while self.running:
            try:
                chunk = process.stdout.read(65536)
            except Exception:
                break
            if not chunk:
                break
            buf.extend(chunk)
            while True:
                start = buf.find(b'\xff\xd8')
                if start < 0:
                    if len(buf) > 10**7:
                        buf.clear()
                    break
                end = buf.find(b'\xff\xd9', start + 2)
                if end < 0:
                    break
                jpeg = bytes(buf[start:end + 2])
                del buf[:end + 2]
                if len(jpeg) > 1000:
                    with self._lock:
                        self._frame = jpeg
                        self._frame_ts = time.time()
                    self.frame_count += 1
                    if self.frame_count % 30 == 0:
                        now = time.time()
                        dt = now - self._fps_t0
                        self.fps_actual = 30 / dt if dt > 0 else 0
                        self._fps_t0 = now

    def start(self):
        self.running = True
        self._spawn()
        threading.Thread(target=self._supervise, daemon=True).start()

    def _spawn(self):
        cmd = [
            'ffmpeg', '-f', 'android_camera',
            '-i', f'{self.camera_id}:0',
            '-vcodec', 'mjpeg', '-q:v', str(self.quality),
            '-r', str(self.fps), '-an',
            '-video_size', self.resolution,
            '-f', 'image2pipe', '-'
        ]
        self.process = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._started_at = time.time()
        self._thread = threading.Thread(target=self._reader, args=(self.process,), daemon=True)
        self._thread.start()

    def _supervise(self):
        while self.running:
            time.sleep(1)
            proc = self.process
            if proc is None or proc.poll() is None:
                continue
            if not self.running:
                break
            # Ran fine for a while before dying — reset the backoff.
            if time.time() - self._started_at > 60:
                self._restart_delay = 1
            print(f'[!] MJPEG ffmpeg exited (code {proc.poll()}), '
                  f'restarting in {self._restart_delay}s...')
            time.sleep(self._restart_delay)
            self._restart_delay = min(self._restart_delay * 2, 30)
            if self.running:
                self.restarts += 1
                try:
                    self._spawn()
                except Exception as e:
                    print(f'[!] MJPEG respawn failed: {e}')

    def stop(self):
        self.running = False
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()

    def get_frame(self):
        with self._lock:
            return self._frame

    def frame_age(self):
        with self._lock:
            return None if self._frame_ts is None else time.time() - self._frame_ts


# ── Fallback MJPEG (termux-camera-photo) ──

class PhotoMJPEGCapture:
    def __init__(self, camera_id=0, fps=8):
        self.camera_id = camera_id
        self.interval = 1.0 / fps
        self.fps = fps
        self.running = False
        self._frame = None
        self._frame_ts = None
        self._lock = threading.Lock()
        self._thread = None
        self.frame_count = 0
        self.fps_actual = 0
        self.restarts = 0
        self._fps_t0 = time.time()

    def _capture_loop(self):
        while self.running:
            t0 = time.time()
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as f:
                    tmp = f.name
                subprocess.run(
                    ['termux-camera-photo', '-c', str(self.camera_id), tmp],
                    capture_output=True, timeout=10)
                with open(tmp, 'rb') as f:
                    data = f.read()
                if data:
                    with self._lock:
                        self._frame = data
                        self._frame_ts = time.time()
                    self.frame_count += 1
                    if self.frame_count % 10 == 0:
                        now = time.time()
                        dt = now - self._fps_t0
                        self.fps_actual = 10 / dt if dt > 0 else 0
                        self._fps_t0 = now
            except Exception:
                pass
            finally:
                if tmp:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            elapsed = time.time() - t0
            if elapsed < self.interval:
                time.sleep(self.interval - elapsed)

    def start(self):
        self.running = True
        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()

    def stop(self):
        self.running = False

    def get_frame(self):
        with self._lock:
            return self._frame

    def frame_age(self):
        with self._lock:
            return None if self._frame_ts is None else time.time() - self._frame_ts


# ── HLS Video mode (ffmpeg → h264_mediacodec → HLS) ──

class HLSVideoCapture:
    def __init__(self, camera_id=0, hls_dir=HLS_DIR, bitrate='1M', fps=30,
                 resolution='1920x1080', audio=False, audio_bitrate='128k'):
        self.camera_id = camera_id
        self.hls_dir = Path(hls_dir)
        self.hls_dir.mkdir(parents=True, exist_ok=True)
        self.bitrate = bitrate
        self.fps = fps
        self.resolution = resolution
        self.audio = audio
        self.audio_bitrate = audio_bitrate
        self.process = None
        self.running = False
        self.restarts = 0
        self._restart_delay = 1
        self._started_at = 0
        self._monitor_thread = None

    def start(self):
        self.running = True
        self._spawn()
        # Exactly one monitor for the lifetime of the object. Starting it from
        # _spawn() would leave the previous monitor running too, doubling the
        # thread (and ffmpeg) count on every crash.
        self._monitor_thread = threading.Thread(target=self._monitor, daemon=True)
        self._monitor_thread.start()

    def _spawn(self):
        for f in self.hls_dir.glob('*'):
            try:
                f.unlink()
            except OSError:
                pass
        playlist = self.hls_dir / 'stream.m3u8'
        cmd = [
            'ffmpeg', '-f', 'android_camera',
            '-i', f'{self.camera_id}:0',
            '-video_size', self.resolution,
            '-c:v', 'h264_mediacodec',
            '-b:v', self.bitrate,
            '-r', str(self.fps),
        ]
        if self.audio:
            cmd += ['-c:a', 'aac', '-b:a', self.audio_bitrate, '-ac', '1', '-ar', '44100']
        else:
            cmd += ['-an']
        cmd += [
            '-f', 'hls',
            '-hls_time', '2',
            '-hls_list_size', '5',
            '-hls_flags', 'delete_segments+append_list',
            '-hls_segment_filename', str(self.hls_dir / 'seg_%03d.ts'),
            '-y',
            str(playlist)
        ]
        self.process = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._started_at = time.time()

    def _monitor(self):
        while self.running:
            time.sleep(1)
            proc = self.process
            if proc is None or proc.poll() is None:
                continue
            if not self.running:
                break
            if time.time() - self._started_at > 60:
                self._restart_delay = 1
            print(f'[!] ffmpeg exited (code {proc.poll()}), '
                  f'restarting in {self._restart_delay}s...')
            time.sleep(self._restart_delay)
            self._restart_delay = min(self._restart_delay * 2, 30)
            if self.running:
                self.restarts += 1
                try:
                    self._spawn()
                except Exception as e:
                    print(f'[!] HLS respawn failed: {e}')

    def stop(self):
        self.running = False
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()

    def has_playlist(self):
        p = self.hls_dir / 'stream.m3u8'
        return p.exists() and p.stat().st_size > 0

    def playlist_path(self):
        return self.hls_dir / 'stream.m3u8'


class HLSFrameExtractor:
    """Pulls JPEGs out of the newest HLS segment.

    Android will not usually hand the camera to two processes at once, so in
    video mode we must not open android_camera a second time just to service
    /snapshot. Decoding the segment ffmpeg already wrote costs no camera
    handle, at the price of a couple of seconds of latency.
    """

    def __init__(self, hls_dir=HLS_DIR, cache_seconds=1.0):
        self.hls_dir = Path(hls_dir)
        self.cache_seconds = cache_seconds
        self.fps = 1
        self.frame_count = 0
        self.fps_actual = 0
        self.restarts = 0
        self.running = True
        self._frame = None
        self._frame_ts = None
        self._extracted_at = 0
        self._lock = threading.Lock()

    def _newest_segment(self):
        segs = sorted(self.hls_dir.glob('seg_*.ts'), key=lambda p: p.stat().st_mtime)
        # The newest file is still being written; the one before it is complete.
        if len(segs) >= 2:
            return segs[-2]
        return segs[-1] if segs else None

    def _extract(self):
        seg = self._newest_segment()
        if seg is None:
            return None
        try:
            r = subprocess.run(
                ['ffmpeg', '-loglevel', 'quiet', '-i', str(seg),
                 '-frames:v', '1', '-q:v', '3', '-f', 'mjpeg', '-'],
                capture_output=True, timeout=15)
            return r.stdout if r.stdout else None
        except Exception:
            return None

    def get_frame(self):
        now = time.time()
        with self._lock:
            fresh = self._frame is not None and now - self._extracted_at < self.cache_seconds
            if fresh:
                return self._frame
        jpeg = self._extract()
        with self._lock:
            self._extracted_at = time.time()
            if jpeg:
                self._frame = jpeg
                self._frame_ts = self._extracted_at
                self.frame_count += 1
            return self._frame

    def frame_age(self):
        with self._lock:
            return None if self._frame_ts is None else time.time() - self._frame_ts

    def stop(self):
        self.running = False


# ── Motion Detection ──

class MotionDetector:
    """Frame-difference motion detection via ffmpeg's PSNR filter.

    Each comparison costs an ffmpeg process, so `interval` (default 2s)
    matters a lot for battery and heat on a phone that is holding a wake
    lock 24/7. Do not drop it back to sub-second without a reason.
    """

    def __init__(self, threshold=25, cooldown=5, capture_dir=None, interval=2.0):
        self.threshold = threshold
        self.cooldown = cooldown
        self.interval = interval
        self.capture_dir = Path(capture_dir) if capture_dir else None
        self._prev = TMP_ROOT / 'plaincam_motion_prev.jpg'
        self._cur = TMP_ROOT / 'plaincam_motion_cur.jpg'
        self._have_prev = False
        self._last_trigger = 0
        self._lock = threading.Lock()
        self.motion_count = 0
        self.error_count = 0
        self.last_error = None
        self.on_motion = None

    def analyze(self, jpeg_bytes):
        now = time.time()
        if now - self._last_trigger < self.cooldown:
            return False
        try:
            self._cur.write_bytes(jpeg_bytes)
        except OSError as e:
            self._note_error(e)
            return False

        if not self._have_prev:
            try:
                shutil.copyfile(self._cur, self._prev)
                self._have_prev = True
            except OSError as e:
                self._note_error(e)
            return False

        triggered = False
        try:
            r = subprocess.run(
                ['ffmpeg', '-i', str(self._cur), '-i', str(self._prev),
                 '-filter_complex', '[0][1]psnr=stats_file=-',
                 '-f', 'null', '-'],
                capture_output=True, text=True, timeout=20)
            m = re.search(r'average:([\d.]+)', r.stderr) or \
                re.search(r'PSNR y:\s*([\d.]+)', r.stderr)
            if m:
                psnr = float(m.group(1))
                if psnr < self.threshold:
                    with self._lock:
                        self._last_trigger = now
                        self.motion_count += 1
                    triggered = True
                    if self.capture_dir:
                        self.capture_dir.mkdir(parents=True, exist_ok=True)
                        ts = time.strftime('%Y%m%d_%H%M%S')
                        shutil.copyfile(self._cur, self.capture_dir / f'motion_{ts}.jpg')
        except Exception as e:
            self._note_error(e)

        try:
            shutil.copyfile(self._cur, self._prev)
        except OSError as e:
            self._note_error(e)

        if triggered and self.on_motion:
            try:
                self.on_motion()
            except Exception as e:
                self._note_error(e)
        return triggered

    def _note_error(self, exc):
        with self._lock:
            self.error_count += 1
            self.last_error = str(exc)


# ── Recording ──

class Recorder:
    """Segmented recording that never opens the camera a second time.

    In video mode it stream-copies the HLS playlist ffmpeg is already
    producing; in MJPEG mode it encodes the frames the server already holds.
    Either way there is exactly one android_camera consumer in the process.
    """

    def __init__(self, output_dir, mode='motion', segment_duration=300,
                 max_segments=0, motion_idle_stop=30, fps=15, bitrate='1M'):
        self.output_dir = Path(output_dir)
        self.mode = mode
        self.segment_duration = max(10, segment_duration)
        self.max_segments = max_segments
        self.motion_idle_stop = motion_idle_stop
        self.fps = fps
        self.bitrate = bitrate
        self.process = None
        self.running = False
        self.source = None           # 'hls' or 'pipe'
        self.playlist = None
        self.capture = None
        self.segments_written = 0
        self.last_error = None
        self._lock = threading.Lock()
        self._last_motion = 0
        self._writer = None

    def configure_hls(self, playlist):
        self.source = 'hls'
        self.playlist = playlist

    def configure_pipe(self, capture):
        self.source = 'pipe'
        self.capture = capture

    def start(self):
        self.running = True
        self.output_dir.mkdir(parents=True, exist_ok=True)
        if self.mode == 'motion':
            threading.Thread(target=self._motion_supervisor, daemon=True).start()
        else:
            self._start_ffmpeg()
        if self.max_segments > 0:
            threading.Thread(target=self._prune_loop, daemon=True).start()

    def note_motion(self):
        with self._lock:
            self._last_motion = time.time()
        if self.mode == 'motion' and not self._recording():
            self._start_ffmpeg()

    def _recording(self):
        return self.process is not None and self.process.poll() is None

    def _motion_supervisor(self):
        while self.running:
            time.sleep(2)
            if not self._recording():
                continue
            with self._lock:
                idle = time.time() - self._last_motion
            if idle > self.motion_idle_stop:
                self._stop_ffmpeg()

    def _build_cmd(self):
        pattern = str(self.output_dir / 'record_%Y%m%d_%H%M%S.mp4')
        seg_args = [
            '-f', 'segment',
            '-segment_time', str(self.segment_duration),
            '-segment_format', 'mp4',
            '-reset_timestamps', '1',
            '-strftime', '1',
            pattern,
        ]
        if self.source == 'hls':
            return ['ffmpeg', '-loglevel', 'error', '-i', str(self.playlist),
                    '-c', 'copy'] + seg_args
        return ['ffmpeg', '-loglevel', 'error',
                '-f', 'image2pipe', '-framerate', str(self.fps), '-i', '-',
                '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p',
                '-b:v', self.bitrate] + seg_args

    def _start_ffmpeg(self):
        if self._recording() or self.source is None:
            return
        try:
            cmd = self._build_cmd()
            if self.source == 'pipe':
                self.process = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self._writer = threading.Thread(target=self._pipe_frames,
                                                args=(self.process,), daemon=True)
                self._writer.start()
            else:
                self.process = subprocess.Popen(
                    cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.segments_written += 1
        except Exception as e:
            self.last_error = str(e)
            print(f'[!] Recorder failed to start: {e}')

    def _pipe_frames(self, proc):
        interval = 1.0 / self.fps
        last = None
        while self.running and proc.poll() is None:
            frame = self.capture.get_frame() if self.capture else None
            if frame and frame is not last:
                try:
                    proc.stdin.write(frame)
                    last = frame
                except (BrokenPipeError, OSError):
                    break
            time.sleep(interval)
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass

    def _stop_ffmpeg(self):
        proc = self.process
        if proc is None:
            return
        self.process = None
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except (OSError, AttributeError):
            pass
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    def _prune_loop(self):
        while self.running:
            time.sleep(30)
            try:
                files = sorted(self.output_dir.glob('record_*.mp4'),
                               key=lambda p: p.stat().st_mtime)
                for old in files[:-self.max_segments]:
                    old.unlink()
            except OSError as e:
                self.last_error = str(e)

    def stop(self):
        self.running = False
        self._stop_ffmpeg()


# ── HTTP Server ──

class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class StreamHandler(BaseHTTPRequestHandler):
    capture = None
    hls_capture = None
    mode = 'video'
    stream_url = 'http://localhost:8080'
    config = None
    auth_enabled = False
    auth_credentials = None
    motion_detector = None
    recorder = None
    talk_enabled = False
    protocol_version = 'HTTP/1.1'

    def _check_auth(self):
        if not self.auth_enabled:
            return True
        header = self.headers.get('Authorization', '')
        if not header.startswith('Basic '):
            return False
        try:
            decoded = base64.b64decode(header[6:]).decode()
            user, _, pw = decoded.partition(':')
        except Exception:
            return False
        want_user, want_pw = self.auth_credentials
        # Constant-time on both fields so response latency can't leak them.
        ok_user = hmac.compare_digest(user, want_user)
        ok_pw = hmac.compare_digest(pw, want_pw)
        return ok_user and ok_pw

    def _require_auth(self):
        body = b'Authentication required'
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="PlainCam"')
        self.send_header('Content-Type', 'text/plain')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _public_url(self):
        """Build the URL the client actually reached us on.

        Through the Cloudflare tunnel the LAN IP is meaningless, so trust the
        Host header (and the proxy's forwarded scheme) for anything shown in
        the UI.
        """
        host = self.headers.get('Host')
        if not host:
            return self.stream_url
        proto = self.headers.get('X-Forwarded-Proto', '').split(',')[0].strip()
        if proto not in ('http', 'https'):
            proto = 'http'
        return f'{proto}://{host}'

    def _send_bytes(self, body, content_type, status=200, extra_headers=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, obj, status=200):
        self._send_bytes(json.dumps(obj, indent=2).encode(), 'application/json',
                         status, {'Access-Control-Allow-Origin': '*'})

    def do_GET(self):
        if self.auth_enabled and not self._check_auth():
            return self._require_auth()

        path = urlparse(self.path).path
        if path == '/':
            self._send_html()
        elif path == '/stream':
            self._send_stream()
        elif path == '/snapshot':
            self._send_snapshot()
        elif path == '/health':
            self._send_health()
        elif path == '/config':
            self._send_config()
        elif path == '/motion':
            self._send_motion()
        elif path == '/manifest.json':
            self._send_bytes(MANIFEST_JSON.encode(), 'application/manifest+json')
        elif path == '/sw.js':
            self._send_bytes(SERVICE_WORKER_JS.encode(), 'application/javascript',
                             extra_headers={'Service-Worker-Allowed': '/'})
        elif path == '/icon.svg':
            self._send_bytes(ICON_SVG.encode(), 'image/svg+xml',
                             extra_headers={'Cache-Control': 'public, max-age=86400'})
        elif path.startswith('/hls/') and self.hls_capture:
            self._serve_hls(path)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.auth_enabled and not self._check_auth():
            return self._require_auth()

        path = urlparse(self.path).path
        if path == '/talk':
            self._handle_talk()
        else:
            self.send_error(404)

    def _send_html(self):
        url = self._public_url()
        talk_block = TALK_HTML if self.talk_enabled else ''
        talk_script = f'<script>{TALK_SCRIPT}</script>' if self.talk_enabled else ''

        if self.mode == 'video' and self.hls_capture:
            player = '<video id="v" autoplay muted playsinline></video>'
            info = (f'<span>H.264</span><span>{self.hls_capture.bitrate}</span>'
                    f'<span>{self.hls_capture.fps}fps</span><span>HLS</span>')
            player_script = f'''<script src="{HLS_JS_URL}"></script>
<script>
var v=document.getElementById('v');
function fallback(){{
  var img=document.createElement('img');
  img.className='live'; img.src='/stream'; img.alt='Live';
  v.replaceWith(img);
}}
if (window.Hls && Hls.isSupported()) {{
  var h=new Hls({{liveSyncDurationCount:1,maxBufferLength:3}});
  h.loadSource('/hls/stream.m3u8');
  h.attachMedia(v);
  h.on(Hls.Events.ERROR, function(_, d){{ if (d.fatal) fallback(); }});
}} else if (v.canPlayType('application/vnd.apple.mpegurl')) {{
  v.src='/hls/stream.m3u8';
}} else {{
  fallback();
}}
</script>'''
            tools = ('<a href="/stream">MJPEG Stream</a><a href="/snapshot">Snapshot</a>'
                     '<a href="/health">Health</a><a href="/config">Config</a>')
        else:
            player = '<img class="live" src="/stream" alt="Live">'
            fps = getattr(self.capture, 'fps', '?')
            info = f'<span>MJPEG</span><span>{fps}fps</span>'
            player_script = ''
            tools = ('<a href="/snapshot">Snapshot</a><a href="/health">Health</a>'
                     '<a href="/config">Config</a>')

        html = f'''<!DOCTYPE html>
<html>
<head>
<title>PlainCam</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
{PWA_HEAD}
<style>{BASE_CSS}</style>
</head>
<body>
<div id="stale" class="stale"></div>
{player}
<div class="info">{info}</div>
<div class="urlbar"><code id="url">{url}</code><button id="copy">Copy</button></div>
<div class="tools">{tools}</div>
{talk_block}
{player_script}
<script>{HEALTH_SCRIPT}</script>
<script>{COPY_SCRIPT}</script>
{talk_script}
</body>
</html>'''
        self._send_bytes(html.encode(), 'text/html; charset=utf-8')

    def _send_stream(self):
        self.send_response(200)
        self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Connection', 'close')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.close_connection = True

        last_sent = None
        last_write = time.time()
        while True:
            frame = self.capture.get_frame() if self.capture else None
            age = self.capture.frame_age() if self.capture else None

            # A stalled pipeline must end the response rather than serve a
            # frozen picture forever — the viewer should see it break.
            if age is not None and age > STALE_FRAME_SECONDS:
                break

            now = time.time()
            # Re-send the current frame periodically even if unchanged: writing
            # is the only way to notice the client has gone away.
            if frame is not None and (frame is not last_sent or now - last_write > 2):
                try:
                    self.wfile.write(b'--frame\r\n')
                    self.wfile.write(b'Content-Type: image/jpeg\r\n')
                    self.wfile.write(f'Content-Length: {len(frame)}\r\n\r\n'.encode())
                    self.wfile.write(frame)
                    self.wfile.write(b'\r\n')
                except (BrokenPipeError, ConnectionResetError, OSError):
                    break
                last_sent = frame
                last_write = now
            elif frame is None and now - last_write > STALE_FRAME_SECONDS:
                break  # never got a frame at all
            time.sleep(0.05)

    def _send_snapshot(self):
        frame = self.capture.get_frame() if self.capture else None
        age = self.capture.frame_age() if self.capture else None
        if frame is None:
            return self.send_error(503, 'No frame available')
        if age is not None and age > STALE_FRAME_SECONDS:
            return self.send_error(503, f'Camera stalled (last frame {age:.0f}s ago)')
        self._send_bytes(frame, 'image/jpeg', extra_headers={
            'Cache-Control': 'no-cache',
            'Access-Control-Allow-Origin': '*',
        })

    def _send_health(self):
        frame = self.capture.get_frame() if self.capture else None
        age = self.capture.frame_age() if self.capture else None
        hls_ok = self.hls_capture.has_playlist() if self.hls_capture else None
        stale = age is None or age > STALE_FRAME_SECONDS
        data = {
            # 'ok' only when frames are actually flowing, so the watchdog can
            # act on this instead of trusting that the process is alive.
            'status': 'degraded' if stale else 'ok',
            'stale': stale,
            'last_frame_age': None if age is None else round(age, 1),
            'stale_after': STALE_FRAME_SECONDS,
            'mode': self.mode,
            'fps_target': getattr(self.hls_capture or self.capture, 'fps', 0),
            'fps_actual': round(getattr(self.capture, 'fps_actual', 0), 1),
            'frames': getattr(self.capture, 'frame_count', 0),
            'has_frame': frame is not None,
            'hls_ready': hls_ok,
            'restarts': {
                'capture': getattr(self.capture, 'restarts', 0),
                'hls': getattr(self.hls_capture, 'restarts', 0) if self.hls_capture else 0,
            },
            'url': self.stream_url,
            'auth': self.auth_enabled,
            'talk': self.talk_enabled,
            'motion': {
                'enabled': True,
                'count': self.motion_detector.motion_count,
                'threshold': self.motion_detector.threshold,
                'interval': self.motion_detector.interval,
                'errors': self.motion_detector.error_count,
                'last_error': self.motion_detector.last_error,
            } if self.motion_detector else None,
            'recording': {
                'enabled': True,
                'mode': self.recorder.mode,
                'source': self.recorder.source,
                'active': self.recorder._recording(),
                'last_error': self.recorder.last_error,
            } if self.recorder else None,
            'uptime': round(time.time() - self._start_time, 1) if hasattr(self, '_start_time') else 0,
        }
        self._send_json(data)

    def _send_config(self):
        cfg = {}
        if self.config:
            for section in self.config.sections():
                cfg[section] = dict(self.config[section])
            # Never echo secrets, whatever section they end up in.
            for section, values in cfg.items():
                for key in values:
                    if 'password' in key or 'secret' in key or 'token' in key:
                        values[key] = '***'
        self._send_json(cfg)

    def _send_motion(self):
        self._send_json({'motion_events': getattr(self.motion_detector, 'motion_count', 0)})

    def _handle_talk(self):
        if not self.talk_enabled:
            return self._send_json(
                {'error': 'Push-to-talk is disabled. Set [talk] enabled = true in config.ini.'}, 403)
        if not shutil.which('termux-media-player'):
            return self._send_json(
                {'error': 'termux-media-player not found (pkg install termux-api)'}, 503)

        length = int(self.headers.get('Content-Length', 0) or 0)
        if length <= 0 or length > MAX_TALK_BYTES:
            return self._send_json({'error': 'Invalid or oversized audio clip'}, 400)

        try:
            data = self.rfile.read(length)
        except (OSError, ConnectionResetError):
            return
        if len(data) != length:
            return self._send_json({'error': 'Truncated upload'}, 400)

        content_type = self.headers.get('Content-Type', '')
        ext = '.ogg' if 'ogg' in content_type else '.webm'

        TALK_DIR.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - 600
        for old in TALK_DIR.glob('talk_*'):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                pass

        clip_path = TALK_DIR / f'talk_{int(time.time() * 1000)}{ext}'
        try:
            clip_path.write_bytes(data)
            subprocess.run(['termux-media-player', 'play', str(clip_path)],
                           timeout=10, capture_output=True)
        except Exception as e:
            return self._send_json({'error': str(e)}, 500)

        self._send_json({'status': 'ok'})

    def _serve_hls(self, path):
        filename = path[len('/hls/'):]
        base = HLS_DIR.resolve()
        try:
            filepath = (HLS_DIR / filename).resolve()
        except OSError:
            return self.send_error(404)
        # is_relative_to, not startswith: a sibling dir like
        # `<tmp>/plaincam_hls_x` shares the string prefix but is outside.
        if not filepath.is_relative_to(base) or not filepath.is_file():
            return self.send_error(404)
        content_type = ('application/vnd.apple.mpegurl' if filename.endswith('.m3u8')
                        else 'video/MP2T')
        try:
            body = filepath.read_bytes()
        except OSError:
            return self.send_error(404)
        self._send_bytes(body, content_type, extra_headers={
            'Cache-Control': 'no-cache',
            'Access-Control-Allow-Origin': '*',
        })

    def log_message(self, fmt, *args):
        pass


def print_banner(ip, port, mode, bitrate, fps, auth, motion, recording, audio, talk):
    url = f'http://{ip}:{port}'
    rows = [
        ('Mode', mode), ('Port', str(port)), ('Bitrate', bitrate), ('FPS', str(fps)),
        ('Auth', str(auth)), ('Motion', str(motion)), ('Record', str(recording)),
        ('Audio', str(audio)), ('Talk', str(talk)),
    ]
    print()
    print('  ┌──────────────────────────────────────────┐')
    print('  │             PlainCam  v2.1               │')
    print('  ├──────────────────────────────────────────┤')
    for label, value in rows:
        print(f'  │  {label + ":":<11s}{value:<28s}│')
    print('  ├──────────────────────────────────────────┤')
    print(f'  │  {"URL:":<11s}{url:<28s}│')
    print('  └──────────────────────────────────────────┘')
    print(f'  Health: {url}/health')
    print()
    return url


def main():
    parser = argparse.ArgumentParser(
        description='PlainCam CCTV Streamer',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''Examples:
  python server.py                            Auto-detect
  python server.py --config config.ini        Use config file
  python server.py --mode video --bitrate 2M  H.264 at 2Mbps
  python server.py --auth                     Enable basic auth
''')
    parser.add_argument('--config', default=str(HERE / 'config.ini'),
                        help='Config file path (default: config.ini)')
    parser.add_argument('--port', type=int, help='HTTP port (overrides config)')
    parser.add_argument('--camera', type=int, help='Camera ID: 0=back, 1=front (overrides config)')
    parser.add_argument('--fps', type=int, help='Target FPS (overrides config)')
    parser.add_argument('--mode', choices=['auto', 'video', 'mjpeg'], help='Streaming mode (overrides config)')
    parser.add_argument('--bitrate', help='Video bitrate (overrides config)')
    parser.add_argument('--resolution', help='Video resolution (overrides config)')
    parser.add_argument('--auth', action='store_true', help='Enable basic auth')
    parser.add_argument('--no-auth', action='store_true', help='Disable basic auth')
    parser.add_argument('--motion', action='store_true', help='Enable motion detection')
    parser.add_argument('--record', action='store_true', help='Enable recording')
    parser.add_argument('--talk', action='store_true', help='Enable push-to-talk')
    args = parser.parse_args()

    cfg = load_config(args.config)

    port = args.port or cfg.getint('server', 'port')
    camera_id = args.camera if args.camera is not None else cfg.getint('server', 'camera_id')
    fps = args.fps or cfg.getint('server', 'fps')
    mode = args.mode or cfg.get('server', 'mode')
    bitrate = args.bitrate or cfg.get('server', 'bitrate')
    resolution = args.resolution or cfg.get('server', 'resolution')
    audio_enabled = cfg.getboolean('audio', 'enabled')
    audio_bitrate = cfg.get('audio', 'bitrate')

    auth_enabled = cfg.getboolean('auth', 'enabled')
    if args.auth:
        auth_enabled = True
    if args.no_auth:
        auth_enabled = False
    auth_user = cfg.get('auth', 'username')
    auth_pass = cfg.get('auth', 'password')

    talk_enabled = cfg.getboolean('talk', 'enabled') or args.talk

    motion_enabled = cfg.getboolean('motion', 'enabled') or args.motion
    motion_threshold = cfg.getint('motion', 'threshold')
    motion_cooldown = cfg.getint('motion', 'cooldown')
    motion_interval = cfg.getfloat('motion', 'interval')
    motion_dir = cfg.get('motion', 'capture_dir')

    record_enabled = cfg.getboolean('recording', 'enabled') or args.record
    record_mode = cfg.get('recording', 'mode')
    record_dir = cfg.get('recording', 'output_dir')

    if auth_enabled and not auth_pass:
        print('[!] Auth is enabled but [auth] password is empty. Set one in config.ini.')
        sys.exit(1)
    if talk_enabled and not auth_enabled:
        print('[!] Push-to-talk is ON without auth: anyone with the URL can play')
        print('    audio through this phone. Enable [auth] unless the URL stays private.')

    has_camera_dev = ffmpeg_has_camera()
    if mode == 'auto':
        if has_camera_dev:
            mode = 'video'
        elif shutil.which('termux-camera-photo'):
            mode = 'mjpeg'
        else:
            print('[!] No camera source available.')
            print('    Install ffmpeg with android_camera or termux-api.')
            sys.exit(1)

    if mode == 'video' and not has_camera_dev:
        print('[!] Video mode requires ffmpeg with android_camera.')
        print('    Run: pkg install ffmpeg')
        print('    Or use: --mode mjpeg')
        sys.exit(1)

    try:
        HLS_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f'[!] Cannot create HLS dir {HLS_DIR}: {e}')
        sys.exit(1)

    cap = None
    hls = None
    motion_detector = None

    if mode == 'video':
        print('[*] Starting H.264 video capture...')
        hls = HLSVideoCapture(
            camera_id=camera_id, bitrate=bitrate, fps=fps,
            resolution=resolution, audio=audio_enabled, audio_bitrate=audio_bitrate)
        hls.start()
        deadline = time.time() + 15
        while time.time() < deadline and not hls.has_playlist():
            time.sleep(0.5)
        if not hls.has_playlist():
            print('[!] HLS failed to start.')
            hls.stop()
            sys.exit(1)
        StreamHandler.hls_capture = hls
        # Snapshots come from the HLS segments — opening android_camera twice
        # fails on most devices.
        cap = HLSFrameExtractor(hls_dir=HLS_DIR)
    else:
        print('[*] Starting MJPEG capture...')
        if has_camera_dev:
            cap = MJPEGCapture(camera_id=camera_id, fps=min(fps, 15), resolution=resolution)
            cap.start()
            time.sleep(1)
        else:
            print('[*] Using termux-camera-photo fallback')
            cap = PhotoMJPEGCapture(camera_id=camera_id, fps=min(fps, 8))
            cap.start()
            time.sleep(2)

    recorder = None
    if record_enabled:
        recorder = Recorder(
            output_dir=record_dir, mode=record_mode,
            segment_duration=cfg.getint('recording', 'segment_duration'),
            max_segments=cfg.getint('recording', 'max_segments'),
            motion_idle_stop=cfg.getint('recording', 'motion_idle_stop'),
            fps=min(fps, 15), bitrate=bitrate)
        if hls:
            recorder.configure_hls(hls.playlist_path())
        else:
            recorder.configure_pipe(cap)
        if record_mode == 'motion' and not motion_enabled:
            print('[!] recording.mode = motion but motion detection is off — '
                  'nothing will ever trigger a recording.')
        recorder.start()
        StreamHandler.recorder = recorder
        print(f'[*] Recording enabled ({record_mode}, source={recorder.source}) -> {record_dir}')

    if motion_enabled:
        motion_detector = MotionDetector(
            threshold=motion_threshold, cooldown=motion_cooldown,
            capture_dir=motion_dir if motion_dir else None,
            interval=motion_interval)
        if recorder and record_mode == 'motion':
            motion_detector.on_motion = recorder.note_motion
        StreamHandler.motion_detector = motion_detector

        def motion_loop():
            # Never let one bad frame kill detection for the rest of the run.
            while getattr(cap, 'running', True):
                try:
                    frame = cap.get_frame()
                    if frame:
                        motion_detector.analyze(frame)
                except Exception as e:
                    motion_detector._note_error(e)
                time.sleep(motion_interval)
        threading.Thread(target=motion_loop, daemon=True).start()
        print(f'[*] Motion detection enabled (threshold={motion_threshold}, '
              f'interval={motion_interval}s, cooldown={motion_cooldown}s)')

    StreamHandler.capture = cap
    StreamHandler.mode = mode
    StreamHandler.config = cfg
    StreamHandler.auth_enabled = auth_enabled
    StreamHandler.talk_enabled = talk_enabled
    if auth_enabled:
        StreamHandler.auth_credentials = (auth_user, auth_pass)
    StreamHandler._start_time = time.time()

    server = ThreadingHTTPServer(('0.0.0.0', port), StreamHandler)
    ip = get_local_ip()
    url = print_banner(ip, port, mode, bitrate, fps, auth_enabled,
                       motion_enabled, record_enabled, audio_enabled, talk_enabled)
    StreamHandler.stream_url = url

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
        print('[*] Shutting down...')
    finally:
        if cap:
            cap.stop()
        if hls:
            hls.stop()
        if recorder:
            recorder.stop()
        server.shutdown()


if __name__ == '__main__':
    main()
