"""The Pi's 40-pin header, and what the Wiring screen shows about what's plugged into it.

Two sources are combined so a wire on the wrong pin stands out:
  * the [[wiring]] list in config.toml: what you physically connected (power and ground included)
  * the pins the app actually drives, worked out from co2_relay_pin, flow_pin, the temp probe and
    the handle sensors (I2C)
"""
from __future__ import annotations

from ..config import Config

# physical pin -> BCM GPIO number (Pi 2 and later, including the Pi 5)
GPIO_BY_PIN = {
    3: 2, 5: 3, 7: 4, 8: 14, 10: 15, 11: 17, 12: 18, 13: 27, 15: 22, 16: 23, 18: 24, 19: 10,
    21: 9, 22: 25, 23: 11, 24: 8, 26: 7, 27: 0, 28: 1, 29: 5, 31: 6, 32: 12, 33: 13, 35: 19,
    36: 16, 37: 26, 38: 20, 40: 21,
}
PIN_BY_GPIO = {g: p for p, g in GPIO_BY_PIN.items()}
POWER = {1: "3v3", 17: "3v3", 2: "5v", 4: "5v",
         6: "gnd", 9: "gnd", 14: "gnd", 20: "gnd", 25: "gnd", 30: "gnd", 34: "gnd", 39: "gnd"}
POWER_LABELS = {"3v3": "3.3V", "5v": "5V", "gnd": "GND"}
# Built-in functions worth knowing about when picking a free pin.
ALT = {2: "I2C SDA", 3: "I2C SCL", 14: "UART TX", 15: "UART RX", 10: "SPI MOSI", 9: "SPI MISO",
       11: "SPI SCLK", 8: "SPI CE0", 7: "SPI CE1", 0: "ID EEPROM", 1: "ID EEPROM"}
ONE_WIRE_GPIO = 4  # dtoverlay=w1-gpio default

HEADER = [
    {"pin": p, "kind": POWER[p], "label": POWER_LABELS[POWER[p]], "gpio": None, "alt": ""}
    if p in POWER else
    {"pin": p, "kind": "gpio", "label": f"GPIO{GPIO_BY_PIN[p]}", "gpio": GPIO_BY_PIN[p],
     "alt": ALT.get(GPIO_BY_PIN[p], "")}
    for p in range(1, 41)
]


def app_pins(cfg: Config) -> list[dict]:
    """GPIO pins the app drives, according to config.toml."""
    uses: list[tuple[int, str]] = []
    for t in cfg.taps:
        if t.has_co2:
            uses.append((t.co2_relay_pin, f"CO2 relay · tap {t.id}"))
        if t.has_flow:
            uses.append((t.flow_pin, f"Flow meter · tap {t.id}"))
    if cfg.temp_enabled:
        uses.append((ONE_WIRE_GPIO, "Temp probe (1-wire)"))
    sensed = [t.id for t in cfg.taps if t.has_handle_sensor]
    if sensed and cfg.i2c_bus == 1:
        taps = ", ".join(str(i) for i in sensed)
        uses.append((2, f"Handle sensors (I2C SDA) · taps {taps}"))
        uses.append((3, f"Handle sensors (I2C SCL) · taps {taps}"))
    return [{"gpio": g, "pin": PIN_BY_GPIO.get(g), "use": u} for g, u in uses]


def _diagram(w, pins: list[dict], problems: list[str]) -> tuple[list[dict], list[dict]]:
    """A device's parts and wires, with each end checked and the Pi's ends filled in."""
    parts = []
    for p in w.parts:
        name = str(p.get("name") or "").strip()
        if not name:
            problems.append(f"{w.name}: a part in its wiring has no name.")
            continue
        parts.append({"name": name, "terminals": [str(t) for t in p.get("terminals") or []]})
    by_name = {p["name"]: p for p in parts}
    roles = {p["pin"]: p["role"] for p in pins}

    def end(ref) -> dict | None:
        part, _, terminal = str(ref).rpartition(":")
        part, terminal = part.strip(), terminal.strip()
        if part.lower() == "pi":
            try:
                pin = int(terminal)
            except ValueError:
                pin = 0
            if not 1 <= pin <= 40:
                problems.append(f'{w.name}: "{ref}" should be a Pi pin number, 1–40.')
                return None
            if pin not in roles:
                problems.append(f"{w.name}: a wire goes to Pi pin {pin}, but its pins list doesn't include pin {pin}.")
            h = HEADER[pin - 1]
            return {"part": "Pi", "pin": pin, "terminal": f"Pin {pin}", "label": h["label"], "role": roles.get(pin, "")}
        if part not in by_name:
            problems.append(f'{w.name}: "{ref}" names a part that isn\'t in its parts list.')
            return None
        if terminal not in by_name[part]["terminals"]:
            problems.append(f'{w.name}: "{ref}": {part} has no terminal called "{terminal}".')
            return None
        return {"part": part, "terminal": terminal}

    wires = []
    for x in w.wires:
        a, b = end(x.get("from", "")), end(x.get("to", ""))
        if a and b:
            if b["part"] == "Pi":   # keep the Pi on the "from" side, for drawing
                a, b = b, a
            wires.append({"from": a, "to": b, "color": str(x.get("color") or "")})
    return parts, wires


def wiring_report(cfg: Config, gpio_mode: str) -> dict:
    problems: list[str] = []
    devices = []
    claimed: dict[int, list[str]] = {}  # GPIO header pin -> devices listed on it
    for w in cfg.wiring:
        pins = []
        for key, role in w.pins.items():
            try:
                pin = int(key)
            except (TypeError, ValueError):
                pin = 0
            if not 1 <= pin <= 40:
                problems.append(f'{w.name}: "{key}" isn\'t a header pin. Use the physical pin number, 1–40.')
                continue
            pins.append({"pin": pin, "role": str(role)})
            if pin in GPIO_BY_PIN:
                claimed.setdefault(pin, []).append(w.name)
        pins.sort(key=lambda p: p["pin"])
        parts, wires = _diagram(w, pins, problems)
        devices.append({"name": w.name, "note": w.note, "pins": pins, "parts": parts, "wires": wires})

    for pin, names in sorted(claimed.items()):
        if len(names) > 1:
            problems.append(f"Pin {pin} (GPIO{GPIO_BY_PIN[pin]}) is listed for {' and '.join(names)}. "
                            "A GPIO pin should only have one thing on it.")

    uses = app_pins(cfg)
    seen: dict[int, str] = {}
    for u in uses:
        if u["gpio"] in seen:
            problems.append(f"config.toml sets GPIO{u['gpio']} for both {seen[u['gpio']]} and {u['use']}.")
        seen.setdefault(u["gpio"], u["use"])
        if u["pin"] is None:
            problems.append(f"{u['use']} is set to GPIO{u['gpio']}, which isn't on the 40-pin header.")
        elif u["pin"] not in claimed:
            problems.append(f"The app uses GPIO{u['gpio']} (pin {u['pin']}) for {u['use']}, "
                            f"but the wiring list has nothing on pin {u['pin']}.")

    return {"gpio": gpio_mode, "header": HEADER, "devices": devices, "app_uses": uses, "problems": problems}
