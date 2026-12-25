"""Load config.toml (falling back to sensible defaults)."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # backend/
EXAMPLE_CONFIG = ROOT / "config.example.toml"


def data_dir() -> Path:
    # /data inside Docker; ./data at the project root when running locally
    return Path(os.environ.get("TAPS_DATA_DIR", ROOT.parent / "data"))


@dataclass
class TapConfig:
    id: int
    flow_pin: int = 0
    pulses_per_liter: float = 5600.0
    co2_relay_pin: int = 0
    co2_relay_active_high: bool = False
    co2_charge_seconds: float = 2.0   # default charge time; the console can change it per tap
    co2_max_seconds: float = 10.0
    co2_auto_max_seconds: float = 30.0   # longest the gas stays open when it follows the handle
    handle_sensor: int = 0            # I2C address of the magnetometer on this tap's handle (0 = none)
    handle_counts_pours: bool = True  # False = only watch the handle's position, never count what's poured

    @property
    def has_flow(self) -> bool:
        return self.flow_pin > 0 and not self.handle_counts   # a handle sensor that counts takes over

    @property
    def has_handle_sensor(self) -> bool:
        return self.handle_sensor > 0

    @property
    def handle_counts(self) -> bool:
        return self.has_handle_sensor and self.handle_counts_pours

    @property
    def has_co2(self) -> bool:
        return self.co2_relay_pin > 0


@dataclass
class WiringDevice:
    """One [[wiring]] entry: something plugged into the 40-pin header (for the Wiring screen)."""
    name: str
    pins: dict[str, str] = field(default_factory=dict)   # physical pin number -> what it's for
    note: str = ""
    # Optional: how it's wired beyond the Pi, for the device's own diagram (see config.toml)
    parts: list[dict] = field(default_factory=list)      # {name, terminals: [...]}
    wires: list[dict] = field(default_factory=list)      # {from: "Part:terminal" or "Pi:pin", to: ..., color}


@dataclass
class Config:
    bar_name: str = "On Tap"
    bar_tagline: str = "The Basement Bar"
    temperature_unit: str = "F"
    volume_unit: str = "gal"
    default_keg: str = "corny"
    admin_pin: str = ""
    host: str = "0.0.0.0"
    port: int = 8000
    mock: bool = False
    demo_pours: bool = False
    gpio_chip: int = 0
    ssh_target: str = ""
    temp_enabled: bool = False
    temp_sensor_id: str = ""
    temp_poll_seconds: float = 10.0
    temp_target_low: float = 36.0
    temp_target_high: float = 41.0
    compressor_watts: float = 120.0
    compressor_swing: float | None = None   # display unit; None = 1 °F / 0.55 °C
    history_days: int = 7
    rates_url: str = ""          # electricity rate service (rates.py); blank = no costs
    rates_refresh_minutes: float = 60
    # handle sensors (MLX90393 magnetometers on the I2C bus, see hardware/handle.py)
    i2c_bus: int = 1
    sensor_gain: int = 0              # MLX90393 GAIN_SEL: 0 = widest range … 7 = most sensitive
    sensor_resolution: int = 0        # MLX90393 RES: 0–3, each step doubles the range
    start_ml_per_second: float = 60.0  # first guess at a full-open pour, before any learning
    taps: list[TapConfig] = field(default_factory=lambda: [TapConfig(id=i) for i in range(1, 5)])
    wiring: list[WiringDevice] = field(default_factory=list)
    db_path: Path = field(default_factory=lambda: data_dir() / "taps.db")

    @property
    def compressor_swing_c(self) -> float:
        """How far past a peak or low (in °C) before we're sure the compressor switched."""
        if self.compressor_swing is None:
            return 0.55
        return self.compressor_swing * 5 / 9 if self.temperature_unit == "F" else self.compressor_swing

    def tap(self, tap_id: int) -> TapConfig | None:
        return next((t for t in self.taps if t.id == tap_id), None)


def config_path() -> Path:
    return Path(os.environ.get("TAPS_CONFIG", data_dir() / "config.toml"))


def load() -> Config:
    path = config_path()
    raw: dict = {}
    if path.exists():
        with open(path, "rb") as f:
            raw = tomllib.load(f)

    bar = raw.get("bar", {})
    display = raw.get("display", {})
    server = raw.get("server", {})
    hw = raw.get("hardware", {})
    temp = raw.get("temperature", {})
    sensors = raw.get("handle_sensors", {})

    cfg = Config(
        bar_name=bar.get("name", Config.bar_name),
        bar_tagline=bar.get("tagline", Config.bar_tagline),
        temperature_unit=str(display.get("temperature_unit", "F")).upper()[:1],
        volume_unit=display.get("volume_unit", "gal"),
        default_keg=display.get("default_keg", "corny"),
        admin_pin=str(display.get("admin_pin", "") or ""),
        host=server.get("host", "0.0.0.0"),
        port=int(server.get("port", 8000)),
        mock=bool(hw.get("mock", False)) or os.environ.get("TAPS_MOCK") == "1",
        demo_pours=bool(hw.get("demo_pours", False)) or os.environ.get("TAPS_DEMO_POURS") == "1",
        gpio_chip=int(hw.get("gpio_chip", 0)),
        ssh_target=os.environ.get("TAPS_SSH_TARGET", ""),
        temp_enabled=bool(temp.get("enabled", False)),
        temp_sensor_id=temp.get("sensor_id", ""),
        temp_poll_seconds=float(temp.get("poll_seconds", 10)),
        temp_target_low=float(temp.get("target_low", 36.0)),
        temp_target_high=float(temp.get("target_high", 41.0)),
        compressor_watts=float(temp.get("compressor_watts", 120)),
        compressor_swing=float(temp["compressor_swing"]) if "compressor_swing" in temp else None,
        history_days=int(temp.get("history_days", 7)),
        rates_url=str(raw.get("electricity", {}).get("rates_url", "") or ""),
        rates_refresh_minutes=float(raw.get("electricity", {}).get("refresh_minutes", 60)),
        i2c_bus=int(sensors.get("i2c_bus", 1)),
        sensor_gain=max(0, min(7, int(sensors.get("gain", 0)))),
        sensor_resolution=max(0, min(3, int(sensors.get("resolution", 0)))),
        start_ml_per_second=float(sensors.get("start_ml_per_second", 60)),
    )
    if "taps" in raw:
        known = set(TapConfig.__dataclass_fields__)
        cfg.taps = []
        for t in raw["taps"]:
            t = dict(t)
            # older configs: co2_boost_seconds = [main button, ...]
            if "co2_charge_seconds" not in t and t.get("co2_boost_seconds"):
                t["co2_charge_seconds"] = t["co2_boost_seconds"][0]
            cfg.taps.append(TapConfig(**{k: v for k, v in t.items() if k in known}))
    cfg.wiring = [
        WiringDevice(name=str(w.get("device") or "Unnamed"), pins=dict(w.get("pins") or {}), note=str(w.get("note") or ""),
                     parts=[p for p in w.get("parts") or [] if isinstance(p, dict)],
                     wires=[x for x in w.get("wires") or [] if isinstance(x, dict)])
        for w in raw.get("wiring", []) if isinstance(w, dict)
    ]
    if os.environ.get("TAPS_DB"):
        cfg.db_path = Path(os.environ["TAPS_DB"])
    return cfg
