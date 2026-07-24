#!/usr/bin/env python3
"""
PlainCam - Email notifications (e.g. new temp-tunnel URL after a reboot)

Off by default. Reads SMTP settings from config.ini [notify]. The SMTP
password can also be supplied via the PLAINCAM_SMTP_PASSWORD env var instead
of being stored in config.ini.
"""

import os, sys, smtplib, configparser
from email.mime.text import MIMEText
from pathlib import Path

HERE = Path(__file__).parent
CONFIG_PATH = HERE / 'config.ini'


def load_notify_config():
    cfg = configparser.ConfigParser()
    cfg.read_dict({
        'notify': {
            'enabled': 'false',
            'smtp_host': 'smtp.gmail.com',
            'smtp_port': '587',
            'smtp_user': '',
            'smtp_password': '',
            'to_addr': '',
        }
    })
    if CONFIG_PATH.exists():
        cfg.read(CONFIG_PATH)
    return cfg['notify']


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
        print('  [notify] Email enabled but smtp_user/smtp_password/to_addr missing — skipping.')
        return False

    msg = MIMEText(body)
    msg['Subject'] = subject
    msg['From'] = user
    msg['To'] = to_addr

    try:
        with smtplib.SMTP(host, port, timeout=15) as s:
            s.starttls()
            s.login(user, password)
            s.sendmail(user, [to_addr], msg.as_string())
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
    user = input('  SMTP username (your email address): ').strip()
    to_addr = input(f'  Send notifications to [{user}]: ').strip() or user
    password = input('  App password (leave blank to set PLAINCAM_SMTP_PASSWORD env var instead): ').strip()

    cfg = configparser.ConfigParser()
    if CONFIG_PATH.exists():
        cfg.read(CONFIG_PATH)
    if not cfg.has_section('notify'):
        cfg.add_section('notify')
    cfg['notify']['enabled'] = 'true'
    cfg['notify']['smtp_host'] = 'smtp.gmail.com'
    cfg['notify']['smtp_port'] = '587'
    cfg['notify']['smtp_user'] = user
    cfg['notify']['to_addr'] = to_addr

    if password:
        cfg['notify']['smtp_password'] = password
        print('')
        print('  [!] App password will be stored in plaintext in config.ini.')
        print('      Keep this repo private. To avoid that, clear smtp_password')
        print('      in config.ini and instead set:')
        print('        export PLAINCAM_SMTP_PASSWORD="your-app-password"')
    else:
        cfg['notify']['smtp_password'] = ''
        print('')
        print('  [*] No password saved. Set PLAINCAM_SMTP_PASSWORD before the')
        print('      watchdog starts, e.g. in ~/.bashrc or the boot script.')

    with open(CONFIG_PATH, 'w') as f:
        cfg.write(f)
    print(f'  Saved to {CONFIG_PATH}')


def main():
    if len(sys.argv) < 2:
        print('  Usage:')
        print('    python notify.py setup   Interactive SMTP setup wizard')
        print('    python notify.py test    Send a test email')
        sys.exit(1)

    cmd = sys.argv[1]
    if cmd == 'setup':
        setup_wizard()
    elif cmd == 'test':
        ok = send_email('PlainCam test notification',
                         'If you got this, PlainCam email notifications are working.')
        sys.exit(0 if ok else 1)
    else:
        print(f'  Unknown command: {cmd}')
        sys.exit(1)


if __name__ == '__main__':
    main()
