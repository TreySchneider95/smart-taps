"""Kegerator temperature from a DS18B20 1-wire probe (read straight from sysfs, no libraries)."""
from __future__ import annotations

import logging
import math
import threading
import time
from pathlib import Path

from ..climate import ReadingFilter

log = logging.getLogger(__name__)
W1_ROOT = Path("/sys/bus/w1/devices")


class TemperatureMonitor:
    """Polls a sensor in a background thread; `.celsius` is the latest reading (or None)."""

    def __init__(self, poll_seconds: float = 10.0):
        self.poll_seconds = poll_seconds
        self.celsius: float | None = None
        self.updated_at: float | None = None
        self.error: str | None = None
        self.on_reading = None  # callback(unix time, celsius): the climate history (climate.py)
        self.on_glitch = None   # callback(unix time, celsius, kind): a reading the filter threw away
        self.filter = ReadingFilter()   # drops glitched readings (climate.py)
        self.rejected = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def read_celsius(self) -> float:
        raise NotImplementedError

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="temperature", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @staticmethod
    def _call(fn, *args) -> None:
        if fn:
            try:
                fn(*args)
            except Exception:
                log.exception("saving temperature history failed")

    def _run(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                c = self.read_celsius()
            except Exception as e:  # sensor unplugged, CRC error, etc.
                self.error = str(e)
                log.warning("temperature read failed: %s", e)
            else:
                now = time.time()
                problem = self.filter.check(now, c)
                for t, bad, kind in self.filter.discarded:
                    self.rejected += 1
                    log.warning("threw away temperature reading of %.3f °C from %s (%s)", bad,
                                time.strftime("%H:%M:%S", time.localtime(t)), "impossible value" if kind == "range" else "lone spike")
                    self._call(self.on_glitch, t, bad, kind)
                if problem:
                    if self.filter.suspect and self.filter.suspect[0] == now:
                        log.info("holding temperature reading of %.3f °C until the next one: %s", c, problem)
                else:
                    self.celsius, self.updated_at, self.error = c, now, None
                    if self.filter.recovered:   # the jump before this one was real after all
                        self._call(self.on_reading, *self.filter.recovered)
                    self._call(self.on_reading, now, c)
            # Keep a steady rhythm: a DS18B20 read itself takes ~0.75 s, and the history counts
            # readings x poll_seconds as time covered, so wait only for what's left of the interval.
            self._stop.wait(max(0.1, self.poll_seconds - (time.monotonic() - started)))


class DS18B20(TemperatureMonitor):
    def __init__(self, sensor_id: str = "", poll_seconds: float = 10.0):
        super().__init__(poll_seconds)
        self.sensor_id = sensor_id

    def _device(self) -> Path:
        if self.sensor_id:
            return W1_ROOT / self.sensor_id
        found = sorted(W1_ROOT.glob("28-*"))
        if not found:
            raise RuntimeError("no DS18B20 found (is dtoverlay=w1-gpio enabled?)")
        return found[0]

    def read_celsius(self) -> float:
        dev = self._device()
        lines = (dev / "w1_slave").read_text().strip().splitlines()
        if not lines or not lines[0].endswith("YES"):
            raise RuntimeError("CRC check failed")
        _, _, raw = lines[1].partition("t=")
        c = int(raw) / 1000.0
        if c == 85.0:  # power-on reset value; not a real reading
            raise RuntimeError("sensor returned power-on value")
        return c


class MockTemperature(TemperatureMonitor):
    """A pretend kegerator around 3 °C (~37 °F): the compressor cools it to 2 °C, switches off,
    and it warms back to 3.6 °C before the compressor kicks in again (~25 min cycles)."""

    COOL_PER_S, WARM_PER_S = 0.004, 0.0012

    def __init__(self, poll_seconds: float = 10.0):
        super().__init__(poll_seconds)
        self._c, self._on, self._t = 2.9, False, time.time()

    def read_celsius(self) -> float:
        t = time.time()
        dt, self._t = min(t - self._t, 2 * self.poll_seconds), t   # a sleeping laptop shouldn't freeze the fridge
        self._c += -self.COOL_PER_S * dt if self._on else self.WARM_PER_S * dt
        if self._c <= 2.0:
            self._on = False
        elif self._c >= 3.6:
            self._on = True
        return round(self._c + 0.03 * math.sin(t / 7), 3)
