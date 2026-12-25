"""CO2 boost relay (e.g. a solenoid valve on the wine keg's gas line).

Safety rules baked in:
  * every boost is a timed pulse, never "on until someone remembers to turn it off"
  * following the tap's handle (AutoCo2) keeps the gas open only while it's told to again and again:
    HOLD_GRACE_SECONDS without hearing the handle is still open shuts it, whatever went wrong. It also
    has its own cap (co2_auto_max_seconds), after which the handle has to close before it opens again
  * a hard per-boost cap (co2_max_seconds) regardless of what the UI asks for
  * a short cooldown between boosts
  * the relay is forced off on startup and shutdown
"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)
COOLDOWN_SECONDS = 3.0
HOLD_GRACE_SECONDS = 1.0


class Co2Relay:
    def __init__(self, tap_id: int, max_seconds: float = 10.0):
        self.tap_id = tap_id
        self.max_seconds = max_seconds
        self.active_until = 0.0
        self.last_off = 0.0
        self._timer: threading.Timer | None = None
        self.held_since: float | None = None   # open because the handle is (AutoCo2), since when
        self._held_until = 0.0
        self._hold_spent = False               # hit the cap: stays shut until the handle closes
        self._lock = threading.Lock()
        self.on_boost = None   # callback(tap_id, started, ended): kept so glitches can be lined up with charges

    # hardware hooks
    def _on(self) -> None: ...
    def _off(self) -> None: ...
    def start(self) -> None:
        self._off()

    def stop(self) -> None:
        self.off()

    @property
    def active(self) -> bool:
        return self.held_since is not None or time.time() < self.active_until

    def boost(self, seconds: float) -> float:
        seconds = max(0.2, min(float(seconds), self.max_seconds))
        with self._lock:
            if self.active:
                raise RuntimeError("Already boosting")
            if time.time() - self.last_off < COOLDOWN_SECONDS:
                raise RuntimeError("Give it a few seconds between boosts")
            self._on()
            self.active_until = time.time() + seconds
            self._timer = threading.Timer(seconds, self.off)
            self._timer.daemon = True
            self._timer.start()
        log.info("CO2 boost tap %s for %.1fs", self.tap_id, seconds)
        if self.on_boost:
            try:
                started = self.active_until - seconds
                self.on_boost(self.tap_id, started, started + seconds)
            except Exception:
                log.exception("couldn't record the CO2 charge")
        return seconds

    # ---------- open for as long as the handle is ----------
    def hold(self, max_seconds: float) -> None:
        """Open, or stay open. Has to be called again within HOLD_GRACE_SECONDS or the gas shuts."""
        with self._lock:
            now = time.monotonic()
            if self._hold_spent or (self.held_since is None and self.active):
                return   # capped, or a timed charge is running: let it finish first
            if self.held_since is None:
                self._on()
                self.held_since = time.time()
                self._hold_cap = now + max_seconds
                self._held_until = min(now + HOLD_GRACE_SECONDS, self._hold_cap)
                self._watch_hold()
                log.info("CO2 tap %s open with the handle", self.tap_id)
            else:
                self._held_until = min(now + HOLD_GRACE_SECONDS, self._hold_cap)

    def _watch_hold(self) -> None:
        self._timer = threading.Timer(max(0.01, self._held_until - time.monotonic()), self._check_hold)
        self._timer.daemon = True
        self._timer.start()

    def _check_hold(self) -> None:
        with self._lock:
            if self.held_since is None:
                return
            now = time.monotonic()
            if now < self._held_until:
                return self._watch_hold()
            if now >= self._hold_cap:
                self._hold_spent = True
                log.warning("CO2 tap %s shut: the handle has been open too long", self.tap_id)
            else:
                log.warning("CO2 tap %s shut: stopped hearing from the handle sensor", self.tap_id)
        self.off()

    def release(self) -> None:
        """The handle is closed (or nothing should be following it)."""
        self._hold_spent = False
        if self.held_since is not None:
            self.off()

    def off(self) -> None:
        with self._lock:
            held, self.held_since = self.held_since, None
            if self._timer:
                self._timer.cancel()
                self._timer = None
            self._off()
            if self.active_until:
                self.last_off = time.time()
            self.active_until = 0.0
        if held is not None:
            log.info("CO2 tap %s shut after %.1fs", self.tap_id, time.time() - held)
            if self.on_boost:
                try:
                    self.on_boost(self.tap_id, held, time.time())
                except Exception:
                    log.exception("couldn't record the CO2 charge")


class AutoCo2:
    """Opens a tap's gas while its handle is open. Off until it's turned on in the console, per tap."""

    def __init__(self, cfg, db, relays: dict[int, Co2Relay], handles):
        self.db = db
        self.relays = relays
        self.handles = handles
        self.max_seconds = {t.id: t.co2_auto_max_seconds for t in cfg.taps
                            if t.id in relays and t.id in handles.trackers}
        saved = db.get_setting("co2_auto") or {}
        self.on = {tid for tid in self.max_seconds if saved.get(str(tid))}

    def available(self, tap_id: int) -> bool:
        return tap_id in self.max_seconds

    def set(self, tap_id: int, on: bool) -> None:
        self.on = self.on | {tap_id} if on else self.on - {tap_id}
        saved = self.db.get_setting("co2_auto") or {}
        saved[str(tap_id)] = on
        self.db.set_setting("co2_auto", saved)
        if not on:
            self.relays[tap_id].release()

    def tick(self) -> None:
        """After every pass over the handle sensors."""
        for tid, cap in self.max_seconds.items():
            relay = self.relays[tid]
            if tid not in self.on or not self.handles.handle_open(tid):
                relay.release()
            elif relay.held_since is not None or self.db.current_keg(tid):   # no keg: nothing to push
                relay.hold(cap)


class GpioCo2Relay(Co2Relay):
    def __init__(self, tap_id: int, pin: int, active_high: bool, max_seconds: float):
        super().__init__(tap_id, max_seconds)
        from gpiozero import OutputDevice  # only on the Pi

        self._dev = OutputDevice(pin, active_high=active_high, initial_value=False)
        log.info("CO2 relay tap %s on GPIO%s", tap_id, pin)

    def _on(self) -> None:
        self._dev.on()

    def _off(self) -> None:
        self._dev.off()

    def stop(self) -> None:
        super().stop()
        self._dev.close()


class MockCo2Relay(Co2Relay):
    def _on(self) -> None:
        log.info("[mock] CO2 relay tap %s ON", self.tap_id)

    def _off(self) -> None:
        log.info("[mock] CO2 relay tap %s OFF", self.tap_id)
