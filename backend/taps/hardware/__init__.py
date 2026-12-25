"""Everything that touches GPIO lives here. The rest of the app only sees `Hardware`."""
from __future__ import annotations

import logging
import time
from pathlib import Path

from ..climate import ClimateLog
from ..config import Config
from ..db import Database
from .flow import FlowMeter, FlowService, GpioFlowMeter, MockFlowMeter
from .handle import HandleService, i2c_mode
from .relay import AutoCo2, Co2Relay, GpioCo2Relay, MockCo2Relay
from .temperature import DS18B20, MockTemperature, TemperatureMonitor

log = logging.getLogger(__name__)


class Hardware:
    def __init__(self, cfg: Config, db: Database):
        self.cfg = cfg
        self.temperature: TemperatureMonitor | None = None
        self.climate: ClimateLog | None = None
        self.meters: dict[int, FlowMeter] = {}
        self.relays: dict[int, Co2Relay] = {}

        if cfg.temp_enabled or cfg.mock:
            self.temperature = (
                MockTemperature(cfg.temp_poll_seconds) if cfg.mock
                else DS18B20(cfg.temp_sensor_id, cfg.temp_poll_seconds)
            )
            self.climate = ClimateLog(db, cfg.compressor_swing_c, cfg.temp_poll_seconds, cfg.history_days)
            self.temperature.on_reading = self.climate.add
            self.temperature.on_glitch = self.climate.add_glitch

        # The same config.toml is used on the Mac and the Pi. Where there's no GPIO chip (a Mac,
        # or a Pi without docker-compose.override.yml), simulate the pins that are configured.
        simulate_gpio = False
        # live | simulated | mock | unused, shown on the console's Wiring screen
        self.gpio_mode = "mock" if cfg.mock else "unused"
        if not cfg.mock and any(t.has_flow or t.has_co2 for t in cfg.taps):
            chip = Path(f"/dev/gpiochip{cfg.gpio_chip}")
            self.gpio_mode = "live" if chip.exists() else "simulated"
            if chip.exists():
                from gpiozero import Device
                from gpiozero.pins.lgpio import LGPIOFactory

                Device.pin_factory = LGPIOFactory(chip=cfg.gpio_chip)
            else:
                simulate_gpio = True
                log.warning(
                    "%s not found: flow meters and CO2 relay are SIMULATED. On the Pi, run "
                    "`cp docker-compose.pi-hardware.yml docker-compose.override.yml && docker compose up -d`.",
                    chip,
                )

        for t in cfg.taps:
            if simulate_gpio:
                if t.has_flow:
                    self.meters[t.id] = MockFlowMeter(t.id, t.pulses_per_liter)
                if t.has_co2:
                    self.relays[t.id] = MockCo2Relay(t.id, t.co2_max_seconds)
                continue
            if cfg.mock:
                # In mock mode every tap without a handle sensor gets a pretend meter; relay only
                # where configured (or on the first tap, so you can try the button).
                if not t.has_handle_sensor:
                    self.meters[t.id] = MockFlowMeter(t.id, t.pulses_per_liter)
                if t.has_co2 or t.id == cfg.taps[0].id:
                    self.relays[t.id] = MockCo2Relay(t.id, t.co2_max_seconds)
                continue
            if t.has_flow:
                self.meters[t.id] = GpioFlowMeter(t.id, t.flow_pin, t.pulses_per_liter)
            if t.has_co2:
                self.relays[t.id] = GpioCo2Relay(t.id, t.co2_relay_pin, t.co2_relay_active_high, t.co2_max_seconds)

        # every CO2 charge is kept, so the History screen can tell if a glitched reading lined up with one
        for r in self.relays.values():
            r.on_boost = db.add_co2_charge
        if self.relays and db.get_setting("co2_log_since") is None:
            db.set_setting("co2_log_since", time.time())

        # Handle sensors (magnetometers on I2C). Simulated where there's no I2C bus, like the GPIO pins.
        self.handles = HandleService(cfg, db, i2c_mode(cfg))
        if self.handles.trackers and self.handles.mode == "simulated":
            log.warning("/dev/i2c-%s not found: handle sensors are SIMULATED. On the Pi, turn on I2C "
                        "(sudo raspi-config nonint do_i2c 0) and use docker-compose.pi-hardware.yml.", cfg.i2c_bus)

        # opens the gas while the handle is open, on taps with both (turned on in the console)
        self.auto_co2 = AutoCo2(cfg, db, self.relays, self.handles)
        self.handles.on_pass = self.auto_co2.tick

        self.flow = FlowService(db, self.meters, demo_pours=cfg.mock and cfg.demo_pours,
                                demo_extra=lambda: list(self.handles.mocks.values()) if cfg.mock else [])

    def start(self) -> None:
        if self.temperature:
            self.temperature.start()
        for r in self.relays.values():
            r.start()
        self.flow.start()
        self.handles.start()

    def stop(self) -> None:
        self.handles.on_pass = None
        for r in self.relays.values():
            try:
                r.stop()
            except Exception:
                log.exception("relay stop failed")
        self.flow.stop()
        self.handles.stop()
        if self.temperature:
            self.temperature.stop()
        if self.climate:
            self.climate.flush()
