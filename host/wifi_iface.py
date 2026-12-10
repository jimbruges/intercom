"""A second Wi-Fi interface for the hotspot, so the board can stay on a normal
network at the same time (the UNO Q's WCN3990 allows a station and an access
point together, on the same channel or on two). Talks to the kernel's nl80211
directly, so nothing needs installing (no `iw`). Creating and deleting an
interface needs root; reading doesn't.

    python3 wifi_iface.py                  what the chip allows at once
    sudo python3 wifi_iface.py add ap0     the hotspot's interface, beside wlan0
    sudo python3 wifi_iface.py del ap0

Standard library only.
"""

from __future__ import annotations

import os
import socket
import struct
import sys
from pathlib import Path

NETLINK_GENERIC = 16
NLM_F_REQUEST, NLM_F_ACK, NLM_F_DUMP = 1, 4, 0x300
CMD_GET_WIPHY, CMD_NEW_INTERFACE, CMD_DEL_INTERFACE = 1, 7, 8
ATTR_WIPHY, ATTR_IFINDEX, ATTR_IFNAME, ATTR_IFTYPE, ATTR_MAC = 1, 3, 4, 5, 6
ATTR_INTERFACE_COMBINATIONS, ATTR_SPLIT_WIPHY_DUMP = 120, 174
IFTYPE_STATION, IFTYPE_AP = 2, 3
IFTYPES = {1: "adhoc", 2: "station", 3: "ap", 8: "p2p-client", 9: "p2p-go", 10: "p2p-device"}


def _attrs(buf: bytes) -> list[tuple[int, bytes]]:
    out, i = [], 0
    while i + 4 <= len(buf):
        ln, ty = struct.unpack_from("HH", buf, i)
        if ln < 4:
            break
        out.append((ty & 0x3FFF, buf[i + 4:i + ln]))
        i += (ln + 3) & ~3
    return out


def _attr(ty: int, data: bytes) -> bytes:
    ln = 4 + len(data)
    return struct.pack("HH", ln, ty) + data + b"\0" * ((4 - ln % 4) % 4)


def _u32(ty: int, v: int) -> bytes:
    return _attr(ty, struct.pack("I", v))


class _Genl:
    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, NETLINK_GENERIC)
        self.sock.bind((0, 0))
        self.seq = 0
        fam = self.request(16, 3, _attr(2, b"nl80211\0"), NLM_F_REQUEST)  # CTRL_CMD_GETFAMILY
        self.family = struct.unpack("H", dict(_attrs(fam[0]))[1][:2])[0]

    def request(self, family: int, cmd: int, payload: bytes, flags: int) -> list[bytes]:
        self.seq += 1
        body = struct.pack("BBH", cmd, 1, 0) + payload
        self.sock.send(struct.pack("IHHII", 16 + len(body), family, flags, self.seq, 0) + body)
        msgs: list[bytes] = []
        while True:
            data = self.sock.recv(1 << 20)
            i = 0
            while i < len(data):
                ln, ty, _fl, _seq, _pid = struct.unpack_from("IHHII", data, i)
                if ty == 3:  # NLMSG_DONE
                    return msgs
                if ty == 2:  # NLMSG_ERROR: 0 is the ack
                    err = struct.unpack_from("i", data, i + 16)[0]
                    if err:
                        raise OSError(-err, os.strerror(-err))
                    return msgs
                msgs.append(data[i + 20:i + ln])
                i += (ln + 3) & ~3
            if not flags & NLM_F_DUMP and msgs:
                return msgs

    def nl80211(self, cmd: int, payload: bytes, flags: int = NLM_F_REQUEST | NLM_F_ACK) -> list[bytes]:
        return self.request(self.family, cmd, payload, flags)


def phy_index(base: str = "wlan0") -> int:
    return int(Path(f"/sys/class/net/{base}/phy80211/index").read_text())


def exists(name: str) -> bool:
    return Path(f"/sys/class/net/{name}").exists()


def ap_mac(base: str = "wlan0") -> bytes:
    """wlan0's address with the locally-administered bit set: the hotspot needs its own."""
    mac = bytearray(bytes.fromhex(Path(f"/sys/class/net/{base}/address").read_text().strip().replace(":", "")))
    mac[0] = (mac[0] | 0x02) & 0xFE
    return bytes(mac)


def add(name: str = "ap0", base: str = "wlan0") -> bool:
    """Create the hotspot's interface on the same radio as `base`. False if it was already there."""
    if exists(name):
        return False
    payload = (_u32(ATTR_WIPHY, phy_index(base)) + _attr(ATTR_IFNAME, name.encode() + b"\0")
               + _u32(ATTR_IFTYPE, IFTYPE_AP) + _attr(ATTR_MAC, ap_mac(base)))
    _Genl().nl80211(CMD_NEW_INTERFACE, payload)
    return True


def delete(name: str = "ap0") -> bool:
    if not exists(name):
        return False
    idx = int(Path(f"/sys/class/net/{name}/ifindex").read_text())
    _Genl().nl80211(CMD_DEL_INTERFACE, _u32(ATTR_IFINDEX, idx))
    return True


def combinations() -> list[dict]:
    """What the chip can run at once: [{"max": n, "channels": n, "limits": [(n, [types])]}]."""
    g = _Genl()
    out = []
    for m in g.nl80211(CMD_GET_WIPHY, _attr(ATTR_SPLIT_WIPHY_DUMP, b""), NLM_F_REQUEST | NLM_F_DUMP):
        for ty, val in _attrs(m):
            if ty != ATTR_INTERFACE_COMBINATIONS:
                continue
            for _, comb in _attrs(val):
                c = dict(_attrs(comb))
                limits = []
                for _, lim in _attrs(c.get(1, b"")):
                    lv = dict(_attrs(lim))
                    limits.append((struct.unpack("I", lv[1][:4])[0], [IFTYPES.get(t, str(t)) for t, _ in _attrs(lv.get(2, b""))]))
                out.append({"max": struct.unpack("I", c[2][:4])[0], "channels": struct.unpack("I", c[4][:4])[0],
                            "limits": limits})
    return out


def station_and_ap(channels: int = 1) -> bool:
    """Can a station and an AP run together on this many different channels?"""
    for c in combinations():
        if c["channels"] < channels:
            continue
        has = lambda t: any(n >= 1 and t in types for n, types in c["limits"])  # noqa: E731
        if has("station") and has("ap") and c["max"] >= 2:
            return True
    return False


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    if cmd == "add":
        print("created" if add(*sys.argv[2:3]) else "already there")
    elif cmd == "del":
        print("deleted" if delete(*sys.argv[2:3]) else "not there")
    else:
        for c in combinations():
            print(f"{c['max']} interfaces, {c['channels']} channel(s):",
                  "; ".join(f"{n}x {'/'.join(t)}" for n, t in c["limits"]))
        print("station + hotspot, same channel:", station_and_ap(1), " different channels:", station_and_ap(2))
