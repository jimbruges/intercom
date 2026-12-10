# SPDX-License-Identifier: MPL-2.0
"""ESC/POS output to a thermal printer, run from a background queue (from BirdBox).

Receipts arrive as 1-bit images and are sent as bit-image graphics, so what
prints is exactly what the debug page previews. Printers differ in which image
command they understand, so there are three encodings (RASTER_MODES); the debug
page's printer tests show which one a printer takes.

Two ways to reach the printer:
- "serial" (default): the MCU's hardware serial pins D0/D1. The bytes go to the
  sketch over the Router Bridge in base64 chunks; it buffers them and feeds the
  UART at the printer's baud rate.
- "usb": a USB printer, written directly from Linux. That's the CSN-A2 on its
  mini USB port, or any other USB printer: the printer-class node (/dev/usb/lp*)
  or a USB serial node (/dev/ttyACM*, /dev/ttyUSB*), at the chosen baud rate.

With no printer attached, jobs are dropped (USB) or simply go nowhere (serial),
and the rest of the app carries on.
"""

from __future__ import annotations

import base64
import glob
import os
import queue
import termios
import threading
import time

from PIL import Image

import logging

logger = logging.getLogger("intercom.printer")

# Where a USB printer shows up: the printer class driver, USB serial, or a
# USB-to-RS-232 adapter.
CANDIDATES = ("/dev/usb/lp*", "/dev/ttyACM*", "/dev/ttyUSB*")
BAUD_CONSTANTS = {9600: termios.B9600, 19200: termios.B19200, 38400: termios.B38400,
                  57600: termios.B57600, 115200: termios.B115200}
BAND_ROWS = 128                 # rows per raster command; keeps each write small
TEAR_FEED_MM = 42               # default feed after a card or summary, so it clears the box

ESC_INIT = b"\x1b@"
HEAT_DOTS = 11                  # ESC 7 n1: dots heated at once (Adafruit's default for the CSN-A2 family)
HEAT_INTERVAL = 40              # ESC 7 n3: gap between heating, in 10 us


def heat(time: int) -> bytes:
    """ESC 7: heating time in 10 us units. Longer is darker and slower. CSN-A2 family."""
    return b"\x1b7" + bytes((HEAT_DOTS, max(3, min(255, time)), HEAT_INTERVAL))
CHUNK = 144                     # raw bytes per Bridge call: 192 base64 chars, inside the RPC buffer
BAUD_RATES = (9600, 19200, 38400, 57600, 115200)


def candidates() -> list[str]:
    """Every USB printer node that's present, in the order they're tried."""
    found: list[str] = []
    for pattern in CANDIDATES:
        found += sorted(glob.glob(pattern))
    return found


def find_device(setting: str = "auto") -> str | None:
    if setting and setting != "auto":
        return setting if os.path.exists(setting) else None
    found = candidates()
    return found[0] if found else None


def _black_rows(image: Image.Image) -> tuple[bytes, int, int]:
    """Row-major packed bits with 1 = black: (data, width in bytes, height)."""
    img = image.convert("1")
    # PIL packs mode "1" with 1 = white; printers want 1 = black.
    return bytes(b ^ 0xFF for b in img.tobytes()), (img.width + 7) // 8, img.height


def raster_gs_v0(image: Image.Image, blank_feed: float | None = None) -> bytes:
    """GS v 0: the modern ESC/POS raster command.

    blank_feed: send runs of blank rows as a paper feed (ESC J, 3 bytes) instead of
    48 bytes a row: about a third less to send at 9600 baud. The value is dots of
    feed per raster row (100 / stretch on a printer whose raster rows are short)."""
    data, width_bytes, height = _black_rows(image)
    out = bytearray()

    def band(top: int, end: int) -> None:
        for t in range(top, end, BAND_ROWS):
            rows = min(BAND_ROWS, end - t)
            out.extend(b"\x1dv0\x00" + bytes((width_bytes & 0xFF, width_bytes >> 8, rows & 0xFF, rows >> 8))
                       + data[t * width_bytes:(t + rows) * width_bytes])

    if not blank_feed:
        band(0, height)
        return bytes(out)
    blank = bytes(width_bytes)
    is_blank = [data[r * width_bytes:(r + 1) * width_bytes] == blank for r in range(height)]
    r = start = 0
    owed = 0.0  # rounding carried from gap to gap, so whole-dot feeds never drift
    while r < height:
        if is_blank[r]:
            e = r
            while e < height and is_blank[e]:
                e += 1
            if e - r >= MIN_BLANK_RUN:
                band(start, r)
                want = (e - r) * blank_feed + owed
                dots = round(want)
                owed = want - dots
                out.extend(feed(dots))
                start = r = e
                continue
            r = e
        else:
            r += 1
    band(start, height)
    return bytes(out)


MIN_BLANK_RUN = 6               # shorter gaps aren't worth a feed command


DC2_BUFFER = 256                # bytes the CSN-A2 can take in one DC2 * block without a handshake line


def raster_dc2_star(image: Image.Image) -> bytes:
    """DC2 *: the raster command of the CSN-A2 / Adafruit family of panel printers.

    Without the DTR handshake the printer only buffers about 256 bytes, so (like
    Adafruit's driver) each block is limited to that: 5 rows at 384 dots wide.
    A larger block overflows it and the rest of the image prints as characters.
    """
    data, width_bytes, height = _black_rows(image)
    chunk = max(1, min(255, DC2_BUFFER // width_bytes))
    out = bytearray()
    for top in range(0, height, chunk):
        rows = min(chunk, height - top)
        out += b"\x12*" + bytes((rows, width_bytes)) + data[top * width_bytes:(top + rows) * width_bytes]
    return bytes(out)


def raster_esc_star(image: Image.Image, spacing: int = 24) -> bytes:
    """ESC * 33: the older column-based bit image, printed in 24-dot bands.

    Between bands the printer feeds one line, set with ESC 3 to `spacing`. Printers
    measure that in different units (dots on most, 1/180 inch or similar on
    others), so it's a setting: the right value makes the bands just touch.
    """
    img = image.convert("1")
    width, height = img.size
    px = img.load()
    out = bytearray(b"\x1b3" + bytes((max(1, min(255, spacing)),)))
    for top in range(0, height, 24):
        out += b"\x1b*\x21" + bytes((width & 0xFF, width >> 8))
        for x in range(width):
            for k in range(3):
                byte = 0
                for bit in range(8):
                    y = top + k * 8 + bit
                    if y < height and px[x, y] == 0:      # 0 = black in mode "1"
                        byte |= 0x80 >> bit
                out.append(byte)
        out += b"\n"
    out += b"\x1b2"                                     # back to the default line spacing
    return bytes(out)


def raster_esc_k(image: Image.Image, reverse: bool = True) -> bytes:
    """ESC K: 8-dot-tall bit-image lines, the image command of SPRT panel printers.

    The RS PRO 178-5731 is an SPRT SP-RMD9. Its manual: ESC K nL nH, then one byte
    per column (top dot = most significant bit), width up to 384; and ESC 1 0 sets
    the line spacing to 0 dots so consecutive 8-dot lines touch.

    In the printer's Reverse direction (its factory setting, so receipts read the
    right way up as they leave a panel) it turns every printed line by 180°. With
    `reverse`, each 8-dot line is pre-rotated so it comes out the right way up.
    """
    img = image.convert("1")
    width, height = img.size
    if height % 8:
        # Pad to whole 8-dot lines so a rotated line keeps its content in place.
        padded = Image.new("1", (width, height + 8 - height % 8), 1)
        padded.paste(img, (0, 0))
        img, height = padded, padded.height
    out = bytearray(b"\x1b1\x00")                       # ESC 1 0: no gap between image lines
    for top in range(0, height, 8):
        band = img.crop((0, top, width, top + 8))
        if reverse:
            band = band.rotate(180)
        px = band.load()
        out += b"\x1bK" + bytes((width & 0xFF, width >> 8))
        for x in range(width):
            byte = 0
            for bit in range(8):
                if px[x, bit] == 0:                       # 0 = black in mode "1"
                    byte |= 0x80 >> bit
            out.append(byte)
        out += b"\n"
    out += b"\x1b1\x06"                                 # back to the text line spacing (6 dots)
    return bytes(out)


RASTER_MODES = {"esc_k": raster_esc_k, "gs_v0": raster_gs_v0, "esc_star": raster_esc_star,
                "dc2_star": raster_dc2_star}


def raster(image: Image.Image, mode: str = "gs_v0", spacing: int = 24, reverse: bool = True,
           blank_feed: float | None = None) -> bytes:
    if mode == "esc_star":
        return raster_esc_star(image, spacing)
    if mode == "esc_k":
        return raster_esc_k(image, reverse)
    if mode == "gs_v0" and blank_feed:
        return raster_gs_v0(image, blank_feed)
    return RASTER_MODES.get(mode, raster_gs_v0)(image)


def feed(dots: int) -> bytes:
    """ESC J: feed paper by `dots` (8 per mm)."""
    out = bytearray()
    while dots > 0:
        step = min(255, dots)
        out += b"\x1bJ" + bytes((step,))
        dots -= step
    return bytes(out)


class Printer:
    """Queues receipts and writes them to the printer one at a time."""

    def __init__(self, bridge_call) -> None:
        self.port = "serial"            # "serial" (MCU UART) or "usb"
        self.baud = 9600
        self.uart = 3                   # 3 = Serial3 on SCL/SDA (D21 TX, D20 RX); 1 = Serial1 on D0/D1
        self.device_setting = "auto"    # USB only
        self.raster_mode = "gs_v0"      # the CSN-A2's image command
        self.line_spacing = 24          # ESC * only: ESC 3 value that makes 24-dot bands touch
        self.reverse = True             # ESC K only: printer set to Reverse direction (SPRT default)
        self.feed_mm = TEAR_FEED_MM     # feed after each receipt, so it clears the paper slot
        self.flip = False               # turn the whole receipt 180° (it comes out the other way round)
        self.heat_time = 0              # ESC 7 heating time (darkness); 0 = leave the printer's own setting
        self.stretch = 100              # vertical scale in %, for printers whose paper step is short or long (CSN-A2: ~136)
        self.fast_blank = True          # blank rows as paper feeds (raster_gs_v0)
        self.status: int | None = None  # last ESC/POS status byte over serial, -1 = no reply
        self.last_error: str | None = None
        self.printed = 0
        self._bridge_call = bridge_call
        self._jobs: queue.Queue = queue.Queue(maxsize=50)
        self._sending = False           # a job is being streamed out right now
        threading.Thread(target=self._worker, name="printer", daemon=True).start()

    @property
    def device(self) -> str | None:
        """Where jobs go, or None when there's nowhere to send them."""
        if self.port == "serial":
            pins = "D0/D1" if self.uart == 1 else "SCL/SDA"
            return f"MCU serial {pins} at {self.baud} baud"
        return find_device(self.device_setting)

    @property
    def usb_candidates(self) -> list[str]:
        """The USB printer nodes found now, for the debug page."""
        if self.device_setting not in ("", "auto"):
            return [self.device_setting] if os.path.exists(self.device_setting) else []
        return candidates()

    @property
    def busy(self) -> bool:
        """A job is waiting or still being sent. While busy, nothing else may go to the
        printer: a status query landing in the middle of a picture's bytes shifts the
        rest of the picture, and the printer prints it as text."""
        return self._sending or not self._jobs.empty()

    def begin(self) -> None:
        """(Re)start the MCU's UART at the configured baud rate."""
        if self.port == "serial":
            self._bridge_call("printer_begin", self.baud, self.uart)

    def check(self) -> int | None:
        """Ask a serial printer for its status; -1 means it didn't answer."""
        if self.port != "serial" or self.busy:
            return self.status
        try:
            self.status = int(self._bridge_call("printer_status"))
        except Exception as err:  # noqa: BLE001 - sketch not up yet
            logger.info(f"Printer status unavailable: {err}")
        return self.status

    def describe_status(self) -> str:
        if self.port != "serial":
            return f"found at {self.device}" if self.device else "not found"
        if self.status is None:
            return "not checked"
        if self.status == -1:
            return "no reply (printer off, or its TX not wired to the MCU's RX pin)"
        if self.status == -2:
            return "printing"
        return "ready" if self.status & 0x08 == 0 else "offline"

    def submit(self, image: Image.Image, label: str, tear: bool = True, mode: str | None = None) -> bool:
        """Queue an image. Returns False (and logs) when there's no printer to send to."""
        return self._queue((image, label, tear, mode))

    def submit_raw(self, data: bytes, label: str) -> bool:
        """Queue ready-made printer bytes (tests)."""
        return self._queue((data, label, True, None))

    def submit_text(self, text: str, label: str) -> bool:
        """Queue plain ASCII text, for checking the wiring and baud rate."""
        return self._queue((text.encode("ascii", "replace"), label, True, None))

    def _queue(self, job: tuple) -> bool:
        label = job[1]
        if self.device is None:
            logger.info(f"No printer found, skipping {label}")
            return False
        try:
            self._jobs.put_nowait(job)
        except queue.Full:
            logger.warning(f"Print queue full, dropping {label}")
            return False
        return True

    def _worker(self) -> None:
        while True:
            content, label, tear, mode = self._jobs.get()
            self._sending = True
            try:
                self._print_job(content, label, tear, mode)
            finally:
                self._sending = False

    def _print_job(self, content, label: str, tear: bool, mode: str | None) -> None:
        if self.stretch != 100 and not isinstance(content, bytes):
            # Repeat (or drop) whole dot rows, so 1-bit images stay crisp.
            height = max(1, round(content.height * self.stretch / 100))
            content = content.convert("1").resize((content.width, height), Image.NEAREST)
        if self.flip and not isinstance(content, bytes):
            content = content.rotate(180)
        body = content if isinstance(content, bytes) else raster(
            content, mode or self.raster_mode, self.line_spacing, self.reverse,
            blank_feed=100 / self.stretch if self.fast_blank else None)
        darkness = heat(self.heat_time) if self.heat_time else b""
        payload = ESC_INIT + darkness + body + (feed(self.feed_mm * 8) if tear else b"")
        try:
            self._write(payload)
            self.printed += 1
            self.last_error = None
            size = f"{content.height / 8:.0f} mm" if not isinstance(content, bytes) else f"{len(content)} bytes"
            logger.info(f"Printed {label} ({size}, {len(payload)} bytes sent)")
        except OSError as err:
            self.last_error = str(err)
            logger.warning(f"Could not print {label}: {err}")

    def _write(self, payload: bytes) -> None:
        if self.port == "serial":
            self._write_serial(payload)
        else:
            self._write_usb(payload)

    def _write_serial(self, payload: bytes) -> None:
        """Stream to the sketch's print buffer, waiting whenever it's full."""
        for start in range(0, len(payload), CHUNK):
            chunk = base64.b64encode(payload[start:start + CHUNK]).decode()
            deadline = time.monotonic() + 30
            while True:
                try:
                    free = int(self._bridge_call("printer_write", chunk))
                except Exception as err:  # noqa: BLE001
                    raise OSError(f"sketch not answering: {err}") from err
                if free >= 0:
                    break
                if time.monotonic() > deadline:
                    raise OSError("printer buffer stayed full for 30 s")
                # The buffer drains at the baud rate (about 1 KB/s at 9600).
                time.sleep(0.05)

    def _write_usb(self, payload: bytes) -> None:
        path = self.device
        if path is None:
            raise OSError("printer disconnected")
        fd = os.open(path, os.O_WRONLY | os.O_NOCTTY)
        try:
            if "tty" in path:
                # A USB serial node (CSN-A2 with a USB-serial bridge): same baud as the serial setting.
                speed = BAUD_CONSTANTS.get(self.baud, termios.B9600)
                attrs = termios.tcgetattr(fd)
                attrs[0] = 0                                    # iflag: raw
                attrs[1] = 0                                    # oflag: no CR/LF translation
                attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
                attrs[3] = 0                                    # lflag: raw
                attrs[4] = attrs[5] = speed
                termios.tcsetattr(fd, termios.TCSANOW, attrs)
            view = memoryview(payload)
            while view:
                written = os.write(fd, view[:4096])
                view = view[written:]
                time.sleep(0.005)                               # let a slow USB printer keep up
        finally:
            os.close(fd)
