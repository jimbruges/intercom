#!/usr/bin/env python3
"""INTERCOM host helper: the few things the App Lab container can't do.

Runs on the board as root (installed by host/setup.sh as intercom-host.service):

  * a unix socket API in the app's data/ folder for the app:
      GET  /status            hotspot / Wi-Fi state, clock
      GET  /clock             {"ntp_synced": bool}: whether the internet has set the clock
      POST /time              {"epoch": s, "tz": "Europe/London"}: sets the board's clock
      POST /hotspot           {"on": true|false}: the INTERCOM hotspot
      GET  /wifi/scan         networks in range
      POST /wifi/connect      {"ssid":, "password":}: join a network
  * the hotspot runs on its own interface, ap0, made beside wlan0 on the same
    radio (wifi_iface.py), so the board stays on a normal network at the same
    time: internet, NTP time, model downloads. The UNO Q's chip allows it on two
    channels; the hotspot is on 2.4 GHz channel 6 (5 GHz wouldn't start), and the
    radio takes turns between the two. A chip that can't do both falls back to
    the hotspot on wlan0, which takes the board off its Wi-Fi.
  * `python3 intercom_host.py hotspot on|off|status` does the same from a shell
    (as root): /usr/local/bin/intercom-portal calls it.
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
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn, UnixStreamServer

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wifi_iface  # noqa: E402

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


_ap_iface: str | None = None
_hotspot_lock = threading.Lock()


def ap_iface() -> str | None:
    """ap0 (beside wlan0, which stays on Wi-Fi) if the chip allows both at once, else wlan0.
    None while the Wi-Fi driver isn't up yet (early in a boot): asked again next time, as
    guessing wlan0 then would put the hotspot on wlan0 and take the board off its network."""
    global _ap_iface
    if _ap_iface is None:
        try:
            if not wifi_iface.exists("wlan0"):
                return None
            combos = wifi_iface.combinations()
            if not combos:
                return None
            _ap_iface = "ap0" if wifi_iface.station_and_ap(channels=2) else "wlan0"
        except OSError:
            return None
    return _ap_iface


def concurrent() -> bool:
    return ap_iface() == "ap0"


def hotspot_wanted() -> bool:
    try:
        return run("nmcli", "-g", "connection.autoconnect", "con", "show", env()["CON"], timeout=5).strip() == "yes"
    except (subprocess.SubprocessError, OSError):
        return False


def hotspot_up() -> str:
    with _hotspot_lock:
        con, iface = env()["CON"], ap_iface()
        if iface is None:
            raise RuntimeError("the Wi-Fi isn't ready yet")
        if iface != "wlan0":
            if wifi_iface.add(iface):
                for _ in range(20):  # NetworkManager takes a moment to see it
                    if iface in run("nmcli", "-t", "-f", "DEVICE", "dev", timeout=5).split():
                        break
                    time.sleep(0.5)
            subprocess.run(["nmcli", "dev", "set", iface, "managed", "yes"], capture_output=True, timeout=10)
        run("nmcli", "con", "modify", con, "connection.interface-name", iface,
            "connection.autoconnect", "yes", "connection.autoconnect-priority", "100")
        run("nmcli", "con", "up", con, "ifname", iface, timeout=60)
        return hotspot_state()


def hotspot_down() -> str:
    with _hotspot_lock:
        con, iface = env()["CON"], ap_iface()
        subprocess.run(["nmcli", "con", "modify", con, "connection.autoconnect", "no"], capture_output=True, timeout=10)
        subprocess.run(["nmcli", "con", "down", con], capture_output=True, timeout=30)
        if iface != "wlan0" and wifi_iface.exists("ap0"):
            # gone, so nothing else (a saved Wi-Fi network) can claim it while the hotspot's off
            wifi_iface.delete(iface)
        return hotspot_state()


def pin_hotspot() -> None:
    """With ap0, the hotspot's saved profile must name ap0: a profile left naming wlan0 (from
    an older version, or a boot that came up before the Wi-Fi driver) is one NetworkManager
    starts on wlan0 by itself at the next boot, taking the board off its network."""
    con = env()["CON"]
    try:
        if run("nmcli", "-g", "connection.interface-name", "con", "show", con, timeout=5).strip() != "ap0":
            run("nmcli", "con", "modify", con, "connection.interface-name", "ap0", timeout=10)
            print("hotspot profile pinned to ap0", flush=True)
    except (subprocess.SubprocessError, OSError) as err:
        print(f"couldn't pin the hotspot to ap0: {err}", flush=True)


def keep_hotspot() -> None:
    """ap0 doesn't survive a reboot, and NetworkManager can't make it: bring the hotspot
    back whenever it's meant to be on and isn't."""
    while True:
        try:
            if concurrent():
                pin_hotspot()
            if hotspot_wanted() and hotspot_state() != "on" and ap_iface():
                print(f"hotspot meant to be on: starting it on {ap_iface()}", flush=True)
                hotspot_up()
        except Exception as err:  # noqa: BLE001
            print(f"hotspot didn't start: {err}", flush=True)
        time.sleep(30)


def hotspot_state() -> str:
    try:
        out = run("nmcli", "-t", "-f", "GENERAL.STATE", "con", "show", env()["CON"], timeout=5)
        return "on" if "activated" in out else "off"
    except (subprocess.SubprocessError, OSError):
        return "missing"


def wifi_state() -> dict:
    try:
        out = run("nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi", "list", "ifname", "wlan0", "--rescan", "no", timeout=10)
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
                                  "ntp_synced": ntp_synced(), "concurrent": concurrent(), "ap_iface": ap_iface()})
            elif self.path == "/wifi/scan":
                out = run("nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "dev", "wifi", "list", "ifname", "wlan0", "--rescan", "yes", timeout=40)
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
                self._reply(200, {"hotspot": hotspot_up() if body.get("on") else hotspot_down()})
            elif self.path == "/wifi/connect":
                ssid = str(body.get("ssid", "")).strip()
                if not ssid:
                    raise ValueError("no network chosen")
                saved = saved_wifi(ssid)
                if saved and not body.get("password"):
                    # `dev wifi connect` without a password fails on a saved network
                    # ("key-mgmt: property is missing"): bring the saved profile up instead
                    args = ["nmcli", "con", "up", "uuid", saved, "ifname", "wlan0"]
                else:
                    args = ["nmcli", "dev", "wifi", "connect", ssid]
                    if body.get("password"):
                        args += ["password", str(body["password"])]
                    args += ["ifname", "wlan0"]
                if concurrent():
                    self._reply(200, {"ok": True, "detail": f"joining {ssid}; the hotspot stays on"})
                else:
                    e = env()
                    subprocess.run(["nmcli", "con", "modify", e["CON"], "connection.autoconnect", "no"], capture_output=True, timeout=10)
                    # answer first: joining takes the hotspot down, and with it the phone asking
                    self._reply(200, {"ok": True, "detail": f"joining {ssid}; the hotspot goes off"})
                threading.Thread(target=lambda: subprocess.run(args, capture_output=True, timeout=60), daemon=True).start()
            else:
                self._reply(404, {"detail": "not found"})
        except Exception as err:  # noqa: BLE001
            self._reply(400, {"detail": str(err)})


def saved_wifi(ssid: str) -> str | None:
    """The uuid of a saved Wi-Fi profile for this network (not the hotspot's), if any."""
    try:
        for line in run("nmcli", "-t", "-f", "UUID,TYPE,NAME", "con", "show", timeout=10).splitlines():
            uuid, typ, name = (line.split(":", 2) + ["", ""])[:3]
            if typ != "802-11-wireless" or name == env().get("CON"):
                continue
            if run("nmcli", "-g", "802-11-wireless.ssid", "con", "show", "uuid", uuid, timeout=5).strip() == ssid:
                return uuid
    except (subprocess.SubprocessError, OSError):
        pass
    return None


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


def own_names() -> set[str]:
    """Every address and name this board answers to: its IPs on any network, and its hostname."""
    names = {"localhost", "127.0.0.1", socket.gethostname().lower(), socket.gethostname().lower() + ".local"}
    try:
        out = subprocess.run(["ip", "-o", "addr", "show"], capture_output=True, text=True, timeout=3).stdout
        for line in out.splitlines():
            parts = line.split()
            if "inet" in parts:
                names.add(parts[parts.index("inet") + 1].split("/")[0])
            elif "inet6" in parts:
                names.add("[" + parts[parts.index("inet6") + 1].split("/")[0] + "]")
    except (OSError, subprocess.SubprocessError):
        pass
    return names


class Redirect(BaseHTTPRequestHandler):
    """Port 80. Typing the board's address (any of its IPs, or intercom.local) opens the web UI
    on :APP_PORT. On the hotspot it's also the captive portal: phones probe it when they join;
    anything but their expected answer makes them open this page. Either way the page first
    sends the phone's time (the board has no battery-backed clock), then opens the web UI."""

    def _send(self, body: bool) -> None:
        ap_ip = env().get("AP_IP", AP_IP)
        raw = self.headers.get("Host") or ""
        host = raw.lower().rsplit(":", 1)[0] if not raw.endswith("]") else raw.lower()
        if host != ap_ip and host in own_names():
            ap_ip = host  # someone typed the board's address on another network: open the web UI there
        elif host != ap_ip:
            # A phone's connectivity check (connectivitycheck.gstatic.com, captive.apple.com, ...):
            # redirect to the board's own address. Answering here instead makes Android open
            # the probe's own URL, and www.google.com is HTTPS-only in its browser, so it fails.
            print(f"portal: {self.client_address[0]} checked {host}{self.path[:40]} -> redirected", flush=True)
            self.send_response(302)
            self.send_header("Location", f"http://{ap_ip}/")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        target = f"http://{ap_ip}:{APP_PORT}/"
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
                print(f"portal: {self.client_address[0]} sent its time ({d.get('tz')})", flush=True)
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
    threading.Thread(target=keep_hotspot, daemon=True).start()
    iface = ap_iface()
    print(f"intercom-host: {SOCK}, portal on :80 -> :{APP_PORT}, hotspot on "
          + (f"{iface}{' beside wlan0' if iface == 'ap0' else ' (takes wlan0 off Wi-Fi)'}" if iface else
             "ap0 or wlan0 once the Wi-Fi driver is up"), flush=True)
    server.serve_forever()


def cli(args: list[str]) -> None:
    what = args[1] if len(args) > 1 else "status"
    if what == "on":
        print(f"hotspot {hotspot_up()} on {ap_iface()}")
    elif what == "off":
        print(f"hotspot {hotspot_down()}")
    else:
        e = env()
        print(f"hotspot {hotspot_state()} on {ap_iface()}   ssid {e.get('SSID')}   portal http://{e.get('AP_IP')}/")
        w = wifi_state()
        print(f"wifi    {w['ssid'] or 'not connected'}" + ("   (stays on with the hotspot)" if concurrent() else ""))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "hotspot":
        cli(sys.argv[1:])
    else:
        main()
