#!/usr/bin/env python3
"""
PlainCam - Termux CCTV Streamer
  --mode video : Real H.264 video via ffmpeg + HLS (smooth 30fps)
  --mode mjpeg : MJPEG stream via ffmpeg pipe or termux-camera-photo fallback
Features: config, auth, motion detection, recording, audio
"""

import os, sys, time, json, re, shutil, subprocess, argparse, threading, socket
import tempfile, configparser, base64, hashlib
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse
from socketserver import ThreadingMixIn

HERE = Path(__file__).parent
HLS_DIR = Path('/tmp/plaincam_hls')
TALK_DIR = Path(tempfile.gettempdir()) / 'plaincam_talk'
MAX_TALK_BYTES = 5 * 1024 * 1024  # generous for a <=15s voice clip
QR_API = 'https://api.qrserver.com/v1/create-qr-code/?size=200x200&data='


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

SERVICE_WORKER_JS = '''const CACHE = "plaincam-v1";
const SHELL = ["/manifest.json", "/icon.svg"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  self.clients.claim();
});

const LIVE_PATHS = new Set(["/stream", "/snapshot", "/health", "/config", "/motion", "/talk"]);

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (LIVE_PATHS.has(url.pathname) || url.pathname.startsWith("/hls/")) {
    return; // never intercept live data
  }
  e.respondWith(caches.match(e.request).then((cached) => cached || fetch(e.request)));
});'''

PWA_HEAD = ('<link rel="manifest" href="/manifest.json">\n'
            '<meta name="theme-color" content="#111111">\n'
            '<link rel="icon" href="/icon.svg" type="image/svg+xml">\n'
            '<link rel="apple-touch-icon" href="/icon.svg">\n'
            '<script>if("serviceWorker" in navigator){navigator.serviceWorker.register("/sw.js");}</script>')


# ── Push-to-talk UI ──

TALK_CSS = ('.talk-btn{margin-top:4px;padding:14px 28px;border-radius:999px;border:none;'
            'background:#4fc3f7;color:#111;font-size:15px;font-weight:600;cursor:pointer;'
            'user-select:none;touch-action:none}\n'
            '.talk-btn.active{background:#f44336;color:#fff}\n'
            '.talk-status{font-size:12px;color:#aaa;min-height:16px;margin-top:4px}')

TALK_HTML = ('<button id="talk" class="talk-btn">\U0001F3A4 Hold to Talk</button>\n'
             '<div id="talkStatus" class="talk-status"></div>')

TALK_SCRIPT = '''(function(){
  var btn = document.getElementById("talk");
  var status = document.getElementById("talkStatus");
  if (!btn) return;
  if (!navigator.mediaDevices || !window.MediaRecorder) {
    btn.disabled = true;
    status.textContent = "Mic not supported in this browser";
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
      .then(function(r) { return r.json(); })
      .then(function(d) { status.textContent = d.status === "ok" ? "Sent" : ("Error: " + (d.error || "")); })
      .catch(function() { status.textContent = "Failed to send"; });
    setTimeout(function(){ status.textContent = ""; }, 2000);
  }

  btn.addEventListener("mousedown", start);
  btn.addEventListener("touchstart", start);
  btn.addEventListener("mouseup", stop);
  btn.addEventListener("touchend", stop);
  btn.addEventListener("mouseleave", function(){ if (recorder && recorder.state === "recording") stop(); });
})();'''


# ── Config ──

def load_config(path=None):
    cfg = configparser.ConfigParser()
    cfg.read_dict({
        'server': {'port': '8080', 'camera_id': '0', 'mode': 'auto',
                   'fps': '30', 'bitrate': '1M', 'resolution': '1920x1080'},
        'auth': {'enabled': 'false', 'username': 'admin', 'password': 'plaincam'},
        'motion': {'enabled': 'false', 'threshold': '25', 'cooldown': '5',
                   'capture_dir': '/sdcard/DCIM/PlainCam/motion'},
        'recording': {'enabled': 'false', 'mode': 'motion',
                      'segment_duration': '300', 'output_dir': '/sdcard/DCIM/PlainCam/recordings',
                      'max_segments': '0'},
        'audio': {'enabled': 'false', 'bitrate': '128k'},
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
    except:
        return False


def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(('10.254.254.254', 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except:
        return '127.0.0.1'


# ── MJPEG via ffmpeg pipe ──

class MJPEGCapture:
    def __init__(self, camera_id=0, fps=15, quality=3, resolution='1920x1080'):
        self.camera_id = camera_id
        self.fps = fps
        self.quality = quality
        self.resolution = resolution
        self.process = None
        self.running = False
        self._frame = None
        self._lock = threading.Lock()
        self._thread = None
        self.frame_count = 0
        self.fps_actual = 0
        self._fps_t0 = time.time()

    def _reader(self):
        buf = bytearray()
        while self.running:
            try:
                chunk = self.process.stdout.read(65536)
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
                    jpeg = bytes(buf[start:end+2])
                    del buf[:end+2]
                    if len(jpeg) > 1000:
                        with self._lock:
                            self._frame = jpeg
                        self.frame_count += 1
                        if self.frame_count % 30 == 0:
                            now = time.time()
                            dt = now - self._fps_t0
                            self.fps_actual = 30 / dt if dt > 0 else 0
                            self._fps_t0 = now
            except:
                break

    def start(self):
        self.running = True
        self._spawn()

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
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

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


# ── Fallback MJPEG (termux-camera-photo) ──

class PhotoMJPEGCapture:
    def __init__(self, camera_id=0, fps=8):
        self.camera_id = camera_id
        self.interval = 1.0 / fps
        self.running = False
        self._frame = None
        self._lock = threading.Lock()
        self._thread = None
        self.frame_count = 0
        self.fps_actual = 0
        self._fps_t0 = time.time()

    def _capture_loop(self):
        while self.running:
            t0 = time.time()
            try:
                with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as f:
                    tmp = f.name
                subprocess.run(
                    ['termux-camera-photo', '-c', str(self.camera_id), tmp],
                    capture_output=True, timeout=10)
                with open(tmp, 'rb') as f:
                    data = f.read()
                os.unlink(tmp)
                if data:
                    with self._lock:
                        self._frame = data
                    self.frame_count += 1
                    if self.frame_count % 10 == 0:
                        now = time.time()
                        dt = now - self._fps_t0
                        self.fps_actual = 10 / dt if dt > 0 else 0
                        self._fps_t0 = now
            except:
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
        self._restart_delay = 1

    def start(self):
        self.running = True
        self._spawn()

    def _spawn(self):
        for f in self.hls_dir.glob('*'):
            f.unlink()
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
        self._monitor_thread = threading.Thread(target=self._monitor, daemon=True)
        self._monitor_thread.start()

    def _monitor(self):
        while self.running:
            ret = self.process.poll()
            if ret is not None and self.running:
                print(f'[!] ffmpeg exited (code {ret}), restarting in {self._restart_delay}s...')
                time.sleep(self._restart_delay)
                self._restart_delay = min(self._restart_delay * 2, 30)
                if self.running:
                    self._spawn()
            time.sleep(1)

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


# ── Motion Detection ──

class MotionDetector:
    def __init__(self, threshold=25, cooldown=5, capture_dir=None):
        self.threshold = threshold
        self.cooldown = cooldown
        self.capture_dir = Path(capture_dir) if capture_dir else None
        self._prev = None
        self._last_trigger = 0
        self._lock = threading.Lock()
        self.motion_count = 0

    def analyze(self, jpeg_bytes):
        now = time.time()
        if now - self._last_trigger < self.cooldown:
            return False
        with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as f:
            cur = f.name
            f.write(jpeg_bytes)
        if self._prev is None:
            self._prev = cur
            return False
        try:
            r = subprocess.run(
                ['ffmpeg', '-i', cur, '-i', self._prev,
                 '-filter_complex', '[0][1]psnr=stats_file=/dev/null',
                 '-f', 'null', '-'],
                capture_output=True, text=True, timeout=10
            )
            m = re.search(r'PSNR y:\s*([\d.]+)', r.stderr)
            if m:
                psnr = float(m.group(1))
                if psnr < self.threshold:
                    with self._lock:
                        self._last_trigger = now
                        self.motion_count += 1
                    if self.capture_dir:
                        self.capture_dir.mkdir(parents=True, exist_ok=True)
                        ts = time.strftime('%Y%m%d_%H%M%S')
                        dst = self.capture_dir / f'motion_{ts}.jpg'
                        shutil.copy2(cur, dst)
                    os.unlink(cur)
                    os.unlink(self._prev)
                    self._prev = None
                    return True
        except:
            pass
        os.unlink(self._prev)
        self._prev = cur
        return False


# ── Recording ──

class Recorder:
    def __init__(self, output_dir, mode='motion', segment_duration=300, max_segments=0):
        self.output_dir = Path(output_dir)
        self.mode = mode
        self.segment_duration = segment_duration
        self.max_segments = max_segments
        self.process = None
        self.running = False

    def start(self, camera_id=0, bitrate='1M', fps=15, audio=False):
        self.running = True
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._rotate()

    def _rotate(self):
        ts = time.strftime('%Y%m%d_%H%M%S')
        out = self.output_dir / f'record_{ts}.mp4'
        cmd = [
            'ffmpeg', '-f', 'android_camera',
            '-i', f'{self.camera_id_input}:0',
            '-c:v', 'h264_mediacodec', '-b:v', self.bitrate_input, '-r', str(self.fps_input),
            '-an',
            '-f', 'mp4',
            str(out)
        ]
        self.process = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self):
        self.running = False
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()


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

    def _check_auth(self):
        if not self.auth_enabled:
            return True
        header = self.headers.get('Authorization', '')
        if not header.startswith('Basic '):
            return False
        try:
            decoded = base64.b64decode(header[6:]).decode()
            user, _, pw = decoded.partition(':')
            return (user, pw) == self.auth_credentials
        except:
            return False

    def _require_auth(self):
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="PlainCam"')
        self.send_header('Content-Type', 'text/plain')
        self.end_headers()
        self.wfile.write(b'Authentication required')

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
            self._send_manifest()
        elif path == '/sw.js':
            self._send_sw()
        elif path == '/icon.svg':
            self._send_icon()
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
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()

        url_enc = self.stream_url.replace(':', '%3A').replace('/', '%2F')
        qr_img = f'{QR_API}{url_enc}'
        auth = self.auth_enabled

        if self.mode == 'video' and self.hls_capture:
            html = f'''<!DOCTYPE html>
<html>
<head>
<title>PlainCam</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
{PWA_HEAD}
<script src="https://cdn.jsdelivr.net/npm/hls.js@latest"></script>
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
body{{background:#111;color:#fff;font-family:-apple-system,sans-serif;display:flex;flex-direction:column;align-items:center;min-height:100vh;padding:12px}}
video{{width:100%;max-width:800px;border-radius:8px;background:#000}}
.info{{display:flex;flex-wrap:wrap;gap:12px;justify-content:center;margin:12px 0;font-size:13px;color:#aaa}}
.info span{{background:#222;padding:4px 10px;border-radius:4px}}
.qr{{margin:8px 0}}
.qr img{{border-radius:8px;width:160px;height:160px}}
.url{{color:#4fc3f7;font-size:14px;word-break:break-all;text-align:center;margin:4px 0 12px}}
a{{color:#4fc3f7}}
.tools{{display:flex;gap:8px;flex-wrap:wrap;justify-content:center;font-size:12px}}
.tools a{{background:#222;padding:4px 10px;border-radius:4px;text-decoration:none}}
.tools a:hover{{background:#333}}
{TALK_CSS}
</style>
</head>
<body>
<video id="v" autoplay muted playsinline></video>
<div class="info">
<span id="mode">H.264</span><span id="br">{self.hls_capture.bitrate if self.hls_capture else '?'}</span><span id="fps">{self.hls_capture.fps if self.hls_capture else '?'}fps</span><span>HLS</span>
</div>
<div class="qr"><img src="{qr_img}" alt="QR"></div>
<div class="url"><a href="{self.stream_url}">{self.stream_url}</a></div>
<div class="tools">
<a href="/stream">MJPEG Stream</a>
<a href="/snapshot">Snapshot</a>
<a href="/health">Health</a>
<a href="/config">Config</a>
</div>
{TALK_HTML}
<script>
var v=document.getElementById('v');
if (Hls.isSupported()) {{
  var h=new Hls({{liveSyncDurationCount:1,maxBufferLength:3}});
  h.loadSource('/hls/stream.m3u8');
  h.attachMedia(v);
}} else if (v.canPlayType('application/vnd.apple.mpegurl')) {{
  v.src='/hls/stream.m3u8';
}}
</script>
<script>{TALK_SCRIPT}</script>
</body>
</html>'''
        else:
            html = f'''<!DOCTYPE html>
<html>
<head>
<title>PlainCam</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
{PWA_HEAD}
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
body{{background:#111;color:#fff;font-family:-apple-system,sans-serif;display:flex;flex-direction:column;align-items:center;min-height:100vh;padding:12px}}
img{{width:100%;max-width:800px;border-radius:8px;background:#000}}
.info{{display:flex;flex-wrap:wrap;gap:12px;justify-content:center;margin:12px 0;font-size:13px;color:#aaa}}
.info span{{background:#222;padding:4px 10px;border-radius:4px}}
.qr{{margin:8px 0}}
.qr img{{border-radius:8px;width:160px;height:160px}}
.url{{color:#4fc3f7;font-size:14px;word-break:break-all;text-align:center;margin:4px 0 12px}}
a{{color:#4fc3f7}}
.tools{{display:flex;gap:8px;flex-wrap:wrap;justify-content:center;font-size:12px}}
.tools a{{background:#222;padding:4px 10px;border-radius:4px;text-decoration:none}}
.tools a:hover{{background:#333}}
{TALK_CSS}
</style>
</head>
<body>
<img src="/stream" alt="Live">
<div class="info">
<span>MJPEG</span><span>{self.hls_capture.fps if self.hls_capture else '?'}fps</span>
</div>
<div class="qr"><img src="{qr_img}" alt="QR"></div>
<div class="url"><a href="{self.stream_url}">{self.stream_url}</a></div>
<div class="tools">
<a href="/snapshot">Snapshot</a>
<a href="/health">Health</a>
<a href="/config">Config</a>
</div>
{TALK_HTML}
<script>{TALK_SCRIPT}</script>
</body>
</html>'''
        self.wfile.write(html.encode())

    def _send_stream(self):
        self.send_response(200)
        self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')
        self.send_header('Connection', 'close')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        while True:
            frame = self.capture.get_frame() if self.capture else None
            if frame:
                try:
                    self.wfile.write(b'--frame\r\n')
                    self.wfile.write(b'Content-Type: image/jpeg\r\n')
                    self.wfile.write(f'Content-Length: {len(frame)}\r\n\r\n'.encode())
                    self.wfile.write(frame)
                    self.wfile.write(b'\r\n')
                except (BrokenPipeError, ConnectionResetError):
                    break
            else:
                time.sleep(0.1)

    def _send_snapshot(self):
        frame = self.capture.get_frame() if self.capture else None
        if frame:
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Content-Length', str(len(frame)))
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(frame)
        else:
            self.send_error(503, 'No frame available')

    def _send_health(self):
        frame = self.capture.get_frame() if self.capture else None
        hls_ok = self.hls_capture.has_playlist() if self.hls_capture else None
        data = {
            'status': 'ok',
            'mode': self.mode,
            'fps_target': getattr(self.hls_capture or self.capture, 'fps', 0),
            'fps_actual': round(getattr(self.capture, 'fps_actual', 0), 1),
            'frames': getattr(self.capture, 'frame_count', 0),
            'has_frame': frame is not None,
            'hls_ready': hls_ok,
            'url': self.stream_url,
            'auth': self.auth_enabled,
            'motion': {
                'enabled': self.motion_detector is not None,
                'count': getattr(self.motion_detector, 'motion_count', 0),
                'threshold': getattr(self.motion_detector, 'threshold', None),
            } if self.motion_detector else None,
            'uptime': round(time.time() - self._start_time, 1) if hasattr(self, '_start_time') else 0,
        }
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(json.dumps(data, indent=2).encode())

    def _send_config(self):
        cfg = {}
        if self.config:
            for section in self.config.sections():
                cfg[section] = dict(self.config[section])
            if 'auth' in cfg:
                cfg['auth']['password'] = '***'
            if 'notify' in cfg and cfg['notify'].get('smtp_password'):
                cfg['notify']['smtp_password'] = '***'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(json.dumps(cfg, indent=2).encode())

    def _send_motion(self):
        count = getattr(self.motion_detector, 'motion_count', 0)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(json.dumps({'motion_events': count}).encode())

    def _send_manifest(self):
        self.send_response(200)
        self.send_header('Content-Type', 'application/manifest+json')
        self.end_headers()
        self.wfile.write(MANIFEST_JSON.encode())

    def _send_sw(self):
        self.send_response(200)
        self.send_header('Content-Type', 'application/javascript')
        self.send_header('Service-Worker-Allowed', '/')
        self.end_headers()
        self.wfile.write(SERVICE_WORKER_JS.encode())

    def _send_icon(self):
        self.send_response(200)
        self.send_header('Content-Type', 'image/svg+xml')
        self.send_header('Cache-Control', 'public, max-age=86400')
        self.end_headers()
        self.wfile.write(ICON_SVG.encode())

    def _handle_talk(self):
        if not shutil.which('termux-media-player'):
            body = json.dumps({'error': 'termux-media-player not found (pkg install termux-api)'}).encode()
            self.send_response(503)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(body)
            return

        length = int(self.headers.get('Content-Length', 0) or 0)
        if length <= 0 or length > MAX_TALK_BYTES:
            self.send_error(400, 'Invalid or oversized audio clip')
            return
        data = self.rfile.read(length)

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
        clip_path.write_bytes(data)

        try:
            subprocess.run(['termux-media-player', 'play', str(clip_path)],
                           timeout=5, capture_output=True)
        except Exception as e:
            body = json.dumps({'error': str(e)}).encode()
            self.send_response(500)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(json.dumps({'status': 'ok'}).encode())

    def _serve_hls(self, path):
        filename = path[len('/hls/'):]
        filepath = HLS_DIR / filename
        if not filepath.exists() or not str(filepath.resolve()).startswith(str(HLS_DIR.resolve())):
            self.send_error(404)
            return
        content_type = ('application/vnd.apple.mpegurl' if filename.endswith('.m3u8')
                        else 'video/MP2T')
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        with open(filepath, 'rb') as f:
            shutil.copyfileobj(f, self.wfile)

    def log_message(self, fmt, *args):
        pass


def print_banner(ip, port, mode, bitrate, fps, auth, motion, recording, audio):
    url = f'http://{ip}:{port}'
    print()
    print('  ╔══════════════════════════════════════════╗')
    print('  ║          PlainCam  v2.0                  ║')
    print('  ╠══════════════════════════════════════════╣')
    print(f'  ║  Mode:      {mode:<30s} ║')
    print(f'  ║  Port:      {port:<30d} ║')
    print(f'  ║  Bitrate:   {bitrate:<30s} ║')
    print(f'  ║  FPS:       {fps:<30d} ║')
    print(f'  ║  Auth:      {str(auth):<30s} ║')
    print(f'  ║  Motion:    {str(motion):<30s} ║')
    print(f'  ║  Record:    {str(recording):<30s} ║')
    print(f'  ║  Audio:     {str(audio):<30s} ║')
    print('  ╠══════════════════════════════════════════╣')
    print(f'  ║  URL:       {url:<30s} ║')
    print(f'  ║  Health:    {url}/health   ║')
    print('  ╚══════════════════════════════════════════╝')
    print()
    return url


def main():
    parser = argparse.ArgumentParser(
        description='PlainCam CCTV Streamer',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''Examples:
  python server.py                            Auto-detect
  python server.py --config config.ini       Use config file
  python server.py --mode video --bitrate 2M H.264 at 2Mbps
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
    args = parser.parse_args()

    cfg = load_config(args.config)

    # Merge CLI args over config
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

    motion_enabled = cfg.getboolean('motion', 'enabled') or args.motion
    motion_threshold = cfg.getint('motion', 'threshold')
    motion_cooldown = cfg.getint('motion', 'cooldown')
    motion_dir = cfg.get('motion', 'capture_dir')

    record_enabled = cfg.getboolean('recording', 'enabled') or args.record
    record_mode = cfg.get('recording', 'mode')
    record_dir = cfg.get('recording', 'output_dir')

    # Camera detection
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

    cap = None
    hls = None
    motion_detector = None

    if mode == 'video':
        print('[*] Starting H.264 video capture...')
        hls = HLSVideoCapture(
            camera_id=camera_id, bitrate=bitrate, fps=fps,
            resolution=resolution, audio=audio_enabled, audio_bitrate=audio_bitrate)
        hls.start()
        time.sleep(3)
        if not hls.has_playlist():
            print('[!] HLS failed to start.')
            hls.stop()
            sys.exit(1)
        StreamHandler.hls_capture = hls
        cap = MJPEGCapture(camera_id=camera_id, fps=5, resolution=resolution)
        cap.start()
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
        StreamHandler.mode = 'mjpeg'

    # Motion detection
    if motion_enabled and has_camera_dev:
        motion_detector = MotionDetector(
            threshold=motion_threshold, cooldown=motion_cooldown,
            capture_dir=motion_dir if motion_dir else None)
        StreamHandler.motion_detector = motion_detector

        def motion_loop():
            while cap.running:
                frame = cap.get_frame()
                if frame and motion_detector:
                    motion_detector.analyze(frame)
                time.sleep(0.5)
        t = threading.Thread(target=motion_loop, daemon=True)
        t.start()
        print(f'[*] Motion detection enabled (threshold={motion_threshold}, cooldown={motion_cooldown}s)')

    # Recording
    recorder = None
    if record_enabled and has_camera_dev:
        recorder = Recorder(
            output_dir=record_dir, mode=record_mode,
            segment_duration=cfg.getint('recording', 'segment_duration'),
            max_segments=cfg.getint('recording', 'max_segments'))
        recorder.camera_id_input = camera_id
        recorder.bitrate_input = bitrate
        recorder.fps_input = min(fps, 15)
        recorder.start()
        print(f'[*] Recording enabled -> {record_dir}')

    # Setup HTTP handler
    StreamHandler.capture = cap
    StreamHandler.mode = mode
    StreamHandler.config = cfg
    StreamHandler.auth_enabled = auth_enabled
    if auth_enabled:
        StreamHandler.auth_credentials = (auth_user, auth_pass)
    StreamHandler._start_time = time.time()

    server = ThreadingHTTPServer(('0.0.0.0', port), StreamHandler)
    ip = get_local_ip()
    url = print_banner(ip, port, mode, bitrate, fps,
                       auth_enabled, motion_enabled, record_enabled, audio_enabled)
    StreamHandler.stream_url = url

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
        print('[*] Shutting down...')
        cap.stop()
        if hls:
            hls.stop()
        if recorder:
            recorder.stop()
        server.shutdown()


if __name__ == '__main__':
    main()
