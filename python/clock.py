"""The device's idea of the time, which has to work with no internet.

The UNO Q has no battery-backed clock and, offline, no NTP. So:
  * the web UI sends the phone's time and time zone whenever it's opened, and
    the hotspot's captive portal does too, as soon as a phone joins,
  * after a power cut the board restores the time systemd-timesyncd saved each
    minute: behind by however long the power was off, so it's "approximate"
    until a phone or the internet sets it,
  * if the host helper is installed it sets the board's clock (hostlink.py),
  * otherwise the app keeps its own offset from the board's clock.
Alarms are stored as local wall-clock times in the configured time zone.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class Clock:
    def __init__(self, state_path: Path) -> None:
        self.path = state_path
        self.offset = 0.0          # seconds to add to time.time()
        self.tz_name = "Europe/London"
        self.synced_at = 0.0       # time.time() when a phone last told us
        self.source = "board"
        self.ntp: bool | None = None  # the internet set the board's clock (None: unknown)
        try:
            d = json.loads(self.path.read_text())
            self.tz_name = d.get("tz", self.tz_name)
            # an offset only means something until the board's clock is set again (a reboot)
            if abs(d.get("boot", 0) - self._boot_id()) < 5:
                self.offset = float(d.get("offset", 0.0))
            self.synced_at = float(d.get("synced_at", 0.0))
        except (OSError, ValueError):
            pass

    @staticmethod
    def _boot_id() -> float:
        """When the board booted, by its own clock: changes when the clock is set or it reboots."""
        try:
            up = float(Path("/proc/uptime").read_text().split()[0])
        except OSError:
            up = time.monotonic()
        return time.time() - up

    def _save(self) -> None:
        try:
            self.path.write_text(json.dumps({"tz": self.tz_name, "offset": self.offset, "synced_at": self.synced_at,
                                             "boot": self._boot_id()}))
        except OSError:
            pass

    @property
    def tz(self):
        try:
            return ZoneInfo(self.tz_name)
        except (ZoneInfoNotFoundError, ValueError):
            return ZoneInfo("UTC")

    def epoch(self) -> float:
        return time.time() + self.offset

    def now(self) -> datetime:
        """Local wall-clock time, naive (alarms are stored naive, in this zone)."""
        return datetime.fromtimestamp(self.epoch(), self.tz).replace(tzinfo=None)

    def to_epoch(self, local: datetime) -> float:
        return local.replace(tzinfo=self.tz).timestamp()

    def sync(self, phone_epoch_ms: float, tz_name: str | None, host_set=None) -> dict:
        """The phone's clock. Returns what changed."""
        phone = phone_epoch_ms / 1000.0
        drift = phone - self.epoch()
        changed = {"drift_s": round(drift, 1)}
        if tz_name and tz_name != self.tz_name:
            try:
                ZoneInfo(tz_name)
                self.tz_name = tz_name
                changed["tz"] = tz_name
            except (ZoneInfoNotFoundError, ValueError):
                pass
        if abs(drift) > 2:
            if host_set is not None and host_set(phone, self.tz_name):
                self.offset = 0.0
                self.source = "board (set from phone)"
            else:
                self.offset = phone - time.time()
                self.source = "phone offset"
            changed["corrected"] = True
        self.synced_at = self.epoch()
        self._save()
        return changed

    @property
    def synced_since_boot(self) -> bool:
        return self.synced_at > self._boot_id() - 5

    @property
    def trustworthy(self) -> bool:
        """A phone has set it since the board booted, or the internet has. Otherwise it's the
        time saved before the power went off, or the board's guess."""
        if self.synced_since_boot or self.ntp:
            return True
        # no helper to ask whether the internet set it: only flag a clock that's plainly wrong
        return self.ntp is None and datetime.now().year >= 2026

    def status(self) -> dict:
        return {"now": self.now().isoformat(timespec="seconds"), "tz": self.tz_name, "offset_s": round(self.offset, 1),
                "source": ("internet" if self.ntp and not self.synced_since_boot else self.source)
                if self.trustworthy else "saved before the power went off (may be behind)",
                "trustworthy": self.trustworthy,
                "synced_ago_s": round(self.epoch() - self.synced_at) if self.synced_at else None}

    def until(self, local_iso: str) -> float:
        return self.to_epoch(datetime.fromisoformat(local_iso)) - self.epoch()


def fmt_delta(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 0:
        return "now"
    d = timedelta(seconds=seconds)
    if d.days:
        return f"{d.days}d {d.seconds // 3600}h"
    h, m = divmod(d.seconds // 60, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"
