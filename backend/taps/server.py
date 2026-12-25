"""Web server: serves the kiosk display + console and a small JSON API."""
from __future__ import annotations

import base64
import binascii
import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import climate as climate_mod
from . import config as config_mod
from . import logos
from .colors import KIND_DEFAULTS, KINDS, SRM_HEX, STILL_KINDS, WINE_COLORS, color_label, display_color, has_bubbles
from .db import KEG_SIZES, Database
from .hardware import Hardware
from .hardware.header import wiring_report
from .rates import RateService

log = logging.getLogger("taps")
# In Docker, nginx (the frontend container) serves the UI and this is API-only.
# Running locally without Docker, the API serves ../frontend itself.
FRONTEND = Path(os.environ.get("TAPS_FRONTEND_DIR", Path(__file__).resolve().parents[2] / "frontend"))


ML_PER_BEER = 16 * 29.5735   # the odometer counts a 16 oz pour as a beer


class AssignBody(BaseModel):
    beer_id: int
    new_keg: bool = True
    keg: str | None = None   # key from KEG_SIZES
    size_ml: float | None = None
    old_empty: bool = True   # a new keg replacing one: did the old one run dry? (for the odometer; handle sensors learn from it)


class BoostBody(BaseModel):
    seconds: float | None = None   # omitted = the tap's saved charge time


class ChargeTimeBody(BaseModel):
    seconds: float


CHARGE_MIN_SECONDS = 1.0
CHARGE_CHOICES = [1, 2, 3, 5, 7, 10, 15, 20]   # offered in the console, up to the tap's co2_max_seconds


class AutoCo2Body(BaseModel):
    on: bool


class PinBody(BaseModel):
    pin: str


class LevelBody(BaseModel):
    percent: float


class BubblesBody(BaseModel):
    on: bool


class BeerBody(BaseModel):
    """A beer (or wine, cider…) as the console's form sends it. Blank text fields are stored as empty."""
    name: str | None = Field(None, max_length=80)
    kind: str = "beer"
    maker: str | None = Field(None, max_length=80)
    style: str | None = Field(None, max_length=80)
    abv: float | None = Field(None, ge=0, le=100)
    ibu: float | None = Field(None, ge=0, le=300)
    srm: float | None = Field(None, ge=1, le=40)      # beer color (wins over color)
    color: str | None = None                          # "#rrggbb", or a word: red, white, rose, orange, sparkling
    description: str | None = Field(None, max_length=600)
    bubbles: bool | None = None                       # None = go by the kind

    @field_validator("name", "maker", "style", "description", "color", mode="before")
    @classmethod
    def blank_is_none(cls, v):
        return (v.strip() or None) if isinstance(v, str) else v

    @field_validator("name")
    @classmethod
    def has_name(cls, v):
        if not v:
            raise ValueError("It needs a name")
        return v

    @field_validator("kind")
    @classmethod
    def known_kind(cls, v: str) -> str:
        v = (v or "beer").strip().lower()
        if v not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        return v

    @field_validator("color")
    @classmethod
    def known_color(cls, v):
        if v is None:
            return v
        v = v.lower()
        if v in WINE_COLORS or re.fullmatch(r"#[0-9a-f]{6}", v):
            return v
        raise ValueError("color must be #rrggbb or one of red, white, rose, orange, sparkling")

    def row(self) -> dict:
        d = self.model_dump()
        if d["srm"] is not None:
            d["color"] = None
        d["bubbles"] = None if d["bubbles"] is None else int(d["bubbles"])
        return d


class LogoBody(BaseModel):
    """Set a beer's logo from an uploaded image (base64) or a web address, or clear it."""
    data: str | None = None        # base64 image bytes (a data: URL is fine too)
    filename: str | None = None    # to tell the image type
    url: str | None = None
    clear: bool = False


class CalibrateBody(BaseModel):
    step: Literal["closed", "open"]


class AddressBody(BaseModel):
    address: int | None = None   # None / 0 = no sensor on this tap


class DryBody(BaseModel):
    on: bool


class MeasureBody(BaseModel):
    action: Literal["start", "cancel", "finish"]
    ml: float | None = None   # finish: what's really in the cup


class HandleBody(BaseModel):
    open: float = Field(ge=0, le=1)


THEMES = ("olive", "plum", "charcoal")
# Scenes are drawn by frontend/static/js/scenery.js; add new ones here too.
SCENES = ("off", "auto", "spring", "summer", "fall", "winter", "gameday", "volleyball", "traitors", "golden")
SURPRISES = ("calm", "lively", "party")
FIZZ = ("few", "some", "lots")
DEFAULT_APPEARANCE = {"theme": "olive", "warmth": 0, "scene": "auto", "surprises": "lively", "fizz": "some"}


class AppearanceBody(BaseModel):
    theme: Literal["olive", "plum", "charcoal"]                       # background color
    warmth: int = Field(0, ge=-5, le=5)                               # -5 coolest .. +5 warmest
    scene: str = "auto"                                               # one of SCENES; auto = season by the date
    surprises: Literal["calm", "lively", "party"] = "lively"          # how often critters show up
    fizz: Literal["few", "some", "lots"] = "some"                     # how many bubbles rise in the kegs

    @field_validator("scene")
    @classmethod
    def known_scene(cls, v: str) -> str:
        if v not in SCENES:
            raise ValueError(f"unknown scene {v!r}")
        return v


def logo_url(name: str | None) -> str | None:
    return f"/api/logos/{name}" if name else None


def create_app(cfg: config_mod.Config | None = None) -> FastAPI:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = cfg or config_mod.load()
    db = Database(cfg.db_path)
    db.init([t.id for t in cfg.taps])
    hw = Hardware(cfg, db)
    rates = RateService(db, cfg.rates_url, cfg.rates_refresh_minutes * 60) if cfg.rates_url else None
    boot_id = uuid.uuid4().hex[:8]

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        hw.start()
        if rates:
            rates.start()
        log.info("smart-taps up (mock=%s) with %d taps", cfg.mock, len(cfg.taps))
        yield
        if rates:
            rates.stop()
        hw.stop()

    app = FastAPI(title="Smart Taps", lifespan=lifespan)

    def require_pin(x_admin_pin: str | None = Header(default=None)):
        if cfg.admin_pin and x_admin_pin != cfg.admin_pin:
            raise HTTPException(401, "PIN required")

    def keg_size(body: AssignBody) -> float:
        if body.size_ml:
            return body.size_ml
        key = body.keg or cfg.default_keg
        return KEG_SIZES.get(key, KEG_SIZES["corny"])[1]

    def temperature_state() -> dict | None:
        t = hw.temperature
        if not t:
            return None
        unit = cfg.temperature_unit
        value = None
        status = "unknown"
        if t.celsius is not None:
            value = t.celsius * 9 / 5 + 32 if unit == "F" else t.celsius
            stale = t.updated_at and time.time() - t.updated_at > max(60, t.poll_seconds * 6)
            if stale:
                status = "stale"
            elif value > cfg.temp_target_high:
                status = "warm"
            elif value < cfg.temp_target_low:
                status = "cold"
            else:
                status = "ok"
        elif t.error:
            status = "error"
        return {
            "value": None if value is None else round(value, 1),
            "unit": unit,
            "status": status,
            "target_low": cfg.temp_target_low,
            "target_high": cfg.temp_target_high,
            "error": t.error,
        }

    def appearance() -> dict:
        a = db.get_setting("appearance") or {}
        def pick(key, allowed):
            return a.get(key) if a.get(key) in allowed else DEFAULT_APPEARANCE[key]

        try:
            warmth = max(-5, min(5, int(a.get("warmth", 0))))
        except (TypeError, ValueError):
            warmth = 0
        return {"theme": pick("theme", THEMES), "warmth": warmth,
                "scene": pick("scene", SCENES), "surprises": pick("surprises", SURPRISES),
                "fizz": pick("fizz", FIZZ)}

    def charge_seconds(tc) -> float:
        """How long one charge opens the gas: set in the console, else config.toml; never past the cap."""
        saved = (db.get_setting("co2_charge_seconds") or {}).get(str(tc.id))
        secs = float(saved if saved is not None else tc.co2_charge_seconds)
        return max(CHARGE_MIN_SECONDS, min(secs, tc.co2_max_seconds))

    def charge_choices(tc) -> list[float]:
        opts = {c for c in CHARGE_CHOICES if c <= tc.co2_max_seconds} | {tc.co2_max_seconds, charge_seconds(tc)}
        return sorted(int(c) if float(c).is_integer() else c for c in opts)

    def tap_state() -> list[dict]:
        rows = {r["tap_id"]: r for r in db.tap_rows()}
        out = []
        for tc in cfg.taps:
            r = rows.get(tc.id, {})
            meter = hw.meters.get(tc.id)
            relay = hw.relays.get(tc.id)
            handle = tc.id in hw.handles.trackers
            beer = keg = None
            if r.get("beer_id"):
                beer = {
                    "id": r["beer_id"], "name": r["name"], "maker": r["maker"], "style": r["style"],
                    "kind": r["kind"], "abv": r["abv"], "ibu": r["ibu"], "srm": r["srm"],
                    "description": r["description"],
                    "color_hex": display_color(r["kind"], r["srm"], r["color"]),
                    "color_label": color_label(r["kind"], r["srm"], r["color"]),
                    "logo_url": logo_url(r["logo"]),
                    "bubbles": has_bubbles(r["kind"], r["color"], r["bubbles"]),
                }
            if r.get("keg_id"):
                remaining = max(0.0, r["size_ml"] - r["poured_ml"])
                keg = {
                    "id": r["keg_id"], "size_ml": r["size_ml"], "poured_ml": round(r["poured_ml"], 1),
                    "remaining_ml": round(remaining, 1),
                    "remaining_pct": round(remaining / r["size_ml"], 4) if r["size_ml"] else None,
                    "tapped_at": r["tapped_at"],
                }
            out.append({
                "id": tc.id,
                "beer": beer,
                "keg": keg,
                # how the level is tracked: "handle" (sensor working), "flow" (meter), or None (set by hand)
                "tracked": "handle" if tc.handle_counts and hw.handles.ok(tc.id) else "flow" if meter else None,
                "pouring": bool(meter and meter.pouring) or hw.handles.pouring(tc.id),
                # the pour going on right now, so far (None when not pouring)
                "pour_ml": round(meter.pour_ml, 1) if meter and meter.pouring else hw.handles.pour_ml(tc.id),
                "sensor": None if not handle else {
                    "status": hw.handles.trackers[tc.id].status(hw.handles.present(tc.id), hw.handles.errors.get(tc.id)),
                    "openness": hw.handles.trackers[tc.id].openness,
                },
                "co2": None if not relay else {
                    "active": relay.active,
                    "charge_seconds": charge_seconds(tc),
                    "max_seconds": tc.co2_max_seconds,
                    "choices": charge_choices(tc),
                    # gas follows the handle (None = this tap has no handle sensor to follow)
                    "auto": None if not hw.auto_co2.available(tc.id) else {
                        "on": tc.id in hw.auto_co2.on,
                        "working": hw.handles.ok(tc.id),
                        "max_seconds": tc.co2_auto_max_seconds,
                    },
                },
            })
        return out

    # ---------------- read API ----------------
    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    # ---------------- kegerator climate (temperature history + compressor energy) ----------------
    def to_unit(c: float | None) -> float | None:
        if c is None:
            return None
        return round(c * 9 / 5 + 32 if cfg.temperature_unit == "F" else c, 2)

    def climate_meta() -> dict:
        return {"unit": cfg.temperature_unit, "watts": cfg.compressor_watts,
                "target_low": cfg.temp_target_low, "target_high": cfg.temp_target_high,
                "electricity": rates.status() if rates else None}

    @app.get("/api/climate")
    def climate_history(range: Literal["hour", "4h", "6h", "day", "week"] = "day"):
        if not hw.climate:
            raise HTTPException(404, "No temperature probe is set up")
        h = climate_mod.history(db, hw.climate, range, cfg.compressor_watts, rates.pricer() if rates else None)
        h["points"] = [[t, to_unit(avg), to_unit(lo), to_unit(hi), on] for t, avg, lo, hi, on in h["points"]]
        for k in ("avg", "min", "max"):
            h["summary"][k] = to_unit(h["summary"][k])
        h["glitches"] = glitch_rows(climate_mod.glitches(db, h["start"], h["end"]))
        h["glitch_total"] = db.count_temp_glitches()
        return {**h, **climate_meta()}

    def glitch_rows(rows: list[dict]) -> list[dict]:
        return [{"t": g["ts"], "value": to_unit(g["celsius"]), "kind": g["kind"], "co2": g["co2"]} for g in rows]

    @app.get("/api/climate/glitches")
    def climate_glitches(limit: int = 200):
        """Probe readings thrown away as impossible, newest first, with any CO2 charge close by."""
        if not hw.climate:
            raise HTTPException(404, "No temperature probe is set up")
        return {"glitches": glitch_rows(climate_mod.glitches(db, limit=max(1, min(limit, 1000)))),
                "total": db.count_temp_glitches(), "co2_since": db.get_setting("co2_log_since"),
                "co2_taps": len(hw.relays), **climate_meta()}

    @app.get("/api/climate/months")
    def climate_months(year: int | None = None):
        if not hw.climate:
            raise HTTPException(404, "No temperature probe is set up")
        r = climate_mod.months(db, hw.climate, year or datetime.now().year, cfg.compressor_watts,
                               rates.pricer() if rates else None)
        for m in r["months"]:
            for k in ("avg", "min", "max"):
                m[k] = to_unit(m[k])
        return {**r, **climate_meta()}

    @app.get("/api/wiring")
    def wiring():
        return wiring_report(cfg, hw.gpio_mode)

    @app.get("/api/meta")
    def meta():
        return {
            "bar": {"name": cfg.bar_name, "tagline": cfg.bar_tagline},
            "volume_unit": cfg.volume_unit,
            "pin_required": bool(cfg.admin_pin),
            "pin_length": len(cfg.admin_pin),
            "kegs": [{"key": k, "label": v[0], "ml": v[1]} for k, v in KEG_SIZES.items()],
            "default_keg": cfg.default_keg,
            "ssh_target": cfg.ssh_target,
            "mock": cfg.mock,
            "appearance": appearance(),
            # for the beer form's live preview (same rules as colors.py)
            "drinks": {
                "kinds": KINDS, "kind_colors": KIND_DEFAULTS, "still_kinds": sorted(STILL_KINDS),
                "named_colors": {k: v for k, v in WINE_COLORS.items() if k != "rosé"}, "srm_hex": SRM_HEX,
            },
        }

    @app.get("/api/state")
    def state():
        return {"boot_id": boot_id, "temperature": temperature_state(), "taps": tap_state(), "appearance": appearance(),
                "beers_drunk": round(db.beer_poured_ml() / ML_PER_BEER, 3)}

    @app.get("/api/flow")
    def flow():
        """Raw pulse counters since startup — used by `taps calibrate`."""
        return {str(k): m.total_pulses for k, m in hw.meters.items()}

    def beer_out(b: dict, on_tap: dict[int, int]) -> dict:
        b["color_hex"] = display_color(b["kind"], b["srm"], b["color"])
        b["logo_url"] = logo_url(b["logo"])
        b["bubbles_setting"] = b["bubbles"]                 # None = by the kind; the form shows "Auto"
        b["bubbles"] = has_bubbles(b["kind"], b["color"], b["bubbles"])
        b["on_tap"] = on_tap.get(b["id"])
        return b

    def taps_by_beer() -> dict[int, int]:
        return {r["beer_id"]: r["tap_id"] for r in db.tap_rows() if r["beer_id"]}

    def known_beer(beer_id: int) -> dict:
        b = db.get_beer(beer_id)
        if not b:
            raise HTTPException(404, "No such beer")
        return b

    @app.get("/api/beers")
    def beers(all: bool = False):
        """The beer library (archived ones too with ?all=true)."""
        on_tap = taps_by_beer()
        return [beer_out(b, on_tap) for b in db.list_beers(include_archived=all)]

    @app.get("/api/logos/{name}")
    def logo(name: str):
        path = (config_mod.data_dir() / "logos" / name).resolve()
        if path.parent != (config_mod.data_dir() / "logos").resolve() or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "public, max-age=86400"})

    # ---------------- console API (PIN-protected if a PIN is set) ----------------
    @app.post("/api/unlock")
    def unlock(body: PinBody):
        if cfg.admin_pin and body.pin != cfg.admin_pin:
            raise HTTPException(401, "Wrong PIN")
        return {"ok": True}

    @app.post("/api/taps/{tap_id}/assign", dependencies=[Depends(require_pin)])
    def assign(tap_id: int, body: AssignBody):
        if body.new_keg and body.old_empty:
            hw.handles.learn(tap_id, "empty")   # the keg coming off ran dry
        try:
            keg_id = db.assign(tap_id, body.beer_id, new_keg=body.new_keg, size_ml=keg_size(body),
                               old_empty=body.old_empty)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "keg_id": keg_id}

    @app.post("/api/taps/{tap_id}/kick", dependencies=[Depends(require_pin)])
    def kick(tap_id: int):
        hw.handles.learn(tap_id, "empty")
        db.kick(tap_id)
        return {"ok": True}

    @app.post("/api/taps/{tap_id}/level", dependencies=[Depends(require_pin)])
    def level(tap_id: int, body: LevelBody):
        rows = {r["tap_id"]: r for r in db.tap_rows()}
        r = rows.get(tap_id)
        if not r or not r["keg_id"]:
            raise HTTPException(400, "No keg on this tap")
        remaining = r["size_ml"] * max(0.0, min(100.0, body.percent)) / 100
        lesson = hw.handles.learn(tap_id, "level", r["size_ml"] - remaining)
        db.set_level(tap_id, remaining)
        hw.handles.after_level_set(tap_id)
        return {"ok": True, "learned": bool(lesson and lesson["used"])}

    @app.post("/api/beers", dependencies=[Depends(require_pin)])
    def add_beer(body: BeerBody):
        beer_id = db.add_beer(body.row())
        return beer_out(db.get_beer(beer_id), taps_by_beer())

    @app.post("/api/beers/{beer_id}", dependencies=[Depends(require_pin)])
    def edit_beer(beer_id: int, body: BeerBody):
        known_beer(beer_id)
        db.update_beer(beer_id, body.row())
        return beer_out(db.get_beer(beer_id), taps_by_beer())

    @app.post("/api/beers/{beer_id}/delete", dependencies=[Depends(require_pin)])
    def delete_beer(beer_id: int):
        """Deleted if it was never on tap; otherwise archived (hidden, history kept, can be restored)."""
        b = known_beer(beer_id)
        tap_id = taps_by_beer().get(beer_id)
        if tap_id:
            raise HTTPException(400, f"{b['name']} is on tap {tap_id} right now. Change that tap first.")
        result = db.delete_beer(beer_id)
        if result == "deleted":
            logos.remove_file(b.get("logo"))   # an archived beer keeps its logo for when it's restored
        return {"ok": True, "result": result}

    @app.post("/api/beers/{beer_id}/restore", dependencies=[Depends(require_pin)])
    def restore_beer(beer_id: int):
        known_beer(beer_id)
        db.update_beer(beer_id, {"archived": 0})
        return beer_out(db.get_beer(beer_id), taps_by_beer())

    @app.post("/api/beers/{beer_id}/logo", dependencies=[Depends(require_pin)])
    def beer_logo(beer_id: int, body: LogoBody):
        b = known_beer(beer_id)
        try:
            if body.clear:
                logos.clear(db, b)
            elif body.url:
                logos.save(db, b, *logos.download(body.url.strip()))
            elif body.data:
                raw = body.data.split(",", 1)[1] if body.data.startswith("data:") else body.data
                if len(raw) > logos.MAX_LOGO_BYTES * 4 // 3 + 8:
                    raise ValueError("That image is over 5 MB; use something smaller.")
                try:
                    data = base64.b64decode(raw, validate=True)
                except (binascii.Error, ValueError):
                    raise ValueError("That upload didn't come through right; try again.")
                logos.save(db, b, data, logos.ext_of(body.filename or ""))
            else:
                raise ValueError("Pick an image or give a web address")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return beer_out(db.get_beer(beer_id), taps_by_beer())

    @app.post("/api/beers/{beer_id}/bubbles", dependencies=[Depends(require_pin)])
    def bubbles(beer_id: int, body: BubblesBody):
        if not db.get_beer(beer_id):
            raise HTTPException(404, "No such beer")
        db.update_beer(beer_id, {"bubbles": int(body.on)})
        return {"ok": True}

    @app.post("/api/settings/appearance", dependencies=[Depends(require_pin)])
    def set_appearance(body: AppearanceBody):
        db.set_setting("appearance", body.model_dump())
        return {"ok": True, "appearance": appearance()}

    # Not PIN-protected: the Charge CO2 button lives on the main screen for whoever is pouring wine.
    # Safety comes from the relay itself (fixed pulse, hard cap, cooldown).
    @app.post("/api/taps/{tap_id}/co2")
    def co2(tap_id: int, body: BoostBody):
        relay = hw.relays.get(tap_id)
        tc = cfg.tap(tap_id)
        if not relay or not tc:
            raise HTTPException(404, "No CO2 relay on this tap")
        try:
            secs = relay.boost(body.seconds if body.seconds is not None else charge_seconds(tc))
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        return {"ok": True, "seconds": secs}

    @app.post("/api/taps/{tap_id}/co2/seconds", dependencies=[Depends(require_pin)])
    def set_charge_time(tap_id: int, body: ChargeTimeBody):
        tc = cfg.tap(tap_id)
        if not tc or tap_id not in hw.relays:
            raise HTTPException(404, "No CO2 relay on this tap")
        if not CHARGE_MIN_SECONDS <= body.seconds <= tc.co2_max_seconds:
            raise HTTPException(400, f"Charge time must be {CHARGE_MIN_SECONDS:g}–{tc.co2_max_seconds:g} seconds")
        saved = db.get_setting("co2_charge_seconds") or {}
        saved[str(tap_id)] = body.seconds
        db.set_setting("co2_charge_seconds", saved)
        return {"ok": True, "seconds": charge_seconds(tc)}

    @app.post("/api/taps/{tap_id}/co2/auto", dependencies=[Depends(require_pin)])
    def set_auto_co2(tap_id: int, body: AutoCo2Body):
        """Open the gas whenever the tap's handle is open (on), or only with the Charge button (off)."""
        if not hw.auto_co2.available(tap_id):
            raise HTTPException(404, "This tap needs a CO2 relay and a handle sensor")
        hw.auto_co2.set(tap_id, body.on)
        return {"ok": True, "on": body.on}

    # ---------------- handle sensors (console → Sensors) ----------------
    def sensor_tap(tap_id: int):
        if tap_id not in hw.handles.trackers:
            raise HTTPException(404, "No handle sensor on this tap")

    @app.get("/api/sensors", dependencies=[Depends(require_pin)])
    def sensors(since: float = 0):
        """Live readout for every handle sensor (since = only trace points after this time)."""
        out = []
        for tid in hw.handles.trackers:
            snap = hw.handles.snapshot(tid, since)
            snap["lessons"] = db.lessons(tid, 8)
            keg = db.current_keg(tid)
            snap["keg"] = None if not keg else {
                "size_ml": keg["size_ml"], "poured_ml": round(keg["poured_ml"], 1),
                "since_known_ml": round(keg["poured_ml"] - keg["anchor_ml"], 1),
                "open_seconds": round(keg["sensor_seconds"], 1), "watched": bool(keg["sensor_ok"])}
            out.append(snap)
        return {"bus": hw.handles.scan(), "taps": out, "now": time.time()}

    @app.post("/api/sensors/{tap_id}/calibrate", dependencies=[Depends(require_pin)])
    def calibrate(tap_id: int, body: CalibrateBody):
        sensor_tap(tap_id)
        try:
            return hw.handles.capture(tap_id, body.step)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/sensors/{tap_id}/dry", dependencies=[Depends(require_pin)])
    def sensor_dry(tap_id: int, body: DryBody):
        """Dry test on/off: with no beer hooked up, the handle is tracked but nothing is counted."""
        sensor_tap(tap_id)
        try:
            hw.handles.set_dry(tap_id, body.on)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/sensors/{tap_id}/measure", dependencies=[Depends(require_pin)])
    def sensor_measure(tap_id: int, body: MeasureBody):
        """Measured pour: start (arm it), cancel, or finish with what's really in the cup (ml)."""
        sensor_tap(tap_id)
        try:
            if body.action == "start":
                hw.handles.start_measure(tap_id)
            elif body.action == "cancel":
                hw.handles.cancel_measure(tap_id)
            else:
                if not body.ml or body.ml <= 0:
                    raise ValueError("How much is in the cup?")
                return {"ok": True, "lesson": hw.handles.finish_measure(tap_id, body.ml)}
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/sensors/{tap_id}/address", dependencies=[Depends(require_pin)])
    def sensor_address(tap_id: int, body: AddressBody):
        sensor_tap(tap_id)
        try:
            hw.handles.set_address(tap_id, body.address or 0)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/sensors/{tap_id}/reset-learning", dependencies=[Depends(require_pin)])
    def sensor_reset_learning(tap_id: int):
        sensor_tap(tap_id)
        hw.handles.reset_learning(tap_id)
        return {"ok": True}

    @app.post("/api/sensors/{tap_id}/reset-neighbors", dependencies=[Depends(require_pin)])
    def sensor_reset_neighbors(tap_id: int):
        sensor_tap(tap_id)
        hw.handles.clear_neighbors(tap_id)
        return {"ok": True}

    @app.post("/api/dev/handle/{tap_id}")
    def dev_handle(tap_id: int, body: HandleBody):
        """Simulated sensors only: move the pretend handle (0 = closed, 1 = open)."""
        sensor_tap(tap_id)
        try:
            hw.handles.set_handle(tap_id, body.open)
        except ValueError as e:
            raise HTTPException(404, str(e))
        return {"ok": True}

    @app.post("/api/dev/pour/{tap_id}")
    def dev_pour(tap_id: int, ml: float = 473):
        target = hw.meters.get(tap_id) or hw.handles.mocks.get(tap_id)
        if not cfg.mock or not hasattr(target, "simulate_pour"):
            raise HTTPException(404, "Only available in mock mode")
        target.simulate_pour(ml)
        return {"ok": True}

    if (FRONTEND / "index.html").exists():
        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(FRONTEND / "index.html", headers={"Cache-Control": "no-cache"})

        app.mount("/static", StaticFiles(directory=FRONTEND / "static"), name="static")
    return app


def serve() -> None:
    """Local (non-Docker) run: API + UI on one port."""
    import uvicorn

    cfg = config_mod.load()
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, log_level="warning")
