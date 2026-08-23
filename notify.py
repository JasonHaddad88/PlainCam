#!/usr/bin/env python3
"""
PlainCam - Email notifications (temp-tunnel URL changes, battery, storage)

Off by default.

Settings live in ~/.config/plaincam/notify.ini, NOT in the repo's config.ini.
That file is git-tracked, so an SMTP app password written there would be
published on the next `git push`. The private file is created with 0600
permissions. PLAINCAM_SMTP_PASSWORD overrides the stored password.
"""

import os, sys, smtplib, configparser
from email.message import EmailMessage
from pathlib import Path

CONFIG_DIR = Path.home() / '.config' / 'plaincam'
NOTIFY_CONFIG = CONFIG_DIR / 'notify.ini'
LEGACY_CONFIG = Path(__file__).parent / 'config.ini'

DEFAULTS = {
    'enabled': 'false',
    'smtp_host': 'smtp.gmail.com',
    'smtp_port': '587',
    'smtp_user': '',
    'smtp_password': '',
    'to_addr': '',
}


def load_notify_config():
    cfg = configparser.ConfigParser()
    cfg.read_dict({'notify': DEFAULTS})
    if NOTIFY_CONFIG.exists():
        cfg.read(NOTIFY_CONFIG)
    return cfg['notify']


def _migrate_from_config_ini():
    """Move any [notify] block out of the tracked config.ini into the private
    file, so an already-saved password stops being a push away from public."""
    if not LEGACY_CONFIG.exists():
        return False
    legacy = configparser.ConfigParser()
    try:
        legacy.read(LEGACY_CONFIG)
    except configparser.Error:
        return False
    if not legacy.has_section('notify'):
        return False

    old = dict(legacy['notify'])
    had_secret = bool(old.get('smtp_password'))
    if any(old.get(k) for k in ('smtp_user', 'smtp_password', 'to_addr')) or \
            old.get('enabled', 'false').lower() == 'true':
        cfg = configparser.ConfigParser()
        cfg.read_dict({'notify': DEFAULTS})
        if NOTIFY_CONFIG.exists():
            cfg.read(NOTIFY_CONFIG)
        for key, value in old.items():
            if value:
                cfg['notify'][key] = value
        _write_private(cfg)
        print(f'  [notify] Migrated settings from config.ini -> {NOTIFY_CONFIG}')

    # Strip the section from the tracked file either way.
    legacy.remove_section('notify')
    with open(LEGACY_CONFIG, 'w') as f:
        legacy.write(f)
    if had_secret:
        print('  [!] An SMTP password was found in config.ini and has been moved.')
        print('      If config.ini was ever committed or pushed, rotate that')
        print('      app password now — git history still contains it.')
    return True


def _write_private(cfg):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with open(NOTIFY_CONFIG, 'w') as f:
        cfg.write(f)
    try:
        os.chmod(NOTIFY_CONFIG, 0o600)
    except OSError:
        pass


def send_email(subject, body):
    """Best-effort — never raises. Returns True if a mail was sent."""
    n = load_notify_config()
    if not n.getboolean('enabled', fallback=False):
        return False

    user = n.get('smtp_user', '')
    password = os.environ.get('PLAINCAM_SMTP_PASSWORD', n.get('smtp_password', ''))
    to_addr = n.get('to_addr', '') or user
    host = n.get('smtp_host', 'smtp.gmail.com')
    port = n.getint('smtp_port', fallback=587)

    if not (user and password and to_addr):
        print('  [notify] Enabled but smtp_user/password/to_addr missing — skipping.')
        return False

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = user
    msg['To'] = to_addr
    msg.set_content(body)

    try:
        with smtplib.SMTP(host, port, timeout=15) as s:
            s.starttls()
            s.login(user, password)
            s.send_message(msg)
        print(f'  [notify] Email sent to {to_addr}: {subject}')
        return True
    except Exception as e:
        print(f'  [notify] Failed to send email: {e}')
        return False


def setup_wizard():
    print('  PlainCam email notification setup')
    print('  (For Gmail: enable 2-Step Verification, then create an App')
    print('   Password at https://myaccount.google.com/apppasswords)')
    print('')
    _migrate_from_config_ini()

    user = input('  SMTP username (your email address): ').strip()
    to_addr = input(f'  Send notifications to [{user}]: ').strip() or user
    host = input('  SMTP host [smtp.gmail.com]: ').strip() or 'smtp.gmail.com'
    port = input('  SMTP port [587]: ').strip() or '587'
    password = input('  App password (blank = use PLAINCAM_SMTP_PASSWORD env var): ').strip()

    cfg = configparser.ConfigParser()
    cfg.read_dict({'notify': DEFAULTS})
    if NOTIFY_CONFIG.exists():
        cfg.read(NOTIFY_CONFIG)
    cfg['notify'].update({
        'enabled': 'true',
        'smtp_host': host,
        'smtp_port': port,
        'smtp_user': user,
        'to_addr': to_addr,
        'smtp_password': password,
    })
    _write_private(cfg)

    print('')
    print(f'  Saved to {NOTIFY_CONFIG} (mode 600, outside the git repo).')
    if not password:
        print('  No password stored. Export it before the watchdog starts:')
        print('    export PLAINCAM_SMTP_PASSWORD="your-app-password"')


def main():
    if len(sys.argv) < 2:
        print('  Usage:')
        print('    python notify.py setup     Interactive SMTP setup wizard')
        print('    python notify.py test      Send a test email')
        print('    python notify.py migrate   Move [notify] out of config.ini')
        sys.exit(1)

    cmd = sys.argv[1]
    if cmd == 'setup':
        setup_wizard()
    elif cmd == 'test':
        ok = send_email('PlainCam test notification',
                        'If you got this, PlainCam email notifications are working.')
        sys.exit(0 if ok else 1)
    elif cmd == 'migrate':
        if not _migrate_from_config_ini():
            print('  Nothing to migrate.')
    else:
        print(f'  Unknown command: {cmd}')
        sys.exit(1)


if __name__ == '__main__':
    main()
