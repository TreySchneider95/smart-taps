/* On-screen management console: swap beers, kick kegs, boost CO2, and (from the header)
   pick the board's appearance and seasonal scene, or see what's wired to the Pi. No typing required,
   except on the Beers screen (beers.js), which is a form meant for a keyboard. */
(function () {
  const app = window.Taps;
  const esc = app.esc;
  const $ = (s, el = document) => el.querySelector(s);
  const IDLE_CLOSE_MS = 120000;

  const ui = {
    open: false,
    pin: "",
    unlocked: false,
    entry: "",
    tapId: null,
    screen: "taps",       // taps | appearance | wiring | climate (History, in climate.js) | sensors (sensors.js) | beers (beers.js)
    beersOpts: {},        // how the Beers screen was opened: { beerId } to edit one, { startNew, forTap } from the picker
    mode: "overview",     // overview | picker | confirm  (on the taps screen)
    filter: "recent",
    beers: [],
    chosen: null,
    kegKey: null,
    fresh: true,
    kickArmed: false,
    lastDetailKey: "",
    look: null,           // appearance being edited: { theme, warmth, scene, surprises }
    wiring: null,         // /api/wiring, fetched when the Wiring screen opens
    wireFocus: null,      // index of the device whose pins are highlighted
    wireDetail: null,     // index of the device whose own wiring diagram is showing
    oldEmpty: true,       // new keg replacing one: did the old one run dry? (for the odometer; handle sensors learn from it)
  };

  const consoleEl = $("#console");
  const body = $("#consoleBody");
  let idleTimer;

  // ---------- plumbing ----------
  async function api(path, data) {
    const res = await fetch(path, {
      method: data === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json", "X-Admin-Pin": ui.pin },
      body: data === undefined ? undefined : JSON.stringify(data),
    });
    const json = await res.json().catch(() => ({}));
    if (res.status === 401) { ui.unlocked = false; ui.pin = ""; render(); }
    if (!res.ok) {
      // a validation error is a list of problems; show the first one readably
      const d = Array.isArray(json.detail) ? json.detail[0]?.msg?.replace(/^Value error, /, "") : json.detail;
      throw new Error(d || `Error ${res.status}`);
    }
    return json;
  }

  let toastTimer;
  function toast(msg, error = false) {
    const t = $("#toast");
    t.textContent = msg;
    t.classList.toggle("error", error);
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (t.hidden = true), 2600);
  }

  app.consoleApi = api;   // for screens in their own files (sensors.js)
  app.toast = toast;

  function bumpIdle() {
    clearTimeout(idleTimer);
    idleTimer = setTimeout(close, IDLE_CLOSE_MS);
  }

  function swatch(b) {
    return b.logo_url ? `<img class="swatch" src="${esc(b.logo_url)}" alt="">` : `<span class="swatch"></span>`;
  }

  function tap() {
    return app.state?.taps.find((t) => t.id === ui.tapId);
  }

  // ---------- open / close ----------
  function open(screen = "taps") {
    ui.open = true;
    ui.unlocked = !app.meta?.pin_required;
    ui.pin = "";
    ui.entry = "";
    ui.tapId = ui.tapId ?? app.state?.taps[0]?.id ?? 1;
    ui.mode = "overview";
    ui.screen = screen;
    consoleEl.hidden = false;
    document.body.classList.add("console-open");
    render();
    bumpIdle();
  }

  function close() {
    app.climate?.unmount();
    app.sensors?.unmount();
    app.beers?.unmount();
    ui.open = false;
    ui.unlocked = false;
    ui.pin = "";
    consoleEl.hidden = true;
    renderOdometer();
    document.body.classList.remove("console-open");
    clearTimeout(idleTimer);
    app.applyAppearance(app.state?.appearance, true); // drop any unsaved preview
  }

  const navBtn = $("#consoleNav");
  const PALETTE = `<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.6" d="M12 3a9 9 0 1 0 0 18c1.4 0 2-1 2-2s-.8-1.6-.8-2.6c0-1.2 1-2 2.2-2H18a3 3 0 0 0 3-3c0-4.6-4-8.4-9-8.4z"/><circle cx="7.5" cy="11" r="1.3" fill="currentColor"/><circle cx="10.5" cy="7" r="1.3" fill="currentColor"/><circle cx="15" cy="7.5" r="1.3" fill="currentColor"/></svg>`;
  const wiringBtn = $("#consoleWiring");
  const PLUG = `<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" d="M9 3v5M15 3v5M6.5 8h11v3.5a5.5 5.5 0 0 1-11 0zM12 17v4"/></svg>`;
  // leaving the Beers screen with unsaved changes takes a second tap
  let leaveArmedAt = 0;
  function mayLeaveBeers() {
    if (ui.screen !== "beers" || !app.beers?.dirty() || Date.now() - leaveArmedAt < 4000) return true;
    leaveArmedAt = Date.now();
    toast("You have unsaved changes. Tap again to drop them.", true);
    return false;
  }

  navBtn.addEventListener("click", () => {
    if (!mayLeaveBeers()) return;
    ui.screen = ui.screen === "taps" ? "appearance" : "taps";
    ui.look = { ...DEFAULT_LOOK, ...(app.state?.appearance || {}) };
    ui.kickArmed = false;
    render();
  });
  const climateBtn = $("#consoleClimate");
  const CHART = `<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" d="M3 20h18M4 15l5-5 4 3 7-7"/></svg>`;
  climateBtn.addEventListener("click", () => {
    ui.screen = "climate";
    ui.kickArmed = false;
    render();
  });
  const sensorsBtn = $("#consoleSensors");
  const MAGNET = `<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" d="M6 4v8a6 6 0 0 0 12 0V4M6 4h4v8a2 2 0 0 0 4 0V4h4M6 8h4M14 8h4"/></svg>`;
  sensorsBtn.addEventListener("click", () => {
    ui.screen = "sensors";
    ui.kickArmed = false;
    render();
  });
  const beersBtn = $("#consoleBeers");
  const GLASS = `<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" d="M6 4h10v15a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2zM16 8h2a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2h-2M6 9h10"/></svg>`;
  function openBeers(opts = {}) {
    ui.screen = "beers";
    ui.beersOpts = opts;
    ui.kickArmed = false;
    render();
  }
  beersBtn.addEventListener("click", () => openBeers());
  wiringBtn.addEventListener("click", () => {
    ui.screen = "wiring";
    ui.wireFocus = null;
    ui.wireDetail = null;
    ui.kickArmed = false;
    render();
  });

  $("#openConsole").addEventListener("click", () => open());
  // tapping the cabinet temperature on the main screen opens its history
  $("#temp").addEventListener("click", () => open("climate"));
  $("#closeConsole").addEventListener("click", () => { if (mayLeaveBeers()) close(); });
  consoleEl.addEventListener("pointerdown", bumpIdle);
  consoleEl.addEventListener("keydown", bumpIdle);   // typing on the Beers screen counts as being here

  // http://<pi>:8000/?console opens straight into the console (handy from a phone)
  if (new URLSearchParams(location.search).has("console")) {
    const wait = setInterval(() => { if (app.state) { clearInterval(wait); open(); } }, 100);
  }

  // ---------- rendering ----------
  function render() {
    if (!ui.open) return;
    if (ui.screen !== "climate") app.climate?.unmount();
    if (ui.screen !== "sensors") app.sensors?.unmount();
    if (ui.screen !== "beers") app.beers?.unmount();
    renderHead();
    if (!ui.unlocked) return renderPin();
    if (ui.screen === "appearance") {
      body.innerHTML = `<div class="look-screen" id="look"></div>`;
      return renderAppearance($("#look"));
    }
    if (ui.screen === "climate") {
      body.innerHTML = `<div class="climate-screen" id="climate"></div>`;
      return app.climate.mount($("#climate"));
    }
    if (ui.screen === "wiring") {
      body.innerHTML = `<div class="wiring-screen" id="wiring"></div>`;
      return renderWiring($("#wiring"));
    }
    if (ui.screen === "sensors") {
      body.innerHTML = `<div class="sensors-screen" id="sensors"></div>`;
      return app.sensors.mount($("#sensors"));
    }
    if (ui.screen === "beers") {
      body.innerHTML = `<div class="beers-screen" id="beers"></div>`;
      return app.beers.mount($("#beers"), ui.beersOpts);
    }
    body.innerHTML = `<div class="tap-list" id="tapList"></div><div class="detail" id="detail"></div>`;
    renderTapList();
    renderDetail();
  }

  function renderHead() {
    const [eyebrow, title] = {
      taps: ["Management", "Tap Console"], appearance: ["Settings", "Appearance"],
      wiring: ["Hardware", "Wiring"], climate: ["Kegerator", "History"], sensors: ["Hardware", "Handle Sensors"],
      beers: ["Library", "Beers"],
    }[ui.screen];
    $("#consoleEyebrow").textContent = eyebrow;
    $("#consoleTitle").textContent = title;
    navBtn.hidden = !ui.unlocked;
    navBtn.innerHTML = ui.screen === "taps" ? `${PALETTE}<span class="btn-label">Appearance</span>` : "‹ Taps";
    navBtn.setAttribute("aria-label", ui.screen === "taps" ? "Appearance" : "Back to taps");
    wiringBtn.hidden = !ui.unlocked || ui.screen !== "taps";
    wiringBtn.innerHTML = `${PLUG}Wiring`;
    climateBtn.hidden = !ui.unlocked || ui.screen !== "taps" || !app.state?.temperature;
    climateBtn.innerHTML = `${CHART}History`;
    sensorsBtn.hidden = !ui.unlocked || ui.screen !== "taps" || !app.state?.taps.some((t) => t.sensor);
    sensorsBtn.innerHTML = `${MAGNET}Sensors`;
    beersBtn.hidden = !ui.unlocked || ui.screen !== "taps";
    beersBtn.innerHTML = `${GLASS}Beers`;
    renderOdometer();
  }

  // ---------- odometer: every beer ever poured here, 16 oz each ----------
  const ODO_WHEELS = 5;   // 4 digits and a tenth; grows past 9,999.9
  const odoEl = $("#odometer");
  let odoShown = null;    // the tenths of a beer on the dial now (null = put away, so it spins up from 0)
  function renderOdometer() {
    const beers = app.state?.beers_drunk;
    odoEl.hidden = !ui.open || !ui.unlocked || beers == null || !["taps", "appearance"].includes(ui.screen);
    if (odoEl.hidden) { odoShown = null; return; }
    const tenths = Math.floor(beers * 10 + 1e-6);   // like a car's: a digit turns once it's earned
    if (tenths === odoShown) return;
    const digits = String(tenths).padStart(ODO_WHEELS, "0");
    if (odoEl.querySelectorAll(".odo__wheel").length !== digits.length) {
      const strip = [...Array(20).keys()].map((n) => `<i>${n % 10}</i>`).join("");   // twice round, so 9 can roll on to 0
      odoEl.innerHTML = `<div class="odo__dial" role="img">${[...digits].map(() => `<span class="odo__wheel"><span class="odo__strip">${strip}</span></span>`).join("")}</div>
        <span class="odo__label">Beers drunk</span>`;
      odoShown = null;
    }
    $(".odo__dial", odoEl).setAttribute("aria-label", `${(tenths / 10).toFixed(1)} beers drunk`);
    const before = String(odoShown ?? 0).padStart(digits.length, "0"), up = tenths >= (odoShown ?? 0);
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    odoEl.querySelectorAll(".odo__strip").forEach((strip, i) => {
      const was = Number(before[i]), is = Number(digits[i]);
      const at = (n) => `translateY(${-n * 5}%)`;   // 20 digits on the strip
      strip.style.transform = at(is);
      if (was === is || still) return;
      const from = !up && is > was ? was + 10 : was, to = up && is < was ? is + 10 : is;
      strip.animate([{ transform: at(from) }, { transform: at(to) }],
        { duration: odoShown == null ? 900 + i * 180 : 700, easing: "cubic-bezier(.3, .8, .3, 1)" });
    });
    odoShown = tenths;
  }

  function renderPin(shake = false) {
    const len = app.meta?.pin_length || 4;
    const dots = Array.from({ length: len }, (_, i) => `<i class="${i < ui.entry.length ? "on" : ""}"></i>`).join("");
    const keys = [1, 2, 3, 4, 5, 6, 7, 8, 9, "", 0, "⌫"]
      .map((k) => (k === "" ? "<span></span>" : `<button data-k="${k}">${k}</button>`)).join("");
    body.innerHTML = `
      <div class="pinpad">
        <div class="eyebrow">Enter PIN</div>
        <div class="pin-dots ${shake ? "shake" : ""}">${dots}</div>
        <div class="keys">${keys}</div>
      </div>`;
    body.querySelectorAll("[data-k]").forEach((b) =>
      b.addEventListener("click", async () => {
        const k = b.dataset.k;
        ui.entry = k === "⌫" ? ui.entry.slice(0, -1) : (ui.entry + k).slice(0, len);
        if (ui.entry.length < len) return renderPin();
        try {
          await api("/api/unlock", { pin: ui.entry });
          ui.pin = ui.entry;
          ui.unlocked = true;
          ui.entry = "";
          render();
        } catch {
          ui.entry = "";
          renderPin(true);
        }
      })
    );
  }

  let tapListKey = "";
  function renderTapList(force = true) {
    const list = $("#tapList");
    if (!list || !app.state) return;
    const key = JSON.stringify([ui.tapId, app.state.taps.map((t) => [t.beer?.id, t.beer?.name, t.beer?.logo_url, t.keg?.id, t.keg && Math.round(t.keg.remaining_pct * 100)])]);
    if (!force && key === tapListKey) return;
    tapListKey = key;
    list.innerHTML = app.state.taps.map((t) => {
      const b = t.beer;
      const pct = b && t.keg ? t.keg.remaining_pct : null;
      return `
        <button class="tap-card ${t.id === ui.tapId ? "selected" : ""}" data-tap="${t.id}" ${b ? `style="--pour:${b.color_hex}"` : ""}>
          ${app.medallionHTML(b, t.id)}
          <div style="flex:1;min-width:0">
            <div class="t-name">${b ? esc(b.name) : "Empty"}</div>
            <div class="t-sub">${b ? esc([b.style, b.abv != null ? b.abv + "%" : null].filter(Boolean).join(" · ")) : "Nothing on tap"}</div>
            ${pct != null ? `<div class="mini-meter"><i style="width:${pct * 100}%"></i></div>` : ""}
          </div>
        </button>`;
    }).join("");
    list.querySelectorAll(".tap-card").forEach((c) =>
      c.addEventListener("click", () => {
        ui.tapId = Number(c.dataset.tap);
        ui.mode = "overview";
        ui.kickArmed = false;
        render();
      })
    );
  }

  function renderDetail() {
    const d = $("#detail");
    const t = tap();
    if (!d || !t) return;
    ui.lastDetailKey = detailKey(t);
    if (ui.mode === "picker") return renderPicker(d, t);
    if (ui.mode === "confirm") return renderConfirm(d, t);

    const b = t.beer;
    if (!b) {
      d.innerHTML = `
        <div class="eyebrow">Tap ${t.id}</div>
        <h2>Empty</h2>
        <div class="sub">Nothing flowing here right now.</div>
        <div style="margin-top:28px" class="actions">
          <button class="btn primary big wide" id="change">Put a beer on tap ${t.id}</button>
        </div>
        ${co2HTML(t)}`;
    } else {
      const facts = [];
      if (t.keg) facts.push(["Tapped", app.tappedAgo(t.keg.tapped_at).replace(/^Tapped /, "")]);
      if (t.keg) facts.push([t.tracked ? "Left" : "Left (est.)", `${Math.round(t.keg.remaining_pct * 100)}% · ${app.remainingText(t).replace(" left", "")}`]);
      if (t.keg) facts.push(["Keg", `${(t.keg.size_ml / 1000).toFixed(1)} L`]);
      d.innerHTML = `
        <div class="eyebrow">Tap ${t.id} · on now</div>
        <h2>${esc(b.name)}</h2>
        <div class="sub">${esc([b.maker, b.style, b.abv != null ? b.abv + "% ABV" : null].filter(Boolean).join(" · "))}</div>
        <div class="facts">${facts.map(([k, v]) => `<div class="fact"><small>${k}</small><b>${esc(v)}</b></div>`).join("")}</div>
        <div class="actions">
          <button class="btn primary big wide" id="change">Change beer</button>
          <button class="btn big" id="fresh">Fresh keg, same beer</button>
          <button class="btn big danger ${ui.kickArmed ? "confirm" : ""}" id="kick">${ui.kickArmed ? "Tap again to confirm" : "Tapped out"}</button>
          <button class="btn big ghost" id="editBeer">Edit beer</button>
        </div>
        ${levelHTML(t)}
        ${bubbleToggleHTML(b)}
        ${co2HTML(t)}`;
      d.querySelectorAll("[data-level]").forEach((c) =>
        c.addEventListener("click", async () => {
          try {
            const r = await api(`/api/taps/${t.id}/level`, { percent: Number(c.dataset.level) });
            toast(`Tap ${t.id} set to ${c.dataset.level}%${r.learned ? " · pour rate adjusted" : ""}`);
          } catch (e) { toast(e.message, true); }
        })
      );
      d.querySelectorAll("[data-bubbles]").forEach((c) =>
        c.addEventListener("click", async () => {
          const on = c.dataset.bubbles === "1";
          if (on === b.bubbles) return;
          try {
            await api(`/api/beers/${b.id}/bubbles`, { on });
            toast(on ? `Bubbles on for ${b.name}` : `${b.name} is still now`);
          } catch (e) { toast(e.message, true); }
        })
      );
      $("#editBeer", d).addEventListener("click", () => openBeers({ beerId: b.id }));
      $("#fresh", d).addEventListener("click", () => {
        ui.chosen = app.state.taps.find((x) => x.id === t.id).beer;
        ui.fresh = true;
        ui.kegKey = null;
        ui.oldEmpty = true;
        ui.mode = "confirm";
        renderDetail();
      });
      $("#kick", d).addEventListener("click", async () => {
        if (!ui.kickArmed) {
          ui.kickArmed = true;
          renderDetail();
          setTimeout(() => { if (ui.kickArmed) { ui.kickArmed = false; renderDetail(); } }, 4000);
          return;
        }
        ui.kickArmed = false;
        try {
          await api(`/api/taps/${t.id}/kick`, {});
          toast(`Tap ${t.id} is tapped out`);
        } catch (e) { toast(e.message, true); }
      });
    }
    $("#change", d).addEventListener("click", openPicker);
    wireCo2(d, t);
  }

  function levelHTML(t) {
    // Without a sensor the gauge is whatever you last set here. With a handle sensor, setting it
    // corrects the count and teaches the tap its pour rate; a flow meter is trusted as is.
    if (t.tracked === "flow" || !t.keg) return "";
    const chips = [100, 75, 50, 25, 10].map((p) => `<button class="chip" data-level="${p}">${p === 100 ? "Full" : p + "%"}</button>`).join("");
    return `
      <div class="panel-row">
        <div class="label"><b>How full is it?</b></div>
        <div class="chips" style="margin:0">${chips}</div>
      </div>`;
  }

  function bubbleToggleHTML(b) {
    return `
      <div class="panel-row">
        <div class="label"><b>Bubbles</b></div>
        <div class="chips" style="margin:0">
          <button class="chip ${b.bubbles ? "on" : ""}" data-bubbles="1">On</button>
          <button class="chip ${!b.bubbles ? "on" : ""}" data-bubbles="0">Off</button>
        </div>
      </div>`;
  }

  function co2HTML(t) {
    if (!t.co2) return "";
    const secs = t.co2.charge_seconds;
    const chips = t.co2.choices
      .map((s) => `<button class="chip ${s === secs ? "on" : ""}" data-charge-time="${s}">${s}s</button>`).join("");
    return `
      <div class="panel-row ${t.co2.active ? "active" : ""}">
        <div class="label">
          <b>Charge CO2${t.co2.active ? " · charging…" : ""}</b>
        </div>
        <button class="btn copper" data-boost ${t.co2.active ? "disabled" : ""}>Charge · ${secs}s</button>
      </div>
      <div class="panel-row">
        <div class="label">
          <b>Charge time</b>
        </div>
        <div class="chips" style="margin:0">${chips}</div>
      </div>${autoCo2HTML(t.co2.auto)}`;
  }

  function autoCo2HTML(auto) {
    if (!auto) return "";
    const note = !auto.on ? "Gas flows while the tap is open, and the button leaves the home screen."
      : auto.working ? `Gas flows while the tap is open, for up to ${auto.max_seconds}s.`
      : "The handle sensor isn't working, so the button is back on the home screen.";
    return `
      <div class="panel-row">
        <div class="label"><b>Open CO2 with the handle</b><div>${note}</div></div>
        <div class="chips" style="margin:0">
          <button class="chip ${auto.on ? "on" : ""}" data-auto-co2="1">On</button>
          <button class="chip ${!auto.on ? "on" : ""}" data-auto-co2="0">Off</button>
        </div>
      </div>`;
  }

  function wireCo2(d, t) {
    d.querySelectorAll("[data-auto-co2]").forEach((c) =>
      c.addEventListener("click", async () => {
        const on = c.dataset.autoCo2 === "1";
        if (on === t.co2.auto.on) return;
        try {
          await api(`/api/taps/${t.id}/co2/auto`, { on });
          t.co2.auto.on = on;
          renderDetail();
          toast(on ? "CO2 opens with the handle" : "CO2 is back on the button");
        } catch (e) { toast(e.message, true); }
      })
    );
    d.querySelectorAll("[data-boost]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        try {
          const r = await api(`/api/taps/${t.id}/co2`, {});
          toast(`CO₂ boost · ${r.seconds}s`);
        } catch (e) { toast(e.message, true); }
      })
    );
    d.querySelectorAll("[data-charge-time]").forEach((c) =>
      c.addEventListener("click", async () => {
        const seconds = Number(c.dataset.chargeTime);
        if (seconds === t.co2.charge_seconds) return;
        try {
          await api(`/api/taps/${t.id}/co2/seconds`, { seconds });
          t.co2.charge_seconds = seconds;
          renderDetail();
          toast(`Charge time · ${seconds}s`);
        } catch (e) { toast(e.message, true); }
      })
    );
  }

  // ---------- appearance (its own screen, from the header button) ----------
  const DEFAULT_LOOK = { theme: "olive", warmth: 0, scene: "auto", surprises: "lively", fizz: "some" };
  const FIZZ_LEVELS = ["few", "some", "lots"];
  const ICONS = {
    off: `<circle cx="16" cy="16" r="10" fill="none" stroke="currentColor" stroke-width="2"/><path d="M9 23L23 9" stroke="currentColor" stroke-width="2"/>`,
    auto: `<rect x="5" y="8" width="22" height="19" rx="3" fill="none" stroke="currentColor" stroke-width="2"/><path d="M5 14H27M11 5v5M21 5v5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><circle cx="16" cy="20.5" r="2.6" fill="currentColor"/>`,
    spring: `<g fill="#F2A7C3">${[0, 72, 144, 216, 288].map((a) => `<circle cx="16" cy="9.5" r="5" transform="rotate(${a} 16 16)"/>`).join("")}</g><circle cx="16" cy="16" r="3.6" fill="#F7D44C"/>`,
    summer: `<g stroke="#F4C430" stroke-width="2.2" stroke-linecap="round">${[0, 45, 90, 135, 180, 225, 270, 315].map((a) => `<path d="M16 3v4" transform="rotate(${a} 16 16)"/>`).join("")}</g><circle cx="16" cy="16" r="6.5" fill="#F4C430"/>`,
    fall: `<path d="M16 3L18.5 9L24 6.5L22 12.5L28 14L22.5 17L24 22L16 19.5L8 22L9.5 17L4 14L10 12.5L8 6.5L13.5 9Z" fill="#E07A2E"/><path d="M16 19V29" stroke="#E07A2E" stroke-width="2" stroke-linecap="round"/>`,
    winter: `<g stroke="#A9D6F0" stroke-width="2" stroke-linecap="round">${[0, 60, 120].map((a) => `<path d="M16 4V28M12 7l4 4l4-4M12 25l4-4l4 4" transform="rotate(${a} 16 16)" fill="none"/>`).join("")}</g>`,
  };
  const SURPRISE_LEVELS = ["calm", "lively", "party"];
  const cap = (w) => w[0].toUpperCase() + w.slice(1);

  function warmthLabel(w) {
    return w === 0 ? "Neutral" : `${w < 0 ? "Cooler" : "Warmer"} ${Math.abs(w)}`;
  }

  function renderAppearance(el) {
    const look = ui.look;
    const colorCards = Object.entries(app.THEMES).map(([key, th]) => `
      <button class="theme-card ${look.theme === key ? "on" : ""}" data-theme="${key}">
        <span class="theme-swatch"></span>
        <span class="theme-name">${esc(th.label)}</span>
      </button>`).join("");
    const now = app.scenery?.seasonOf() || "fall";
    // None, Auto, then every scene scenery.js knows about (seasons first, then themes)
    const scenes = [{ key: "off", label: "None" }, { key: "auto", label: "Auto" }, ...(app.scenery?.catalog || [])];
    const sceneCards = scenes.map(({ key, label, icon }) => `
      <button class="scene-card ${look.scene === key ? "on" : ""}" data-scene="${key}">
        <svg viewBox="0 0 32 32" aria-hidden="true">${icon || ICONS[key] || ""}</svg>
        <span class="name">${esc(label)}</span>
        ${key === "auto" ? `<span class="hint">Now: ${cap(now)}</span>` : ""}
      </button>`).join("");
    const chips = SURPRISE_LEVELS
      .map((k) => `<button class="chip ${look.surprises === k ? "on" : ""}" data-surprises="${k}">${cap(k)}</button>`).join("");
    const fizzChips = FIZZ_LEVELS
      .map((k) => `<button class="chip ${look.fizz === k ? "on" : ""}" data-fizz="${k}">${cap(k)}</button>`).join("");

    el.innerHTML = `
      <section class="look-section">
        <h3>Background color</h3>
        <div class="theme-cards">${colorCards}</div>
        <h3 style="margin-top:22px">Warmth</h3>
        <div class="warmth">
          <span>Cooler</span>
          <input type="range" id="warmth" min="-5" max="5" step="1" value="${look.warmth}" aria-label="Warmth">
          <span>Warmer</span>
        </div>
        <div class="warmth" style="justify-content:center;margin-top:2px"><span class="warmth-value" id="warmthValue">${warmthLabel(look.warmth)}</span></div>
        <h3 style="margin-top:20px">Keg bubbles</h3>
        <div class="chips" style="margin-bottom:6px">${fizzChips}</div>
        <button class="btn ghost" id="resetLook" style="margin-top:14px">Reset everything</button>
      </section>
      <section class="look-section">
        <h3>Season scene</h3>
        <div class="scene-cards">${sceneCards}</div>
        <h3 style="margin-top:22px">Surprises</h3>
        <div class="chips" style="margin-bottom:6px">${chips}</div>
        <div class="look-note">Party also hides how much is left in each keg: guests see a full glass and the tasting notes.</div>
        <button class="btn primary" id="previewSurprise" style="margin-top:16px;width:100%" ${look.scene === "off" ? "disabled" : ""}>
          ${look.scene === "off" ? "Pick a scene to see surprises" : "Show me a surprise"}
        </button>
      </section>`;
    paintSwatches(el);

    el.querySelectorAll("[data-theme]").forEach((c) =>
      c.addEventListener("click", () => {
        if (look.theme === c.dataset.theme) return;
        look.theme = c.dataset.theme;
        el.querySelectorAll("[data-theme]").forEach((x) => x.classList.toggle("on", x === c));
        app.paintAppearance(look);
        saveLook();
      })
    );
    const slider = $("#warmth", el);
    slider.addEventListener("input", () => {   // live preview while dragging
      look.warmth = Number(slider.value);
      $("#warmthValue", el).textContent = warmthLabel(look.warmth);
      paintSwatches(el);
      app.paintAppearance(look);
    });
    slider.addEventListener("change", saveLook); // save when you let go
    el.querySelectorAll("[data-scene]").forEach((c) =>
      c.addEventListener("click", () => {
        if (look.scene === c.dataset.scene) return;
        look.scene = c.dataset.scene;
        saveLook();
        renderAppearance(el);
      })
    );
    el.querySelectorAll("[data-fizz]").forEach((c) =>
      c.addEventListener("click", () => {
        look.fizz = c.dataset.fizz;
        el.querySelectorAll("[data-fizz]").forEach((x) => x.classList.toggle("on", x === c));
        saveLook();
      })
    );
    el.querySelectorAll("[data-surprises]").forEach((c) =>
      c.addEventListener("click", () => {
        look.surprises = c.dataset.surprises;
        el.querySelectorAll("[data-surprises]").forEach((x) => x.classList.toggle("on", x === c));
        saveLook();
      })
    );
    $("#previewSurprise", el).addEventListener("click", () => {
      close();
      setTimeout(() => app.scenery?.play(), 500);
    });
    $("#resetLook", el).addEventListener("click", () => {
      ui.look = { ...DEFAULT_LOOK };
      app.paintAppearance(ui.look);
      saveLook();
      renderAppearance(el);
    });
  }

  // each color card previews its theme at the current warmth
  function paintSwatches(el) {
    el.querySelectorAll("[data-theme]").forEach((c) => {
      const p = app.themePalette(c.dataset.theme, ui.look.warmth);
      const sw = $(".theme-swatch", c);
      sw.style.setProperty("--sw", p["--slate"]);
      sw.style.setProperty("--sw-hi", p["--board-hi"]);
      sw.style.setProperty("--sw-deep", p["--slate-deep"]);
    });
  }

  async function saveLook() {
    try {
      const r = await api("/api/settings/appearance", ui.look);
      if (app.state) app.state.appearance = r.appearance;
      app.applyAppearance(r.appearance, true);
      app.holdAppearance();
    } catch (e) {
      toast(e.message, true);
      app.applyAppearance(app.state?.appearance, true);
    }
  }

  // ---------- picker ----------
  async function openPicker() {
    ui.mode = "picker";
    ui.filter = "recent";
    try {
      ui.beers = await api("/api/beers");
    } catch (e) { toast(e.message, true); }
    renderDetail();
  }

  function filteredBeers() {
    let list = ui.beers.slice();
    if (ui.filter === "az") list.sort((a, b) => a.name.localeCompare(b.name));
    if (ui.filter === "beer") list = list.filter((b) => b.kind === "beer");
    if (ui.filter === "wine") list = list.filter((b) => b.kind === "wine");
    if (ui.filter === "other") list = list.filter((b) => b.kind !== "beer" && b.kind !== "wine");
    return list;
  }

  function renderPicker(d, t) {
    const onTap = new Map(app.state.taps.filter((x) => x.beer).map((x) => [x.beer.id, x.id]));
    const chips = [["recent", "Recent"], ["az", "A – Z"], ["beer", "Beer"], ["wine", "Wine"], ["other", "Other"]]
      .map(([k, label]) => `<button class="chip ${ui.filter === k ? "on" : ""}" data-f="${k}">${label}</button>`).join("");
    const tiles = filteredBeers().map((b) => {
      const where = onTap.get(b.id);
      const sub = [b.style, b.abv != null ? b.abv + "%" : null, b.maker].filter(Boolean).join(" · ");
      const tag = where ? `On tap ${where}` : b.last_tapped_at ? app.tappedAgo(b.last_tapped_at).replace("Tapped", "Last on") : "New";
      return `
        <button class="beer-tile" data-id="${b.id}" style="--pour:${b.color_hex}">
          ${swatch(b)}
          <div style="min-width:0">
            <div class="tag">${esc(tag)}</div>
            <div class="b-name">${esc(b.name)}</div>
            <div class="b-sub">${esc(sub)}</div>
          </div>
        </button>`;
    }).join("");
    d.innerHTML = `
      <div class="picker-head">
        <button class="btn ghost" id="back">‹ Back</button>
        <div class="title">What's going on tap ${t.id}?</div>
      </div>
      <div class="chips">${chips}</div>
      <div class="beer-grid">
        <button class="beer-tile new-tile" id="newBeer"><span class="plus">+</span><div class="b-name">New beer</div></button>
        ${tiles}
      </div>`;
    $("#newBeer", d).addEventListener("click", () => openBeers({
      startNew: true,
      forTap: t.id,
      onCancel: () => { ui.screen = "taps"; ui.mode = "picker"; render(); },
      onTapped: (beer) => {   // saved: straight on to "Tap it" for the tap it was made for
        ui.screen = "taps";
        ui.tapId = t.id;
        ui.chosen = beer;
        ui.fresh = true;
        ui.kegKey = null;
        ui.oldEmpty = true;
        ui.mode = "confirm";
        render();
      },
    }));
    $("#back", d).addEventListener("click", () => { ui.mode = "overview"; renderDetail(); });
    d.querySelectorAll("[data-f]").forEach((c) => c.addEventListener("click", () => { ui.filter = c.dataset.f; renderDetail(); }));
    d.querySelectorAll(".beer-tile").forEach((tile) =>
      tile.addEventListener("click", () => {
        ui.chosen = ui.beers.find((b) => b.id === Number(tile.dataset.id));
        ui.fresh = true;
        ui.kegKey = null;
        ui.oldEmpty = true;
        ui.mode = "confirm";
        renderDetail();
      })
    );
  }

  // ---------- confirm ----------
  function renderConfirm(d, t) {
    const b = ui.chosen;
    const kegs = app.meta?.kegs || [];
    ui.kegKey = ui.kegKey || app.meta?.default_keg || "corny";
    const kegChips = kegs.map((k) => `<button class="chip ${k.key === ui.kegKey ? "on" : ""}" data-keg="${k.key}">${esc(k.label)}</button>`).join("");
    const canRelabel = !!t.keg && t.beer?.id !== b.id;
    const askEmpty = ui.fresh && !!t.keg;
    d.innerHTML = `
      <div class="picker-head">
        <button class="btn ghost" id="back">‹ Back</button>
        <div class="title">Tap ${t.id}</div>
      </div>
      <div class="confirm-card" style="--pour:${b.color_hex}">
        ${swatch(b)}
        <div>
          <div class="b-name" style="font-size:42px;font-weight:700;line-height:1.05">${esc(b.name)}</div>
          <div class="sub">${esc([b.maker, b.style, b.abv != null ? b.abv + "%" : null].filter(Boolean).join(" · "))}</div>
        </div>
      </div>
      ${canRelabel ? `
        <div class="field-label">What happened?</div>
        <div class="chips">
          <button class="chip ${ui.fresh ? "on" : ""}" data-fresh="1">New keg (full)</button>
          <button class="chip ${!ui.fresh ? "on" : ""}" data-fresh="0">Just fix the label</button>
        </div>` : ""}
      ${ui.fresh ? `<div class="field-label">Keg size</div><div class="chips">${kegChips}</div>` : ""}
      ${askEmpty ? `
        <div class="field-label">Old keg</div>
        <div class="chips">
          <button class="chip ${ui.oldEmpty ? "on" : ""}" data-old-empty="1">Ran dry</button>
          <button class="chip ${!ui.oldEmpty ? "on" : ""}" data-old-empty="0">Still had some</button>
        </div>` : ""}
      <div style="margin-top:auto;padding-top:16px">
        <button class="btn primary big" style="width:100%" id="go">Tap it</button>
      </div>`;
    $("#back", d).addEventListener("click", () => { ui.mode = t.beer?.id === b.id && !canRelabel ? "overview" : "picker"; renderDetail(); });
    d.querySelectorAll("[data-keg]").forEach((c) => c.addEventListener("click", () => { ui.kegKey = c.dataset.keg; renderDetail(); }));
    d.querySelectorAll("[data-fresh]").forEach((c) => c.addEventListener("click", () => { ui.fresh = c.dataset.fresh === "1"; renderDetail(); }));
    d.querySelectorAll("[data-old-empty]").forEach((c) => c.addEventListener("click", () => { ui.oldEmpty = c.dataset.oldEmpty === "1"; renderDetail(); }));
    $("#go", d).addEventListener("click", async () => {
      try {
        await api(`/api/taps/${t.id}/assign`, { beer_id: b.id, new_keg: ui.fresh, keg: ui.fresh ? ui.kegKey : null, old_empty: askEmpty && ui.oldEmpty });
        toast(`Tap ${t.id} → ${b.name}`);
        ui.mode = "overview";
        ui.lastDetailKey = "";
      } catch (e) { toast(e.message, true); }
    });
  }

  // ---------- wiring (its own screen: what's plugged into the Pi's 40-pin header) ----------
  // The list comes from [[wiring]] in config.toml; the server adds the GPIO pins the app drives.
  const WIRE_COLORS = ["#8FC1CE", "#E3B95B", "#B99AE8", "#86CB92", "#EE9A8E", "#94A9F2", "#E6E08A"];
  const GPIO_MODES = { live: "Live", simulated: "Simulated", mock: "Mock mode", unused: "Not in use" };
  const wireColor = (i) => WIRE_COLORS[i % WIRE_COLORS.length];

  async function renderWiring(el) {
    el.innerHTML = `<div class="look-hint">Loading…</div>`;
    try {
      ui.wiring = await api("/api/wiring");
    } catch (e) {
      el.innerHTML = `<div class="look-hint">${esc(e.message)}</div>`;
      return;
    }
    paintWiring(el);
  }

  function paintWiring(el) {
    const w = ui.wiring;
    const wired = {};    // pin -> [{ i, name, role }]
    w.devices.forEach((d, i) => d.pins.forEach((p) => (wired[p.pin] ||= []).push({ i, name: d.name, role: p.role })));
    const appUses = {};  // pin -> ["CO2 relay · tap 1", ...]
    w.app_uses.forEach((u) => { if (u.pin) (appUses[u.pin] ||= []).push(u.use); });
    const dimmed = (pin) => ui.wireFocus != null && !(wired[pin] || []).some((o) => o.i === ui.wireFocus);

    const pinDot = (h) => {
      const dev = (wired[h.pin] || [])[0];
      const cls = ["pin", `k-${h.kind}`, dev && "wired", !dev && appUses[h.pin] && "app-only", h.pin === 1 && "square", dimmed(h.pin) && "dim"];
      return `<span class="${cls.filter(Boolean).join(" ")}" ${dev ? `style="--dev:${wireColor(dev.i)}"` : ""}>${h.pin}</span>`;
    };
    const pinLabel = (h, side) => {
      const on = wired[h.pin] || [];
      const lines = on.map((o) => `<b style="color:${wireColor(o.i)}">${esc(o.name)} · ${esc(o.role)}</b>`);
      if (appUses[h.pin]) {
        const uses = esc(appUses[h.pin].join(", "));
        lines.push(on.length ? `<small class="app">App: ${uses}</small>` : `<b class="warn">App: ${uses} · not listed</b>`);
      }
      const name = h.label + (h.alt ? ` · ${h.alt}` : "");
      const cls = ["pin-label", side, !on.length && !appUses[h.pin] && "idle", dimmed(h.pin) && "dim"];
      return `<div class="${cls.filter(Boolean).join(" ")}">${lines.join("")}<small>${esc(name)}</small></div>`;
    };
    let rows = "";
    for (let r = 0; r < 20; r++) {
      const odd = w.header[2 * r], even = w.header[2 * r + 1];
      rows += `${pinLabel(odd, "left")}<div class="pin-pair ${r === 0 ? "first" : r === 19 ? "last" : ""}">${pinDot(odd)}${pinDot(even)}</div>${pinLabel(even, "right")}`;
    }

    const cards = w.devices.map((d, i) => `
      <div class="wire-card ${ui.wireFocus === i ? "on" : ""}" data-wire="${i}" style="--dev:${wireColor(i)}" role="button" tabindex="0">
        <span class="wire-dot"></span>
        <span class="wire-body">
          <b>${esc(d.name)}</b>
          ${d.note ? `<span class="wire-note">${esc(d.note)}</span>` : ""}
          <span class="wire-pins">${d.pins.map((p) => `Pin ${p.pin} · ${esc(p.role)}`).join("<br>")}</span>
        </span>
        ${d.wires.length ? `<button class="btn wire-open ${ui.wireDetail === i ? "on" : ""}" data-detail="${i}">Wiring ›</button>` : ""}
      </div>`).join("");

    const detail = ui.wireDetail != null && w.devices[ui.wireDetail];
    el.innerHTML = `
      <section class="pinout-wrap">
        ${detail ? wiringDetailHTML(detail, ui.wireDetail) : `
        <div class="pinout">${rows}</div>`}
      </section>
      <section class="wire-side">
        <h3>Right now</h3>
        <div class="wire-status" id="wireStatus"></div>
        ${w.problems.length ? `<h3>Check these</h3>${w.problems.map((p) => `<div class="wire-problem">${esc(p)}</div>`).join("")}` : ""}
        <h3>Connected</h3>
        ${cards || `<div class="look-hint">Nothing listed yet.</div>`}
      </section>`;
    paintWiringStatus();
    const repaint = () => { const top = el.scrollTop; paintWiring(el); el.scrollTop = top; };
    el.querySelectorAll("[data-wire]").forEach((c) => {
      // tapping a card highlights its pins on the header (and leaves a diagram)
      const pick = () => {
        const i = Number(c.dataset.wire);
        ui.wireFocus = ui.wireFocus === i && ui.wireDetail == null ? null : i;
        ui.wireDetail = null;
        repaint();
      };
      c.addEventListener("click", pick);
      c.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    });
    el.querySelectorAll("[data-detail]").forEach((b) =>
      b.addEventListener("click", (e) => {
        e.stopPropagation();
        const i = Number(b.dataset.detail);
        ui.wireDetail = ui.wireDetail === i ? null : i;
        ui.wireFocus = ui.wireDetail ?? ui.wireFocus;
        repaint();
        el.scrollTop = 0;
      })
    );
    el.querySelector("[data-back]")?.addEventListener("click", () => { ui.wireDetail = null; repaint(); });
  }

  // ---------- one device's own wiring diagram (its Wiring button) ----------
  // The Pi's pins on the left, the device's parts stacked on the right. Wires from the Pi cross
  // the gap between them; wires between parts loop around the right-hand side, each in its own lane.
  const WIRE_HEX = {
    red: "#e5534b", black: "#1d1f16", yellow: "#e8c547", white: "#ecece4", blue: "#4f8fe6",
    green: "#4cb860", orange: "#e8903a", purple: "#a77be0", gray: "#9a9d90", grey: "#9a9d90",
  };
  const SIGNAL_COLORS = ["yellow", "blue", "green", "white", "purple"];

  // A wire's color: the one in config.toml, else a guess from what it connects.
  function wireHex(wire, n) {
    if (WIRE_HEX[wire.color?.toLowerCase()]) return WIRE_HEX[wire.color.toLowerCase()];
    if (wire.color?.startsWith("#")) return wire.color;
    const text = [wire.from.terminal, wire.from.label, wire.from.role, wire.to.terminal].join(" ");
    if (/gnd|ground|(^|\s)[-−](\s|$)|black/i.test(text)) return WIRE_HEX.black;
    if (/3\.3\s*v/i.test(wire.from.label || "")) return WIRE_HEX.orange;
    if (/5\s*v|vcc|(^|\s)\+(\s|$)|red/i.test(text)) return WIRE_HEX.red;
    return WIRE_HEX[SIGNAL_COLORS[n % SIGNAL_COLORS.length]];
  }

  function wiringDiagramSVG(dev) {
    const ROW = 30, TITLE = 36, PAD = 10, GAP_PARTS = 22, PI_W = 180, PART_W = 210, GAP = 130, LANE = 16;
    const svgEsc = esc;
    const piPins = [...new Map(dev.wires.filter((w) => w.from.part === "Pi").map((w) => [w.from.pin, w.from])).values()]
      .sort((a, b) => a.pin - b.pin);
    const colX = PI_W + GAP;

    // which side of each part terminal has a wire: left = from the Pi, right = to another part
    const side = {};
    const key = (e) => `${e.part}\u0000${e.terminal}`;
    for (const w of dev.wires) {
      if (w.from.part === "Pi") (side[key(w.to)] ||= {}).left = true;
      else { (side[key(w.from)] ||= {}).right = true; (side[key(w.to)] ||= {}).right = true; }
    }

    // stack the parts
    const anchor = {};   // key -> { y, left, right }
    let y = 0;
    const boxes = dev.parts.map((p) => {
      const h = TITLE + p.terminals.length * ROW + PAD;
      const box = { p, y, h };
      p.terminals.forEach((t, i) => {
        anchor[key({ part: p.name, terminal: t })] = { y: y + TITLE + i * ROW + ROW / 2, left: colX, right: colX + PART_W };
      });
      y += h + GAP_PARTS;
      return box;
    });
    const rightH = Math.max(0, y - GAP_PARTS);
    const piH = TITLE + piPins.length * ROW + PAD;
    const piY = Math.max(0, (rightH - piH) / 2);
    piPins.forEach((pp, i) => { anchor[`Pi\u0000${pp.terminal}`] = { y: piY + TITLE + i * ROW + ROW / 2, right: PI_W }; });

    // lanes for part-to-part wires: shortest first, each in the first lane where it doesn't overlap
    const loops = dev.wires.filter((w) => w.from.part !== "Pi").map((w) => {
      const a = anchor[key(w.from)].y, b = anchor[key(w.to)].y;
      return { w, lo: Math.min(a, b), hi: Math.max(a, b) };
    }).sort((p, q) => (p.hi - p.lo) - (q.hi - q.lo));
    const lanes = [];
    for (const l of loops) {
      let k = lanes.findIndex((lane) => lane.every((o) => l.hi + 8 < o.lo || l.lo - 8 > o.hi));
      if (k < 0) { k = lanes.length; lanes.push([]); }
      lanes[k].push(l);
      l.lane = k;
    }
    const laneX = (k) => colX + PART_W + 20 + k * LANE;
    const W = colX + PART_W + (lanes.length ? 20 + lanes.length * LANE : 0) + 8;
    const H = Math.max(rightH, piY + piH) + 4;

    let out = "";
    // boxes
    out += `<rect x="0" y="${piY}" width="${PI_W}" height="${piH}" rx="10" class="wd-box pi"/>`
      + `<text x="14" y="${piY + 23}" class="wd-title">Raspberry Pi</text>`;
    piPins.forEach((pp, i) => {
      const ty = piY + TITLE + i * ROW + ROW / 2;
      out += `<text x="14" y="${ty + 5}" class="wd-term"><tspan class="wd-strong">${svgEsc(pp.terminal)}</tspan> · ${svgEsc(pp.label)}${pp.role ? ` · ${svgEsc(pp.role)}` : ""}</text>`;
    });
    for (const { p, y: by, h } of boxes) {
      out += `<rect x="${colX}" y="${by}" width="${PART_W}" height="${h}" rx="10" class="wd-box"/>`
        + `<text x="${colX + 14}" y="${by + 23}" class="wd-title">${svgEsc(p.name)}</text>`;
      p.terminals.forEach((t, i) => {
        const s = side[key({ part: p.name, terminal: t })] || {};
        const ty = by + TITLE + i * ROW + ROW / 2 + 5;
        if (!s.left && !s.right) {
          out += `<text x="${colX + 18}" y="${ty}" class="wd-term idle">${svgEsc(t)} · not connected</text>`;
        } else if (s.right && !s.left) {
          out += `<text x="${colX + PART_W - 18}" y="${ty}" class="wd-term" text-anchor="end">${svgEsc(t)}</text>`;
        } else {
          out += `<text x="${colX + 18}" y="${ty}" class="wd-term">${svgEsc(t)}</text>`;
        }
      });
    }
    // wires: a light halo under each so dark wires show on the dark board, then the wire
    const paths = [];
    dev.wires.forEach((w, n) => {
      const color = wireHex(w, n);
      if (w.from.part === "Pi") {
        const a = anchor[`Pi\u0000${w.from.terminal}`], b = anchor[key(w.to)];
        const mid = GAP / 2;
        paths.push([`M${a.right},${a.y} C${a.right + mid},${a.y} ${b.left - mid},${b.y} ${b.left},${b.y}`, color, [[a.right, a.y], [b.left, b.y]]]);
      } else {
        const l = loops.find((o) => o.w === w);
        const a = anchor[key(w.from)], b = anchor[key(w.to)];
        const lx = laneX(l.lane), r = Math.min(7, Math.abs(b.y - a.y) / 2), dir = b.y > a.y ? 1 : -1;
        paths.push([`M${a.right},${a.y} H${lx - r} Q${lx},${a.y} ${lx},${a.y + dir * r} V${b.y - dir * r} Q${lx},${b.y} ${lx - r},${b.y} H${b.right}`,
          color, [[a.right, a.y], [b.right, b.y]]]);
      }
    });
    for (const [d] of paths) out += `<path d="${d}" class="wd-halo"/>`;
    for (const [d, c] of paths) out += `<path d="${d}" class="wd-wire" stroke="${c}"/>`;
    const dots = new Map();
    for (const [, , ends] of paths) for (const [x, yy] of ends) dots.set(`${x},${yy}`, [x, yy]);
    for (const [x, yy] of dots.values()) out += `<circle cx="${x}" cy="${yy}" r="5" class="wd-dot"/>`;
    return `<svg class="wd" viewBox="0 0 ${W} ${H}" style="max-width:${W}px" role="img" aria-label="${svgEsc(dev.name)} wiring">${out}</svg>`;
  }

  function wiringDetailHTML(dev, i) {
    const name = (e) => (e.part === "Pi" ? `Pi pin ${e.pin} (${e.label})` : `${e.part} ${e.terminal}`);
    const list = dev.wires.map((w, n) => `
      <div class="wd-conn"><span class="key line" style="--c:${wireHex(w, n)}"></span>${esc(name(w.from))} <span class="arrow">→</span> ${esc(name(w.to))}</div>`).join("");
    return `
      <div class="wd-head">
        <button class="btn ghost wd-back" data-back>‹ All pins</button>
        <div>
          <b><span class="wire-dot" style="--dev:${wireColor(i)}"></span>${esc(dev.name)}</b>
          ${dev.note ? `<div class="look-hint">${esc(dev.note)}</div>` : ""}
        </div>
      </div>
      <div class="wd-wrap">${wiringDiagramSVG(dev)}</div>
      <h3 class="wd-sub">Connections</h3>
      <div class="wd-list">${list}</div>`;
  }

  // Live bits from /api/state, refreshed on every poll while the screen is open.
  function paintWiringStatus() {
    const el = $("#wireStatus");
    if (!el || !ui.wiring) return;
    const mode = GPIO_MODES[ui.wiring.gpio] || ui.wiring.gpio;
    const rows = [["GPIO", mode, "", ui.wiring.gpio === "simulated"]];
    const t = app.state?.temperature;
    if (t) {
      const value = t.value == null ? "No reading" : `${t.value.toFixed(1)}°${t.unit}`;
      rows.push(["Temp probe", t.status === "stale" ? "Stale" : value, "", t.status === "error" || t.status === "stale"]);
    }
    for (const tp of app.state?.taps || []) {
      if (tp.co2) rows.push([`CO2 relay · tap ${tp.id}`, tp.co2.active ? "Open (charging)" : "Closed", "", false]);
      if (tp.sensor) {
        const st = tp.sensor.status, o = tp.sensor.openness;
        const v = st === "ok" ? (o > 0.08 ? `Open ${Math.round(o * 100)}%` : "Closed")
          : { missing: "Not found", error: "Not answering", uncalibrated: "Not calibrated", "open-needed": "Not calibrated",
              disturbed: "Disturbed", waiting: "No readings" }[st] || st;
        rows.push([`Handle sensor · tap ${tp.id}`, v, "", st !== "ok"]);
      }
    }
    el.innerHTML = rows.map(([k, v, hint, bad]) => `
      <div class="wire-stat ${bad ? "bad" : ""}"><span>${esc(k)}</span><b>${esc(v)}</b>${hint ? `<small>${esc(hint)}</small>` : ""}</div>`).join("");
  }

  // ---------- live updates while open ----------
  function detailKey(t) {
    return JSON.stringify([t.beer?.id, t.beer?.name, t.beer?.maker, t.beer?.style, t.beer?.abv, t.beer?.color_hex, t.beer?.logo_url, t.beer?.bubbles, t.keg?.id, t.keg && Math.round(t.keg.remaining_pct * 100), t.co2?.active, t.co2?.charge_seconds, t.co2?.auto?.on, t.co2?.auto?.working]);
  }

  app.onState(() => {
    if (ui.open) renderOdometer();
    if (ui.open && ui.unlocked && ui.screen === "wiring") return paintWiringStatus();
    if (ui.open && ui.unlocked && ui.screen === "climate") return app.climate.tick();
    if (!ui.open || !ui.unlocked || ui.screen !== "taps") return;
    renderTapList(false);
    const t = tap();
    if (ui.mode === "overview" && t && detailKey(t) !== ui.lastDetailKey) renderDetail();
  });
})();
