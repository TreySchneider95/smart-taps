"""MLX90393 three-axis magnetometer (Adafruit "Wide-Range Triple-axis Magnetometer", STEMMA QT/Qwiic).

Talks to it over I2C with smbus2. Every command is one write followed by a read that starts with
a status byte. A reading is two commands: SM (start a single measurement), then, once the
conversion is done, RM (read it back). The service starts a measurement on every sensor first and
reads them all back after one shared wait, so three sensors cost about the same time as one.

Adafruit's board answers on 0x18 and its A0/A1 jumpers give 0x19, 0x1A and 0x1B. The bare chip's
addresses (0x0C–0x0F) are checked too when scanning the bus.
"""
from __future__ import annotations

import math
import random
import threading
import time

ADDRESSES = (0x18, 0x19, 0x1A, 0x1B, 0x0C, 0x0D, 0x0E, 0x0F)

CMD_SM = 0x30        # start single measurement | axes
CMD_RM = 0x40        # read measurement | axes
CMD_RR = 0x50        # read register
CMD_WR = 0x60        # write register
CMD_EX = 0x80        # exit any running mode
AXES_XYZ = 0x0E      # z | y | x (no temperature)
STATUS_ERROR = 0x10

# Filter settings: oversampling 1 and digital filter 5 take about 4.4 ms per axis
# (datasheet: 67 + 64 · 2^OSR · (2 + 2^DIG_FILT) µs). Quiet enough, and quick.
OSR = 1
DIG_FILT = 5
HALLCONF = 0x0C
CONVERSION_SECONDS = 3 * (67 + 64 * 2 ** OSR * (2 + 2 ** DIG_FILT)) / 1e6 + 0.004

# µT per count at RES 0, by GAIN_SEL (HALLCONF 0xC): (x and y, z). Each RES step doubles it.
SENSITIVITY = [(0.751, 1.210), (0.601, 0.968), (0.451, 0.726), (0.376, 0.605),
               (0.300, 0.484), (0.250, 0.403), (0.200, 0.323), (0.150, 0.242)]


class SensorError(OSError):
    pass


def open_bus(number: int):
    from smbus2 import SMBus   # only on the Pi

    return SMBus(number)


class MLX90393:
    """One sensor on a shared bus. Calls raise OSError if it doesn't answer."""

    simulated = False

    def __init__(self, bus, address: int, gain: int = 0, resolution: int = 0):
        self.bus = bus
        self.address = address
        self.gain = gain
        self.resolution = resolution
        xy, z = SENSITIVITY[gain]
        self.ut_per_count = (xy * 2 ** resolution, xy * 2 ** resolution, z * 2 ** resolution)

    def _cmd(self, command: int, extra: bytes = b"", reply: int = 0) -> bytes:
        from smbus2 import i2c_msg

        w = i2c_msg.write(self.address, bytes([command]) + extra)
        r = i2c_msg.read(self.address, 1 + reply)
        self.bus.i2c_rdwr(w, r)
        data = bytes(r)
        if data[0] & STATUS_ERROR:
            raise SensorError(f"sensor 0x{self.address:02X} reported an error (status 0x{data[0]:02X})")
        return data[1:]

    def _read_reg(self, reg: int) -> int:
        d = self._cmd(CMD_RR, bytes([reg << 2]), 2)
        return d[0] << 8 | d[1]

    def _write_reg(self, reg: int, value: int) -> None:
        self._cmd(CMD_WR, bytes([value >> 8 & 0xFF, value & 0xFF, reg << 2]))

    def setup(self) -> None:
        try:
            self._cmd(CMD_EX)
        except SensorError:
            pass   # the first command after power-up can report a stale error
        time.sleep(0.002)
        r0 = self._read_reg(0x00)
        self._write_reg(0x00, (r0 & ~0x7F) | (self.gain << 4) | HALLCONF)
        r2 = self._read_reg(0x02)
        res = self.resolution
        r2 = (r2 & ~0x07FF) | OSR | (DIG_FILT << 2) | (res << 5) | (res << 7) | (res << 9)
        self._write_reg(0x02, r2)

    def start(self) -> None:
        self._cmd(CMD_SM | AXES_XYZ)

    def read(self) -> tuple[tuple[float, float, float], bool]:
        """(x, y, z) in µT, and whether any axis is at the end of its range."""
        d = self._cmd(CMD_RM | AXES_XYZ, reply=6)
        raw = [d[i] << 8 | d[i + 1] for i in (0, 2, 4)]
        if self.resolution <= 1:      # two's complement
            vals = [v - 65536 if v >= 32768 else v for v in raw]
            limit = 32000
        else:                         # unsigned with an offset
            off = 32768 if self.resolution == 2 else 16384
            vals = [v - off for v in raw]
            limit = 32000 if self.resolution == 2 else 16000
        saturated = any(abs(v) >= limit for v in vals)
        return tuple(v * k for v, k in zip(vals, self.ut_per_count)), saturated

    @staticmethod
    def present(bus, address: int) -> bool:
        """Does an MLX90393 answer at this address? (Sends only the harmless "exit mode" command.)"""
        from smbus2 import i2c_msg

        try:
            w = i2c_msg.write(address, bytes([CMD_EX]))
            r = i2c_msg.read(address, 1)
            bus.i2c_rdwr(w, r)
            return True
        except OSError:
            return False


class MockMLX90393:
    """A pretend sensor on a pretend handle, for mock mode and machines without I2C.

    The handle swings between closed (0) and open (1); the field follows a curved path between
    two made-up points, with a little noise, like a magnet on a handle would.
    """

    simulated = True
    SWING_SECONDS = 0.3   # closed to fully open

    def __init__(self, address: int, seed: int = 0):
        self.address = address
        rnd = random.Random(seed or address)
        self.closed = (rnd.uniform(-300, 300), rnd.uniform(-300, 300), rnd.uniform(400, 900))
        self.open = tuple(c + rnd.uniform(-700, 700) for c in self.closed)
        self.position = 0.0
        self.target = 0.0
        self._t = time.monotonic()
        self._lock = threading.Lock()

    def setup(self) -> None: ...
    def start(self) -> None: ...

    def set_handle(self, openness: float) -> None:
        with self._lock:
            self.target = max(0.0, min(1.0, openness))

    def simulate_pour(self, ml: float = 473, seconds: float = 6.0) -> None:
        def run():
            self.set_handle(1.0)
            time.sleep(seconds)
            self.set_handle(0.0)

        threading.Thread(target=run, daemon=True).start()

    def field_at(self, p: float) -> tuple[float, float, float]:
        bulge = math.sin(p * math.pi) * 120   # the magnet swings on an arc, not a straight line
        return (self.closed[0] + p * (self.open[0] - self.closed[0]) + bulge,
                self.closed[1] + p * (self.open[1] - self.closed[1]),
                self.closed[2] + p * (self.open[2] - self.closed[2]) - bulge / 2)

    def read(self) -> tuple[tuple[float, float, float], bool]:
        now = time.monotonic()
        with self._lock:
            step = (now - self._t) / self.SWING_SECONDS
            self._t = now
            if self.position < self.target:
                self.position = min(self.target, self.position + step)
            else:
                self.position = max(self.target, self.position - step)
            p = self.position
        x, y, z = self.field_at(p)
        return (x + random.gauss(0, 1.5), y + random.gauss(0, 1.5), z + random.gauss(0, 2.5)), False
