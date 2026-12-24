"""SQLite storage shared by the web server and the `taps` CLI.

Model:
  beers  - your library of everything you've ever had on tap (beer, wine, cider...)
  kegs   - one row per keg you've tapped; holds how much has been poured from it
  taps   - each physical tap points at the keg currently on it (or nothing)
  pours  - individual pours recorded by a flow meter or handle sensor (for future stats)
  settings - display preferences set from the console (background theme)
  temp_readings   - every temperature reading, kept for about a week (the history graph)
  temp_days       - one row per day with data: readings, seconds covered, min/max/avg (kept forever)
  compressor_runs - when the kegerator's compressor ran, inferred from the temperature (kept forever)
  energy_rates    - the electricity price in effect each day, from the rate service (rates.py)
  temp_glitches   - probe readings thrown away as impossible (climate.ReadingFilter), kept forever
  co2_charges     - every CO2 charge (relay pulse), kept forever, to line up against glitches
  level_lessons   - each time a real amount was learned on a tap with a handle sensor (a keg kicked or
                    its level set by hand, or a measured pour into a cup): what the estimate said,
                    what was true, and how the pour rate changed

Kegs on a tap with a handle sensor also keep an "anchor": the poured_ml at the last moment the level
was known for sure (tapped full, set by hand, or sensor calibrated), and how many seconds the handle
was open since then (sensor_seconds, as full-open seconds). When the real level turns up later, the
true volume since the anchor over those seconds is the tap's real pour rate (hardware/handle.py).

Flow meters write *increments* (poured_ml = poured_ml + x) so the CLI and the
server can safely touch the same database at the same time.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

KEG_SIZES = {
    # key: (label, milliliters)
    "corny": ("Corny keg (5 gal)", 18927),
    "sixtel": ("Sixtel (1/6 bbl)", 19550),
    "quarter": ("Quarter barrel (1/4 bbl)", 29337),
    "half": ("Half barrel (1/2 bbl)", 58674),
    "mini": ("Mini keg (5 L)", 5000),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS beers (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    maker       TEXT,
    style       TEXT,
    kind        TEXT NOT NULL DEFAULT 'beer',
    abv         REAL,
    ibu         REAL,
    srm         REAL,
    color       TEXT,
    description TEXT,
    logo        TEXT,
    bubbles     INTEGER,
    archived    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kegs (
    id          INTEGER PRIMARY KEY,
    tap_id      INTEGER NOT NULL,
    beer_id     INTEGER NOT NULL REFERENCES beers(id),
    size_ml     REAL NOT NULL,
    poured_ml   REAL NOT NULL DEFAULT 0,
    tapped_at   TEXT NOT NULL,
    kicked_at   TEXT,
    anchor_ml      REAL NOT NULL DEFAULT 0,   -- poured_ml when the level was last known for sure
    sensor_seconds REAL NOT NULL DEFAULT 0,   -- full-open handle seconds since then
    sensor_ok      INTEGER NOT NULL DEFAULT 1, -- 0 if the handle sensor missed any of that time
    ran_dry        INTEGER NOT NULL DEFAULT 0  -- 1 if it came off empty, so all of it was poured
);
CREATE TABLE IF NOT EXISTS taps (
    id          INTEGER PRIMARY KEY,
    keg_id      INTEGER REFERENCES kegs(id)
);
CREATE TABLE IF NOT EXISTS pours (
    id          INTEGER PRIMARY KEY,
    tap_id      INTEGER NOT NULL,
    keg_id      INTEGER,
    ml          REAL NOT NULL,
    started_at  TEXT NOT NULL,
    ended_at    TEXT NOT NULL,
    open_seconds REAL                       -- handle sensor: full-open seconds (NULL for flow meters)
);
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS kegs_beer ON kegs(beer_id);
CREATE TABLE IF NOT EXISTS temp_readings (
    ts          REAL PRIMARY KEY,           -- unix time
    celsius     REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS temp_days (
    day         TEXT PRIMARY KEY,           -- local date, YYYY-MM-DD
    readings    INTEGER NOT NULL DEFAULT 0,
    seconds     REAL NOT NULL DEFAULT 0,    -- how much of the day had readings
    temp_sum    REAL NOT NULL DEFAULT 0,
    temp_min    REAL,
    temp_max    REAL
);
CREATE TABLE IF NOT EXISTS compressor_runs (
    id          INTEGER PRIMARY KEY,
    started     REAL NOT NULL,              -- unix time
    ended       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS compressor_runs_started ON compressor_runs(started);
CREATE TABLE IF NOT EXISTS energy_rates (
    day         TEXT PRIMARY KEY,           -- local date, YYYY-MM-DD
    rate        REAL NOT NULL,              -- USD per kWh (energy charge + fuel adjustment)
    season      TEXT
);
CREATE TABLE IF NOT EXISTS temp_glitches (
    ts          REAL PRIMARY KEY,           -- unix time of the reading
    celsius     REAL,                       -- what the probe said (NULL if it wasn't a number)
    kind        TEXT NOT NULL               -- "range" (impossible value) or "spike" (lone jump)
);
CREATE TABLE IF NOT EXISTS co2_charges (
    id          INTEGER PRIMARY KEY,
    tap_id      INTEGER NOT NULL,
    started     REAL NOT NULL,              -- unix time
    ended       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS co2_charges_started ON co2_charges(started);
CREATE TABLE IF NOT EXISTS level_lessons (
    id            INTEGER PRIMARY KEY,
    tap_id        INTEGER NOT NULL,
    keg_id        INTEGER,
    ts            REAL NOT NULL,            -- unix time
    kind          TEXT NOT NULL,            -- "empty" (kicked), "level" (set by hand) or "measured" (into a cup)
    open_seconds  REAL NOT NULL,            -- full-open handle seconds since the keg's anchor
    estimated_ml  REAL NOT NULL,            -- what the app thought was poured since the anchor
    actual_ml     REAL NOT NULL,            -- what really was
    size_ml       REAL,
    rate_before   REAL NOT NULL,            -- ml per full-open second
    rate_after    REAL NOT NULL,
    used          INTEGER NOT NULL,         -- 0 = not learned from (see note)
    note          TEXT
);
CREATE INDEX IF NOT EXISTS level_lessons_tap ON level_lessons(tap_id, ts);
"""

BEER_FIELDS = ("name", "maker", "style", "kind", "abv", "ibu", "srm", "color", "description", "logo", "bubbles")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def conn(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def init(self, tap_ids: list[int]) -> None:
        with self.conn() as c:
            c.execute("PRAGMA journal_mode = WAL")
            c.executescript(SCHEMA)
            # migrations for databases created by older versions
            cols = {r["name"] for r in c.execute("PRAGMA table_info(beers)")}
            if "logo" not in cols:
                c.execute("ALTER TABLE beers ADD COLUMN logo TEXT")
            if "bubbles" not in cols:  # NULL = decide from the kind (see colors.has_bubbles)
                c.execute("ALTER TABLE beers ADD COLUMN bubbles INTEGER")
            cols = {r["name"] for r in c.execute("PRAGMA table_info(kegs)")}
            if "anchor_ml" not in cols:
                c.execute("ALTER TABLE kegs ADD COLUMN anchor_ml REAL NOT NULL DEFAULT 0")
                c.execute("ALTER TABLE kegs ADD COLUMN sensor_seconds REAL NOT NULL DEFAULT 0")
                c.execute("ALTER TABLE kegs ADD COLUMN sensor_ok INTEGER NOT NULL DEFAULT 1")
                # kegs already on tap were poured before any sensor: nothing to learn from them
                c.execute("UPDATE kegs SET sensor_ok = 0")
            if "ran_dry" not in cols:
                c.execute("ALTER TABLE kegs ADD COLUMN ran_dry INTEGER NOT NULL DEFAULT 0")
            if "open_seconds" not in {r["name"] for r in c.execute("PRAGMA table_info(pours)")}:
                c.execute("ALTER TABLE pours ADD COLUMN open_seconds REAL")
            for tid in tap_ids:
                c.execute("INSERT OR IGNORE INTO taps (id) VALUES (?)", (tid,))

    # ---------- settings (small JSON values, e.g. the display's appearance) ----------
    def get_setting(self, key: str, default=None):
        with self.conn() as c:
            r = c.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    def set_setting(self, key: str, value) -> None:
        with self.conn() as c:
            c.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )

    # ---------- beers ----------
    def list_beers(self, include_archived: bool = False) -> list[dict]:
        sql = """
            SELECT b.*,
                   MAX(k.tapped_at) AS last_tapped_at,
                   COUNT(k.id)      AS times_tapped
            FROM beers b LEFT JOIN kegs k ON k.beer_id = b.id
            {where}
            GROUP BY b.id
            ORDER BY last_tapped_at IS NULL, last_tapped_at DESC, b.name COLLATE NOCASE
        """.format(where="" if include_archived else "WHERE b.archived = 0")
        with self.conn() as c:
            return [dict(r) for r in c.execute(sql)]

    def get_beer(self, beer_id: int) -> dict | None:
        with self.conn() as c:
            r = c.execute("SELECT * FROM beers WHERE id = ?", (beer_id,)).fetchone()
            return dict(r) if r else None

    def find_beers(self, query: str) -> list[dict]:
        """Lookup by id, exact name, or partial name/maker match."""
        q = query.strip()
        if q.isdigit():
            b = self.get_beer(int(q))
            return [b] if b else []
        beers = self.list_beers(include_archived=True)
        exact = [b for b in beers if b["name"].lower() == q.lower()]
        if exact:
            return exact
        ql = q.lower()
        return [b for b in beers if ql in b["name"].lower() or ql in (b["maker"] or "").lower()]

    def add_beer(self, data: dict) -> int:
        fields = {k: data.get(k) for k in BEER_FIELDS}
        if not fields.get("name"):
            raise ValueError("name is required")
        fields["kind"] = fields.get("kind") or "beer"
        ts = now()
        with self.conn() as c:
            cur = c.execute(
                f"INSERT INTO beers ({', '.join(BEER_FIELDS)}, created_at, updated_at) "
                f"VALUES ({', '.join('?' * len(BEER_FIELDS))}, ?, ?)",
                (*fields.values(), ts, ts),
            )
            return cur.lastrowid

    def update_beer(self, beer_id: int, data: dict) -> None:
        fields = {k: v for k, v in data.items() if k in BEER_FIELDS or k == "archived"}
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE beers SET {sets}, updated_at = ? WHERE id = ?", (*fields.values(), now(), beer_id))

    def delete_beer(self, beer_id: int) -> str:
        """Hard-delete if it was never tapped, otherwise archive (keeps keg history intact)."""
        with self.conn() as c:
            used = c.execute("SELECT COUNT(*) FROM kegs WHERE beer_id = ?", (beer_id,)).fetchone()[0]
            if used:
                c.execute("UPDATE beers SET archived = 1, updated_at = ? WHERE id = ?", (now(), beer_id))
                return "archived"
            c.execute("DELETE FROM beers WHERE id = ?", (beer_id,))
            return "deleted"

    # ---------- taps & kegs ----------
    def tap_rows(self) -> list[dict]:
        sql = """
            SELECT t.id AS tap_id, k.id AS keg_id, k.size_ml, k.poured_ml, k.tapped_at,
                   b.id AS beer_id, b.name, b.maker, b.style, b.kind, b.abv, b.ibu, b.srm,
                   b.color, b.description, b.logo, b.bubbles
            FROM taps t
            LEFT JOIN kegs k ON k.id = t.keg_id
            LEFT JOIN beers b ON b.id = k.beer_id
            ORDER BY t.id
        """
        with self.conn() as c:
            return [dict(r) for r in c.execute(sql)]

    def assign(self, tap_id: int, beer_id: int, *, new_keg: bool = True, size_ml: float | None = None,
               old_empty: bool = False) -> int:
        """Put a beer on a tap. new_keg=False just relabels the keg that's already there.
        old_empty: the keg a new one replaces ran dry."""
        with self.conn() as c:
            if not c.execute("SELECT 1 FROM beers WHERE id = ?", (beer_id,)).fetchone():
                raise ValueError(f"No beer with id {beer_id}")
            tap = c.execute("SELECT keg_id FROM taps WHERE id = ?", (tap_id,)).fetchone()
            if tap is None:
                raise ValueError(f"No tap {tap_id}")
            current = tap["keg_id"]
            if current and not new_keg:
                c.execute("UPDATE kegs SET beer_id = ? WHERE id = ?", (beer_id, current))
                if size_ml:
                    c.execute("UPDATE kegs SET size_ml = ? WHERE id = ?", (size_ml, current))
                c.execute("UPDATE beers SET archived = 0 WHERE id = ?", (beer_id,))
                return current
            ts = now()
            if current:
                c.execute("UPDATE kegs SET kicked_at = ?, ran_dry = ? WHERE id = ?", (ts, int(old_empty), current))
            cur = c.execute(
                "INSERT INTO kegs (tap_id, beer_id, size_ml, tapped_at) VALUES (?, ?, ?, ?)",
                (tap_id, beer_id, size_ml or KEG_SIZES["corny"][1], ts),
            )
            c.execute("UPDATE taps SET keg_id = ? WHERE id = ?", (cur.lastrowid, tap_id))
            c.execute("UPDATE beers SET archived = 0 WHERE id = ?", (beer_id,))
            return cur.lastrowid

    def kick(self, tap_id: int) -> None:
        """Mark the keg on this tap as empty and leave the tap dry."""
        with self.conn() as c:
            tap = c.execute("SELECT keg_id FROM taps WHERE id = ?", (tap_id,)).fetchone()
            if tap and tap["keg_id"]:
                c.execute("UPDATE kegs SET kicked_at = ?, ran_dry = 1 WHERE id = ?", (now(), tap["keg_id"]))
            c.execute("UPDATE taps SET keg_id = NULL WHERE id = ?", (tap_id,))

    def beer_poured_ml(self) -> float:
        """Beer poured from every keg there's ever been (the console's odometer). Beer only: no wine,
        cider and so on. A keg that ran dry counts in full, whatever the estimate said."""
        with self.conn() as c:
            return c.execute(
                "SELECT COALESCE(SUM(CASE WHEN k.ran_dry THEN k.size_ml ELSE MIN(k.poured_ml, k.size_ml) END), 0) "
                "FROM kegs k JOIN beers b ON b.id = k.beer_id WHERE b.kind = 'beer'").fetchone()[0]

    def set_level(self, tap_id: int, remaining_ml: float) -> None:
        """Set by hand: the level is now known, so it's also the keg's new anchor."""
        with self.conn() as c:
            c.execute(
                "UPDATE kegs SET poured_ml = MAX(0, size_ml - ?), anchor_ml = MAX(0, size_ml - ?), sensor_seconds = 0 "
                "WHERE id = (SELECT keg_id FROM taps WHERE id = ?)",
                (remaining_ml, remaining_ml, tap_id),
            )

    def current_keg(self, tap_id: int) -> dict | None:
        with self.conn() as c:
            r = c.execute("SELECT k.* FROM taps t JOIN kegs k ON k.id = t.keg_id WHERE t.id = ?", (tap_id,)).fetchone()
            return dict(r) if r else None

    # ---------- handle sensor hooks (hardware/handle.py) ----------
    def add_sensor_pour(self, tap_id: int, ml: float, open_seconds: float) -> None:
        with self.conn() as c:
            c.execute(
                "UPDATE kegs SET poured_ml = poured_ml + ?, sensor_seconds = sensor_seconds + ? "
                "WHERE id = (SELECT keg_id FROM taps WHERE id = ?)",
                (ml, open_seconds, tap_id),
            )

    def adjust_poured(self, tap_id: int, delta_ml: float) -> None:
        """Correct the keg on this tap by a known amount (e.g. a measured pour counted at the old rate)."""
        with self.conn() as c:
            c.execute("UPDATE kegs SET poured_ml = MAX(0, poured_ml + ?) WHERE id = (SELECT keg_id FROM taps WHERE id = ?)",
                      (delta_ml, tap_id))

    def recount_keg(self, keg_id: int, poured_ml: float, ml_per_second: float) -> None:
        """The pour rate changed: set the keg to a recounted amount, and put each logged handle pour
        at the new rate too (its full-open seconds × the rate)."""
        with self.conn() as c:
            c.execute("UPDATE kegs SET poured_ml = MAX(0, ?) WHERE id = ?", (poured_ml, keg_id))
            c.execute("UPDATE pours SET ml = open_seconds * ? WHERE keg_id = ? AND open_seconds IS NOT NULL",
                      (ml_per_second, keg_id))

    def anchor_keg(self, tap_id: int, sensor_ok: bool) -> None:
        """Take the keg's current level as known (e.g. right after calibrating the sensor)."""
        with self.conn() as c:
            c.execute(
                "UPDATE kegs SET anchor_ml = poured_ml, sensor_seconds = 0, sensor_ok = ? "
                "WHERE id = (SELECT keg_id FROM taps WHERE id = ?)",
                (int(sensor_ok), tap_id),
            )

    def mark_keg_unsure(self, keg_id: int) -> None:
        """The handle sensor wasn't working for some of this keg, so its pours can't be learned from."""
        with self.conn() as c:
            c.execute("UPDATE kegs SET sensor_ok = 0 WHERE id = ?", (keg_id,))

    def add_lesson(self, row: dict) -> None:
        keys = ("tap_id", "keg_id", "ts", "kind", "open_seconds", "estimated_ml", "actual_ml", "size_ml",
                "rate_before", "rate_after", "used", "note")
        with self.conn() as c:
            c.execute(f"INSERT INTO level_lessons ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})",
                      tuple(row.get(k) for k in keys))

    def lessons(self, tap_id: int, limit: int = 10) -> list[dict]:
        with self.conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM level_lessons WHERE tap_id = ? ORDER BY ts DESC LIMIT ?", (tap_id, limit))]

    # ---------- flow meter hooks ----------
    def add_poured(self, tap_id: int, ml: float) -> None:
        with self.conn() as c:
            c.execute(
                "UPDATE kegs SET poured_ml = poured_ml + ? WHERE id = (SELECT keg_id FROM taps WHERE id = ?)",
                (ml, tap_id),
            )

    def log_pour(self, tap_id: int, ml: float, started_at: str, ended_at: str, open_seconds: float | None = None) -> None:
        with self.conn() as c:
            c.execute(
                "INSERT INTO pours (tap_id, keg_id, ml, started_at, ended_at, open_seconds) "
                "VALUES (?, (SELECT keg_id FROM taps WHERE id = ?), ?, ?, ?, ?)",
                (tap_id, tap_id, ml, started_at, ended_at, open_seconds),
            )

    # ---------- kegerator climate (see climate.py) ----------
    def add_temp_readings(self, rows: list[tuple[float, float]], poll_seconds: float) -> None:
        """Store readings and fold them into the per-day summary (local dates)."""
        days: dict[str, list[float]] = {}
        for ts, c in rows:
            days.setdefault(datetime.fromtimestamp(ts).strftime("%Y-%m-%d"), []).append(c)
        with self.conn() as c:
            c.executemany("INSERT OR REPLACE INTO temp_readings (ts, celsius) VALUES (?, ?)", rows)
            for day, temps in days.items():
                c.execute(
                    "INSERT INTO temp_days (day, readings, seconds, temp_sum, temp_min, temp_max) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(day) DO UPDATE SET "
                    "readings = readings + excluded.readings, seconds = seconds + excluded.seconds, "
                    "temp_sum = temp_sum + excluded.temp_sum, "
                    "temp_min = MIN(COALESCE(temp_min, excluded.temp_min), excluded.temp_min), "
                    "temp_max = MAX(COALESCE(temp_max, excluded.temp_max), excluded.temp_max)",
                    (day, len(temps), len(temps) * poll_seconds, sum(temps), min(temps), max(temps)),
                )

    def temp_readings_since(self, since: float) -> list[tuple[float, float]]:
        with self.conn() as c:
            return [(r["ts"], r["celsius"]) for r in
                    c.execute("SELECT ts, celsius FROM temp_readings WHERE ts > ? ORDER BY ts", (since,))]

    def remove_temp_readings(self, bad: list[tuple[float, float]], poll_seconds: float, plausible: tuple[float, float]) -> None:
        """Delete glitched readings and take them back out of their days' summaries."""
        lo, hi = plausible
        days: dict[str, list[float]] = {}
        for ts, c in bad:
            days.setdefault(datetime.fromtimestamp(ts).strftime("%Y-%m-%d"), []).append(c)
        with self.conn() as c:
            c.executemany("DELETE FROM temp_readings WHERE ts = ?", [(ts,) for ts, _ in bad])
            for day, temps in days.items():
                row = c.execute("SELECT temp_min, temp_max FROM temp_days WHERE day = ?", (day,)).fetchone()
                if not row:
                    continue
                start = datetime.strptime(day, "%Y-%m-%d")
                left = c.execute(
                    "SELECT MIN(celsius) AS lo, MAX(celsius) AS hi FROM temp_readings WHERE ts >= ? AND ts < ?",
                    (start.timestamp(), (start + timedelta(days=1)).timestamp())).fetchone()
                # keep the day's low/high unless it was one of the glitches (or is impossible anyway)
                tmin, tmax = row["temp_min"], row["temp_max"]
                if tmin is None or tmin in temps or not lo <= tmin <= hi:
                    tmin = left["lo"]
                if tmax is None or tmax in temps or not lo <= tmax <= hi:
                    tmax = left["hi"]
                c.execute(
                    "UPDATE temp_days SET readings = MAX(0, readings - ?), seconds = MAX(0, seconds - ?), "
                    "temp_sum = temp_sum - ?, temp_min = ?, temp_max = ? WHERE day = ?",
                    (len(temps), len(temps) * poll_seconds, sum(temps), tmin, tmax, day))

    def prune_temp_readings(self, before: float) -> None:
        with self.conn() as c:
            c.execute("DELETE FROM temp_readings WHERE ts < ?", (before,))

    def temp_buckets(self, start: float, end: float, bucket: float) -> list[tuple[int, float, float, float]]:
        """Readings per time bucket: [(bucket number from start, average, lowest, highest)] in °C."""
        with self.conn() as c:
            return [(int(r["b"]), r["c"], r["lo"], r["hi"]) for r in c.execute(
                "SELECT CAST((ts - ?) / ? AS INTEGER) AS b, AVG(celsius) AS c, MIN(celsius) AS lo, MAX(celsius) AS hi "
                "FROM temp_readings WHERE ts >= ? AND ts < ? GROUP BY b ORDER BY b", (start, bucket, start, end))]

    def temp_summary(self, start: float, end: float, max_gap: float = 60) -> dict:
        """Count, average, low and high, plus `covered`: seconds with readings, from the gaps
        between them (any gap over max_gap counts as no data), so it doesn't depend on how often
        the probe was being read at the time."""
        with self.conn() as c:
            r = c.execute(
                "SELECT COUNT(*) AS n, AVG(celsius) AS avg, MIN(celsius) AS lo, MAX(celsius) AS hi, "
                "COALESCE(SUM(CASE WHEN gap <= ? THEN gap ELSE 0 END), 0) AS covered FROM ("
                "  SELECT celsius, ts - LAG(ts) OVER (ORDER BY ts) AS gap FROM temp_readings WHERE ts >= ? AND ts < ?)",
                (max_gap, start, end)).fetchone()
        return dict(r)

    def temp_days_between(self, first_day: str, last_day: str) -> list[dict]:
        with self.conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM temp_days WHERE day >= ? AND day <= ? ORDER BY day", (first_day, last_day))]

    def climate_years(self) -> list[int]:
        with self.conn() as c:
            return [int(r["y"]) for r in c.execute(
                "SELECT DISTINCT substr(day, 1, 4) AS y FROM temp_days ORDER BY y")]

    def add_compressor_run(self, started: float, ended: float) -> None:
        with self.conn() as c:
            c.execute("INSERT INTO compressor_runs (started, ended) VALUES (?, ?)", (started, ended))

    def last_compressor_run_end(self) -> float | None:
        with self.conn() as c:
            r = c.execute("SELECT MAX(ended) AS e FROM compressor_runs").fetchone()
        return r["e"]

    def compressor_runs_between(self, start: float, end: float) -> list[tuple[float, float]]:
        """Runs that overlap [start, end), not clipped."""
        with self.conn() as c:
            return [(r["started"], r["ended"]) for r in c.execute(
                "SELECT started, ended FROM compressor_runs WHERE ended > ? AND started < ? ORDER BY started",
                (start, end))]

    # ---------- glitched probe readings and CO2 charges (the History screen's "Removed" overlay) ----------
    def add_temp_glitches(self, rows: list[tuple[float, float | None, str]]) -> None:
        with self.conn() as c:
            c.executemany("INSERT OR IGNORE INTO temp_glitches (ts, celsius, kind) VALUES (?, ?, ?)", rows)

    def temp_glitches(self, start: float = 0, end: float = float("inf"), limit: int = -1) -> list[dict]:
        """Newest first."""
        with self.conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT ts, celsius, kind FROM temp_glitches WHERE ts >= ? AND ts < ? ORDER BY ts DESC LIMIT ?",
                (start, end, limit))]

    def count_temp_glitches(self) -> int:
        with self.conn() as c:
            return c.execute("SELECT COUNT(*) FROM temp_glitches").fetchone()[0]

    def add_co2_charge(self, tap_id: int, started: float, ended: float) -> None:
        with self.conn() as c:
            c.execute("INSERT INTO co2_charges (tap_id, started, ended) VALUES (?, ?, ?)", (tap_id, started, ended))

    def co2_charges_between(self, start: float, end: float) -> list[dict]:
        """Charges that overlap [start, end)."""
        with self.conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT tap_id, started, ended FROM co2_charges WHERE ended > ? AND started < ? ORDER BY started",
                (start, end))]

    # ---------- electricity prices (see rates.py) ----------
    def record_rate(self, day: str, rate: float, season: str | None) -> None:
        with self.conn() as c:
            c.execute("INSERT INTO energy_rates (day, rate, season) VALUES (?, ?, ?) "
                      "ON CONFLICT(day) DO UPDATE SET rate = excluded.rate, season = excluded.season",
                      (day, rate, season))

    def rates_by_day(self) -> dict[str, float]:
        with self.conn() as c:
            return {r["day"]: r["rate"] for r in c.execute("SELECT day, rate FROM energy_rates")}
