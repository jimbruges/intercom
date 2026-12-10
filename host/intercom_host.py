#!/usr/bin/env python3
"""INTERCOM host helper: the few things the App Lab container can't do.

Runs on the board as root (installed by host/setup.sh as intercom-host.service):

  * a unix socket API in the app's data/ folder for the app:
      GET  /status            hotspot / Wi-Fi state, clock
      GET  /clock             {"ntp_synced": bool}: whether the internet has set the clock
      POST /time              {"epoch": s, "tz": "Europe/London"}: sets the board's clock
      POST /hotspot           {"on": true|false}: the INTERCOM hotspot, or back to saved Wi-Fi
      GET  /wifi/scan         networks in range
      POST /wifi/connect      {"ssid":, "password":}: join a network (leaves the hotspot)
  * the captive portal: port 80 answers every request with a small page that
    sends the phone's time to the app, then opens the web UI (port 7000). Phones
    open it on their own when they join the hotspot (Android: "Sign in to
    network"), so any phone that joins sets the clock, the UNO Q having no
    battery-backed one. After a power cut systemd-timesyncd restores the time it
    saved each minute, which is behind by however long the power was off.

Standard library only.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn, UnixStreamServer

APP_DIR = Path(os.environ.get("INTERCOM_APP_DIR", Path(__file__).resolve().parent.parent))
SOCK = APP_DIR / "data" / "host.sock"
ENV = Path("/etc/intercom/portal.env")
APP_PORT = int(os.environ.get("APP_PORT", "7000"))
AP_IP = os.environ.get("AP_IP", "10.42.0.1")
RUN_AS_UID = int(os.environ.get("RUN_AS_UID", "1000"))


def env() -> dict:
    out = {"SSID": "INTERCOM", "CON": "intercom-ap", "AP_IP": AP_IP}
    try:
        for line in ENV.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def run(*args: str, timeout: float = 30) -> str:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=True).stdout


def hotspot_state() -> str:
    try:
        out = run("nmcli", "-t", "-f", "GENERAL.STATE", "con", "show", env()["CON"], timeout=5)
        return "on" if "activated" in out else "off"
    except (subprocess.SubprocessError, OSError):
        return "missing"


def wifi_state() -> dict:
    try:
        out = run("nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi", timeout=10)
        for line in out.splitlines():
            parts = line.split(":")
            if parts and parts[0] == "yes":
                return {"ssid": parts[1], "signal": int(parts[2] or 0)}
    except (subprocess.SubprocessError, OSError, ValueError):
        pass
    return {"ssid": "", "signal": 0}


def online() -> bool:
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=2).close()
        return True
    except OSError:
        return False


class Api(BaseHTTPRequestHandler):
    def _reply(self, code: int, data: dict) -> None:
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def address_string(self) -> str:  # unix sockets have no client address
        return "app"

    def log_message(self, fmt, *args) -> None:
        pass

    def do_GET(self) -> None:
        try:
            if self.path == "/clock":
                self._reply(200, {"ntp_synced": ntp_synced()})
            elif self.path == "/status":
                e = env()
                self._reply(200, {"hotspot": hotspot_state(), "ssid": e.get("SSID"), "portal": f"http://{e.get('AP_IP')}/",
                                  "wifi": wifi_state(), "online": online(), "time": time.time(),
                                  "ntp_synced": ntp_synced()})
            elif self.path == "/wifi/scan":
                out = run("nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "dev", "wifi", "list", "--rescan", "yes", timeout=40)
                nets = {}
                for line in out.splitlines():
                    ssid, sig, sec = (line.rsplit(":", 2) + ["", ""])[:3]
                    if ssid and (ssid not in nets or int(sig or 0) > nets[ssid]["signal"]):
                        nets[ssid] = {"ssid": ssid, "signal": int(sig or 0), "secure": bool(sec)}
                self._reply(200, {"networks": sorted(nets.values(), key=lambda n: -n["signal"])})
            else:
                self._reply(404, {"detail": "not found"})
        except Exception as err:  # noqa: BLE001
            self._reply(500, {"detail": str(err)})

    def do_POST(self) -> None:
        try:
            body = self._body()
            if self.path == "/time":
                epoch = float(body["epoch"])
                if not 1.7e9 < epoch < 4e9:
                    raise ValueError("implausible time")
                tz = str(body.get("tz") or "")
                if tz and Path("/usr/share/zoneinfo", tz).exists() and ".." not in tz:
                    run("timedatectl", "set-timezone", tz)
                # NTP would undo it the moment there's internet, which is fine: that's right too
                run("date", "-u", "-s", "@%d" % int(epoch))
                self._reply(200, {"ok": True})
            elif self.path == "/hotspot":
                e = env()
                if body.get("on"):
                    run("nmcli", "con", "modify", e["CON"], "connection.autoconnect", "yes", "connection.autoconnect-priority", "100")
                    run("nmcli", "con", "up", e["CON"], timeout=40)
                else:
                    run("nmcli", "con", "modify", e["CON"], "connection.autoconnect", "no")
                    subprocess.run(["nmcli", "con", "down", e["CON"]], capture_output=True, timeout=30)
                self._reply(200, {"hotspot": hotspot_state()})
            elif self.path == "/wifi/connect":
                ssid = str(body.get("ssid", "")).strip()
                if not ssid:
                    raise ValueError("no network chosen")
                args = ["nmcli", "dev", "wifi", "connect", ssid]
                if body.get("password"):
                    args += ["password", str(body["password"])]
                e = env()
                subprocess.run(["nmcli", "con", "modify", e["CON"], "connection.autoconnect", "no"], capture_output=True, timeout=10)
                # answer first: joining takes the hotspot down, and with it the phone asking
                self._reply(200, {"ok": True, "detail": f"joining {ssid}; the hotspot goes off"})
                threading.Thread(target=lambda: subprocess.run(args, capture_output=True, timeout=60), daemon=True).start()
            else:
                self._reply(404, {"detail": "not found"})
        except Exception as err:  # noqa: BLE001
            self._reply(400, {"detail": str(err)})


class UnixHTTPServer(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True

    def get_request(self):
        request, _ = super().get_request()
        return request, ("app", 0)


def ntp_synced() -> bool:
    try:
        return run("timedatectl", "show", "-p", "NTPSynchronized", "--value", timeout=5).strip() == "yes"
    except Exception:  # noqa: BLE001
        return False


def forward_time(epoch_ms: float, tz: str) -> None:
    """A phone's clock, from the portal page, to the app (which sets the board's clock through /time)."""
    import urllib.request

    if not 1.7e12 < epoch_ms < 4e12:
        return
    req = urllib.request.Request(f"http://127.0.0.1:{APP_PORT}/api/time", method="POST",
                                 data=json.dumps({"epoch_ms": epoch_ms, "tz": tz[:64]}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except OSError as err:
        print(f"couldn't pass the phone's time to the app: {err}", flush=True)


class Redirect(BaseHTTPRequestHandler):
    """Port 80, the captive portal. Phones probe it when they join the hotspot; anything but
    their expected answer makes them open this page, which first sends the phone's time
    (the board has no battery-backed clock) and then opens the web UI."""

    def _send(self, body: bool) -> None:
        target = f"http://{env().get('AP_IP', AP_IP)}:{APP_PORT}/"
        page = (f'<!doctype html><meta name=viewport content="width=device-width"><title>INTERCOM</title>'
                f'<body style="font:16px system-ui;padding:24px"><p><a href="{target}">Open INTERCOM settings</a></p>'
                '<script>const go=()=>location.replace(' + json.dumps(target) + ');'
                'setTimeout(go,1500);'
                'fetch("/clock",{method:"POST",headers:{"Content-Type":"text/plain"},body:JSON.stringify('
                '{epoch_ms:Date.now(),tz:Intl.DateTimeFormat().resolvedOptions().timeZone})}).finally(go)</script>').encode()
        self.send_response(200)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        if body:
            self.wfile.write(page)

    def do_GET(self) -> None:
        self._send(True)

    def do_POST(self) -> None:
        if self.path == "/clock":
            try:
                n = min(int(self.headers.get("Content-Length", 0)), 512)
                d = json.loads(self.rfile.read(n) or b"{}")
                forward_time(float(d["epoch_ms"]), str(d.get("tz") or ""))
            except (ValueError, KeyError, TypeError):
                pass
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._send(True)

    def do_HEAD(self) -> None:
        self._send(False)

    def log_message(self, fmt, *args) -> None:
        pass


def serve_redirect() -> None:
    while True:
        try:
            ThreadingHTTPServer(("0.0.0.0", 80), Redirect).serve_forever()
        except OSError as err:
            print(f"port 80 busy ({err}); retrying in 10 s", flush=True)
            time.sleep(10)


def main() -> None:
    SOCK.parent.mkdir(parents=True, exist_ok=True)
    try:
        SOCK.unlink()
    except FileNotFoundError:
        pass
    server = UnixHTTPServer(str(SOCK), Api)
    # the app's container runs as the board's user: let it connect
    os.chown(SOCK, RUN_AS_UID, RUN_AS_UID)
    os.chmod(SOCK, 0o660)
    threading.Thread(target=serve_redirect, daemon=True).start()
    print(f"intercom-host: {SOCK}, portal on :80 -> :{APP_PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
