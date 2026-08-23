#!/usr/bin/env python3
"""
PlainCam - Battery & storage health checks.

Run periodically by wifi-watchdog.sh (or manually: `python healthcheck.py`).
Emails via notify.py when battery is low and discharging, or free storage
drops below a threshold. Only re-alerts after the condition clears and trips
again, so it doesn't spam.
"""

import json, shutil, subprocess, configparser
from pathlib import Path

HERE = Path(__file__).parent
CONFIG_PATH = HERE / 'config.ini'
STATE_PATH = Path.home() / '.config' / 'plaincam' / 'health_state.json'


def load_health_config():
    cfg = configparser.ConfigParser()
    cfg.read_dict({
        'health': {
            'battery_threshold': '15',
            'storage_threshold_mb': '500',
            'storage_path': '/sdcard/DCIM/PlainCam',
        }
    })
    if CONFIG_PATH.exists():
        cfg.read(CONFIG_PATH)
    return cfg['health']


def load_state():
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {'battery_alerted': False, 'storage_alerted': False}


def save_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state))


def get_battery():
    if not shutil.which('termux-battery-status'):
        return None
    try:
        out = subprocess.run(['termux-battery-status'], capture_output=True,
                             text=True, timeout=10)
        return json.loads(out.stdout)
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError):
        return None


def get_free_mb(path):
    try:
        return shutil.disk_usage(path).free / (1024 * 1024)
    except OSError:
        return None


def check():
    cfg = load_health_config()
    state = load_state()
    changed = False

    battery = get_battery()
    if battery:
        pct = battery.get('percentage')
        status = battery.get('status', '')
        threshold = cfg.getint('battery_threshold')
        low = pct is not None and pct < threshold and status != 'CHARGING'
        if low and not state['battery_alerted']:
            import notify
            notify.send_email(
                'PlainCam: low battery',
                f'Battery at {pct}% and not charging. The camera may go offline soon.')
            state['battery_alerted'] = True
            changed = True
        elif not low and state['battery_alerted']:
            state['battery_alerted'] = False
            changed = True

    # Check the nearest existing ancestor rather than creating directories as
    # a side effect of a health check — the target may not exist until
    # recording is enabled, and /sdcard may not be granted at all.
    storage_path = Path(cfg.get('storage_path'))
    probe = storage_path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    free_mb = get_free_mb(probe)
    if free_mb is not None:
        threshold_mb = cfg.getint('storage_threshold_mb')
        low = free_mb < threshold_mb
        if low and not state['storage_alerted']:
            import notify
            notify.send_email(
                'PlainCam: low storage',
                f'Only {free_mb:.0f}MB free at {storage_path}. '
                'Recordings/motion snapshots may start failing.')
            state['storage_alerted'] = True
            changed = True
        elif not low and state['storage_alerted']:
            state['storage_alerted'] = False
            changed = True

    if changed:
        save_state(state)

    return {'battery': battery, 'free_mb': free_mb}


def main():
    # Runs on a loop from the watchdog — a failure here must never be fatal.
    try:
        print(json.dumps(check(), indent=2, default=str))
    except Exception as e:
        print(json.dumps({'error': str(e)}))


if __name__ == '__main__':
    main()
