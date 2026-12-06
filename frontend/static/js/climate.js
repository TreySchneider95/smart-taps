/* Kegerator history screen (console → History): temperature over the last 1, 4 or 6 hours, day or week,
   when the compressor ran, readings thrown away as glitches, and energy use month by month. Charts are plain SVG (works offline).
   The compressor isn't measured directly; the server works it out from the temperature (climate.py). */
(function () {
  const app = window.Taps;
  const esc = app.esc;
  const $ = (s, el = document) => el.querySelector(s);
  const SVGNS = "http://www.w3.org/2000/svg";
  const BLUE = "#3987e5";    // temperature line, energy bars
  const AMBER = "#c98500";   // compressor running
  const RED = "#e5534b";     // readings thrown away as glitches
  const REFRESH_MS = 30000;
  // time ranges for the temperature tab: menu label, "last …" wording, minutes between x-axis marks
  const RANGES = {
    hour: { label: "1 hour", span: "hour", tick: 10 },
    "4h": { label: "4 hours", span: "4 hours", tick: 30 },
    "6h": { label: "6 hours", span: "6 hours", tick: 60 },
    day: { label: "1 day", span: "24 hours", tick: 180 },
    week: { label: "1 week", span: "7 days", tick: 0 },   // 0 = a mark at each midnight
  };

  const ui = { tab: "temp", range: "hour", overlay: false, removed: false, sheet: null, year: null, table: false, data: null, months: null, el: null, fetchedAt: 0, seq: 0, metric: "kwh" };

  // ---------- formatting ----------
  const deg = (v, unit) => (v == null ? "--" : `${v.toFixed(1)}°${unit}`);
  const pct = (v) => (v == null ? "--" : `${Math.round(v * 100)}%`);
  const kwh = (v) => (v == null ? "--" : v < 1 ? `${Math.round(v * 1000)} Wh` : `${v.toFixed(v < 10 ? 2 : 1)} kWh`);
  const money = (v) => {
    if (v == null) return "--";
    if (v >= 100) return `$${Math.round(v)}`;
    if (v >= 1 || v === 0) return `$${v.toFixed(2)}`;
    return `${+(v * 100).toFixed(v < 0.1 ? 1 : 0)}¢`;   // an hour of compressor is a fraction of a cent
  };
  const cents = (v) => (v == null ? "--" : `${(v * 100).toFixed(2)}¢/kWh`);
  const hours = (h) => (h < 1 ? `${Math.round(h * 60)} min` : `${h.toFixed(h < 10 ? 1 : 0)} h`);
  const fullTime = (t) => new Date(t * 1000).toLocaleString(undefined,
    { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });
  const glitchKind = (k) => (k === "range" ? "Impossible value" : "Lone spike");
  // where a thrown-away reading sits against CO2 charges: [text, class]
  const co2Text = (co2) => {
    if (co2 === "unknown") return ["Before CO₂ charges were recorded", ""];
    if (!co2) return ["No CO₂ charge within a minute", ""];
    const tap = `tap ${co2.tap_id}`;
    if (co2.offset === 0) return [`During a CO₂ charge (${tap})`, "hit"];
    const sec = Math.max(1, Math.round(Math.abs(co2.offset)));
    return [`${sec} s ${co2.offset < 0 ? "before" : "after"} a CO₂ charge (${tap})`, "near"];
  };
  const timeLabel = (t, withDay) => {
    const d = new Date(t * 1000);
    const hm = d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
    return withDay ? `${d.toLocaleDateString(undefined, { weekday: "short" })} ${hm}` : hm;
  };

  function niceStep(span, target) {
    const raw = span / target;
    const pow = 10 ** Math.floor(Math.log10(raw));
    return [1, 2, 2.5, 5, 10].map((m) => m * pow).find((s) => s >= raw) || raw;
  }

  function svg(tag, attrs = {}, parent) {
    const n = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (parent) parent.appendChild(n);
    return n;
  }

  // ---------- data ----------
  async function load() {
    const el = ui.el;
    if (!el) return;
    const seq = ++ui.seq;   // a quick second tap wins over a slower first request
    el.classList.add("loading");
    try {
      if (ui.tab === "temp") {
        const data = await (await fetchOk(`/api/climate?range=${ui.range}`)).json();
        if (seq !== ui.seq) return;
        ui.data = data;
      } else {
        const months = await (await fetchOk(`/api/climate/months${ui.year ? `?year=${ui.year}` : ""}`)).json();
        if (seq !== ui.seq) return;
        ui.months = months;
        ui.year = months.year;
      }
      ui.fetchedAt = Date.now();
      paint();
    } catch (e) {
      if (seq === ui.seq) $(".climate-body", el).innerHTML = `<div class="climate-empty">${esc(e.message)}</div>`;
    } finally {
      if (seq === ui.seq) el.classList.remove("loading");
    }
  }

  async function fetchOk(url) {
    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `Error ${res.status}`);
    return res;
  }

  // ---------- frame ----------
  function mount(el) {
    ui.el = el;
    // every visit starts on the last hour, without the compressor overlay
    Object.assign(ui, { tab: "temp", range: "hour", overlay: false, removed: false, sheet: null, table: false, metric: "kwh", year: null });
    el.innerHTML = `
      <div class="climate-bar" id="climateBar"></div>
      <div class="climate-tiles" id="climateTiles"></div>
      <div class="climate-body"></div>
      <div class="climate-foot" id="climateFoot"></div>
      <div class="climate-sheet" id="climateSheet" hidden></div>`;
    paintBar();
    load();
  }

  function paintBar() {
    const bar = $("#climateBar", ui.el);
    document.removeEventListener("pointerdown", outside, true);   // a repaint replaces any open menu
    const chip = (attr, val, label, on) => `<button class="chip ${on ? "on" : ""}" ${attr}="${val}">${label}</button>`;
    let html = `<div class="chips seg">${chip("data-tab", "temp", "Temperature", ui.tab === "temp")}${chip("data-tab", "power", "Power", ui.tab === "power")}</div>`;
    if (ui.tab === "temp") {
      html += `<div class="dropdown"><button class="chip on dd-btn" data-dd aria-haspopup="listbox" aria-expanded="false">${RANGES[ui.range].label}</button>
        <div class="dd-menu" role="listbox" hidden>${Object.entries(RANGES).map(([r, v]) =>
          `<button class="dd-item ${ui.range === r ? "on" : ""}" role="option" aria-selected="${ui.range === r}" data-range="${r}">${v.label}</button>`).join("")}</div></div>`;
      html += `<button class="chip toggle ${ui.overlay ? "on" : ""}" data-overlay>Compressor</button>`;
      const n = ui.data?.glitches?.length || 0;
      html += `<div class="chips seg"><button class="chip toggle removed-toggle ${ui.removed ? "on" : ""}" data-removed>Removed${n ? ` <span class="count">${n}</span>` : ""}</button>`
        + `<button class="chip info-btn" data-glitch-info aria-label="Removed readings">i</button></div>`;
    } else {
      const years = ui.months?.years || [];
      html += `<div class="chips seg">${years.map((y) => chip("data-year", y, y, y === ui.year)).join("")}</div>`;
      if (ui.months?.electricity && !ui.table) {
        html += `<div class="chips seg">${chip("data-metric", "kwh", "kWh", ui.metric === "kwh")}${chip("data-metric", "cost", "Cost", ui.metric === "cost")}</div>`;
      }
      html += `<div class="chips seg">${chip("data-view", "chart", "Chart", !ui.table)}${chip("data-view", "table", "Table", ui.table)}</div>`;
    }
    bar.innerHTML = html;
    bar.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => { ui.tab = b.dataset.tab; paintBar(); load(); }));
    bar.querySelectorAll("[data-range]").forEach((b) => b.addEventListener("click", () => {
      closeMenu();
      if (ui.range === b.dataset.range) return;
      ui.range = b.dataset.range; paintBar(); load();
    }));
    const dd = $("[data-dd]", bar);
    if (dd) dd.addEventListener("click", (e) => {
      e.stopPropagation();
      const menu = dd.nextElementSibling;
      if (!menu.hidden) return closeMenu();
      menu.hidden = false;
      dd.setAttribute("aria-expanded", "true");
      // close on the next touch anywhere outside the menu
      document.addEventListener("pointerdown", outside, true);
    });
    bar.querySelectorAll("[data-year]").forEach((b) => b.addEventListener("click", () => { ui.year = Number(b.dataset.year); paintBar(); load(); }));
    bar.querySelectorAll("[data-metric]").forEach((b) => b.addEventListener("click", () => { ui.metric = b.dataset.metric; paintBar(); paint(); }));
    bar.querySelectorAll("[data-view]").forEach((b) => b.addEventListener("click", () => { ui.table = b.dataset.view === "table"; paintBar(); paint(); }));
    const ov = $("[data-overlay]", bar);
    if (ov) ov.addEventListener("click", () => { ui.overlay = !ui.overlay; paintBar(); paint(); });
    const rm = $("[data-removed]", bar);
    if (rm) rm.addEventListener("click", () => { ui.removed = !ui.removed; paint(); });
    const info = $("[data-glitch-info]", bar);
    if (info) info.addEventListener("click", openSheet);
  }

  function outside(e) {
    if (!e.target.closest(".dropdown")) closeMenu();
  }

  function closeMenu() {
    document.removeEventListener("pointerdown", outside, true);
    const menu = ui.el && $(".dd-menu", ui.el);
    if (menu) menu.hidden = true;
    const dd = ui.el && $("[data-dd]", ui.el);
    if (dd) dd.setAttribute("aria-expanded", "false");
  }

  function paint() {
    if (!ui.el) return;
    paintBar();
    if (ui.tab === "temp") paintTemp();
    else paintPower();
  }

  function tiles(list) {
    $("#climateTiles", ui.el).innerHTML = list.map(([label, value, sub]) => `
      <div class="ctile"><small>${esc(label)}</small><b>${esc(value)}</b>${sub ? `<span>${esc(sub)}</span>` : ""}</div>`).join("");
  }

  // "10.02¢/kWh · winter", or why there's no price
  function rateNote(e) {
    if (e.rate_per_kwh == null) return "rate service unavailable";
    return `${cents(e.rate_per_kwh)}${e.season ? ` · ${e.season}` : ""}${e.stale ? " · not current" : ""}`;
  }

  // ---------- temperature tab ----------
  function paintTemp() {
    const d = ui.data;
    if (!d) return;
    const s = d.summary;
    const u = d.unit;
    const now = app.state?.temperature?.value;
    const span = RANGES[d.range].span;
    tiles([
      ["Now", deg(now ?? null, u), d.running ? "Compressor running" : "Compressor off"],
      ["Average", deg(s.avg, u), `last ${span}`],
      ["Low – high", s.min == null ? "--" : `${s.min.toFixed(1)} – ${s.max.toFixed(1)}°`, `target ${d.target_low}–${d.target_high}°${u}`],
      ["Compressor on", pct(s.duty), `${s.runs} run${s.runs === 1 ? "" : "s"} · ${hours(s.run_seconds / 3600)}`],
      ["Energy", kwh(s.kwh), `at ${d.watts} W`],
      ...(d.electricity ? [["Cost", money(s.cost), rateNote(d.electricity)]] : []),
    ]);
    const body = $(".climate-body", ui.el);
    const has = d.points.some((p) => p[1] != null);
    if (!has) {
      body.innerHTML = `<div class="climate-empty">No readings in the last ${span} yet.</div>`;
    } else {
      body.innerHTML = `<div class="chart" id="tempChart"></div><div class="ctip" hidden></div>`;
      requestAnimationFrame(() => drawTempChart($("#tempChart", body), d));
    }
    const legend = [`<span class="key line" style="--c:${BLUE}"></span>Temperature${d.bucket > 60 ? " (average)" : ""}`];
    if (d.bucket > 60) legend.push(`<span class="key area" style="--c:${BLUE}"></span>Low–high range`);
    legend.push( `<span class="key band"></span>Target ${d.target_low}–${d.target_high}°${u}`);
    if (ui.overlay) legend.push(`<span class="key area" style="--c:${AMBER}"></span>Compressor running`);
    if (ui.removed) legend.push(`<span class="key line" style="--c:${RED}"></span>Removed reading`);
    const note = s.coverage < 0.9 && has ? `Readings cover ${pct(s.coverage)} of this ${d.range === "hour" ? "hour" : "time"}.` : "";
    $("#climateFoot", ui.el).innerHTML = `<div class="legend">${legend.join("")}</div>${note ? `<div>${esc(note)}</div>` : ""}`;
  }

  // x-axis marks in local time: every 10 min (1 h), 30 min (4 h), hour (6 h), 3 h (day), each midnight (week)
  function timeTicks(d) {
    const t = new Date(d.start * 1000);
    const out = [];
    const step = RANGES[d.range].tick;
    if (step) {
      t.setSeconds(0, 0);
      const mins = t.getHours() * 60 + t.getMinutes();
      t.setHours(0, (Math.floor(mins / step) + 1) * step);
      for (; t.getTime() / 1000 < d.end; t.setMinutes(t.getMinutes() + step)) out.push(t.getTime() / 1000);
    } else {
      t.setHours(24, 0, 0, 0);
      for (; t.getTime() / 1000 < d.end; t.setDate(t.getDate() + 1)) out.push(t.getTime() / 1000);
    }
    return out;
  }

  function drawTempChart(host, d) {
    const W = host.clientWidth, H = Math.max(200, host.clientHeight);
    const m = { l: 48, r: 14, t: 10, b: 26 };
    const pw = W - m.l - m.r, ph = H - m.t - m.b;
    const vals = d.points.flatMap((p) => [p[2], p[3]]).filter((v) => v != null);
    let lo = Math.min(...vals, d.target_low), hi = Math.max(...vals, d.target_high);
    const pad = (hi - lo) * 0.08 || 1;
    lo -= pad; hi += pad;
    const step = niceStep(hi - lo, 5);
    lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
    const x = (t) => m.l + ((t - d.start) / (d.end - d.start)) * pw;
    const y = (v) => m.t + (1 - (v - lo) / (hi - lo)) * ph;

    const s = svg("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Temperature over time" });
    // target band
    svg("rect", { x: m.l, y: y(d.target_high), width: pw, height: y(d.target_low) - y(d.target_high), class: "band" }, s);
    // compressor runs: a wash over the plot plus a solid strip along the bottom
    if (ui.overlay) {
      for (const [a, b] of d.runs) {
        const x0 = x(a), w = Math.max(1, x(b) - x0);
        svg("rect", { x: x0, y: m.t, width: w, height: ph, fill: AMBER, "fill-opacity": 0.16 }, s);
        svg("rect", { x: x0, y: m.t + ph - 4, width: w, height: 4, fill: AMBER }, s);
      }
    }
    // y grid + labels
    for (let v = lo; v <= hi + 1e-9; v += step) {
      svg("line", { x1: m.l, x2: m.l + pw, y1: y(v), y2: y(v), class: "grid" }, s);
      const t = svg("text", { x: m.l - 8, y: y(v) + 4, class: "tick", "text-anchor": "end" }, s);
      t.textContent = `${+v.toFixed(1)}°`;
    }
    // x labels
    for (const t of timeTicks(d)) {
      const lbl = d.range === "week" ? new Date(t * 1000).toLocaleDateString(undefined, { weekday: "short" }) : timeLabel(t);
      const tx = svg("text", { x: x(t), y: H - 6, class: "tick", "text-anchor": "middle" }, s);
      tx.textContent = lbl;
      svg("line", { x1: x(t), x2: x(t), y1: m.t + ph, y2: m.t + ph + 4, class: "axis" }, s);
    }
    svg("line", { x1: m.l, x2: m.l + pw, y1: m.t + ph, y2: m.t + ph, class: "axis" }, s);
    // low-high range in each time block (matters on Day/Week, where a block holds many readings),
    // then the average line on top; both break where there were no readings
    const segs = [];
    for (const p of d.points) {
      if (p[1] == null) { segs.push(null); continue; }
      if (!segs.length || segs[segs.length - 1] == null) segs.push([]);
      segs[segs.length - 1].push(p);
    }
    let band = "", path = "";
    for (const seg of segs.filter(Boolean)) {
      band += `M${seg.map((p) => `${x(p[0]).toFixed(1)},${y(p[3]).toFixed(1)}`).join("L")}`
        + `L${seg.slice().reverse().map((p) => `${x(p[0]).toFixed(1)},${y(p[2]).toFixed(1)}`).join("L")}Z`;
      path += `M${seg.map((p) => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join("L")}`;
    }
    if (d.bucket > 60) svg("path", { d: band, fill: BLUE, "fill-opacity": 0.18 }, s);
    svg("path", { d: path, fill: "none", stroke: BLUE, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, s);
    const last = [...d.points].reverse().find((p) => p[1] != null);
    if (last) svg("circle", { cx: x(last[0]), cy: y(last[1]), r: 4, fill: BLUE, class: "ring" }, s);
    // thrown-away readings: a red line at the time, and a marker at the value (or an arrow at the
    // edge when it was off the chart, like -3600 °F)
    const shown = ui.removed ? (d.glitches || []).filter((g) => g.t >= d.start && g.t <= d.end) : [];
    for (const g of shown) {
      const gx = x(g.t);
      svg("line", { x1: gx, x2: gx, y1: m.t, y2: m.t + ph, stroke: RED, "stroke-width": 2, "stroke-opacity": 0.55 }, s);
      if (g.value != null && g.value >= lo && g.value <= hi) {
        svg("circle", { cx: gx, cy: y(g.value), r: 5, fill: RED, class: "ring" }, s);
      } else {
        const up = g.value != null && g.value > hi, ey = up ? m.t : m.t + ph;
        const k = up ? 1 : -1;   // arrow points out of the chart
        svg("path", { d: `M${gx - 7},${ey + k * 10}L${gx + 7},${ey + k * 10}L${gx},${ey}Z`, fill: RED }, s);
      }
    }

    // hover: crosshair snaps to the nearest reading
    const cross = svg("line", { y1: m.t, y2: m.t + ph, class: "cross", visibility: "hidden" }, s);
    const dot = svg("circle", { r: 4, fill: BLUE, class: "ring", visibility: "hidden" }, s);
    const hit = svg("rect", { x: m.l, y: 0, width: pw, height: H, fill: "transparent" }, s);
    const tip = host.parentElement.querySelector(".ctip");
    const hide = () => { cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); tip.hidden = true; };
    hit.addEventListener("pointermove", (e) => {
      const r = s.getBoundingClientRect();
      const t = d.start + ((e.clientX - r.left - m.l) / pw) * (d.end - d.start);
      const g = shown.reduce((a, g) => (Math.abs(x(g.t) - (e.clientX - r.left)) <= 10
        && (!a || Math.abs(g.t - t) < Math.abs(a.t - t)) ? g : a), null);
      if (g) {
        const gx = x(g.t);
        cross.setAttribute("x1", gx); cross.setAttribute("x2", gx); cross.setAttribute("visibility", "visible");
        dot.setAttribute("visibility", "hidden");
        const [co2, cls] = co2Text(g.co2);
        tip.innerHTML = `<b class="red">Removed: ${g.value == null ? "not a number" : deg(g.value, d.unit)}</b>`
          + `<span>${esc(fullTime(g.t))}</span><span>${glitchKind(g.kind)}</span><span class="co2 ${cls}">${esc(co2)}</span>`;
        tip.hidden = false;
        tip.style.left = `${Math.min(Math.max(gx - tip.offsetWidth / 2, 0), W - tip.offsetWidth)}px`;
        tip.style.top = `${m.t + 8}px`;
        return;
      }
      let best = null;
      for (const p of d.points) if (p[1] != null && (!best || Math.abs(p[0] - t) < Math.abs(best[0] - t))) best = p;
      if (!best) return hide();
      const px = x(best[0]), py = y(best[1]);
      cross.setAttribute("x1", px); cross.setAttribute("x2", px); cross.setAttribute("visibility", "visible");
      dot.setAttribute("cx", px); dot.setAttribute("cy", py); dot.setAttribute("visibility", "visible");
      const [t0, avg, low, high, on] = best;
      const when = d.bucket > 60
        ? `${timeLabel(t0 - d.bucket / 2, d.range === "week")} – ${timeLabel(t0 + d.bucket / 2)}`
        : timeLabel(t0);
      const comp = d.bucket > 60
        ? (on > 0 ? `Compressor on ${pct(on)} of the time` : "Compressor off")
        : (on > 0 ? "Compressor running" : "Compressor off");
      tip.innerHTML = `<b>${deg(avg, d.unit)}</b><span>${esc(when)}</span>`
        + (d.bucket > 60 ? `<span>Range ${low.toFixed(1)} – ${high.toFixed(1)}°</span>` : "")
        + (ui.overlay ? `<span><i class="key line" style="--c:${on > 0 ? AMBER : "var(--chalk-faint)"}"></i>${comp}</span>` : "");
      tip.hidden = false;
      const left = Math.min(Math.max(px - tip.offsetWidth / 2, 0), W - tip.offsetWidth);
      tip.style.left = `${left}px`;
      tip.style.top = `${Math.max(0, py - tip.offsetHeight - 14)}px`;
    });
    hit.addEventListener("pointerleave", hide);
    host.appendChild(s);
  }

  // ---------- removed readings (the "i" button) ----------
  async function openSheet() {
    const el = $("#climateSheet", ui.el);
    el.hidden = false;
    el.innerHTML = `<div class="sheet-card"><div class="sheet-head"><h3>Removed readings</h3>
      <button class="chip" data-close>Close</button></div><div class="sheet-body"><div class="climate-empty">Loading…</div></div></div>`;
    const close = () => { el.hidden = true; el.innerHTML = ""; ui.sheet = null; };
    $("[data-close]", el).addEventListener("click", close);
    el.addEventListener("click", (e) => { if (e.target === el) close(); });
    try {
      ui.sheet = await (await fetchOk("/api/climate/glitches")).json();
    } catch (e) {
      $(".sheet-body", el).innerHTML = `<div class="climate-empty">${esc(e.message)}</div>`;
      return;
    }
    if (el.hidden) return;
    paintSheet();
  }

  function paintSheet() {
    const d = ui.sheet;
    const el = $("#climateSheet", ui.el);
    if (!d || !el || el.hidden) return;
    const body = $(".sheet-body", el);
    if (!d.glitches.length) {
      body.innerHTML = `<div class="climate-empty">No readings have been removed.</div>`;
      return;
    }
    const hits = d.glitches.filter((g) => g.co2 && g.co2 !== "unknown").length;
    const since = d.co2_since ? new Date(d.co2_since * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : null;
    const summary = [`${d.total} removed`];
    if (d.co2_taps) summary.push(`${hits} within a minute of a CO₂ charge`);
    if (d.co2_taps && since) summary.push(`CO₂ charges recorded since ${since}`);
    if (d.total > d.glitches.length) summary.push(`newest ${d.glitches.length} shown`);
    body.innerHTML = `<div class="sheet-sum">${summary.map(esc).join(" · ")}</div>
      <table class="ctable glitch-table"><thead><tr><th>When</th><th>Reading</th><th>Why</th>${d.co2_taps ? "<th>CO₂ charge</th>" : ""}</tr></thead>
      <tbody>${d.glitches.map((g) => {
        const [co2, cls] = co2Text(g.co2);
        return `<tr><td>${esc(fullTime(g.t))}</td><td class="red">${g.value == null ? "--" : deg(g.value, d.unit)}</td>`
          + `<td>${glitchKind(g.kind)}</td>${d.co2_taps ? `<td class="co2 ${cls}">${esc(co2)}</td>` : ""}</tr>`;
      }).join("")}</tbody></table>`;
  }

  // ---------- power tab ----------
  // The chart shows energy or cost (one at a time, one axis); tiles, table and tooltips show both.
  function metricOf(d) {
    return ui.metric === "cost" && d.electricity
      ? { val: (m) => m.cost ?? 0, proj: (m) => m.projected_cost, fmt: money, axis: "$", tick: (v) => `$${+v.toFixed(2)}`, name: "Cost" }
      : { val: (m) => m.kwh, proj: (m) => m.projected_kwh, fmt: kwh, axis: "kWh", tick: (v) => `${+v.toFixed(1)}`, name: "Energy use" };
  }

  function paintPower() {
    const d = ui.months;
    if (!d) return;
    const months = d.months;
    const priced = !!d.electricity;
    const seen = months.filter((m) => m.coverage);
    const fair = seen.filter((m) => m.coverage >= 0.5 && !m.current);
    const total = months.reduce((a, m) => a + m.kwh, 0);
    const totalCost = priced ? months.reduce((a, m) => a + (m.cost ?? 0), 0) : null;
    const byProj = (m) => m.projected_kwh ?? m.kwh;
    const hiM = fair.reduce((a, m) => (!a || byProj(m) > byProj(a) ? m : a), null);
    const loM = fair.reduce((a, m) => (!a || byProj(m) < byProj(a) ? m : a), null);
    const readings = seen.reduce((a, m) => a + (m.avg != null ? 1 : 0), 0);
    const avgT = readings ? seen.reduce((a, m) => a + (m.avg ?? 0), 0) / readings : null;
    const monthSub = (m) => `${m.name} · ${priced ? `${money(m.projected_cost ?? m.cost)} · ` : ""}on ${pct(m.duty)} of the time`;
    tiles([
      [`${d.year} energy`, kwh(total), `${hours(months.reduce((a, m) => a + m.run_hours, 0))} of compressor time`],
      ...(priced ? [[`${d.year} cost`, money(totalCost), seen.length ? `about ${money(totalCost / seen.length)} a month` : rateNote(d.electricity)]] : []),
      ["Busiest month", hiM ? kwh(byProj(hiM)) : "--", hiM ? monthSub(hiM) : "needs a full month"],
      ["Quietest month", loM ? kwh(byProj(loM)) : "--", loM ? monthSub(loM) : "needs a full month"],
      ["Average temp", deg(avgT, d.unit), `across ${seen.length} month${seen.length === 1 ? "" : "s"}`],
    ]);
    const body = $(".climate-body", ui.el);
    if (!seen.length) {
      body.innerHTML = `<div class="climate-empty">No data for ${d.year} yet.</div>`;
    } else if (ui.table) {
      const full = (m) => (m.projected_kwh == null ? "--" : priced ? `${kwh(m.projected_kwh)} · ${money(m.projected_cost)}` : kwh(m.projected_kwh));
      body.innerHTML = `<div class="ctable-wrap"><table class="ctable">
        <thead><tr><th>Month</th><th>Energy</th>${priced ? "<th>Cost</th><th>Price</th>" : ""}<th>Full month</th><th>Compressor on</th><th>Run time</th><th>Avg temp</th><th>Data</th></tr></thead>
        <tbody>${months.filter((m) => m.coverage != null).map((m) => `<tr>
          <td>${esc(m.name)}</td><td>${kwh(m.kwh)}</td>${priced ? `<td>${money(m.cost)}</td><td>${cents(m.price)}</td>` : ""}<td>${full(m)}</td>
          <td>${pct(m.duty)}</td><td>${hours(m.run_hours)}</td><td>${deg(m.avg, d.unit)}</td><td>${pct(m.coverage)}</td></tr>`).join("")}</tbody>
      </table></div>`;
    } else {
      body.innerHTML = `<div class="chart" id="powerChart"></div><div class="ctip" hidden></div>`;
      requestAnimationFrame(() => drawPowerChart($("#powerChart", body), d));
    }
    // only says something when the price isn't current
    let rateLine = "";
    if (priced && d.electricity.rate_per_kwh == null) {
      rateLine = `<div>Can't reach the electricity rate service, so there are no costs. (${esc(d.electricity.error || "no answer")})</div>`;
    } else if (priced && d.electricity.stale) {
      rateLine = `<div>Couldn't refresh the electricity rate; using the last one (${cents(d.electricity.rate_per_kwh)}).</div>`;
    }
    $("#climateFoot", ui.el).innerHTML = `<div class="legend"><span class="key area solid" style="--c:${BLUE}"></span>Measured
      <span class="key area" style="--c:${BLUE}"></span>Missing days, estimated (or this month, on pace for)</div>
      ${rateLine}`;
  }

  function drawPowerChart(host, d) {
    const W = host.clientWidth, H = Math.max(200, host.clientHeight);
    const m = { l: 48, r: 14, t: 22, b: 26 };
    const pw = W - m.l - m.r, ph = H - m.t - m.b;
    const M = metricOf(d);
    const top = Math.max(M.axis === "$" ? 0.5 : 1, ...d.months.map((x) => Math.max(M.val(x), M.proj(x) ?? 0)));
    const step = niceStep(top, 5);
    const hi = Math.ceil(top / step) * step;
    const y = (v) => m.t + (1 - v / hi) * ph;
    const slot = pw / 12;
    const bw = Math.min(24, slot * 0.6);
    const priced = !!d.electricity;

    const s = svg("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${M.name} by month, ${d.year}` });
    for (let v = 0; v <= hi + 1e-9; v += step) {
      svg("line", { x1: m.l, x2: m.l + pw, y1: y(v), y2: y(v), class: v ? "grid" : "axis" }, s);
      const t = svg("text", { x: m.l - 8, y: y(v) + 4, class: "tick", "text-anchor": "end" }, s);
      t.textContent = M.tick(v);
    }
    if (M.axis !== "$") svg("text", { x: m.l - 8, y: 10, class: "tick", "text-anchor": "end" }, s).textContent = M.axis;
    const tip = host.parentElement.querySelector(".ctip");
    d.months.forEach((mo, i) => {
      const cx = m.l + slot * (i + 0.5);
      const lbl = svg("text", { x: cx, y: H - 6, class: "tick", "text-anchor": "middle" }, s);
      lbl.textContent = mo.name;
      if (mo.coverage == null) return;
      const val = M.val(mo);
      const proj = M.proj(mo) ?? val;
      const extended = proj > val + hi * 0.005;
      // estimated part: a pale column up to the full-month figure (drawn first, under the measured bar)
      if (extended) svg("path", { d: column(cx - bw / 2, y(proj), bw, y(0) - y(proj)), fill: BLUE, "fill-opacity": 0.28 }, s);
      const bar = val > 0 ? svg("path", { d: column(cx - bw / 2, y(val), bw, y(0) - y(val), extended), fill: BLUE, class: "bar" }, s) : null;
      const hit = svg("rect", { x: cx - slot / 2, y: m.t, width: slot, height: ph, fill: "transparent", tabindex: 0 }, s);
      const show = () => {
        const name = new Date(d.year, mo.month - 1, 1).toLocaleDateString(undefined, { month: "long", year: "numeric" });
        const both = (k, c) => (priced ? `${kwh(k)} · ${money(c)}` : kwh(k));
        let extra = "";
        if (mo.current) extra = `<span>On pace for ${both(mo.projected_kwh, mo.projected_cost)} this month</span>`;
        else if (mo.coverage < 0.95 && mo.projected_kwh != null) extra = `<span>${pct(mo.coverage)} of the month recorded · full month ≈ ${both(mo.projected_kwh, mo.projected_cost)}</span>`;
        const lead = M.axis === "$" ? money(mo.cost) : kwh(mo.kwh);
        const second = priced ? (M.axis === "$" ? `${kwh(mo.kwh)} at ${cents(mo.price)}` : `${money(mo.cost)} at ${cents(mo.price)}`) : null;
        tip.innerHTML = `<b>${lead}</b><span>${esc(name)}</span>${second ? `<span>${second}</span>` : ""}`
          + `<span>Compressor on ${pct(mo.duty)} of the time · ${hours(mo.run_hours)}</span><span>Avg ${deg(mo.avg, d.unit)}</span>${extra}`;
        tip.hidden = false;
        const left = Math.min(Math.max(cx - tip.offsetWidth / 2, 0), W - tip.offsetWidth);
        tip.style.left = `${left}px`;
        tip.style.top = `${Math.max(0, y(proj) - tip.offsetHeight - 12)}px`;
        s.querySelectorAll(".bar.hl").forEach((n) => n.classList.remove("hl"));
        bar?.classList.add("hl");
      };
      const hide = () => { tip.hidden = true; s.querySelectorAll(".bar.hl").forEach((n) => n.classList.remove("hl")); };
      hit.addEventListener("pointerenter", show);
      hit.addEventListener("pointerdown", show);
      hit.addEventListener("focus", show);
      hit.addEventListener("pointerleave", hide);
      hit.addEventListener("blur", hide);
    });
    host.appendChild(s);
  }

  // a column with a 4px rounded top and a square base (flat top when an estimate sits on it)
  function column(x0, y0, w, h, flatTop = false) {
    const r = flatTop ? 0 : Math.min(4, w / 2, h);
    return `M${x0},${y0 + h}V${y0 + r}Q${x0},${y0} ${x0 + r},${y0}H${x0 + w - r}Q${x0 + w},${y0} ${x0 + w},${y0 + r}V${y0 + h}Z`;
  }

  // ---------- hooks for the console ----------
  app.climate = {
    mount,
    unmount() { ui.el = null; },
    tick() {   // called on every /api/state poll while the screen is open
      if (!ui.el) return;
      if (ui.tab === "temp" && Date.now() - ui.fetchedAt > REFRESH_MS) load();
    },
  };
  let resizeTimer;
  window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(paint, 150); });
})();
