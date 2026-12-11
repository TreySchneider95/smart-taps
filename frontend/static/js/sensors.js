/* Handle sensors screen (console → Sensors): a live readout of each tap's magnetometer, calibration
   (mark closed, then sweep it open), how much the neighboring handles pull on it, and the pour rate
   it has learned. The work happens on the server (backend/taps/hardware/handle.py). */
(function () {
  const app = window.Taps;
  const esc = app.esc;
  const $ = (s, el = document) => el.querySelector(s);
  const POLL_MS = 300;
  const TRACE_S = 30;
  const OPEN_AT = 0.3;
  const ML_PER_OZ = 29.5735;
  const MEASURE_OZ = [8, 10, 12, 16];

  const ui = { el: null, timer: null, data: null, tapId: null, traces: {}, since: 0, busy: null, structKey: "", seq: 0,
    measureOz: 10, cupOz: null };

  const STATUS = {
    ok: ["Working", "good"], uncalibrated: ["Needs calibrating", "warn"], "open-needed": ["Mark it open", "warn"],
    disturbed: ["Disturbed", "bad"], missing: ["Not found", "bad"], error: ["Not answering", "bad"],
    waiting: ["Waiting for readings", "warn"], off: ["No sensor", ""],
  };
  const statusOf = (s) => (s.address ? STATUS[s.status] || [s.status, ""] : STATUS.off);
  const ml = (v) => (Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(1)} L` : `${Math.round(v)} ml`);
  const when = (t) => new Date(t * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  const pctTxt = (v) => (v == null ? "--" : `${Math.round(v * 100)}%`);
  const oz = (v) => `${(v / ML_PER_OZ).toFixed(1)} oz`;
  const hex = (a) => (a ? `0x${a.toString(16).toUpperCase().padStart(2, "0")}` : "None");

  function tap(id = ui.tapId) { return ui.data?.taps.find((t) => t.id === id); }
  function beerName(id) { return app.state?.taps.find((t) => t.id === id)?.beer?.name || "Empty"; }

  // ---------- polling ----------
  async function poll() {
    const seq = ++ui.seq;
    try {
      const d = await app.consoleApi(`/api/sensors?since=${ui.since}`);
      if (seq !== ui.seq || !ui.el) return;
      for (const t of d.taps) {
        const tr = (ui.traces[t.id] ||= []);
        for (const p of t.trace) if (!tr.length || p[0] > tr[tr.length - 1][0]) tr.push(p);
        while (tr.length && tr[0][0] < d.now - TRACE_S) tr.shift();
      }
      ui.since = Math.max(ui.since, ...d.taps.flatMap((t) => t.trace.map((p) => p[0])), 0);
      ui.data = d;
      ui.tapId = tap() ? ui.tapId : d.taps.find((t) => t.address)?.id ?? d.taps[0]?.id;
      paint();
    } catch (e) {
      if (ui.el && !ui.data) ui.el.innerHTML = `<div class="look-hint" style="padding:24px">${esc(e.message)}</div>`;
    }
  }

  function mount(el) {
    ui.el = el;
    ui.structKey = "";
    ui.since = 0;
    ui.traces = {};
    if (!ui.data) el.innerHTML = `<div class="look-hint" style="padding:24px">Loading…</div>`;
    else paint();
    clearInterval(ui.timer);
    poll();
    ui.timer = setInterval(poll, POLL_MS);
  }

  function unmount() {
    clearInterval(ui.timer);
    ui.timer = null;
    ui.el = null;
  }

  // ---------- painting: the layout is rebuilt only when something structural changes ----------
  function structureKey(d) {
    const t = tap();
    return JSON.stringify([ui.tapId, ui.busy, d.bus.found, d.bus.mode, d.taps.map((x) => [x.address, x.status]),
      t && [{ ...t.calibration, drift_pct: null }, t.rate, t.learned_l, t.lessons.length, t.lessons[0]?.ts, t.neighbors.map((n) => [n.tap, Math.round(n.ut)]),
        t.simulated, t.keg && t.keg.watched, !!t.keg, t.measure && Math.min(t.measure.pours, 1), t.measured_pours, t.dry_left > 0],
      ui.measureOz, ui.cupOz]);
  }

  function paint() {
    const d = ui.data;
    if (!ui.el || !d) return;
    const key = structureKey(d);
    if (key !== ui.structKey) {
      ui.structKey = key;
      const top = $(".detail", ui.el)?.scrollTop || 0;
      ui.el.innerHTML = `<div class="tap-list" id="sensList"></div><div class="detail sens-detail" id="sensDetail"></div>`;
      renderList();
      renderDetail();
      $(".detail", ui.el).scrollTop = top;
    }
    paintLive();
  }

  function renderList() {
    const list = $("#sensList", ui.el);
    list.innerHTML = ui.data.taps.map((t) => {
      const [label, cls] = statusOf(t);
      return `
        <button class="tap-card sens-card ${t.id === ui.tapId ? "selected" : ""}" data-tap="${t.id}">
          ${app.medallionHTML(null, t.id)}
          <div style="flex:1;min-width:0">
            <div class="t-name">${esc(beerName(t.id))}</div>
            <div class="t-sub"><span class="sens-pill ${cls}">${esc(label)}</span> ${esc(hex(t.address))}</div>
            <div class="mini-meter sens-meter"><i data-live-bar="${t.id}"></i></div>
          </div>
        </button>`;
    }).join("") + busHTML();
    list.querySelectorAll("[data-tap]").forEach((c) =>
      c.addEventListener("click", () => { ui.tapId = Number(c.dataset.tap); ui.structKey = ""; paint(); }));
  }

  function busHTML() {
    const b = ui.data.bus;
    const mode = { live: "Live", simulated: "Simulated", mock: "Mock mode" }[b.mode] || b.mode;
    return `
      <div class="sens-bus">
        <div><span>I2C bus ${b.bus}</span><b>${esc(mode)}</b></div>
        <div><span>Found</span><b>${b.found.length ? esc(b.found.join(" · ")) : "Nothing"}</b></div>
        ${b.error ? `<div class="bad">${esc(b.error)}</div>` : ""}
      </div>`;
  }

  function renderDetail() {
    const d = $("#sensDetail", ui.el);
    const t = tap();
    if (!t) { d.innerHTML = `<div class="look-hint">No taps have a handle sensor.</div>`; return; }
    const [label, cls] = statusOf(t);
    const c = t.calibration;
    const calibrated = c.closed && c.open;
    const busy = ui.busy;
    d.innerHTML = `
      <div class="eyebrow">Tap ${t.id} · ${esc(hex(t.address))}${t.simulated ? " · simulated" : ""}</div>
      <h2 class="sens-title"><span data-live="title">${esc(label)}</span></h2>
      ${t.error && t.status === "error" ? `<div class="sens-warn">${esc(t.error)}</div>` : ""}
      <div class="sens-grid">
        <section>
          <h3>Live</h3>
          <div class="sens-gauge">
            <div class="sens-gauge-track"><i data-live="fill"></i><b class="mark" style="left:${OPEN_AT * 100}%"></b></div>
            <div class="sens-gauge-labels"><span>Closed</span><span data-live="pct">--</span><span>Open</span></div>
          </div>
          <svg class="sens-trace" viewBox="0 0 300 70" preserveAspectRatio="none" data-live="trace"></svg>
          <div class="sens-read">
            <div><small>X</small><b data-live="x">--</b></div>
            <div><small>Y</small><b data-live="y">--</b></div>
            <div><small>Z</small><b data-live="z">--</b></div>
            <div><small>Total</small><b data-live="mag">--</b></div>
            <div><small>Off path</small><b data-live="off">--</b></div>
            <div><small>This pour</small><b data-live="pour">--</b></div>
          </div>
          <div class="sens-warn" data-live="sat" hidden>Saturated: the magnet is too strong this close. Raise resolution in config.toml.</div>
          ${t.simulated ? `
            <div class="panel-row">
              <div class="label"><b>Pretend handle</b></div>
              <div class="chips" style="margin:0">
                ${[["Closed", 0], ["Half", 0.5], ["Open", 1]].map(([l, v]) => `<button class="chip" data-sim="${v}">${l}</button>`).join("")}
              </div>
            </div>` : ""}

          <h3>Calibrate</h3>
          <div class="sens-steps">
            <button class="btn big ${c.closed && !busy ? "" : "primary"}" data-cal="closed" ${busy || !t.address || t.status === "missing" || t.status === "error" ? "disabled" : ""}>
              ${busy === "closed" ? "Hold still…" : `${c.closed ? "✓ " : ""}1 · Mark closed`}</button>
            <button class="btn big ${c.closed && !c.open ? "primary" : ""}" data-cal="open" ${busy || !c.closed || t.status === "missing" || t.status === "error" ? "disabled" : ""}>
              ${busy === "open" ? "Pull slowly open, then hold…" : `${c.open ? "✓ " : ""}2 · Sweep open`}</button>
          </div>
          <div class="sens-note">${busy === "open" ? "Slowly, all the way, then hold it there." : "No beer needed. Keep the other handles closed."}</div>
          <div class="panel-row sens-dry ${t.dry_left > 0 ? "on" : ""}">
            <div class="label"><b>Dry test</b><div>${t.dry_left > 0
              ? `On: pulls are shown, not poured from the keg · <span data-live="dry">--</span>`
              : "For testing with no beer hooked up: pulls won't count as pours."}</div></div>
            <button class="chip ${t.dry_left > 0 ? "on" : ""}" data-dry="${t.dry_left > 0 ? 0 : 1}">${t.dry_left > 0 ? "On" : "Off"}</button>
          </div>
          ${calibrated ? `
            <div class="sens-facts">
              <div><small>Calibrated</small><b>${c.at ? esc(when(c.at)) : "--"}</b></div>
              <div><small>Travel</small><b>${c.span} µT</b></div>
              <div><small>Path</small><b>${c.path_points ? `${c.path_points} point${c.path_points === 1 ? "" : "s"}` : "Straight"}</b></div>
              <div><small>Drift</small><b class="${c.needs_recal ? "bad" : ""}"><span data-live="drift">--</span>${c.needs_recal ? " · recalibrate" : ""}</b></div>
            </div>` : ""}
        </section>
        <section>
          <h3>Neighbors</h3>
          ${neighborsHTML(t)}

          <h3>Pour rate</h3>
          <div class="sens-facts">
            <div><small>Full open</small><b>${t.rate} ml/s</b></div>
            <div><small>Learned from</small><b>${learnedFrom(t)}</b></div>
            ${t.keg ? `<div><small>Since level known</small><b><span data-live="since">--</span>${t.keg.watched ? "" : " · not watched"}</b></div>` : ""}
          </div>
          ${t.keg && t.keg.watched && calibrated ? `
            <button class="btn ghost" data-recount>Recount this keg at ${t.rate} ml/s</button>
            <div class="sens-note">Counts everything poured since the level was last known again at the current rate.
              A flow measurement does this on its own.</div>` : ""}
          ${measureHTML(t, calibrated)}
          ${lessonsHTML(t)}
          <button class="btn ghost" data-reset="learning" ${t.learned_l || t.measured_pours ? "" : "disabled"}>Reset pour rate</button>

          <h3>Address</h3>
          <div class="chips">
            ${[0x18, 0x19, 0x1a, 0x1b, 0].map((a) => {
              const found = a && ui.data.bus.found.includes(hex(a));
              const other = a && ui.data.taps.find((x) => x.id !== t.id && x.address === a);
              return `<button class="chip ${t.address === (a || null) ? "on" : ""} ${found ? "found" : ""}" data-addr="${a}" ${other ? "disabled" : ""}>
                ${hex(a)}${found ? " ●" : ""}${other ? ` · tap ${other.id}` : ""}</button>`;
            }).join("")}
          </div>
        </section>
      </div>`;

    d.querySelectorAll("[data-cal]").forEach((b) => b.addEventListener("click", () => calibrate(t.id, b.dataset.cal)));
    d.querySelectorAll("[data-sim]").forEach((b) => b.addEventListener("click", () => act(`/api/dev/handle/${t.id}`, { open: Number(b.dataset.sim) })));
    d.querySelectorAll("[data-addr]").forEach((b) => b.addEventListener("click", () => {
      const a = Number(b.dataset.addr) || null;
      if (a === t.address) return;
      act(`/api/sensors/${t.id}/address`, { address: a }, `Tap ${t.id} · ${hex(a)}`);
    }));
    d.querySelectorAll("[data-oz]").forEach((b) => b.addEventListener("click", () => {
      ui.measureOz = Number(b.dataset.oz);
      ui.cupOz = null;
      paint();
    }));
    d.querySelectorAll("[data-cup]").forEach((b) => b.addEventListener("click", () => {
      ui.cupOz = Math.max(0.5, cupOz() + Number(b.dataset.cup));
      paint();
    }));
    $("[data-dry]", d)?.addEventListener("click", (e) => {
      const on = e.currentTarget.dataset.dry === "1";
      act(`/api/sensors/${t.id}/dry`, { on }, on ? `Tap ${t.id}: dry test on, nothing will be counted` : `Tap ${t.id}: dry test off`);
    });
    $("[data-measure=start]", d)?.addEventListener("click", () => {
      ui.cupOz = null;
      act(`/api/sensors/${t.id}/measure`, { action: "start" });
    });
    $("[data-measure=cancel]", d)?.addEventListener("click", () => act(`/api/sensors/${t.id}/measure`, { action: "cancel" }, "Measured pour cancelled"));
    $("[data-measure=finish]", d)?.addEventListener("click", () => finishMeasure(t.id));
    $("[data-recount]", d)?.addEventListener("click", async () => {
      try {
        const r = await app.consoleApi(`/api/sensors/${t.id}/recount`, {});
        const oz = Math.abs(r.change_ml) / ML_PER_OZ;
        app.toast(oz < 0.5 ? `Tap ${t.id}: already right` : `Tap ${t.id}: ${oz.toFixed(0)} oz ${r.change_ml < 0 ? "back in the keg" : "more poured than it thought"}`);
      } catch (e) { app.toast(e.message, true); }
      ui.structKey = "";
      poll();
    });
    $("[data-reset=learning]", d)?.addEventListener("click", () => act(`/api/sensors/${t.id}/reset-learning`, {}, "Pour rate reset"));
    $("[data-reset=neighbors]", d)?.addEventListener("click", () => act(`/api/sensors/${t.id}/reset-neighbors`, {}, "Neighbor filter cleared"));
  }

  // ---------- calibration step 3: pour a known amount into a measuring cup ----------
  const cupOz = () => ui.cupOz ?? ui.measureOz;

  function measureHTML(t, calibrated) {
    const m = t.measure;
    const canMeasure = calibrated && !ui.busy && t.status !== "missing" && t.status !== "error";
    if (!m) {
      return `
        <div class="sens-measure">
          <div class="sens-measure-head">
            <b>${t.measured_pours ? "✓ " : ""}Measure the flow</b>
            <small>Needs beer hooked up. Pour a known amount into a measuring cup so the rate is measured,
              not guessed. Do it any time after the handle is calibrated; calibrating again keeps it.</small>
          </div>
          <div class="chips">
            ${MEASURE_OZ.map((v) => `<button class="chip ${v === ui.measureOz ? "on" : ""}" data-oz="${v}">${v} oz</button>`).join("")}
          </div>
          <button class="btn big ${calibrated && !t.measured_pours ? "primary" : ""}" data-measure="start" ${canMeasure ? "" : "disabled"}>
            Pour ${ui.measureOz} oz</button>
          ${calibrated ? "" : `<div class="sens-note">Calibrate the handle first (steps 1 and 2, no beer needed).</div>`}
        </div>`;
    }
    if (!m.pours) {
      return `
        <div class="sens-measure armed">
          <div class="sens-measure-head">
            <b>Pour ${ui.measureOz} oz into a measuring cup</b>
            <small>Pull the handle like you normally would. Stop at the line, or close to it.</small>
          </div>
          <div class="sens-facts"><div><small>Counted so far</small><b data-live="measured">--</b></div></div>
          <button class="btn ghost" data-measure="cancel">Cancel</button>
        </div>`;
    }
    return `
      <div class="sens-measure armed">
        <div class="sens-measure-head">
          <b>How much is in the cup?</b>
          <small>Read it once the foam settles. Still short? Pour more; it adds on.</small>
        </div>
        <div class="sens-cup">
          <button class="btn" data-cup="-0.5">−</button>
          <b>${cupOz().toFixed(1)} oz</b>
          <button class="btn" data-cup="0.5">+</button>
        </div>
        <div class="sens-facts"><div><small>Counted at current rate</small><b data-live="measured">--</b></div></div>
        <div class="sens-steps">
          <button class="btn big primary" data-measure="finish">Use ${cupOz().toFixed(1)} oz</button>
          <button class="btn big" data-measure="cancel">Cancel</button>
        </div>
      </div>`;
  }

  async function finishMeasure(tapId) {
    try {
      const r = await app.consoleApi(`/api/sensors/${tapId}/measure`, { action: "finish", ml: cupOz() * ML_PER_OZ });
      const l = r.lesson;
      const fix = l.recount_ml == null || Math.abs(l.recount_ml) < ML_PER_OZ / 2 ? ""
        : ` · keg recounted (${Math.round(Math.abs(l.recount_ml) / ML_PER_OZ)} oz ${l.recount_ml < 0 ? "back" : "more"})`;
      app.toast(l.used ? `Tap ${tapId}: pour rate ${Math.round(l.rate_before)} → ${Math.round(l.rate_after)} ml/s${fix}` : l.note, !l.used);
    } catch (e) { app.toast(e.message, true); }
    ui.cupOz = null;
    ui.structKey = "";
    poll();
  }

  // learned_l is the weight behind the rate; each measured pour counts as MEASURE_WEIGHT_L of it
  const MEASURE_WEIGHT_L = 8;
  function learnedFrom(t) {
    if (!t.measured_pours) return t.learned_l ? `${t.learned_l} L of kegs` : "Nothing yet";
    const pours = `${t.measured_pours} measured pour${t.measured_pours === 1 ? "" : "s"}`;
    return t.learned_l > t.measured_pours * MEASURE_WEIGHT_L + 0.5 ? `${pours} + kegs` : pours;
  }

  function neighborsHTML(t) {
    if (!t.neighbors.length) return `<div class="sens-note">Measured when a neighbor is swept open, and on its pours.</div>`;
    return `
      <div class="sens-neighbors">
        ${t.neighbors.map((n) => `
          <div class="sens-nb ${n.pct != null && n.pct >= 15 ? "strong" : ""}">
            <span>Tap ${n.tap}</span>
            <b>${n.ut} µT${n.pct != null ? ` · ${n.pct}% of travel` : ""}</b>
            <small data-live-nb="${n.tap}">Filtered out</small>
          </div>`).join("")}
      </div>
      <button class="btn ghost" data-reset="neighbors">Clear neighbor filter</button>`;
  }

  function lessonsHTML(t) {
    if (!t.lessons.length) return "";
    return `<div class="sens-lessons">${t.lessons.map((l) => {
      if (l.kind === "measured") {
        const res = l.used ? `${Math.round(l.rate_before)} → ${Math.round(l.rate_after)} ml/s` : esc(l.note || "Not used");
        return `<div class="sens-lesson ${l.used ? "" : "skip"}"><span>${esc(when(l.ts))} · Measured pour</span>
          <b>${esc(`${oz(l.actual_ml)} in the cup, counted ${oz(l.estimated_ml)}`)}</b><small>${res}</small></div>`;
      }
      const what = l.kind === "empty" ? "Marked empty" : "Level set";
      const off = l.size_ml ? (l.actual_ml - l.estimated_ml) / l.size_ml : 0;
      const miss = l.kind === "empty"
        ? (off >= 0 ? `showed ${pctTxt(off)} left` : `ran ${pctTxt(-off)} past empty`)
        : `counted ${ml(l.estimated_ml)}, really ${ml(l.actual_ml)}`;
      const result = l.used ? `${Math.round(l.rate_before)} → ${Math.round(l.rate_after)} ml/s` : esc(l.note || "Not used");
      return `<div class="sens-lesson ${l.used ? "" : "skip"}"><span>${esc(when(l.ts))} · ${what}</span><b>${esc(miss)}</b><small>${result}</small></div>`;
    }).join("")}</div>`;
  }

  // ---------- live values, updated in place on every poll ----------
  function paintLive() {
    for (const s of ui.data.taps) {
      const bar = $(`[data-live-bar="${s.id}"]`, ui.el);
      if (bar) bar.style.width = `${Math.max(0, Math.min(1, s.openness ?? 0)) * 100}%`;
    }
    const t = tap();
    const d = $("#sensDetail", ui.el);
    if (!t || !d) return;
    const set = (k, v) => { const e = $(`[data-live="${k}"]`, d); if (e) e.textContent = v; };
    const f = t.field;
    set("x", f ? `${f[0].toFixed(0)} µT` : "--");
    set("y", f ? `${f[1].toFixed(0)} µT` : "--");
    set("z", f ? `${f[2].toFixed(0)} µT` : "--");
    set("mag", t.magnitude != null ? `${t.magnitude.toFixed(0)} µT` : "--");
    set("off", t.off_path != null ? pctTxt(t.off_path) : "--");
    set("pour", t.pour_ml != null ? ml(t.pour_ml) : "--");
    if (t.measure) set("measured", oz(t.measure.counted_ml + (t.pour_ml || 0)));
    set("since", t.keg ? ml(t.keg.since_known_ml) : "--");
    set("drift", `${t.calibration.drift_pct ?? 0}%`);
    set("pct", t.openness != null ? pctTxt(Math.max(0, t.openness)) : "--");
    const [label] = statusOf(t);
    if (t.dry_left > 0) set("dry", `${Math.ceil(t.dry_left / 60)} min left`);
    const pourWord = t.dry_left > 0 ? "Dry pull" : "Pouring";
    set("title", t.status === "ok" ? (t.pouring ? `${pourWord} · ${pctTxt(t.openness)} open` : t.openness > 0.08 ? `${pctTxt(t.openness)} open` : "Closed") : label);
    const fill = $(`[data-live="fill"]`, d);
    if (fill) {
      fill.style.width = `${Math.max(0, Math.min(1, t.openness ?? 0)) * 100}%`;
      fill.classList.toggle("pouring", !!t.pouring);
    }
    const sat = $(`[data-live="sat"]`, d);
    if (sat) sat.hidden = !t.saturated;
    for (const n of t.neighbors) {
      const e = $(`[data-live-nb="${n.tap}"]`, d);
      if (e) e.textContent = n.removing_ut >= 1 ? `Removing ${n.removing_ut.toFixed(0)} µT now` : "Filtered out";
    }
    paintTrace($(`[data-live="trace"]`, d), ui.traces[t.id] || [], ui.data.now);
  }

  function paintTrace(svgEl, pts, now) {
    if (!svgEl) return;
    const W = 300, H = 70, y = (s) => H - 4 - (Math.max(-0.1, Math.min(1.15, s)) + 0.1) / 1.25 * (H - 8);
    const x = (t) => W - (now - t) / TRACE_S * W;
    const line = pts.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join("");
    svgEl.innerHTML = `
      <line x1="0" x2="${W}" y1="${y(0)}" y2="${y(0)}" class="base"/>
      <line x1="0" x2="${W}" y1="${y(1)}" y2="${y(1)}" class="base"/>
      <line x1="0" x2="${W}" y1="${y(OPEN_AT)}" y2="${y(OPEN_AT)}" class="thresh"/>
      ${line ? `<path d="${line}" class="trace"/>` : ""}`;
  }

  // ---------- actions ----------
  async function act(path, body, msg) {
    try {
      await app.consoleApi(path, body);
      if (msg) app.toast(msg);
      ui.structKey = "";
      poll();
    } catch (e) { app.toast(e.message, true); }
  }

  async function calibrate(tapId, step) {
    ui.busy = step;
    ui.structKey = "";
    paint();
    try {
      await app.consoleApi(`/api/sensors/${tapId}/calibrate`, { step });
      app.toast(step === "closed" ? `Tap ${tapId}: closed marked. Now sweep it open.` : `Tap ${tapId} calibrated`);
    } catch (e) { app.toast(e.message, true); }
    ui.busy = null;
    ui.structKey = "";
    poll();
  }

  app.sensors = { mount, unmount };
})();
