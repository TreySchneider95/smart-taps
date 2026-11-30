"""Electricity price for costing the kegerator's energy use.

It comes from the OPPD rate service (a separate app running on the same Pi; see its README).
Its `rate_per_kwh` is the energy charge plus fuel adjustment for today's season, without the
fixed monthly service charge or taxes, which the kegerator doesn't change.

Every refresh records the rate in effect that day, so each day's energy is priced at the rate
that applied on that day, through season switches and rate changes. Days without a recorded
rate (from before this was set up, or while the service was down) are priced at the summer or
winter rate from the latest response, depending on the season, and counted as estimates.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from datetime import date, datetime

from .db import Database

log = logging.getLogger(__name__)
SETTING = "electricity_rates"   # the last good response, kept so a restart doesn't lose it


def _in_period(d: date, p: dict) -> bool:
    start, end, md = (p["start_month"], p["start_day"]), (p["end_month"], p["end_day"]), (d.month, d.day)
    return start <= md <= end if start <= end else (md >= start or md <= end)   # winter wraps the new year


class RateService:
    def __init__(self, db: Database, url: str, refresh_seconds: float = 3600):
        self.db = db
        self.url = url
        self.refresh_seconds = refresh_seconds
        self.latest: dict | None = db.get_setting(SETTING)
        self.checked_at: float | None = None
        self.error: str | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, name="rates", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.fetch()
            self._stop.wait(self.refresh_seconds)

    def fetch(self) -> None:
        try:
            with urllib.request.urlopen(self.url, timeout=5) as r:
                data = json.load(r)
            rate = float(data["rate_per_kwh"])
            if not 0 < rate < 1:
                raise ValueError(f"implausible rate {rate} $/kWh")
        except Exception as e:
            if self.error is None:   # log when it breaks, not every hour after
                log.warning("couldn't get the electricity rate from %s: %s", self.url, e)
            self.error = str(e) or type(e).__name__
            return
        if self.error is not None:
            log.info("electricity rate service is reachable again")
        self.error = None
        self.checked_at = time.time()
        if not self.latest or self.latest.get("rate_per_kwh") != data.get("rate_per_kwh"):
            log.info("electricity rate: $%.5f/kWh (%s)", rate, data.get("season"))
        self.latest = data
        self.db.set_setting(SETTING, data)
        self.db.record_rate(datetime.now().strftime("%Y-%m-%d"), rate, data.get("season"))

    def pricer(self):
        """A function day ('YYYY-MM-DD') -> (USD per kWh, recorded that day?) or None if unknown."""
        recorded = self.db.rates_by_day()
        latest = self.latest

        def price(day: str) -> tuple[float, bool] | None:
            if day in recorded:
                return recorded[day], True
            if not latest:
                return None
            try:
                summer = _in_period(date.fromisoformat(day), latest["summer_period"])
                return float(latest["summer_rate_per_kwh" if summer else "winter_rate_per_kwh"]), False
            except (KeyError, TypeError, ValueError):
                return float(latest["rate_per_kwh"]), False
        return price

    def status(self) -> dict:
        """For the History screen's footer."""
        d = self.latest or {}
        return {
            "rate_per_kwh": d.get("rate_per_kwh"),
            "season": d.get("season"),
            "provider": d.get("provider"),
            "rate_plan": d.get("rate_plan"),
            "last_updated": d.get("last_updated"),        # when the service last scraped its source
            "checked_at": self.checked_at,                # when we last heard from the service
            "stale": bool(d.get("stale")) or self.error is not None,
            "error": self.error,
        }
