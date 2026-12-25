"""Handle sensors: a magnet on each tap handle's collar and an MLX90393 magnetometer beside it.

How the handle's position is read
  * Calibration: "mark closed" stores the field with the handle at rest. "Sweep open" records the
    field while the handle is pulled slowly all the way open, then held: the readings along the
    way are the handle's own path (a curve, since the magnet swings on an arc) and the held end is
    fully open.
  * Every reading is placed at the nearest point on that path: its position along it is how open
    the handle is (0 closed … 1 open, partway included), and its distance from it is checked too.
    A neighbor's magnet sits off to the side, so it mostly pushes the reading *off* the path, which
    the position ignores. A big miss means something else is moving the field (a sensor knocked
    loose, a magnet nearby) and nothing is counted.
  * Pours: the handle has to pass 30% open and stay past 20% for 0.3 s before it's a pour (bumps
    and wobble never get there); that first 0.3 s still counts. Back under 20% for a second ends it.
    A handle cracked partway counts for less (see flow_fraction); time is counted in "full-open
    seconds", and a pour is that × the tap's pour rate (ml per second).

How it filters out the neighbors
  * Each sensor also feels the magnets on the handles next to it. That pull (a field change per
    unit of the neighbor's position) is measured when a neighbor is swept open during calibration
    (the other handles stay shut for that), and refined on every pour where one tap is clearly the
    one being poured: held steady, partway or fully open, with every other handle reading less than
    half as open. A straight-line fit over that pour gives the pull per unit of position.
  * All the sensors are read together, and each one's position depends on its neighbors', so they're
    solved together: each neighbor's pull, scaled by how open it is right now, is taken back out of
    every reading. Two taps poured at once work too.

How it fixes itself
  * Pour rate: it starts at start_ml_per_second and is learned. Whenever the real level of a keg
    turns up (it's marked empty, or its level is set by hand), the real volume poured since the
    level was last known, divided by the full-open seconds counted since then, is the rate the tap
    really pours at. That's blended into the tap's rate, weighted by how much beer it covers
    (an empty keg counts fully, a level set by eye counts half), with older lessons fading out.
    Anything wildly off (under a third or over 3× the current rate) is recorded but not learned
    from, since it more likely means the sensor or calibration was wrong.
  * Drift: while every tap is idle and a handle sits closed and still, its closed position is
    re-zeroed slowly, and the rest of its path moves with it, so temperature drift doesn't creep
    into the readings. If it wanders too far, the tap asks to be calibrated again.
  * Kegs the sensor didn't watch the whole time (it was unplugged or not calibrated yet) aren't
    learned from.

Each sensor is independent: any of them can be missing, and the rest carry on. Missing sensors are
looked for again every few seconds, so one plugged in later is picked up without a restart.
"""
from __future__ import annotations

import logging
import math
import statistics
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from .mlx90393 import ADDRESSES, CONVERSION_SECONDS, MLX90393, MockMLX90393, open_bus

log = logging.getLogger(__name__)

SAMPLE_SECONDS = 0.08        # ~12 readings a second per sensor
RETRY_SECONDS = 5            # look for missing sensors this often
OPEN_AT = 0.30               # handle position at which a pour starts…
CLOSED_AT = 0.20             # …and drops back below to end
CONFIRM_SECONDS = 0.3        # it has to stay open this long to be a pour (that time still counts)
FLOW_FROM, FLOW_FULL = 0.15, 0.70   # flow starts at 15% open and is full from 70%
POUR_IDLE_SECONDS = 1.0      # closed this long = the pour is over
MIN_POUR_SECONDS = 0.4       # less than this (full-open seconds) = a bump, not a pour
MIN_LOGGED_POUR_ML = 30
OFF_PATH = 0.8               # off the handle's path by more than this (× its length) = disturbed
MIN_SEPARATION_UT = 30       # closed and open must differ by at least this much to calibrate
CAPTURE_SECONDS = 1.2        # "mark closed": average this long
SWEEP_MAX_SECONDS = 10.0     # "sweep open": pull it slowly open and hold, within this long
HOLD_SECONDS = 1.0           # held still this long at the far end of the sweep = fully open; the sweep ends
PATH_BINS = 10               # the swept path is kept as this many points between closed and open
# drift
DRIFT_WINDOW = 25            # readings, all closed and still
DRIFT_EVERY = 3.0            # seconds between drift updates
DRIFT_STEP = 0.1             # how far toward the new closed position each update moves
DRIFT_LIMIT = 0.25           # × the closed→open distance before asking for a recalibration
SAVE_EVERY = 600
# learning
LEARN_CAP_L = 40             # how much past evidence (liters) the rate keeps: about two kegs
LEARN_MIN_ML = {"empty": 2000, "level": 3000}
LEARN_WEIGHT = {"empty": 1.0, "level": 0.5}
MEASURE_WEIGHT_L = 8         # a measured pour counts like this many liters of keg evidence
MEASURE_MIN_SECONDS = 1.5    # full-open seconds a measured pour needs to be worth anything
MEASURE_TIMEOUT = 600        # an armed measured pour gives up after this long
DRY_TEST_SECONDS = 30 * 60   # a dry test (no beer hooked up) turns itself off after this long
LEARN_RATIO = (1 / 3, 3)
RATE_BOUNDS = (5, 400)       # ml per full-open second that could possibly be real
TRACE_SECONDS = 30
# neighbors (crosstalk)
XT_SETTLE = 0.5              # seconds into a neighbor's pour before its pull is measured
XT_MIN_OPEN = 0.4            # the poured handle has to be at least this open, and held steady…
XT_STEADY = 0.04             # …moving no more than this across its last few readings
XT_OTHERS_SHARE = 0.5        # every other handle has to read less than half as open
XT_MIN_READINGS = 8
XT_STEP = 0.2                # how far toward a new measurement each clean pour moves it
XT_MAX_SHARE = 0.6           # a "pull" over this share of a sensor's own travel is its own handle moving


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a, k):
    return (a[0] * k, a[1] * k, a[2] * k)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _norm(a):
    return math.sqrt(_dot(a, a))


def flow_fraction(openness: float) -> float:
    return max(0.0, min(1.0, (openness - FLOW_FROM) / (FLOW_FULL - FLOW_FROM)))


ZERO = (0.0, 0.0, 0.0)


def pull_at(table: list, s: float):
    """A neighbor's pull at its position s, from its table of [position, x, y, z] (straight between
    entries, from zero at closed; past the last entry it carries on in proportion)."""
    if not table or s <= 0:
        return ZERO
    prev_s, prev_v = 0.0, ZERO
    for row in table:
        s1, v1 = row[0], tuple(row[1:])
        if s <= s1:
            k = (s - prev_s) / (s1 - prev_s) if s1 > prev_s else 1.0
            return _add(prev_v, _scale(_sub(v1, prev_v), k))
        prev_s, prev_v = s1, v1
    return _scale(prev_v, s / prev_s) if prev_s > 0 else ZERO


def pull_table(pairs) -> list:
    """[position, x, y, z] rows from (neighbor position, field change here) pairs, averaged in slices."""
    bins: dict[int, list] = {}
    for s, d in pairs:
        if 0.02 < s <= 1.15:
            bins.setdefault(min(PATH_BINS, int(s * PATH_BINS)), []).append((s, d))
    rows = []
    for k in sorted(bins):
        b = bins[k]
        if len(b) >= 2:
            rows.append([statistics.fmean(x[0] for x in b), *(statistics.fmean(x[1][i] for x in b) for i in range(3))])
    return rows


def merge_table(old: list, new: list, step: float) -> list:
    """Move the old table toward a new measurement where they overlap; take new slices as they are."""
    out = [list(r) for r in old]
    for r in new:
        near = min(out, key=lambda o: abs(o[0] - r[0]), default=None)
        if near is not None and abs(near[0] - r[0]) <= 0.5 / PATH_BINS:
            for i in range(4):
                near[i] += step * (r[i] - near[i])
        else:
            out.append(list(r))
    return sorted(out, key=lambda r: r[0])


def table_fit(table: list, pairs) -> float:
    """How far (µT, worst axis) the measured pairs sit from the table: big = something else moved."""
    return max(statistics.pstdev([d[k] - pull_at(table, s)[k] for s, d in pairs]) for k in range(3))


def build_path(closed, open_, sweep) -> list:
    """The handle's own path from closed to open, from the readings taken while it was swept open.

    Readings are sorted by how far along the straight closed→open line they sit and averaged in
    PATH_BINS slices; slices the sweep skipped (a quick pull) fall back to the straight line.
    """
    d = _sub(open_, closed)
    span2 = _dot(d, d)
    bins: list[list] = [[] for _ in range(PATH_BINS)]
    for f in sweep:
        s = _dot(_sub(f, closed), d) / span2
        if 0.02 < s < 0.98:
            bins[min(PATH_BINS - 1, int(s * PATH_BINS))].append(f)
    nodes = [tuple(closed)]
    for b in bins:
        if len(b) >= 2:
            nodes.append(tuple(statistics.fmean(a) for a in zip(*b)))
    nodes.append(tuple(open_))
    return nodes


class HandleTracker:
    """Turns one sensor's readings into handle position and pours. No I/O: fed by HandleService."""

    def __init__(self, tap_id: int, saved: dict | None = None, start_rate: float = 60.0):
        saved = saved or {}
        self.tap_id = tap_id
        self.closed = tuple(saved["closed"]) if saved.get("closed") else None
        self.open = tuple(saved["open"]) if saved.get("open") and saved.get("closed") else None
        self.path = [tuple(p) for p in saved.get("path") or []] if self.open else []
        if self.open and len(self.path) < 2:
            self.path = [self.closed, self.open]
        self.noise = float(saved.get("noise") or 1.0)
        self.calibrated_at = saved.get("calibrated_at")
        self.drift = tuple(saved.get("drift") or (0.0, 0.0, 0.0))
        self.rate = float(saved.get("rate") or start_rate)
        self.weight = float(saved.get("weight") or 0.0)
        self.needs_recal = bool(saved.get("needs_recal"))
        self.measured_pours = int(saved.get("measured_pours") or 0)
        # a measured pour in progress: {"armed_at", "seconds", "counted_ml", "pours"} (not saved)
        self.measure: dict | None = None
        # dry test (no beer hooked up) until this time: the handle is tracked but nothing is counted
        self.dry_until = 0.0
        # neighbor tap id -> how much it moves the field here, by its position: [[s, x, y, z], ...]
        self.crosstalk = {int(k): [list(r) for r in v] for k, v in (saved.get("crosstalk") or {}).items()
                          if v and isinstance(v[0], list)}
        self.reset_live()

    def reset_live(self) -> None:
        self.raw = None               # latest (x, y, z) µT, as read
        self.field = None             # the same with the neighbors' pull taken out
        self.saturated = False
        self.updated_at = None
        self.openness = None          # handle position along its own path: 0 closed, 1 open
        self.off_path = None
        self.disturbed = False
        self.samples: deque = deque(maxlen=160)       # (t, raw, field), ~13 s, for calibration capture
        self.recent_s: deque = deque(maxlen=3)        # raw positions, for a median
        self.still: deque = deque(maxlen=DRIFT_WINDOW)
        self.last_drift = 0.0
        self.trace: deque = deque()                   # (t, position) for the live graph
        self.pouring = False          # a confirmed pour, handle open now
        self.confirmed = False        # the current pour stayed open long enough to be real
        self.pour_started = None      # when the handle first passed OPEN_AT
        self.last_open = 0.0
        self.pour_seconds = 0.0       # full-open seconds in the current pour
        self.pending = 0.0            # not yet handed to the db
        self.committed = False        # the current pour is long enough to count
        self._last_t = None

    # ---------- calibration ----------
    @property
    def calibrated(self) -> bool:
        return self.closed is not None and self.open is not None

    def points(self):
        """Closed and open with the tracked drift applied."""
        return _add(self.closed, self.drift), _add(self.open, self.drift)

    def set_closed(self, field, noise) -> None:
        self.closed, self.open, self.path = tuple(field), None, []
        self.noise = max(0.5, noise)
        self.drift = (0.0, 0.0, 0.0)
        self.needs_recal = False
        self.still.clear()

    def set_open(self, field, noise, sweep=()) -> None:
        if self.closed is None:
            raise ValueError("Mark it closed first")
        gap = _norm(_sub(field, self.closed))
        need = max(MIN_SEPARATION_UT, 10 * max(noise, self.noise))
        if gap < need:
            raise ValueError(f"Open and closed are only {gap:.0f} µT apart (need {need:.0f}). "
                             "Move the magnet closer to the sensor, or check the handle really moved.")
        self.open = tuple(field)
        self.path = build_path(self.closed, self.open, sweep)
        self.noise = max(self.noise, noise, 0.5)
        self.calibrated_at = time.time()
        self.drift = (0.0, 0.0, 0.0)
        self.needs_recal = False

    def saved(self) -> dict:
        return {"closed": self.closed, "open": self.open, "path": self.path, "noise": self.noise,
                "calibrated_at": self.calibrated_at, "drift": self.drift, "rate": self.rate, "weight": self.weight,
                "needs_recal": self.needs_recal, "crosstalk": {str(k): v for k, v in self.crosstalk.items()},
                "measured_pours": self.measured_pours}

    @property
    def path_points(self) -> int:
        return max(0, len(self.path) - 2)

    def locate(self, field) -> tuple[float, float]:
        """(position along the handle's path, distance off it), both as a share of the path's length.

        The nearest point on the path gives the position, so a nudge sideways (a neighbor's magnet,
        mostly) barely moves it. Before closed and past open the end pieces carry on straight.
        """
        nodes = [_add(p, self.drift) for p in self.path]
        lengths = [_norm(_sub(b, a)) for a, b in zip(nodes, nodes[1:])]
        total = sum(lengths) or 1.0
        best = None
        walked = 0.0
        last = len(lengths) - 1
        for k, (a, b) in enumerate(zip(nodes, nodes[1:])):
            seg = _sub(b, a)
            seg2 = _dot(seg, seg) or 1e-9
            t = _dot(_sub(field, a), seg) / seg2
            lo = -math.inf if k == 0 else 0.0
            hi = math.inf if k == last else 1.0
            t = max(lo, min(hi, t))
            dist = _norm(_sub(field, _add(a, _scale(seg, t))))
            if best is None or dist < best[1] - 1e-9:
                best = (walked + t * lengths[k], dist)
            walked += lengths[k]
        return best[0] / total, best[1] / total

    # ---------- readings ----------
    def neighbor_pull(self, neighbors: dict[int, float]):
        """The field the neighboring handles add here right now, given how open each one is."""
        pull = (0.0, 0.0, 0.0)
        for j, s_j in neighbors.items():
            table = self.crosstalk.get(j)
            if table and s_j:
                pull = _add(pull, pull_at(table, s_j))
        return pull

    def estimate(self, raw, neighbors: dict[int, float]) -> float | None:
        """Handle position for a reading (unsmoothed), with the neighbors' pull taken out. No state change."""
        if not self.calibrated:
            return None
        return self.locate(_sub(raw, self.neighbor_pull(neighbors)))[0]

    def update(self, t: float, raw, saturated: bool = False, neighbors: dict[int, float] | None = None,
               all_idle: bool = True) -> None:
        dt = 0.0 if self._last_t is None else min(0.5, max(0.0, t - self._last_t))
        self._last_t = t
        field = _sub(raw, self.neighbor_pull(neighbors or {}))
        self.raw, self.field, self.saturated, self.updated_at = raw, field, saturated, t
        self.samples.append((t, raw, field))
        if not self.calibrated:
            self.openness = self.off_path = None
            return
        s, self.off_path = self.locate(field)
        self.recent_s.append(s)
        s = statistics.median(self.recent_s)
        self.openness = s
        self.disturbed = self.off_path > OFF_PATH
        self.trace.append((t, max(-0.2, min(1.2, s))))
        while self.trace and self.trace[0][0] < t - TRACE_SECONDS:
            self.trace.popleft()

        # Pour detection: past OPEN_AT starts one, but it only becomes a pour once it has stayed
        # above CLOSED_AT for CONFIRM_SECONDS (a bump never gets there and is forgotten). Dropping
        # below CLOSED_AT ends it, unless it opens again within POUR_IDLE_SECONDS.
        above = not self.disturbed and s >= (CLOSED_AT if self.pour_started is not None else OPEN_AT)
        if above:
            if self.pour_started is None:
                self.pour_started = t
                self.pour_seconds = self.pending = 0.0
                self.confirmed = self.committed = False
            self.last_open = t
            if not self.confirmed and t - self.pour_started >= CONFIRM_SECONDS:
                self.confirmed = True
            self.pouring = self.confirmed
        else:
            self.pouring = False
            if self.pour_started is not None and not self.confirmed:
                self.pour_started = None          # a bump
                self.pour_seconds = self.pending = 0.0
        if self.pour_started is not None and not self.disturbed:
            f = flow_fraction(s) * dt
            self.pour_seconds += f
            self.pending += f
            if self.confirmed and self.pour_seconds >= MIN_POUR_SECONDS:
                self.committed = True

        self._track_drift(t, field, s, all_idle)

    def _track_drift(self, t, field, s, all_idle) -> None:
        """Re-zero the closed position, slowly, while every tap is idle and this one sits still."""
        if (not all_idle or self.pour_started is not None or self.disturbed or s > 0.08 or s < -0.15):
            self.still.clear()
            return
        self.still.append(field)
        if len(self.still) < DRIFT_WINDOW or t - self.last_drift < DRIFT_EVERY:
            return
        self.last_drift = t
        axes = list(zip(*self.still))
        if max(statistics.pstdev(a) for a in axes) > max(3 * self.noise, 2.0):
            return   # something's moving
        mean = tuple(statistics.fmean(a) for a in axes)
        target = _sub(mean, self.closed)
        span = _norm(_sub(self.open, self.closed))
        if _norm(target) > DRIFT_LIMIT * span:
            if not self.needs_recal:
                log.warning("handle sensor tap %s: closed position has moved %.0f%% of its travel; recalibrate",
                            self.tap_id, 100 * _norm(target) / span)
            self.needs_recal = True
            return
        self.drift = tuple(d + DRIFT_STEP * (g - d) for d, g in zip(self.drift, target))

    def take(self) -> float:
        """Full-open seconds poured since the last call, once the pour is long enough to be real."""
        if not self.committed:
            return 0.0
        s, self.pending = self.pending, 0.0
        return s

    def finish_pour_if_idle(self, now: float):
        """(full-open seconds, started, ended) when a confirmed pour has ended, else None."""
        if self.pour_started is None or self.pouring or now - self.last_open < POUR_IDLE_SECONDS:
            return None
        result = (self.pour_seconds, self.pour_started, self.last_open) if self.committed else None
        self.pour_started = None
        self.pour_seconds = self.pending = 0.0
        self.confirmed = self.committed = False
        return result

    # ---------- learning ----------
    def learn(self, kind: str, actual_ml: float, open_seconds: float, sensor_ok: bool) -> tuple[bool, str]:
        """Fold in a real level. Returns (learned?, why not)."""
        if not sensor_ok:
            return False, "The sensor wasn't watching this keg the whole time"
        if actual_ml < LEARN_MIN_ML[kind]:
            return False, "Too little poured since the level was last known"
        if open_seconds < 10:
            return False, "The handle was barely opened since the level was last known"
        seen = actual_ml / open_seconds
        ratio = seen / self.rate
        if not LEARN_RATIO[0] <= ratio <= LEARN_RATIO[1] or not RATE_BOUNDS[0] <= seen <= RATE_BOUNDS[1]:
            return False, f"Way off ({seen:.0f} ml/s against {self.rate:.0f}); check the calibration"
        self._blend(seen, actual_ml / 1000 * LEARN_WEIGHT[kind])
        return True, ""

    def _blend(self, seen: float, w: float) -> None:
        old = min(self.weight, LEARN_CAP_L)
        self.rate = (self.rate * old + seen * w) / (old + w)
        self.weight = old + w

    def learn_measured(self, actual_ml: float, open_seconds: float) -> tuple[bool, str]:
        """A pour of a known volume into a measuring cup: the most direct reading of the rate there is.
        Blended in like MEASURE_WEIGHT_L of keg. The starting guess carries no weight, so on a fresh tap the
        first one sets the rate outright."""
        if open_seconds < MEASURE_MIN_SECONDS:
            return False, "The pour was too short to measure; pour a bit more slowly or a bigger amount"
        seen = actual_ml / open_seconds
        if not RATE_BOUNDS[0] <= seen <= RATE_BOUNDS[1]:
            return False, f"{seen:.0f} ml/s can't be right; check the calibration"
        self._blend(seen, MEASURE_WEIGHT_L)
        self.measured_pours += 1
        return True, ""

    # ---------- what the console shows ----------
    def status(self, present: bool, error: str | None) -> str:
        if not present:
            return "error" if error else "missing"
        if self.field is None or (self.updated_at and time.time() - self.updated_at > 5):
            return "waiting"
        if not self.calibrated:
            return "open-needed" if self.closed is not None else "uncalibrated"
        if self.disturbed:
            return "disturbed"
        return "ok"


class HandleService:
    """Reads every handle sensor on one thread, writes pours to the db, and learns pour rates."""

    def __init__(self, cfg, db, mode: str):
        self.cfg = cfg
        self.db = db
        self.mode = mode             # live | simulated | mock
        self.error: str | None = None
        self.bus = None
        self.found: list[int] = []   # addresses that answered on the last scan
        self.sensors: dict[int, object] = {}     # tap id -> sensor (only ones that answered)
        self.errors: dict[int, str] = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._last_retry = 0.0
        self._last_save = time.time()
        self._last_keg_check = 0.0
        self._keg_marked: dict[int, int] = {}
        self._xt: dict | None = None      # a pour where neighbors' pull is being measured
        self._xt_base: dict[int, dict] = {}   # tap -> {other tap: raw field} at its closed calibration
        self.on_pass = None                 # called after every pass over the sensors (relay.AutoCo2)
        self._calibrating = 0               # captures running (no learning from pours meanwhile)
        saved = db.get_setting("handle_sensors") or {}
        self.trackers = {t.id: HandleTracker(t.id, saved.get(str(t.id)), cfg.start_ml_per_second)
                         for t in cfg.taps if t.has_handle_sensor}
        # The rest are position only (handle_counts_pours = false): calibrated, shown and filtered out
        # of their neighbors like any other, but nothing is counted, logged or learned from them.
        self.counting = {t.id for t in cfg.taps if t.handle_counts}
        self.mocks: dict[int, MockMLX90393] = {}
        if mode == "mock":
            for tid, tr in self.trackers.items():   # ready to pour straight away in mock mode
                if not tr.calibrated:
                    m = self._mock(tid, self.address(tid) or 0x18)
                    tr.set_closed(m.field_at(0), 1.5)
                    tr.set_open(m.field_at(1), 1.5, [m.field_at(k / 40) for k in range(41)])

    # ---------- addresses (config.toml, overridable from the console) ----------
    def address(self, tap_id: int) -> int:
        override = (self.db.get_setting("handle_addresses") or {}).get(str(tap_id))
        if override is not None:
            return int(override)
        tc = self.cfg.tap(tap_id)
        return tc.handle_sensor if tc else 0

    def set_address(self, tap_id: int, address: int) -> None:
        if tap_id not in self.trackers:
            raise ValueError("This tap has no handle sensor")
        if address and address not in ADDRESSES:
            raise ValueError(f"0x{address:02X} isn't an MLX90393 address")
        for other in self.trackers:
            if other != tap_id and address and self.address(other) == address:
                raise ValueError(f"Tap {other} already uses 0x{address:02X}")
        saved = self.db.get_setting("handle_addresses") or {}
        saved[str(tap_id)] = address
        self.db.set_setting("handle_addresses", saved)
        with self._lock:
            self.sensors.pop(tap_id, None)
            self.errors.pop(tap_id, None)
            self.trackers[tap_id].reset_live()
            self._last_retry = 0.0   # look for it on the next pass

    def _mock(self, tap_id: int, address: int) -> MockMLX90393:
        m = self.mocks.get(tap_id)
        if not m or m.address != address:
            m = self.mocks[tap_id] = MockMLX90393(address, seed=tap_id * 97 + address)
        return m

    # ---------- the read loop ----------
    def start(self) -> None:
        if not self.trackers:
            return
        threading.Thread(target=self._run, name="handles", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self.save()

    def _connect(self) -> None:
        """Open the bus if needed and look for any sensors that aren't answering yet."""
        now = time.time()
        if now - self._last_retry < RETRY_SECONDS:
            return
        self._last_retry = now
        if self.mode != "live":
            for tid in self.trackers:
                addr = self.address(tid)
                if addr and tid not in self.sensors:
                    self.sensors[tid] = self._mock(tid, addr)
            self.found = sorted({s.address for s in self.sensors.values()})
            return
        if self.bus is None:
            try:
                self.bus = open_bus(self.cfg.i2c_bus)
                self.error = None
            except Exception as e:
                self.error = f"Can't open I2C bus {self.cfg.i2c_bus}: {e}"
                return
        self.found = [a for a in ADDRESSES if MLX90393.present(self.bus, a)]
        for tid in self.trackers:
            addr = self.address(tid)
            if not addr or tid in self.sensors:
                continue
            if addr not in self.found:
                self.errors.pop(tid, None)
                continue
            s = MLX90393(self.bus, addr, self.cfg.sensor_gain, self.cfg.sensor_resolution)
            try:
                s.setup()
                self.sensors[tid] = s
                self.errors.pop(tid, None)
                log.info("handle sensor tap %s found at 0x%02X", tid, addr)
            except OSError as e:
                self.errors[tid] = str(e)

    def _lost(self, tid: int, e: Exception) -> None:
        log.warning("handle sensor tap %s stopped answering: %s", tid, e)
        self.sensors.pop(tid, None)
        self.errors[tid] = str(e)
        self.trackers[tid].reset_live()

    def _run(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                with self._lock:
                    self._connect()
                    live = list(self.sensors.items())
                    for tid, s in live:
                        try:
                            s.start()
                        except OSError as e:
                            self._lost(tid, e)
                if live:
                    time.sleep(CONVERSION_SECONDS)
                now = time.time()
                with self._lock:
                    readings = {}
                    for tid, s in live:
                        if self.sensors.get(tid) is not s:
                            continue
                        try:
                            readings[tid] = s.read()
                        except OSError as e:
                            self._lost(tid, e)
                    # Each sensor's openness depends on its neighbors' (their pull is taken out), so
                    # solve them together: start from the last pass and refine a few times.
                    opens = self.openness_all()
                    for _ in range(3):
                        nxt = dict(opens)
                        for tid, (raw, _sat) in readings.items():
                            e = self.trackers[tid].estimate(raw, {j: v for j, v in opens.items() if j != tid})
                            if e is not None:
                                nxt[tid] = max(0.0, min(1.1, e))
                        opens = nxt
                    all_idle = all(tr.pour_started is None for tr in self.trackers.values())
                    for tid, (raw, sat) in readings.items():
                        self.trackers[tid].update(now, raw, sat, {j: v for j, v in opens.items() if j != tid}, all_idle)
                    self._watch_neighbors(now)
                if self.on_pass:
                    self.on_pass()
                self._flush(now)
            except Exception:
                log.exception("handle sensor loop failed")
                time.sleep(1)
            self._stop.wait(max(0.0, SAMPLE_SECONDS - (time.monotonic() - started)))

    def openness_all(self) -> dict[int, float]:
        return {j: max(0.0, min(1.1, tr.openness)) for j, tr in self.trackers.items()
                if tr.openness is not None and self.present(j)}

    def _watch_neighbors(self, now: float) -> None:
        """Measure how much one tap's handle moves the other sensors, whenever it's clearly the one being poured.

        That's a confirmed pour held steady at least XT_MIN_OPEN open (partway is fine), while every
        other handle reads less than half as open (with the pull not known yet a neighbor can look
        partly open; the tap that moved most is the one that was pulled). Each steady reading pairs
        the poured handle's position with how far every other sensor has moved from where it sat
        just before the pour; a straight-line fit through zero over the pour gives the pull per unit
        of position, so a pour held half open teaches as well as a full one.
        """
        xt = self._xt
        if xt:
            trj = self.trackers[xt["tap"]]
            if trj.pour_started != xt["started"]:      # that pour is over
                if xt["clean"]:
                    self._finish_neighbors(xt)
                self._xt = xt = None
        if xt is None:
            poured = [j for j, tr in self.trackers.items() if tr.pouring]
            # every sensor that's answering has to be calibrated: an uncalibrated handle could be
            # the one really moving, with no way to tell
            if not poured or self._calibrating or any(
                    self.present(i) and not tr.calibrated for i, tr in self.trackers.items()):
                return
            # the handle that moved most is the one being poured (a neighbor can look partly open)
            j = max(poured, key=lambda k: self.trackers[k].openness or 0)
            trj = self.trackers[j]
            base = {}   # the others' fields just before this pour, from their recent readings
            for i, tri in self.trackers.items():
                if i == j or not self.present(i):
                    continue
                before = [r for t, r, _ in tri.samples if trj.pour_started - 1.5 <= t < trj.pour_started - 0.3]
                if len(before) >= 3:
                    base[i] = tuple(statistics.fmean(a) for a in zip(*before))
            self._xt = xt = {"tap": j, "started": trj.pour_started, "base": base,
                             "seen": {i: [] for i in base}, "n": 0, "clean": True}
        j = xt["tap"]
        trj = self.trackers[j]
        s_j = trj.openness or 0
        if self._calibrating:
            xt["clean"] = False
        others = [tr.openness or 0 for i, tr in self.trackers.items() if i != j]
        if any(o >= XT_OTHERS_SHARE * max(s_j, XT_MIN_OPEN) for o in others):
            xt["clean"] = False   # someone else is really pouring too
        steady = len(trj.recent_s) == trj.recent_s.maxlen and max(trj.recent_s) - min(trj.recent_s) <= XT_STEADY
        if now - trj.pour_started < XT_SETTLE or not steady or s_j < XT_MIN_OPEN:
            return
        xt["n"] += 1
        for i in xt["base"]:
            tri = self.trackers[i]
            if tri.raw is not None and tri.updated_at == now:
                xt["seen"][i].append((s_j, tri.raw))

    def _finish_neighbors(self, xt: dict) -> None:
        if xt["n"] < XT_MIN_READINGS:
            return
        j = xt["tap"]
        changed = False
        for i, seen in xt["seen"].items():
            tri = self.trackers[i]
            seen = seen[:-2]   # the handle may already have been on its way back
            if len(seen) < XT_MIN_READINGS:
                continue
            pairs = [(s_j, _sub(r, xt["base"][i])) for s_j, r in seen]
            new = pull_table(pairs)
            if not new or table_fit(new, pairs) > max(4 * tri.noise, 3.0):
                continue   # that handle (or something else) moved too
            if tri.calibrated and _norm(pull_at(new, 1.0)) > XT_MAX_SHARE * _norm(_sub(tri.open, tri.closed)):
                continue   # far too big for a neighbor: that handle moved
            tri.crosstalk[j] = merge_table(tri.crosstalk.get(j, []), new, XT_STEP)
            changed = True
        if changed:
            self.save()

    def _flush(self, now: float) -> None:
        for tid, tr in self.trackers.items():
            secs = tr.take()
            if tid not in self.counting:
                tr.finish_pour_if_idle(now)
                continue
            dry = now < tr.dry_until
            if secs and not dry:
                self.db.add_sensor_pour(tid, secs * tr.rate, secs)
            if tr.measure and now - tr.measure["armed_at"] > MEASURE_TIMEOUT:
                tr.measure = None
            done = tr.finish_pour_if_idle(now)
            if done and dry:
                continue
            if done and tr.measure is not None:
                # into the measuring cup: pours add up until it's confirmed (topping up is fine)
                tr.measure["seconds"] += done[0]
                tr.measure["counted_ml"] += done[0] * tr.rate
                tr.measure["pours"] += 1
            if done:
                total, t0, t1 = done
                if total * tr.rate >= MIN_LOGGED_POUR_ML and total >= MIN_POUR_SECONDS:
                    self.db.log_pour(tid, total * tr.rate, _iso(t0), _iso(t1), round(total, 2))
        if now - self._last_keg_check > 5:
            self._last_keg_check = now
            for tid in self.counting:
                if not self.ok(tid):
                    keg = self.db.current_keg(tid)
                    if keg and keg["sensor_ok"] and self._keg_marked.get(tid) != keg["id"]:
                        self.db.mark_keg_unsure(keg["id"])
                        self._keg_marked[tid] = keg["id"]
        if now - self._last_save > SAVE_EVERY:
            self.save()

    def save(self) -> None:
        self._last_save = time.time()
        self.db.set_setting("handle_sensors", {str(t): tr.saved() for t, tr in self.trackers.items()})

    # ---------- state ----------
    def present(self, tap_id: int) -> bool:
        return tap_id in self.sensors

    def ok(self, tap_id: int) -> bool:
        tr = self.trackers.get(tap_id)
        return bool(tr) and self.present(tap_id) and tr.calibrated and tr.field is not None

    def pouring(self, tap_id: int) -> bool:
        tr = self.trackers.get(tap_id)
        return bool(tr and tap_id in self.counting and tr.pouring and self.present(tap_id) and time.time() >= tr.dry_until)

    def handle_open(self, tap_id: int) -> bool:
        """Is the handle really open right now (not a bump, a dry test or a calibration)?"""
        tr = self.trackers.get(tap_id)
        return bool(tr and tr.pouring and self.ok(tap_id) and not self._calibrating and time.time() >= tr.dry_until)

    def pour_ml(self, tap_id: int) -> float | None:
        """How much the pour going on right now has poured so far (None when not pouring, or when the
        tap has no working, calibrated sensor)."""
        if not self.ok(tap_id) or not self.pouring(tap_id):
            return None
        tr = self.trackers[tap_id]
        return round(tr.pour_seconds * tr.rate, 1)

    def snapshot(self, tap_id: int, since: float = 0) -> dict:
        tr = self.trackers[tap_id]
        present = self.present(tap_id)
        span = None
        if tr.calibrated:
            span = _norm(_sub(tr.open, tr.closed))
        return {
            "id": tap_id,
            "address": self.address(tap_id) or None,
            "counts": tap_id in self.counting,
            "status": tr.status(present, self.errors.get(tap_id)),
            "error": self.errors.get(tap_id),
            "simulated": bool(present and getattr(self.sensors[tap_id], "simulated", False)),
            "field": None if tr.field is None else [round(v, 1) for v in tr.field],
            "magnitude": None if tr.field is None else round(_norm(tr.field), 1),
            "saturated": tr.saturated,
            "openness": None if tr.openness is None else round(tr.openness, 3),
            "off_path": None if tr.off_path is None else round(tr.off_path, 3),
            "pouring": tr.pouring and present,
            "pour_ml": round(tr.pour_seconds * tr.rate) if tr.pour_started is not None and tap_id in self.counting else None,
            "calibration": {
                "closed": tr.closed and [round(v, 1) for v in tr.closed],
                "open": tr.open and [round(v, 1) for v in tr.open],
                "at": tr.calibrated_at,
                "noise": round(tr.noise, 2),
                "span": span and round(span, 1),
                "drift_pct": round(100 * _norm(tr.drift) / span, 1) if span else None,
                "needs_recal": tr.needs_recal,
                "path_points": tr.path_points,
                "sweep_seconds": SWEEP_MAX_SECONDS,
            },
            "rate": round(tr.rate, 1),
            "learned_l": round(tr.weight, 1),
            "measured_pours": tr.measured_pours,
            "dry_left": max(0, round(tr.dry_until - time.time())),
            "measure": None if tr.measure is None else {
                "pours": tr.measure["pours"], "seconds": round(tr.measure["seconds"], 2),
                "counted_ml": round(tr.measure["counted_ml"], 1)},
            "neighbors": self.neighbor_report(tap_id),
            "trace": [[round(t, 2), round(s, 3)] for t, s in tr.trace if t > since],
        }

    def neighbor_report(self, tap_id: int) -> list[dict]:
        """How hard each neighbor's handle pulls on this sensor, and how much of that is being removed now."""
        tr = self.trackers[tap_id]
        span = d = None
        if tr.calibrated:
            d = _sub(tr.open, tr.closed)
            span = _norm(d)
        opens = self.openness_all()
        out = []
        for j, table in sorted(tr.crosstalk.items()):
            c = pull_at(table, 1.0)
            along = abs(_dot(c, d)) / span if span else None
            out.append({"tap": j, "ut": round(_norm(c), 1),
                        # as a share of this handle's own travel: what it would fake without the filter
                        "pct": None if along is None else round(100 * along / span, 1),
                        "removing_ut": round(_norm(pull_at(table, opens.get(j, 0.0))), 1),
                        "points": len(table)})
        return out

    def clear_neighbors(self, tap_id: int) -> None:
        with self._lock:
            self.trackers[tap_id].crosstalk.clear()
            for tr in self.trackers.values():
                tr.crosstalk.pop(tap_id, None)
            self.save()

    # ---------- calibration ----------
    def capture(self, tap_id: int, step: str) -> dict:
        self._calibrating += 1
        try:
            return self._capture(tap_id, step)
        finally:
            self._calibrating -= 1

    def _capture(self, tap_id: int, step: str) -> dict:
        """Calibrate one step.

        closed: average the next CAPTURE_SECONDS of readings, handle at rest.
        open: a sweep. The handle is pulled slowly all the way open and held there. As soon as it has
        been held still for HOLD_SECONDS, well away from closed, the sweep ends: the readings along
        the way become its path and the held ones are the open position.
        Meanwhile every other sensor's readings show how much this handle pulls on it (they're
        compared with what they read during this tap's closed step), so the others must stay shut.
        """
        tr = self.trackers.get(tap_id)
        if not tr:
            raise ValueError("This tap has no handle sensor")
        if not self.present(tap_id):
            raise ValueError("The sensor isn't answering")
        t0 = time.time()
        if step == "closed":
            time.sleep(CAPTURE_SECONDS)
            hold_from = t0
        else:
            if tr.closed is None:
                raise ValueError("Mark it closed first")
            need = max(MIN_SEPARATION_UT, 10 * tr.noise)
            still = max(4 * tr.noise, 6.0)
            while True:
                time.sleep(0.1)
                now = time.time()
                if now - t0 > SWEEP_MAX_SECONDS:
                    raise ValueError("It never sat still all the way open. Pull it open, hold it there, and try again.")
                hold_from = now - HOLD_SECONDS
                with self._lock:
                    swept = [(t, f) for t, _, f in tr.samples if t >= t0]
                held = [f for t, f in swept if t >= hold_from]
                if now - t0 < 1.5 or len(held) < 5:
                    continue
                axes = list(zip(*held))
                mean = tuple(statistics.fmean(a) for a in axes)
                far = max(_norm(_sub(f, tr.closed)) for _, f in swept)
                gap = _norm(_sub(mean, tr.closed))
                # still, clear of closed, and at the far end of where the sweep went (not a pause partway)
                if max(statistics.pstdev(a) for a in axes) <= still and gap >= need and gap >= 0.9 * far:
                    break
        with self._lock:
            mine = [(t, f) for t, _, f in tr.samples if t >= t0]
            held = [f for t, f in mine if t >= hold_from]
            # what every other sensor read (raw) meanwhile: how much this handle pulls on each of them
            others = {i: [(t, r) for t, r, _ in tri.samples if t >= t0]
                      for i, tri in self.trackers.items() if i != tap_id and self.present(i)}
        if len(held) < 4:
            raise ValueError("The sensor stopped sending readings")
        axes = list(zip(*held))
        mean = tuple(statistics.fmean(a) for a in axes)
        noise = max(statistics.pstdev(a) for a in axes)
        if step == "closed" and noise > 25:
            raise ValueError("The readings are jumping around. Hold the handle still and try again.")
        with self._lock:
            if step == "closed":
                tr.set_closed(mean, noise)
                self._xt_base[tap_id] = {i: tuple(statistics.fmean(a) for a in zip(*(r for _, r in seen)))
                                         for i, seen in others.items() if len(seen) >= 4}
            else:
                tr.set_open(mean, noise, [f for _, f in mine])
                tr.reset_live()
                # this handle's position at each moment of the sweep, on its new path
                where = [(t, tr.locate(f)[0]) for t, f in mine]
                base = self._xt_base.get(tap_id, {})
                for i, seen in others.items():
                    tri = self.trackers[i]
                    ref = base.get(i)
                    if ref is None and tri.calibrated:
                        ref = tri.points()[0]   # no reading from the closed step: use its own closed spot
                    if ref is None or len(seen) < 8:
                        continue
                    pairs = []
                    for t, r in seen:
                        tj, sj = min(where, key=lambda w: abs(w[0] - t))
                        if abs(tj - t) < 0.06:   # read in the same pass
                            pairs.append((sj, _sub(r, ref)))
                    table = pull_table(pairs)
                    if table and table_fit(table, pairs) <= max(4 * tri.noise, 3.0):
                        tri.crosstalk[tap_id] = table
                    # else that handle moved during the sweep; its pours will teach it instead
            self.save()
        if tr.calibrated:
            log.info("handle sensor tap %s calibrated (closed→open %.0f µT, path of %d points)", tap_id,
                     _norm(_sub(tr.open, tr.closed)), tr.path_points)
        if tr.calibrated and tap_id in self.counting:
            # what's on the tap now is the starting point for learning
            self.db.anchor_keg(tap_id, sensor_ok=True)
            self._keg_marked.pop(tap_id, None)
        return self.snapshot(tap_id)

    def set_handle(self, tap_id: int, openness: float) -> None:
        """Mock/simulated only: move the pretend handle."""
        m = self.sensors.get(tap_id)
        if not isinstance(m, MockMLX90393):
            raise ValueError("Only for simulated sensors")
        m.set_handle(openness)

    # ---------- learning ----------
    def learn(self, tap_id: int, kind: str, actual_poured_ml: float | None = None) -> dict | None:
        """The real level of the keg on this tap just turned up.

        kind "empty": it's been marked empty, so everything since the anchor was poured.
        kind "level": it was set by hand; actual_poured_ml is what that means had been poured in all.
        Call before the keg is kicked or its level changed.
        """
        tr = self.trackers.get(tap_id)
        keg = self.db.current_keg(tap_id)
        if not tr or not keg or tap_id not in self.counting:
            return None
        poured = keg["size_ml"] if kind == "empty" else actual_poured_ml
        actual = poured - keg["anchor_ml"]
        estimated = keg["poured_ml"] - keg["anchor_ml"]
        if kind == "level" and abs(actual - estimated) < 1:
            return None   # nothing new
        before = tr.rate
        with self._lock:
            used, note = tr.learn(kind, actual, keg["sensor_seconds"], bool(keg["sensor_ok"]))
            if used:
                self.save()
        row = {"tap_id": tap_id, "keg_id": keg["id"], "ts": time.time(), "kind": kind,
               "open_seconds": round(keg["sensor_seconds"], 2), "estimated_ml": round(estimated, 1),
               "actual_ml": round(actual, 1), "size_ml": keg["size_ml"], "rate_before": round(before, 2),
               "rate_after": round(tr.rate, 2), "used": int(used), "note": note or None}
        self.db.add_lesson(row)
        log.info("tap %s %s: thought %.0f ml poured, really %.0f ml; rate %.1f → %.1f ml/s%s", tap_id, kind,
                 estimated, actual, before, tr.rate, f" (not learned: {note})" if note else "")
        return row

    # ---------- measured pour (calibration step 3) ----------
    def start_measure(self, tap_id: int) -> None:
        tr = self.trackers.get(tap_id)
        if not tr:
            raise ValueError("This tap has no handle sensor")
        if tap_id not in self.counting:
            raise ValueError("This tap's sensor doesn't count pours")
        if not self.ok(tap_id):
            raise ValueError("Calibrate the handle first")
        with self._lock:
            tr.dry_until = 0.0   # a measured pour means beer is hooked up
            tr.measure = {"armed_at": time.time(), "seconds": 0.0, "counted_ml": 0.0, "pours": 0}

    def set_dry(self, tap_id: int, on: bool) -> None:
        """Dry test: no beer hooked up, so handle moves are shown but never counted as pours."""
        tr = self.trackers.get(tap_id)
        if not tr:
            raise ValueError("This tap has no handle sensor")
        with self._lock:
            tr.dry_until = time.time() + DRY_TEST_SECONDS if on else 0.0
            tr.measure = None if on else tr.measure

    def cancel_measure(self, tap_id: int) -> None:
        tr = self.trackers.get(tap_id)
        if tr:
            tr.measure = None

    def finish_measure(self, tap_id: int, actual_ml: float) -> dict:
        """What's really in the cup. Sets the rate from it and fixes the keg for the beer just poured."""
        tr = self.trackers.get(tap_id)
        m = tr and tr.measure
        if not m or not m["pours"]:
            raise ValueError("Nothing's been poured yet")
        before = tr.rate
        with self._lock:
            used, note = tr.learn_measured(actual_ml, m["seconds"])
            tr.measure = None
            if used:
                self.save()
        keg = self.db.current_keg(tap_id)
        # Everything since the level was last known was counted at the old rate: count it again at
        # the new one (the cup at what was really in it). If the sensor missed some of that, only
        # the cup can be put right.
        recounted = self._recount(tap_id, cup_seconds=m["seconds"], cup_ml=actual_ml) if used else None
        if recounted is None:
            self.db.adjust_poured(tap_id, actual_ml - m["counted_ml"])
        row = {"tap_id": tap_id, "keg_id": keg and keg["id"], "ts": time.time(), "kind": "measured",
               "open_seconds": round(m["seconds"], 2), "estimated_ml": round(m["counted_ml"], 1),
               "actual_ml": round(actual_ml, 1), "size_ml": keg and keg["size_ml"], "rate_before": round(before, 2),
               "rate_after": round(tr.rate, 2), "used": int(used), "note": note or None}
        self.db.add_lesson(row)
        log.info("tap %s measured pour: %.0f ml in %.1f full-open s (counted %.0f ml); rate %.1f → %.1f ml/s%s",
                 tap_id, actual_ml, m["seconds"], m["counted_ml"], before, tr.rate, f" (not used: {note})" if note else "")
        return {**row, "recount_ml": recounted}

    def _recount(self, tap_id: int, cup_seconds: float = 0.0, cup_ml: float = 0.0) -> float | None:
        """Count the keg again at the tap's current rate: its level when last known for sure, plus every
        full-open second since then × the rate (a measured cup at its real amount). Returns how much the
        keg's poured amount changed, or None when it can't be done (no keg, or the sensor wasn't
        watching the whole time)."""
        keg = self.db.current_keg(tap_id)
        tr = self.trackers.get(tap_id)
        if not keg or not tr or not keg["sensor_ok"]:
            return None
        poured = keg["anchor_ml"] + max(0.0, keg["sensor_seconds"] - cup_seconds) * tr.rate + cup_ml
        self.db.recount_keg(keg["id"], poured, tr.rate)
        log.info("tap %s keg recounted at %.1f ml/s: %.0f → %.0f ml poured", tap_id, tr.rate, keg["poured_ml"], poured)
        return poured - keg["poured_ml"]

    def after_level_set(self, tap_id: int) -> None:
        """The level was just set by hand: a fresh anchor, watched from here if the sensor works."""
        if tap_id in self.counting:
            self.db.anchor_keg(tap_id, sensor_ok=self.ok(tap_id))
            self._keg_marked.pop(tap_id, None)

    def reset_learning(self, tap_id: int) -> None:
        tr = self.trackers[tap_id]
        with self._lock:
            tr.rate, tr.weight, tr.measured_pours = self.cfg.start_ml_per_second, 0.0, 0
            self.save()

    def scan(self) -> dict:
        return {"mode": self.mode, "error": self.error, "bus": self.cfg.i2c_bus,
                "found": [f"0x{a:02X}" for a in self.found],
                "addresses": [f"0x{a:02X}" for a in ADDRESSES[:4]]}


def i2c_mode(cfg) -> str:
    if cfg.mock:
        return "mock"
    return "live" if Path(f"/dev/i2c-{cfg.i2c_bus}").exists() else "simulated"
