# Smart Taps

A tap list display and management system for a home kegerator, built for a
Raspberry Pi 5 with a touch display.

- **The display (what guests see).** A chalkboard with one column per tap: a silver
  medallion (the beer's logo, or the tap number), the name, style
  and ABV, and a keg gauge filled with the beer's real color (from its SRM, or
  red/white/rosé for wine) showing % and gallons left. It bubbles while someone is
  pouring. The wine tap has a **Charge CO2** button, and the cabinet temperature sits
  top right. Behind it all runs a seasonal scene (see below).
- **The console (gear icon, top right).** Swap what's on each tap from your
  beer library, mark a keg as kicked, start a fresh keg, set how full a keg is (the beer
  taps' handle sensors count pours for you), and charge CO₂. The **Appearance** button at the top picks
  the background color and seasonal scene. Everything is done by tapping; there's no
  keyboard on screen. You can lock it with a PIN.
- **The `taps` CLI (over SSH).** Add new beers from your Mac, edit them, and
  import or export the library.

Stack:
- **Backend:** Python 3.12, FastAPI, SQLite, gpiozero/lgpio
- **Frontend:** plain HTML/CSS/JS served by nginx, with fonts bundled so it works offline
- **Runs locally** with Docker Compose. No cloud services.

---

## Quick start

```bash
docker compose up --build
```

On first start the backend creates `data/config.toml` and the database.

| What | URL |
|---|---|
| The display (on the Pi's touch screen) | http://localhost:8080/?kiosk=1 (`?kiosk=1` hides the mouse cursor) |
| From your phone or Mac, same Wi-Fi | `http://<pi-hostname>.local:8080` |
| Straight into the console | `http://<pi-hostname>.local:8080/?console` |
| API docs | http://localhost:8001/docs (from the Pi itself only) |

Ports can be changed with `APP_PORT` and `API_PORT`, either in `.env` (see `.env.example`) or inline:
`APP_PORT=9000 docker compose up -d`. If this runs on the same Pi as Workout Pal, change both, since
those are the same defaults.

**Try it with fake hardware** (simulated temperature probe, handle sensors, CO₂ relay, and random pours):

```bash
TAPS_MOCK=1 TAPS_DEMO_POURS=1 docker compose up --build
./taps demo        # loads five sample beers onto the taps
```

> **Security:** the console PIN only keeps guests off the touch screen. Don't expose port 8080 to
> the internet.

### On the Pi

Same as Workout Pal: copy the folder over, run `docker compose up -d --build` once, and Docker
starts it again on every boot (`restart: unless-stopped`). From your Mac:

```bash
./deploy/push.sh pi@kegerator.local     # rsyncs to ~/smart-taps and runs docker compose up -d --build
```

Run `push.sh` again after any change. The display notices the server restarted and reloads itself.
It copies `data/config.toml` too, but never touches the database, logos or `.env` on the Pi.

Or, if the Pi has a git clone: commit and push from your Mac, then on the Pi run
`git pull && docker compose up -d --build`.

Point the touch screen's kiosk browser at `http://localhost:8080/?kiosk=1`, the same way you did for
Workout Pal. If you'd rather use a script, `deploy/kiosk.sh` waits for the app and then opens
Chromium full-screen (instructions inside). For landscape, set the screen's **Orientation** in
**Raspberry menu → Preferences → Screen Configuration**. There's also a portrait layout (2 × 2 taps)
if you mount it vertically.

---

## Day-to-day: managing beers

**From a browser:** open the console (the gear, or `http://<pi-hostname>.local:8080/?console` from your Mac) and
tap **Beers** at the bottom. It's a form for the whole library: add a beer, wine, cider or anything
else; edit any of them (name, kind, brewery, style, ABV, IBU, color, tasting notes, bubbles); give
it a logo by uploading an image from your computer or pasting an image's web address; and delete it,
or archive it if it's been on tap before (archived ones can be restored under **Show archived**).
**Edit beer** on a tap goes straight to that beer, and **+ New beer** in the "What's going on tap"
list lets you add one and put it on that tap in one go. It's made for a keyboard, so use it from
your Mac or phone rather than the touchscreen.

**From the command line:** the `./taps` script in the project folder runs the CLI inside the backend container
(it's `docker compose exec backend taps …`).

```bash
ssh pi@kegerator.local
cd smart-taps
./taps                     # what's on tap
./taps add                 # add a new beer; it asks you questions
./taps tap 2 pliny         # put it on tap 2 (fresh keg). Name, partial name, or #id
./taps kick 2              # tap 2 ran dry
./taps beers               # your library, most recently tapped first
./taps edit pliny          # fix a typo, add tasting notes
./taps --help              # everything else
```

**Tip:** add this to `~/.zshrc` on your Mac and you can run `taps add` right from your Mac:

```bash
alias taps='ssh -t pi@kegerator.local smart-taps/taps'
```

Adding a beer in one line works too, for example:
`taps add --name "Hazy Little Thing" --maker "Sierra Nevada" --style "Hazy IPA" --abv 6.7 --ibu 40 --color gold --tap 1`

For wine, use `--kind wine --color red` (or `white`, `rose`, `orange`).
Colors can be an SRM number (1 to 40), a word (`straw`, `gold`, `amber`,
`copper`, `brown`, `black`), or a `#hex` value.

**Logos** go in the silver medallion. Point it at an image URL, or copy a file into the
project's `data/` folder first:

```bash
./taps logo pliny https://example.com/pliny-logo.png
scp pliny.png pi@kegerator.local:smart-taps/data/ && ssh pi@kegerator.local 'cd smart-taps && ./taps logo pliny data/pliny.png'
./taps logo pliny --clear
```

Round or square logos look best (they're cropped to a circle). PNG, JPG, WebP, SVG or GIF, up to 5 MB.

To bulk-load beers, put them in a JSON list (run `taps export` to see the format) and pipe it in:
`ssh pi@kegerator.local 'cd smart-taps && ./taps import -' < beers.json`

Set `TAPS_SSH_TARGET` in `.env` (e.g. `pi@kegerator.local`) so the touch console shows the right SSH command.

### The beers-drunk odometer

Bottom left of the console (and of Appearance): every beer poured here so far, counting 16 oz as one
beer, with a tenth that rolls over as you pour. It adds up every beer keg there's been:

- On a tap with a working sensor it climbs during the pour. On other taps it moves when you set
  **How full is it?**.
- A keg that ran dry counts in full: **Tapped out**, or **Ran dry** when you put a new keg on.
  Kegs taken off before this was added count only what was recorded as poured.
- Only drinks of the kind **beer** count, so not wine, cider and so on.

Since it comes from the keg levels, correcting a level corrects it too, even backwards.

### Appearance and seasonal scenes

Gear icon, then **Appearance**:

- **Background color:** olive, deep plum or charcoal, each with a cooler/warmer slider.
- **Scene:** a small animated scene behind the taps, plus surprises that wander through.
  **Auto** picks the season by the calendar (Mar–May spring, Jun–Aug summer, Sep–Nov fall, Dec–Feb winter).

  | Scene | Always there | Surprises |
  |---|---|---|
  | Spring | blooming flowers, grass, a blossom tree, drifting petals | bunny, duck family, rain shower and rainbow, butterflies, hedgehog, birds |
  | Summer | swaying grass, sunflowers, a shade tree, sun and clouds | birds, butterflies, a bee, hot-air balloon, a plane towing a banner |
  | Fall | scarecrow, pumpkins and a jack-o'-lantern, falling leaves, harvest moon | ghost (more in October, sometimes says BOO), bats, black cat, squirrel, gust of leaves |
  | Winter | snowfall, snowman (who waves now and then), pines, string lights | Santa's sleigh (mostly in December), shooting stars, sliding penguin, northern lights, flurries |
  | Game Day | the red zone, from the 40 to the end zone and goal posts, with stands full of red | touchdown run (red balloons after the first one each day), field goal, a big hit on a black-and-gold visitor, a corn mascot doing cartwheels, the wave, red and white fireworks, red balloons |
  | Volleyball | a court with the net between the middle taps, a crowd of red, title banners (1995, 2000, 2006, 2015, 2017), a big red N drifting in the background | G·B·R signs going up one at a time, a kill that knocks a visitor flat, a rally over the net, red-and-white confetti, lights down with phone flashlights, the wave, the corn mascot |
  | Traitors | a candlelit banquet in black, burgundy and gold, with a chandelier, portraits whose eyes move, and one red-eyed guest at the table (this scene also recolors the board, overriding Background color) | a cloaked figure sneaking past, a magnifying glass finding clues, a traitor taking out a guest (chalk outline and ghost included), poison in a glass, a hood peeking from behind a keg, anonymous notes, one of your drinks accused of treason, a suspicious toast, purple bats, lights out with eyes in the dark, blood running down the walls |
  | Golden 27 | a black room with gold glitter always falling, a tiered gold cake, foil 2 and 7 balloons, balloon bunches on stacks of presents, champagne and a HAPPY GOLDEN BIRTHDAY banner (this scene also recolors the board, overriding Background color) | gold balloons, confetti cannons, make-a-wish candles, a golden retriever in a party hat, a shower of 27 coins, a champagne pop, sparks that spell 27, a present opening, a crown landing on one keg, a gold disco ball, birthday cards |

- **Keg bubbles:** Few, Some or Lots of bubbles rising in the kegs. (Each drink's own Bubbles
  switch still turns them off for still wine and the like.)
- **Surprises:** Calm (every few minutes), Lively (about once a minute) or Party (all the time).
  **Party also hides how much is left**, so guests don't skip a keg that's nearly gone: each tap shows
  a full glass in the drink's color, with its tasting notes (or the maker) underneath. While a tap
  with a working sensor pours, its glass fills along with the real one. The console still shows
  every level, and there's a secret button for the host: hold the **bottom-right corner** of the main
  screen (nothing is drawn there) to see the levels. They go away when you let go.
  **Show me a surprise** closes the console and plays one right away.

Everything is drawn behind the taps, so it never covers a name or a keg. The scene pauses while
the console is open. To try a scene or surprise from a browser without changing the setting, add
it to the URL, e.g. `http://<pi>.local:8080/?scene=winter&surprise=santa`.

---

## Where your data lives

Everything is in `data/`, mounted into the backend container at `/data`:

```
data/
  config.toml    bar name, console PIN, temperature range, keg default, sensor pins
  taps.db        SQLite: beer library, keg history, pour log
  logos/         beer logos added with `taps logo`
```

It survives `docker compose down`, restarts and rebuilds. After editing `config.toml`, run
`docker compose restart backend`. To back up, copy `data/` somewhere safe while the app is stopped.

`config.toml` is the one file in `data/` that's tracked in git, so the Mac and the Pi share the same
wiring. Edit it on the Mac and deploy, rather than editing it on the Pi. (Since the repo is public,
don't put a console PIN you care about in it.) On a machine without GPIO or I2C (your Mac), the CO₂ relay, any
flow meters and the handle sensors are simulated automatically, and the backend log says so.

---

## Adding the hardware later

Everything below is already supported in code. Wire it up, set the pins in `data/config.toml`
(on the Mac, then deploy), and restart. Each piece is optional and independent; the display only shows what's actually installed.

**First, give the container access to the GPIO pins and the I2C bus** (one time):

```bash
sudo raspi-config nonint do_i2c 0
cp docker-compose.pi-hardware.yml docker-compose.override.yml
docker compose up -d
```

The first line turns on the Pi's I2C bus (pins 3 and 5) for the handle sensors; reboot if
`/dev/i2c-1` doesn't appear. `docker compose` loads the override file automatically. It passes the
Pi 5's GPIO chip (`/dev/gpiochip0`) and I2C bus (`/dev/i2c-1`) into the backend. It isn't in the
main compose file because those devices don't exist on a Mac, so `docker compose up` would fail there.

**Wiring screen:** gear → **Wiring** draws the Pi's 40-pin header with everything that's plugged in,
for troubleshooting. You keep the list in the `[[wiring]]` entries at the bottom of `data/config.toml`
(physical pin numbers 1–40, power and ground included). The screen also marks the GPIO pins the app
actually drives, flags any that aren't in your list, and shows live status (GPIO access, temperature
reading, relay open or closed). Tap a device to highlight its pins. Devices that also list their
`parts` and `wires` get a **Wiring ›** button, which swaps the header for a diagram of that device
alone: its Pi pins, each part beyond the Pi (relay, power supply, solenoid…) and every wire between
them, plus the same connections as a list. A typo in a part or terminal name shows up under
"Check these".

Pins in use (BCM numbering):

| Part                              | GPIO      | Header pin |
|-----------------------------------|-----------|-----------|
| Handle sensors, 3.3V and GND      |           | 1, 14     |
| Handle sensors, I2C SDA / SCL     | 2 / 3     | 3 / 5     |
| DS18B20 temp probe (data / GND)   | 4         | 7 / 9     |
| CO₂ relay (wine tap)              | 24        | 18        |

### Temperature (DS18B20 waterproof probe)

1. Wiring: the probe sits on an adapter board (it has the 4.7 kΩ pull-up resistor built in).
   Adapter DAT → GPIO4 (pin 7), adapter GND → pin 9, adapter VCC → MLX #1's VIN header pin
   (solder the header on). Without an adapter: red → 3.3V, black → GND,
   yellow → GPIO4, with a 4.7 kΩ resistor between data and 3.3V.
2. On the Pi (not in Docker), add `dtoverlay=w1-gpio` to `/boot/firmware/config.txt` and reboot.
3. `ls /sys/bus/w1/devices/` should list a `28-…` device.
4. In `data/config.toml`, under `[temperature]`, set `enabled = true`, then run `docker compose restart backend`.
   A temperature chip appears in the top bar. It turns amber if the kegerator gets warm.

Tape the probe to the side of a keg, or drop it in a small jar of water inside the
fridge, so you read beer temperature rather than air temperature.

Glitched readings are thrown away before they reach the display or the history: anything outside
-22–122 °F, and any lone jump of more than 3.6 °F from the reading before it (a real change is kept
once the next reading backs it up). They're logged as `threw away temperature reading` in
`docker compose logs backend`. Glitches saved before this check existed are removed at startup.

On the History screen, the **Removed** toggle marks thrown-away readings on the graph in red (with a
count for the range shown), and the **i** button lists every one with its date and time, what the
probe said, and whether it came during or near a CO₂ charge. Every CO₂ charge is recorded for this.

**History and energy use.** Tap the temperature chip (or gear → **History**) for:

- **Temperature:** a graph of the last 1, 4 or 6 hours, day or week (pick it from the dropdown), with the target range shaded. From 6 hours
  up, each point is an average, with the low–high range shaded behind it. The **Compressor**
  toggle overlays when the compressor was running, plus how much of the time it ran and the
  energy it used.
- **Power:** energy use for each month of a year, to compare summer and winter. Months with
  missing days also show an estimate for the full month. Switch to **Table** for the numbers.

The compressor isn't wired to anything. Its on/off times are worked out from the temperature: it
cools while running and warms while off. Once the temperature has moved `compressor_swing` (1° by
default) past a peak or low, the app is sure it switched, then looks back over the readings to find
when: the moment they left the steady warming (or cooling) trend. Energy is run time ×
`compressor_watts` (120 W). Raw readings are kept for `history_days` (a week); compressor runs and a
daily summary are kept forever in `taps.db`.

Where the probe sits matters here. In the air, run times come out within seconds. In a jar of water
or taped to a keg it reads the drink, which lags the air by a few minutes, so runs come out a bit
long and the up-and-down is smaller. If it swings less than about 1°F, lower `compressor_swing`
(say to 0.5) or no runs will be found. DS18B20s share one wire, so a second probe in the air is an
option (not supported in the app yet).

**What it costs.** With an electricity rate service running on the Pi (the OPPD rate API, on port
8082), History also shows cost: a **Cost** tile on the Temperature tab, and on the Power tab a cost
per month (switch the chart between **kWh** and **Cost**). The app checks the service every hour and
records the rate in effect each day, so each day's energy is priced at that day's rate, through
summer/winter switches and rate changes. Days from before it was set up are priced at that season's
current rate. Prices are the energy charge plus fuel adjustment; the fixed monthly service charge
and taxes are left out, since the kegerator doesn't change them. Set it up under `[electricity]` in
`data/config.toml`. Inside Docker the Pi is `host.docker.internal`, which `docker-compose.yml`
maps for the backend. If the service can't be reached, the last rate seen is used and marked as not
current. Leave `rates_url` blank to turn costs off.

### Handle sensors

A small magnet on each tap handle's collar, and an Adafruit **MLX90393** wide-range magnetometer
next to it. When the handle tilts, the magnet moves and the field the sensor reads changes; the app
turns that into how far open the handle is, and how long it was open into how much was poured.

**Wiring.** One 150 mm Qwiic-to-jumper cable from the Pi to the first sensor, then Qwiic cables
from sensor to sensor:

| Pi pin | Wire | | Sensor | Address | Tap |
|---|---|---|---|---|---|
| 1 (3.3V) | red | | MLX #4 (from the Pi) | 0x1B (A0 and A1 jumpers set) | 1 |
| 3 (SDA) | blue | | MLX #1 (from #4's second port) | 0x18 (as it comes) | 2 |
| 5 (SCL) | yellow | | MLX #2 (from #1's second port) | 0x19 (A0 jumper set) | 3 |
| 14 (GND) | black | | MLX #3 (from #2's second port; its own second port stays empty) | 0x1A (A1 jumper set) | 4 |

The order along the chain doesn't matter, only the addresses: two sensors at the same address clash,
so set the jumpers before plugging them in together.

Put each sensor just above its own tap's shank, rather than off to one side, so the neighbors'
magnets stay as far away as possible. The addresses are set per tap in `data/config.toml`
(`handle_sensor = 0x18` etc.), and can be changed from the console without editing the file.

**The wine tap's sensor is position only** (`handle_counts_pours = false` on tap 1). It's calibrated
and shown like the others, and its magnet is filtered out of tap 2's readings, but nothing is counted:
no pours, pour rate or level changes. Its level is still set by hand.

**Calibrate each tap** (gear → **Sensors**, pick the tap). No beer needed:

1. **Mark closed**: with the handle at rest.
2. **Sweep open**: tap it, then pull the handle slowly all the way open and hold it there. It
   finishes on its own once the handle has been held still at the far end for a second.

Keep the other handles closed while you do this. To keep testing the handle with no beer hooked
up, turn on **Dry test**: pulls show on the screen but aren't counted as pours and don't come off
the keg. It turns itself off after 30 minutes.

**Measure the flow** (under Pour rate; needs beer hooked up). This is separate from calibrating
and can be done any time after; calibrating again later keeps it. Pick an amount (8, 10, 12 or
16 oz; 10 is the default), tap **Pour 10 oz**, and pour that much into a measuring cup the way you
normally would. Then set what's really in the cup with − / + and tap **Use**. If you stopped short,
pour more before answering; it adds on. This sets the tap's pour rate from a real pour instead of
the starting guess (`start_ml_per_second`), and the keg is recounted at the new rate: everything
poured since its level was last known (tapping it, or setting **How full is it?**), so beers poured
before you measured are put right too. (If the sensor missed part of the keg, only the cup is put
right; set **How full is it?** for the rest.) Repeat it any time; later ones are blended in. Calibrate every tap at least once: a tap that
isn't calibrated could be the one really moving, so no tap learns its neighbors' pull until all of
the connected sensors are calibrated.

The Sensors screen also shows each sensor's live reading (x, y, z in µT, how open the handle is,
a 30-second trace, how far the reading is off the handle's path, the current pour), what's on the
I2C bus, how much each neighbor's handle pulls on it, and the pour rate it has learned.

How it works (details in `backend/taps/hardware/handle.py`):

- **Position along the handle's own path.** The sweep records the curve the field follows from
  closed to open. Each reading is placed at the nearest point on that curve: how far along it is
  how open the handle is (partway included), and a neighbor's magnet, which sits off to the side,
  mostly pushes the reading off the curve, which the position ignores. A reading far off the curve
  (a sensor knocked loose, a magnet nearby) is marked **Disturbed** and nothing is counted.
- **Neighbors are filtered out.** Each sensor also feels the handles next to it. How much, at each
  position of each neighbor, is recorded while that neighbor is swept open, and refined on pours
  where one tap is clearly the one being poured (held steady, partway or fully open, with the
  others reading less than half as open; the tap that moved most is the one that was pulled). All
  sensors are read together and solved together, so every neighbor's pull is taken out at its
  current position, even with two taps pouring at once.
- **Pours.** The handle has to pass 30% open and stay open for 0.3 s before it counts (bumps and
  wobble never get there); dropping under 20% for a second ends it. A handle cracked partway counts
  for less.
- **Re-zeroing.** While every tap is idle, a closed handle's resting reading is tracked slowly, so
  temperature drift doesn't creep in. If it wanders more than a quarter of the handle's travel, the
  screen asks you to calibrate again.
- **Learning the pour rate.** Each tap starts at `start_ml_per_second` (60 ml/s) until the
  flow measurement replaces it with a real number. A measured pour counts like 8 L of keg
  evidence. After that it keeps learning whenever the real level turns up: when you mark a keg empty (**Tapped out**, or
  **Ran dry** when putting a new keg on), or set **How full is it?** by hand. If it thought 5% was
  still left when the keg ran dry, it was counting about 5% low, so the rate goes up to match. An
  empty keg counts fully; a level set by eye counts half. Lessons fade over about two kegs so it
  keeps up with changes (pressure, temperature). Anything wildly off is listed but not learned from,
  and so is a keg the sensor didn't watch the whole time (unplugged, or not calibrated yet).
  Calibrating a tap takes its current level as the starting point, so set **How full is it?** first
  if it's wrong.

**Testing with one sensor.** Each sensor works on its own; missing ones show **Not found** and are
looked for again every few seconds, so plugging one in later needs no restart. To try a single
sensor on tap 4 before setting its jumpers, plug it in as it comes (0x18), then on the Sensors
screen set tap 2's address to **None** and tap 4's to **0x18**. Set them back once the rest are in.

**Settings** (`[handle_sensors]` in `data/config.toml`): `gain` (0 = widest range … 7 = most
sensitive) and `resolution` (0–3, each step doubles the range). If the screen says **Saturated**,
the magnet is too strong that close: raise `resolution`.

### Flow meters (optional, a tap without a handle sensor)

Inline flow meters are still supported for a tap without a handle sensor. Use **food-safe** meters
rated for the drink, installed in the line between keg and shank.

- **Voltage:** Pi GPIO pins are **3.3 V only**. Most meters are open-collector, which works fine with the
  Pi's internal pull-up that the app enables. If yours pushes 5 V on the signal wire, put a voltage
  divider (e.g. 10 kΩ / 20 kΩ) or a level shifter in between.
- Set `flow_pin` for each tap in `data/config.toml` and restart.
- **Calibrate:** run `./taps calibrate 1 --ml 500`, pour exactly 500 ml into a measuring jug, press Enter,
  and copy the suggested `pulses_per_liter` into the config. Do it 2 or 3 times and average.
- When you put a new keg on, choose the keg size in the console (or `--keg sixtel` in the CLI) so the
  level starts from the right volume.
- A tap with neither a meter nor a handle sensor shows whatever you last set: **How full is it?** in
  the console (Full / 75 / 50 / 25 / 10%), or `./taps level 1 60`.

With a meter or handle sensor, the gauge drains on its own, the % turns copper under 15%,
and every pour bubbles live. Each pour is also logged for future stats.

### CO₂ boost for the wine keg

A 12 V normally-closed solenoid valve on a gas line to the wine keg, driven by a relay module.

- Relay module IN → GPIO24, VCC → 5V, GND → GND. Most cheap boards are **active-low**; that's the
  default (`co2_relay_active_high = false`).
- The solenoid must be powered from its own 12 V supply through the relay's COM/NO contacts.
  Put a flyback diode across the solenoid if the relay board doesn't have one.
- Set `co2_relay_pin` on the wine tap in `data/config.toml` (already set to 24 on tap 1). That tap gets
  the **Charge CO2** button on the main screen. Each charge opens the gas for the tap's **Charge time**,
  which you pick in the console (tap → Charge time). `co2_charge_seconds` is the starting value, and
  `co2_max_seconds` caps what the console offers.

**Open CO2 with the handle** (console → tap 1; off by default, needs a calibrated handle sensor) opens
the gas while the tap is open and shuts it when the tap closes. The **Charge CO2** button leaves the main
screen while this is on, and comes back if the sensor stops working; the console keeps its own button.
The gas shuts after `co2_auto_max_seconds` (30 s) even if the handle is still open, and then waits for it
to close. It also shuts within about a second if the sensor stops reading, and doesn't open during
calibration or with no keg on the tap.

Safety: the main-screen button isn't behind the PIN, so anyone pouring wine can use it. Every charge is a
timed pulse with a hard cap (`co2_max_seconds`, default 10 s) enforced by the server, plus a short
cooldown between charges. The relay is forced off when the backend starts and
stops. Keep a regulator with a pressure relief valve upstream of the solenoid. The
relay only opens the gas; it never sets the pressure.

---

## Development

Docker (above) is the easy way. To run without Docker, with the API and UI on one port and hot editing of the frontend:

```bash
cd backend
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
TAPS_MOCK=1 TAPS_DEMO_POURS=1 .venv/bin/python -m taps serve      # http://localhost:8000
.venv/bin/python -m taps demo                                    # in another terminal
```

This uses `../data` by default (`TAPS_DATA_DIR` overrides it). To trigger a pour in mock mode:
`curl -X POST localhost:8000/api/dev/pour/2`. Simulated handle sensors also get **Pretend handle**
buttons on the Sensors screen (closed / half / open), for trying calibration without hardware.

### Project layout

```
docker-compose.yml               backend + frontend (nginx), same shape as Workout Pal
docker-compose.pi-hardware.yml   GPIO passthrough; copy to docker-compose.override.yml on the Pi
taps                             ./taps … → runs the CLI in the backend container
backend/
  taps/
    server.py      FastAPI JSON API (/api/state, /api/beers, /api/taps/{id}/…)
    cli.py         the `taps` command
    logos.py       beer logos in data/logos (shared by the CLI and the Beers screen)
    db.py          SQLite: beers, kegs, taps, pours
    colors.py      SRM / wine color → hex
    config.py      reads data/config.toml
    hardware/      temperature.py (DS18B20), handle.py + mlx90393.py (handle sensors), flow.py (meters),
                   relay.py (CO₂) + mock versions
  config.example.toml   copied to data/config.toml on first start
frontend/
  index.html, static/   chalkboard display + console (plain JS: console.js, climate.js for History,
                        sensors.js for Sensors, beers.js for Beers), bundled font (Barlow Condensed);
                        js/scenery.js + css/scenery.css draw the seasonal scenes
  nginx.conf            serves the UI, proxies /api to the backend
deploy/
  push.sh        rsync to the Pi + docker compose up -d --build
  kiosk.sh       optional Chromium kiosk launcher
data/            config + database (created at runtime)
```

- The display polls `/api/state` once a second, so changes made from the CLI show up right away.
- The CLI and server share the SQLite database. Pours are written as volume *increments*, so the two
  never clobber each other.
- Beers that have been on tap are archived (by `taps rm` or the Beers screen's **Archive**) rather than
  deleted, which keeps keg history intact.
- The display is fluid (sized from the screen's height and width), so it fits any panel. The console
  stacks into a single column on a phone.
