#!/usr/bin/env python3
"""
PlainCam Tunnel Manager
Manages cloudflared tunnels for permanent remote access via Cloudflare.
"""

import os, sys, time, json, subprocess, shutil, signal
from pathlib import Path

CONFIG_DIR = Path.home() / '.config' / 'plaincam'
TUNNEL_CONFIG = CONFIG_DIR / 'tunnel.json'


def check_tool(name):
    return shutil.which(name) is not None


def load_config():
    if TUNNEL_CONFIG.exists():
        return json.loads(TUNNEL_CONFIG.read_text())
    return {}


def save_config(cfg):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    TUNNEL_CONFIG.write_text(json.dumps(cfg, indent=2))


def log(msg):
    print(f'  {msg}')


def setup_tunnel(port):
    if not check_tool('cloudflared'):
        log('[!] cloudflared not found.')
        log('    Install: pkg install cloudflared')
        sys.exit(1)

    cfg_dir = Path.home() / '.cloudflared'
    cert = cfg_dir / 'cert.pem'

    if not cert.exists():
        log('[*] Cloudflare login required.')
        log('    A URL will open — log in and authorize cloudflared.')
        subprocess.run(['cloudflared', 'tunnel', 'login'])
        if not cert.exists():
            log('[!] Login failed or cancelled.')
            sys.exit(1)
        log('[*] Login successful!')

    log('[*] Checking existing tunnels...')
    result = subprocess.run(
        ['cloudflared', 'tunnel', 'list', '--output', 'json'],
        capture_output=True, text=True)

    tunnels = json.loads(result.stdout) if result.stdout else []
    existing = None
    for t in tunnels:
        if t.get('name') == 'plaincam':
            existing = t
            break

    if existing:
        log(f'[*] Using existing tunnel: plaincam ({existing["id"]})')
    else:
        log('[*] Creating new tunnel: plaincam')
        subprocess.run(['cloudflared', 'tunnel', 'create', 'plaincam'], check=True)
        result = subprocess.run(
            ['cloudflared', 'tunnel', 'list', '--output', 'json'],
            capture_output=True, text=True, check=True)
        tunnels = json.loads(result.stdout)
        for t in tunnels:
            if t.get('name') == 'plaincam':
                existing = t
                break

    tunnel_id = existing['id']
    tunnel_name = existing['name']

    log('')
    log('[*] For a permanent tunnel, you need a domain in Cloudflare.')
    log('    (Free domain? Try https://freedns.afraid.org or https://nic.eu.org)')
    log('')
    domain = input('  Enter your domain (e.g., example.com): ').strip()
    subdomain = input(f'  Enter subdomain for camera (e.g., cam -> cam.{domain}): ').strip()
    hostname = f'{subdomain}.{domain}' if subdomain else domain

    config_yml = f'''tunnel: {tunnel_id}
credentials-file: {cfg_dir}/{tunnel_id}.json
ingress:
  - hostname: {hostname}
    service: http://localhost:{port}
  - service: http_status:404
'''
    config_path = cfg_dir / f'{tunnel_name}.yml'
    config_path.write_text(config_yml)
    log(f'[*] Config written to {config_path}')

    log(f'[*] Creating DNS record: {hostname} -> tunnel...')
    subprocess.run(['cloudflared', 'tunnel', 'route', 'dns', tunnel_id, hostname], check=True)

    save_config({
        'tunnel_id': tunnel_id,
        'tunnel_name': tunnel_name,
        'hostname': hostname,
        'port': port,
        'config_file': str(config_path)
    })

    log('')
    log('╔══════════════════════════════════════════╗')
    log('║         Tunnel Setup Complete            ║')
    log('╠══════════════════════════════════════════╣')
    log(f'║  URL:  https://{hostname}')
    log('╠══════════════════════════════════════════╣')
    log(f'║  Start:  python tunnel.py start         ║')
    log('╚══════════════════════════════════════════╝')
    log('')


def start_tunnel():
    cfg = load_config()
    if not cfg:
        log('[!] No tunnel configured. Run setup first:')
        log('    python tunnel.py setup')
        sys.exit(1)

    tunnel_name = cfg['tunnel_name']
    hostname = cfg.get('hostname', '?')
    log(f'[*] Starting tunnel: {tunnel_name}')
    log(f'[*] Tunnel URL: https://{hostname}')
    log(f'[*] Make sure server.py is already running on port {cfg["port"]}')
    log('')

    proc = subprocess.Popen(
        ['cloudflared', 'tunnel', 'run', tunnel_name],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    try:
        for line in iter(proc.stdout.readline, b''):
            decoded = line.decode().rstrip()
            if 'error' in decoded.lower() or 'warn' in decoded.lower():
                print(f'  {decoded}')
            elif 'connection' in decoded.lower() or 'http' in decoded.lower():
                print(f'  {decoded}')
    except KeyboardInterrupt:
        proc.terminate()
        log('[*] Tunnel stopped.')


def tunnel_status():
    cfg = load_config()
    if not cfg:
        url_file = CONFIG_DIR / 'current_url.txt'
        if url_file.exists():
            log(f'  Temp tunnel URL (last seen): {url_file.read_text().strip()}')
        else:
            log('[!] No tunnel configuration found.')
        return
    hostname = cfg.get('hostname', '?')
    tunnel_name = cfg['tunnel_name']
    port = cfg.get('port', 8080)

    log(f'  Tunnel:   {tunnel_name}')
    log(f'  URL:      https://{hostname}')
    log(f'  Local:    http://localhost:{port}')
    log(f'  Config:   {cfg.get("config_file", "?")}')
    log('')

    # Check if server is running
    try:
        import urllib.request
        resp = urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)
        data = json.loads(resp.read())
        log(f'  Server:    running')
        log(f'  Mode:      {data.get("mode", "?")}')
        log(f'  FPS:       {data.get("fps_actual", "?")}')
        log(f'  Frames:    {data.get("frames", "?")}')
    except:
        log(f'  Server:    not running on port {port}')
        log(f'  Start it:  python server.py --port {port}')


def adhoc_tunnel(port):
    if not check_tool('cloudflared'):
        log('[!] cloudflared not found.')
        sys.exit(1)

    log('[*] Starting temporary Cloudflare tunnel...')
    log('[*] URL will change each restart (use setup for permanent URL)')
    log('')

    proc = subprocess.Popen(
        ['cloudflared', 'tunnel', '--url', f'http://localhost:{port}'],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    found_url = None
    try:
        for line in iter(proc.stdout.readline, b''):
            decoded = line.decode().rstrip()
            if 'https://' in decoded and '.trycloudflare.com' in decoded:
                parts = decoded.split()
                for p in parts:
                    if 'trycloudflare.com' in p:
                        found_url = p.strip()
                if found_url:
                    log('')
                    log('╔══════════════════════════════════════════╗')
                    log('║       Temporary Tunnel Active            ║')
                    log('╠══════════════════════════════════════════╣')
                    log(f'║  URL: {found_url}')
                    log('╠══════════════════════════════════════════╣')
                    log('║  Note: URL changes each restart         ║')
                    log('║  For permanent: python tunnel.py setup  ║')
                    log('╚══════════════════════════════════════════╝')
                    log('')

                    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                    (CONFIG_DIR / 'current_url.txt').write_text(found_url)
                    try:
                        import notify
                        notify.send_email(
                            'PlainCam camera is back online',
                            f'New temporary URL: {found_url}\n\n'
                            'This changes every time the tunnel restarts '
                            '(e.g. after a power cut). Disabled by default — '
                            'configure with `python notify.py setup`.'
                        )
                    except Exception as e:
                        log(f'[!] Notify failed: {e}')
            else:
                print(f'  {decoded}')
    except KeyboardInterrupt:
        proc.terminate()
        log('[*] Tunnel closed.')


def main():
    if len(sys.argv) < 2:
        print('  Usage:')
        print('    python tunnel.py setup [port]   Set up permanent tunnel')
        print('    python tunnel.py start          Start configured tunnel')
        print('    python tunnel.py status         Show tunnel status')
        print('    python tunnel.py temp [port]    Start temporary tunnel')
        sys.exit(1)

    cmd = sys.argv[1]
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8080

    cmds = {
        'setup': lambda: setup_tunnel(port),
        'start': start_tunnel,
        'status': tunnel_status,
        'temp': lambda: adhoc_tunnel(port),
    }

    fn = cmds.get(cmd)
    if fn:
        fn()
    else:
        print(f'  Unknown command: {cmd}')
        sys.exit(1)


if __name__ == '__main__':
    main()
