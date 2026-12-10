"""Talks to the INTERCOM host helper (host/intercom_host.py) on the board.

The app runs in a container that can't set the board's clock or manage its
Wi-Fi, so a small helper does that, outside App Lab. It listens on a socket
file in the app's data/ folder, which the container shares. Without the
helper the app still runs: the clock falls back to an offset (clock.py) and
the Wi-Fi panel says how to install it.
"""

from __future__ import annotations

import http.client
import json
import socket
from pathlib import Path

SOCKET = Path(__file__).resolve().parent.parent / "data" / "host.sock"
INSTALL = "sudo ./host/setup.sh"


class _Conn(http.client.HTTPConnection):
    def __init__(self, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(SOCKET))


def call(method: str, path: str, body: dict | None = None, timeout: float = 10) -> dict:
    if not SOCKET.exists():
        raise ConnectionError(f"The host helper isn't installed. On the board, in the app folder, run: {INSTALL}")
    conn = _Conn(timeout)
    try:
        payload = json.dumps(body).encode() if body is not None else None
        conn.request(method, path, body=payload, headers={"Content-Type": "application/json"} if payload else {})
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"{}")
    except OSError as err:
        raise ConnectionError(f"The host helper isn't answering ({err}). Check: journalctl -u intercom-host") from err
    finally:
        conn.close()
    if resp.status >= 400:
        raise RuntimeError(data.get("detail") or f"HTTP {resp.status}")
    return data


def status() -> dict:
    try:
        return {"installed": True, **call("GET", "/status", timeout=5)}
    except (ConnectionError, RuntimeError) as err:
        return {"installed": False, "detail": str(err), "install": INSTALL}


def ntp_synced() -> bool | None:
    """Whether the internet set the board's clock (None: no helper to ask)."""
    try:
        return bool(call("GET", "/clock", timeout=8).get("ntp_synced"))
    except (ConnectionError, RuntimeError):
        return None


def set_time(epoch: float, tz: str) -> bool:
    try:
        call("POST", "/time", {"epoch": epoch, "tz": tz}, timeout=10)
        return True
    except (ConnectionError, RuntimeError):
        return False
