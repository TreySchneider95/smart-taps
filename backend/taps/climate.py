"""Kegerator climate: temperature history and compressor run time (and so energy use).

Nothing is wired to the compressor. Its on/off times are worked out from the temperature:
while it runs the cabinet cools, and while it's off the cabinet slowly warms. It's done in
two steps:

  1. Be sure it switched: wait until the temperature has moved `swing` (about 1 °F) past
     its last peak or low. Small wiggles never get that far.
  2. Pin down when: look back over the readings around that turn, find the corner with two
     straight-line fits (the trend before it and after it), then the moment the readings
     first left the "before" trend, e.g. stopped warming at the steady rate. That's when it
     switched. (See fit_switch_time; the closer the probe is to the air, the more exact.)

Energy is run time x the kegerator's rated watts.

Storage (see db.py): raw readings for about a week; a per-day summary and every compressor
run forever, so months and years can be compared.
"""
from __future__ import annotations

import calendar
import logging
import math
import statistics
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Callable

from .db import Database

log = logging.getLogger(__name__)

GAP_SECONDS = 600        # readings further apart than this: don't guess what happened in between
FLUSH_SECONDS = 60       # readings are written to the database in batches (easy on the SD card)
PRUNE_SECONDS = 3600
MIN_RUN_SECONDS = 30
SMOOTH_READINGS = 5      # running median, so sensor jitter isn't mistaken for a turn
LOOKBACK_SECONDS = 15 * 60   # how much of the trend before a turn the line fit looks at
MIN_FIT_POINTS = 4           # readings needed on each side of a turn to fit its line
KEEP_SECONDS = 4 * 3600      # most readings the detector holds on to
PRIME_SECONDS = 6 * 3600

# Readings that can't be real. A garbled 1-wire read can pass the probe's CRC check and come back
# as nonsense (one came in at -1962 °C / -3500 °F), so every reading is checked before it's used:
PLAUSIBLE_C = (-30.0, 50.0)   # outside -22..122 °F: a glitch, whatever the probe says
MAX_STEP_C = 2.0              # a kegerator can't move 3.6 °F between two readings a few seconds apart,
STEP_WINDOW = 60              # ...so a lone jump like that within a minute of a good reading is a glitch too

# history ranges: (length in seconds, bucket size in seconds)
RANGES = {"hour": (3600, 20), "4h": (4 * 3600, 60), "6h": (6 * 3600, 90), "day": (86400, 300), "week": (7 * 86400, 1800)}


class ReadingFilter:
    """Keeps impossible readings off the display and out of the history.

    Out of range is always a glitch. A big jump from the last good reading is held back until the
    next reading: if that one backs it up it was a real change (e.g. the probe was moved) and both
    count (`recovered` hands back the held one); if not, it was a one-off spike and is dropped.
    After each check, `discarded` lists the readings that are now known to be glitches, as
    (time, °C, kind) with kind "range" or "spike". Used live (hardware/temperature.py) and to
    clean up readings already saved (ClimateLog)."""

    def __init__(self):
        self.last: tuple[float, float] | None = None              # (time, °C) of the last good reading
        self.suspect: tuple[float, float, str] | None = None      # a big jump, waiting to be backed up
        self.recovered: tuple[float, float] | None = None
        self.discarded: list[tuple[float, float, str]] = []

    def check(self, t: float, c: float) -> str | None:
        """Why this reading can't be trusted (yet), or None if it's good (and becomes the last good one)."""
        self.recovered, self.discarded = None, []
        lo, hi = PLAUSIBLE_C
        if not math.isfinite(c) or not lo <= c <= hi:
            self.discarded.append((t, c, "range"))
            return "outside the possible range"
        jump = self.last and t - self.last[0] <= STEP_WINDOW and abs(c - self.last[1]) > MAX_STEP_C
        backed_up = self.suspect is not None and abs(c - self.suspect[1]) <= MAX_STEP_C
        if jump and not backed_up:
            if self.suspect:
                self.discarded.append(self.suspect)
            self.suspect = (t, c, "spike")
            return f"jumped {c - self.last[1]:+.1f} °C from the last reading"
        if self.suspect:
            if backed_up:
                self.recovered = self.suspect[:2]
            else:
                self.discarded.append(self.suspect)
        self.suspect = None
        self.last = (t, c)
        return None


def fit_switch_time(points: list[tuple[float, float]], turned_down: bool) -> float | None:
    """When the trend changed, looking back over the readings around a turn.

    First find the corner: fit two straight lines that meet (one before, one after the turn)
    and keep the meeting point that fits best. Then walk back from that corner to where the
    readings first left the "before" line (e.g. stopped warming at the steady rate): that's
    when the compressor switched. The probe lags the cabinet, which rounds the corner; the
    first departure from the old trend is less affected by that than the corner itself.
    `turned_down` = warming -> cooling (compressor on); otherwise cooling -> warming (off)."""
    n = len(points)
    if n < 2 * MIN_FIT_POINTS + 1:
        return None
    t0 = points[0][0]
    ts = [t - t0 for t, _ in points]
    cs = [c for _, c in points]
    sy = sum(cs)
    best = None
    for k in range(MIN_FIT_POINTS, n - MIN_FIT_POINTS):
        b = ts[k]
        # c = a + s1*min(t-b, 0) + s2*max(t-b, 0): ordinary least squares, solved directly
        # (the two slope columns never overlap, so the normal equations stay small)
        d1 = [min(t - b, 0.0) for t in ts]
        d2 = [max(t - b, 0.0) for t in ts]
        s1, s2 = sum(d1), sum(d2)
        s11, s22 = sum(x * x for x in d1), sum(x * x for x in d2)
        s1y = sum(x * y for x, y in zip(d1, cs))
        s2y = sum(x * y for x, y in zip(d2, cs))
        if s11 <= 0 or s22 <= 0:
            continue
        denom = n - s1 * s1 / s11 - s2 * s2 / s22
        if abs(denom) < 1e-12:
            continue
        a = (sy - s1 * s1y / s11 - s2 * s2y / s22) / denom
        slope1 = (s1y - a * s1) / s11
        slope2 = (s2y - a * s2) / s22
        if (slope2 >= slope1) if turned_down else (slope2 <= slope1):
            continue
        sse = sum((y - (a + slope1 * x1 + slope2 * x2)) ** 2 for y, x1, x2 in zip(cs, d1, d2))
        if best is None or sse < best[0]:
            best = (sse, k)
    if not best:
        return None
    corner = best[1]

    # The "before" trend: a straight line through the readings before the corner, leaving out
    # the last third (where it's already bending).
    pre = list(zip(ts[:corner], cs[:corner]))[: max(MIN_FIT_POINTS, corner * 2 // 3)]
    mt = statistics.fmean(t for t, _ in pre)
    mc = statistics.fmean(c for _, c in pre)
    var = sum((t - mt) ** 2 for t, _ in pre)
    slope = sum((t - mt) * (c - mc) for t, c in pre) / var if var else 0.0
    resid = [c - (mc + slope * (t - mt)) for t, c in zip(ts, cs)]
    # how far off the line counts as "left it": a bit more than the usual scatter around it
    off_line = max(2.5 * statistics.pstdev(resid[: len(pre)]), 0.04) / 2
    sign = -1 if turned_down else 1
    first = corner
    for i in range(corner, len(pre) - 1, -1):
        if sign * resid[i] > off_line:
            first = i
        else:
            break
    return points[first][0]


class CompressorDetector:
    """Feed it readings in time order; it hands back each finished compressor run."""

    def __init__(self, swing_c: float):
        self.swing = swing_c
        self.reset()

    def reset(self, state: str = "unknown", last_switch: float | None = None) -> None:
        self.state = state       # unknown | off (warming) | on (cooling)
        self.peak: tuple[float, float] | None = None   # highest point since the last low (smoothed)
        self.low: tuple[float, float] | None = None    # lowest point since the last peak (smoothed)
        self.on_since: float | None = None
        self.last_switch = last_switch                 # when the last switch we pinned down happened
        self.last_t: float | None = None
        self.first_t: float | None = None   # first reading since we started watching
        self.early_t: float | None = None   # once the smoothing has warmed up
        self.seen = 0
        self.recent: deque[float] = deque(maxlen=SMOOTH_READINGS)
        self.readings: deque[tuple[float, float]] = deque()   # raw, for the line fits

    def feed(self, t: float, c: float) -> tuple[float, float] | None:
        if self.last_t is not None and t - self.last_t > GAP_SECONDS:
            self.reset()
        self.last_t = t
        self.seen += 1
        if self.first_t is None:
            self.first_t = t
        if self.seen == SMOOTH_READINGS + 1:
            self.early_t = t
        self.readings.append((t, c))
        keep_from = max(t - KEEP_SECONDS, (self.last_switch or 0) - LOOKBACK_SECONDS)
        while self.readings and self.readings[0][0] < keep_from:
            self.readings.popleft()
        self.recent.append(c)
        s = statistics.median(self.recent)
        if self.state != "on" and (self.peak is None or s >= self.peak[1]):
            self.peak = (t, s)
        if self.state != "off" and (self.low is None or s <= self.low[1]):
            self.low = (t, s)

        if self.state != "on" and self.peak and s <= self.peak[1] - self.swing:
            # well past the peak and cooling: the compressor came on around that peak.
            # If it was already cooling when we started watching, it was already running then.
            already = self.state == "unknown" and (self.early_t is None or self.peak[0] <= self.early_t)
            when = self.first_t if already else self._pin(self.peak[0], turned_down=True)
            self.state, self.on_since, self.last_switch, self.low = "on", when, when, (t, s)
            return None
        if self.state != "off" and self.low and s >= self.low[1] + self.swing:
            # well past the low and warming: it went off around that low
            when = self._pin(self.low[0], turned_down=False)
            run = (self.on_since, when) if self.state == "on" else None
            self.state, self.peak, self.on_since, self.last_switch = "off", (t, s), None, when
            if run and run[1] - run[0] >= MIN_RUN_SECONDS:
                return run
        return None

    def _pin(self, extreme_t: float, turned_down: bool) -> float:
        """Exact switch time, from the readings around the turn (falls back to the peak/low)."""
        start = extreme_t - LOOKBACK_SECONDS
        if self.last_switch is not None:
            start = max(start, self.last_switch + 60)
        when = fit_switch_time([p for p in self.readings if p[0] >= start], turned_down)
        return when if when is not None else extreme_t


class ClimateLog:
    """Receives every temperature reading (from the monitor thread) and keeps the history."""

    def __init__(self, db: Database, swing_c: float, poll_seconds: float, history_days: int = 7):
        self.db = db
        self.poll_seconds = poll_seconds
        self.history_days = history_days
        self.detector = CompressorDetector(swing_c)
        self._pending: list[tuple[float, float]] = []
        self._lock = threading.Lock()
        self._last_flush = time.time()
        self._last_prune = 0.0
        self._clean()
        self._prime()

    def _clean(self) -> None:
        """Take out any glitched readings saved before ReadingFilter existed (or got past it)."""
        f = ReadingFilter()
        found = []
        for t, c in self.db.temp_readings_since(0):
            f.check(t, c)
            found += f.discarded
        if found:
            bad = [(t, c) for t, c, _ in found]
            self.db.remove_temp_readings(bad, self.poll_seconds, PLAUSIBLE_C)
            self.db.add_temp_glitches(found)
            log.warning("removed %d glitched temperature reading(s) from the history: %s", len(bad),
                        ", ".join(f"{c:.1f} °C" for _, c in bad[:10]) + (" ..." if len(bad) > 10 else ""))

    def _prime(self) -> None:
        """After a restart, replay recent readings so a run in progress isn't lost."""
        last_end = self.db.last_compressor_run_end()
        now = time.time()
        if last_end and now - last_end < PRIME_SECONDS:
            self.detector.reset("off", last_end)   # the last thing we know: it had just switched off
            since = last_end
        else:
            since = now - PRIME_SECONDS
        for t, c in self.db.temp_readings_since(since):
            run = self.detector.feed(t, c)
            if run and (last_end is None or run[0] >= last_end):
                self.db.add_compressor_run(*run)

    @property
    def running_since(self) -> float | None:
        """When the current run started, if the compressor looks to be on right now."""
        return self.detector.on_since if self.detector.state == "on" else None

    def add(self, t: float, celsius: float) -> None:
        with self._lock:
            run = self.detector.feed(t, celsius)
            self._pending.append((t, celsius))
        if run:
            self.db.add_compressor_run(*run)
            log.info("compressor ran %.1f min", (run[1] - run[0]) / 60)
        if t - self._last_flush >= FLUSH_SECONDS:
            self.flush()
        if t - self._last_prune >= PRUNE_SECONDS:
            self._last_prune = t
            self.db.prune_temp_readings(t - self.history_days * 86400)

    def add_glitch(self, t: float, celsius: float, kind: str) -> None:
        """A reading the probe's filter threw away; kept so the History screen can show it."""
        self.db.add_temp_glitches([(t, celsius if math.isfinite(celsius) else None, kind)])

    def flush(self) -> None:
        with self._lock:
            rows, self._pending = self._pending, []
            self._last_flush = time.time()
        if rows:
            try:
                self.db.add_temp_readings(rows, self.poll_seconds)
            except Exception:
                log.exception("couldn't save temperature readings")


# ---------------- reports for the API ----------------

def _overlap(runs: list[tuple[float, float]], start: float, end: float) -> float:
    return sum(max(0.0, min(e, end) - max(s, start)) for s, e in runs)


def _seconds_by_day(runs: list[tuple[float, float]], start: float, end: float) -> dict[str, float]:
    """Compressor run time per local day ('YYYY-MM-DD'), within [start, end)."""
    out: dict[str, float] = {}
    for s, e in runs:
        s, e = max(s, start), min(e, end)
        while s < e:
            day = datetime.fromtimestamp(s)
            next_midnight = datetime(day.year, day.month, day.day) + timedelta(days=1)
            cut = min(e, next_midnight.timestamp())
            out[day.strftime("%Y-%m-%d")] = out.get(day.strftime("%Y-%m-%d"), 0.0) + cut - s
            s = cut
    return out


Pricer = Callable[[str], "tuple[float, bool] | None"]   # day -> (USD per kWh, recorded that day?)


def _cost(by_day: dict[str, float], watts: float, price: Pricer | None) -> tuple[float | None, bool]:
    """(USD, every day priced at a rate recorded that day?) for run time per day."""
    if price is None:
        return None, False
    total, exact = 0.0, True
    for day, seconds in by_day.items():
        p = price(day)
        if p is None:
            return None, False
        total += seconds / 3600 * watts / 1000 * p[0]
        exact = exact and p[1]
    return total, exact


def _runs_with_current(db: Database, climate: ClimateLog | None, start: float, end: float) -> list[tuple[float, float]]:
    runs = db.compressor_runs_between(start, end)
    since = climate.running_since if climate else None
    if since is not None and since < end:
        # the run so far: up to the latest reading (that's as far as we've seen)
        last = climate.detector.last_t or time.time()
        runs.append((since, min(time.time(), end, last)))
    return runs


CO2_NEAR_SECONDS = 60   # a CO2 charge this close to a glitch is worth pointing out


def glitches(db: Database, start: float = 0, end: float = float("inf"), limit: int = -1) -> list[dict]:
    """Thrown-away readings, newest first, each with the nearest CO2 charge (if any was close):
    co2.offset is 0 if the reading came during the charge, else seconds before (-) or after (+) it.
    co2 is "unknown" for readings from before CO2 charges were being recorded."""
    rows = db.temp_glitches(start, end, limit)
    since = db.get_setting("co2_log_since")
    for g in rows:
        t = g["ts"]
        if since is None or t < since:
            g["co2"] = "unknown"
            continue
        best = None
        for ch in db.co2_charges_between(t - CO2_NEAR_SECONDS, t + CO2_NEAR_SECONDS):
            # the probe takes ~0.75 s to read, so allow a second either side of the charge
            off = 0.0 if ch["started"] - 1 <= t <= ch["ended"] + 1 else (t - ch["started"] if t < ch["started"] else t - ch["ended"])
            if best is None or abs(off) < abs(best["offset"]):
                best = {**ch, "offset": round(off, 1)}
        g["co2"] = best
    return rows


def history(db: Database, climate: ClimateLog | None, rng: str, watts: float, price: Pricer | None = None) -> dict:
    """Temperature (in °C) and compressor runs over the last hour, 4 h, 6 h, day or week."""
    if climate:
        climate.flush()   # include the readings from the last minute that haven't been saved yet
    length, bucket = RANGES[rng]
    end = time.time()
    start = end - length
    by_bucket = {b: (avg, lo, hi) for b, avg, lo, hi in db.temp_buckets(start, end, bucket)}
    runs = _runs_with_current(db, climate, start, end)
    points = []   # [middle of bucket, average, lowest, highest, share of the bucket the compressor ran]
    for i in range(int(length // bucket)):
        a = start + i * bucket
        avg, lo, hi = by_bucket.get(i, (None, None, None))
        points.append([a + bucket / 2, avg, lo, hi, round(_overlap(runs, a, a + bucket) / bucket, 3)])
    s = db.temp_summary(start, end)
    observed = min(length, s["covered"])
    run_seconds = _overlap(runs, start, end)
    cost, exact = _cost(_seconds_by_day(runs, start, end), watts, price)
    return {
        "range": rng, "start": start, "end": end, "bucket": bucket,
        "points": points,
        "runs": [[max(a, start), min(b, end)] for a, b in runs],
        "running": bool(climate and climate.running_since is not None),
        "summary": {
            "avg": s["avg"], "min": s["lo"], "max": s["hi"],
            "coverage": observed / length,
            "runs": len(runs),
            "run_seconds": run_seconds,
            "duty": min(1.0, run_seconds / observed) if observed else None,
            "kwh": run_seconds / 3600 * watts / 1000,
            "cost": cost,
            "cost_exact": exact,
        },
    }


def months(db: Database, climate: ClimateLog | None, year: int, watts: float, price: Pricer | None = None) -> dict:
    """Energy use (and cost) for each month of a year. Months with gaps are also projected to a
    full month; the projected cost uses the month's average price so far (seasons and rate
    changes start on the 1st, so that's the month's price)."""
    if climate:
        climate.flush()
    now = time.time()
    first, last = datetime(year, 1, 1), datetime(year + 1, 1, 1)
    runs = _runs_with_current(db, climate, first.timestamp(), last.timestamp())
    by_day = _seconds_by_day(runs, first.timestamp(), last.timestamp())
    days = db.temp_days_between(f"{year}-01-01", f"{year}-12-31")
    out = []
    for m in range(1, 13):
        m_start = datetime(year, m, 1)
        m_end = datetime(year + (m == 12), m % 12 + 1, 1)
        a, b = m_start.timestamp(), m_end.timestamp()
        mdays = [d for d in days if d["day"].startswith(f"{year}-{m:02d}")]
        observed = sum(d["seconds"] for d in mdays)
        readings = sum(d["readings"] for d in mdays)
        run_seconds = _overlap(runs, a, b)
        elapsed = max(0.0, min(now, b) - a)
        duty = min(1.0, run_seconds / observed) if observed else None
        kwh = run_seconds / 3600 * watts / 1000
        projected_kwh = duty * (b - a) / 3600 * watts / 1000 if duty is not None else None
        cost, exact = _cost({d: s for d, s in by_day.items() if d.startswith(f"{year}-{m:02d}")}, watts, price)
        unit_price = None
        if cost is not None and kwh > 0:
            unit_price = cost / kwh
        elif price is not None and elapsed:
            p = price(m_start.strftime("%Y-%m-%d"))
            unit_price = p[0] if p else None
        out.append({
            "month": m,
            "name": calendar.month_abbr[m],
            "days": len(mdays),
            "kwh": kwh,
            "run_hours": run_seconds / 3600,
            "duty": duty,
            "coverage": min(1.0, observed / elapsed) if elapsed else None,   # None = hasn't started yet
            "projected_kwh": projected_kwh,
            "cost": cost if elapsed else None,
            "cost_exact": exact,
            "projected_cost": projected_kwh * unit_price if projected_kwh is not None and unit_price is not None else None,
            "price": unit_price,
            "avg": sum(d["temp_sum"] for d in mdays) / readings if readings else None,
            "min": min((d["temp_min"] for d in mdays), default=None),
            "max": max((d["temp_max"] for d in mdays), default=None),
            "current": a <= now < b,
        })
    years = db.climate_years()
    if year not in years:
        years = sorted(set(years) | {year})
    return {"year": year, "years": years, "months": out}
