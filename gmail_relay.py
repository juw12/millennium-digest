"""Millennium's own copy of the Gmail relay sender (it can only send to juwpegatron@gmail.com).

Until 27 Nov 2026 notify_juwen.py borrowed this from the job digest folder on the Desktop. That folder
moved to the Mac, so the sender lives here now. The relay address and its secret are in gmail_sender.bin
next to this file: protected by Windows for this user only (DPAPI) and git-ignored.
"""
import json
from pathlib import Path

import requests
import win32crypt

RELAY_FILE = Path(__file__).resolve().parent / "gmail_sender.bin"


def load_gmail_relay():
    """Returns {"url": ..., "secret": ...} read from the protected file."""
    protected = RELAY_FILE.read_bytes()
    _description, plain = win32crypt.CryptUnprotectData(protected, None, None, None, 0)
    relay = json.loads(plain.decode("utf-8"))
    if not relay.get("url") or not relay.get("secret"):
        raise RuntimeError(f"{RELAY_FILE.name} has no relay address or secret")
    return relay


def send_via_gmail(config, subject, html_body):
    """Sends one mail to Juwen through the relay. `config` is unused (kept so old callers still fit)."""
    relay = load_gmail_relay()
    response = requests.post(
        relay["url"],
        json={"secret": relay["secret"], "subject": subject, "html": html_body},
        timeout=120,
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(f"the Gmail relay refused the mail: {result.get('error', 'no reason given')}")
    return result
