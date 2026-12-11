/* Beer library (console → Beers): add and edit beers, wines and the rest with a form, logo included.
   Meant for a keyboard (the console opened from a laptop or phone); the CLI (`taps add`, `taps edit`,
   `taps logo`) still works the same. The server side is /api/beers in backend/taps/server.py. */
(function () {
  const app = window.Taps;
  const esc = app.esc;
  const $ = (s, el = document) => el.querySelector(s);
  const MAX_LOGO_BYTES = 5 * 1024 * 1024;
  const LOGO_ACCEPT = "image/png,image/jpeg,image/webp,image/svg+xml,image/gif";
  const BEER_WORDS = [["Straw", 2], ["Gold", 5], ["Amber", 10], ["Copper", 14], ["Red", 17], ["Brown", 22], ["Black", 40]];
  const COLOR_LABELS = { red: "Red", white: "White", rose: "Rosé", orange: "Orange", sparkling: "Sparkling" };
  const FALLBACK = {
    kinds: ["beer", "wine", "cider", "seltzer", "kombucha", "cold brew", "soda", "other"],
    kind_colors: {}, still_kinds: ["wine", "cold brew", "other"], named_colors: {}, srm_hex: [],
  };

  const ui = {
    el: null,
    opts: {},          // { beerId, startNew, forTap, onTapped(beer) } from the console
    beers: [],
    search: "",
    archived: false,   // show archived beers in the list
    sel: null,         // beer id being edited, or "new"
    draft: null,       // the form's values
    base: null,        // the values as saved, to tell whether anything changed
    pending: null,     // logo to apply on save: { dataUrl, filename } | { url } | { clear: true }
    armed: null,       // "delete", or a beer id whose card was tapped once with unsaved changes
    saving: false,
  };

  const drinks = () => app.meta?.drinks || FALLBACK;
  const current = () => ui.beers.find((b) => b.id === ui.sel) || null;
  const kindLabel = (k) => k.charAt(0).toUpperCase() + k.slice(1);
  // field labels and examples that fit the kind of drink
  const WORDS = {
    beer: { maker: "Brewery", style: "Style", name: "e.g. Lumberjack Hazy", eg: "e.g. Hazy IPA" },
    wine: { maker: "Winery", style: "Varietal", name: "e.g. Estate Pinot Noir", eg: "e.g. Pinot Noir" },
    cider: { maker: "Cidery", style: "Style", name: "e.g. Bramble Cider", eg: "e.g. Dry cider" },
  };
  const words = (kind) => WORDS[kind] || { maker: "Maker", style: "Style", name: "", eg: "" };

  // ---------- mount ----------
  async function mount(el, opts = {}) {
    ui.el = el;
    ui.opts = opts;
    ui.search = "";
    ui.armed = null;
    ui.pending = null;
    el.innerHTML = `<div class="look-hint" style="padding:24px">Loading…</div>`;
    await load();
    if (!ui.el) return;
    const want = opts.startNew ? "new" : opts.beerId ?? ui.beers.find((b) => !b.archived)?.id ?? "new";
    ui.archived = !!ui.beers.find((b) => b.id === want)?.archived;
    select(want);
  }

  function unmount() {
    ui.el = null;
  }

  async function load() {
    try {
      ui.beers = await app.consoleApi("/api/beers?all=true");
      ui.beers.sort((a, b) => a.name.localeCompare(b.name));
    } catch (e) { app.toast(e.message, true); }
  }

  function select(id) {
    ui.sel = id;
    ui.armed = null;
    ui.pending = null;
    ui.draft = draftFrom(id === "new" ? null : current());
    ui.base = norm(ui.draft);
    paint();
  }

  function draftFrom(b) {
    if (!b) {
      return { name: "", kind: "beer", maker: "", style: "", abv: "", ibu: "", srm: null, color: null, description: "", bubbles: null };
    }
    return {
      name: b.name || "", kind: b.kind || "beer", maker: b.maker || "", style: b.style || "",
      abv: b.abv ?? "", ibu: b.ibu ?? "", srm: b.srm ?? null, color: b.color ?? null,
      description: b.description || "", bubbles: b.bubbles_setting == null ? null : !!b.bubbles_setting,
    };
  }

  // what gets sent (and compared, to know whether there's anything to save)
  function norm(d) {
    const num = (v) => (v === "" || v == null ? null : Number(v));
    return {
      name: d.name.trim(), kind: d.kind, maker: d.maker.trim() || null, style: d.style.trim() || null,
      abv: num(d.abv), ibu: num(d.ibu), srm: d.srm, color: d.srm != null ? null : d.color,
      description: d.description.trim() || null, bubbles: d.bubbles,
    };
  }

  const dirty = () => ui.sel === "new" || !!ui.pending || JSON.stringify(norm(ui.draft)) !== JSON.stringify(ui.base);

  // same rules as display_color / has_bubbles in backend/taps/colors.py
  function previewHex(d) {
    const k = drinks();
    if (d.srm == null && d.color) {
      if (d.color.startsWith("#")) return d.color;
      if (k.named_colors[d.color]) return k.named_colors[d.color];
    }
    if (d.srm != null && k.srm_hex.length) return k.srm_hex[Math.max(1, Math.min(40, Math.round(d.srm))) - 1];
    return k.kind_colors[d.kind] || k.kind_colors.other || "#C9A24A";
  }
  const autoBubbles = (d) => d.color === "sparkling" || !drinks().still_kinds.includes(d.kind);

  // ---------- painting ----------
  function paint() {
    if (!ui.el) return;
    ui.el.innerHTML = `
      <div class="tap-list beer-list">
        <div class="beer-list-head">
          <input type="search" class="bf-input" id="beerSearch" placeholder="Search" value="${esc(ui.search)}" autocomplete="off" aria-label="Search beers">
          <button class="btn primary" id="beerNew">+ New</button>
        </div>
        <div class="beer-list-items" id="beerItems"></div>
      </div>
      <div class="detail beer-form" id="beerForm"></div>`;
    $("#beerSearch", ui.el).addEventListener("input", (e) => { ui.search = e.target.value; paintList(); });
    $("#beerNew", ui.el).addEventListener("click", () => leaveTo("new"));
    paintList();
    paintForm();
  }

  function paintList() {
    const box = $("#beerItems", ui.el);
    if (!box) return;
    const q = ui.search.trim().toLowerCase();
    const archivedCount = ui.beers.filter((b) => b.archived).length;
    const shown = ui.beers.filter((b) => (ui.archived || !b.archived || b.id === ui.sel)
      && (!q || [b.name, b.maker, b.style, b.kind].some((v) => v && v.toLowerCase().includes(q))));
    box.innerHTML = shown.map((b) => {
      const sub = [b.style, b.abv != null ? `${b.abv}%` : null, b.maker].filter(Boolean).join(" · ");
      const tag = b.archived ? "Archived" : b.on_tap ? `On tap ${b.on_tap}` : "";
      return `
        <button class="tap-card beer-card ${b.id === ui.sel ? "selected" : ""} ${b.archived ? "archived" : ""}" data-id="${b.id}" style="--pour:${b.color_hex}">
          ${b.logo_url ? `<img class="swatch" src="${esc(b.logo_url)}" alt="">` : `<span class="swatch"></span>`}
          <div style="flex:1;min-width:0">
            ${tag ? `<div class="bc-tag">${esc(tag)}</div>` : ""}
            <div class="t-name">${esc(b.name)}</div>
            <div class="t-sub">${esc(sub || kindLabel(b.kind))}</div>
          </div>
        </button>`;
    }).join("") || `<div class="empty-note">${q ? "Nothing matches." : "No beers yet. Add one with + New."}</div>`;
    if (archivedCount) {
      box.insertAdjacentHTML("beforeend", `
        <button class="chip ${ui.archived ? "on" : ""}" id="beerArchived">${ui.archived ? "Hide" : "Show"} archived (${archivedCount})</button>`);
      $("#beerArchived", box).addEventListener("click", () => { ui.archived = !ui.archived; paintList(); });
    }
    box.querySelectorAll("[data-id]").forEach((c) => c.addEventListener("click", () => leaveTo(Number(c.dataset.id))));
  }

  // switching away from unsaved changes takes a second tap
  function leaveTo(id) {
    if (id === ui.sel) return;
    if (dirty() && !(ui.sel === "new" && !ui.draft.name.trim() && !ui.pending) && ui.armed !== id) {
      ui.armed = id;
      app.toast("You have unsaved changes. Tap again to drop them.", true);
      return;
    }
    select(id);
    paintList();
  }

  function paintForm() {
    const f = $("#beerForm", ui.el);
    if (!f) return;
    const d = ui.draft;
    const b = current();
    const isNew = ui.sel === "new";
    const isBeer = d.kind === "beer";
    const forTap = isNew && ui.opts.forTap;
    const status = isNew ? (forTap ? `New · for tap ${forTap}` : "New")
      : b.archived ? "Archived" : b.on_tap ? `On tap ${b.on_tap}` : b.last_tapped_at ? app.tappedAgo(b.last_tapped_at).replace("Tapped", "Last on tap") : "Never tapped";
    const autoOn = autoBubbles(d);
    const w = words(d.kind);
    f.innerHTML = `
      <div class="bf-head">
        <div class="bf-preview" data-live="preview">${previewHTML()}</div>
        <div style="min-width:0">
          <div class="eyebrow">${esc(status)}</div>
          <h2 data-live="name">${esc(d.name.trim() || (isNew ? "New beer" : "Untitled"))}</h2>
        </div>
      </div>
      <div class="bf-grid">
        <label class="bf-field wide"><span>Name</span>
          <input class="bf-input" data-f="name" value="${esc(d.name)}" maxlength="80" autocomplete="off" placeholder="${w.name}"></label>
        <div class="bf-field wide"><span>Kind</span>
          <div class="chips">${drinks().kinds.map((k) => `<button class="chip ${k === d.kind ? "on" : ""}" data-kind="${esc(k)}">${esc(kindLabel(k))}</button>`).join("")}</div></div>
        <label class="bf-field"><span>${w.maker}</span>
          <input class="bf-input" data-f="maker" value="${esc(d.maker)}" maxlength="80" autocomplete="off"></label>
        <label class="bf-field"><span>${w.style}</span>
          <input class="bf-input" data-f="style" value="${esc(d.style)}" maxlength="80" autocomplete="off" placeholder="${w.eg}"></label>
        <label class="bf-field"><span>ABV %</span>
          <input class="bf-input" data-f="abv" type="number" inputmode="decimal" min="0" max="100" step="0.1" value="${esc(String(d.abv))}"></label>
        ${isBeer ? `<label class="bf-field"><span>IBU</span>
          <input class="bf-input" data-f="ibu" type="number" inputmode="numeric" min="0" max="300" step="1" value="${esc(String(d.ibu))}"></label>` : `<div></div>`}
        <div class="bf-field wide"><span>Color</span>${colorHTML(d)}</div>
        <label class="bf-field wide"><span>Tasting notes</span>
          <textarea class="bf-input" data-f="description" rows="3" maxlength="600" placeholder="One or two lines">${esc(d.description)}</textarea></label>
        <div class="bf-field"><span>Bubbles in the keg gauge</span>
          <div class="chips">
            <button class="chip ${d.bubbles == null ? "on" : ""}" data-bubbles="auto">Auto (${autoOn ? "on" : "off"})</button>
            <button class="chip ${d.bubbles === true ? "on" : ""}" data-bubbles="on">On</button>
            <button class="chip ${d.bubbles === false ? "on" : ""}" data-bubbles="off">Off</button>
          </div></div>
        <div class="bf-field wide"><span>Logo</span>${logoHTML(b)}</div>
      </div>
      ${!isNew && b.on_tap ? `<div class="sens-note">It's on tap ${b.on_tap}, so it can't be archived until that tap changes.</div>` : ""}
      <div class="bf-actions">
        <button class="btn primary big" id="bfSave">${forTap ? `Save and put on tap ${forTap}` : isNew ? "Add it" : "Save"}</button>
        ${!isNew ? `<button class="btn big" id="bfRevert">Undo changes</button>` : ""}
        ${isNew ? (forTap ? `<button class="btn big ghost" id="bfCancel">Cancel</button>` : "")
          : b.archived ? `<button class="btn big" id="bfRestore">Restore</button>`
          : `<button class="btn big danger ${ui.armed === "delete" ? "confirm" : ""}" id="bfDelete" ${b.on_tap ? "disabled" : ""}>
              ${ui.armed === "delete" ? "Tap again to confirm" : b.last_tapped_at ? "Archive" : "Delete"}</button>`}
      </div>`;
    wireForm(f);
    paintDirty();
  }

  function previewHTML() {
    const src = logoSrc();
    return src ? `<img src="${esc(src)}" alt="">` : `<span class="bf-dot" style="--pour:${previewHex(ui.draft)}"></span>`;
  }

  function logoSrc() {
    const p = ui.pending;
    if (p?.clear) return null;
    if (p?.dataUrl) return p.dataUrl;
    if (p?.url) return p.url;
    return current()?.logo_url || null;
  }

  function colorHTML(d) {
    const k = drinks();
    if (d.kind === "beer") {
      const srm = d.srm ?? 10;
      const stops = k.srm_hex.map((h, i) => `${h} ${((i / 39) * 100).toFixed(1)}%`).join(", ");
      const custom = d.srm == null && d.color;
      return `
        <div class="bf-color">
          <div class="bf-srm">
            <input type="range" min="1" max="40" step="1" value="${srm}" data-srm style="--srm-track:linear-gradient(90deg, ${stops})" aria-label="SRM">
            <b data-live="srm">${d.srm != null ? `SRM ${d.srm}` : custom ? "Custom" : "Default"}</b>
          </div>
          <div class="chips">
            ${BEER_WORDS.map(([w, v]) => `<button class="chip ${d.srm === v ? "on" : ""}" data-srm-word="${v}">${w}</button>`).join("")}
            <button class="chip ${d.srm == null && !d.color ? "on" : ""}" data-color-default>Default</button>
          </div>
        </div>`;
    }
    const custom = d.color && d.color.startsWith("#") ? d.color : null;
    return `
      <div class="chips bf-named">
        ${Object.entries(k.named_colors).map(([name, hex]) => `
          <button class="chip ${d.srm == null && d.color === name ? "on" : ""}" data-color="${name}" style="--pour:${hex}">
            <i class="bf-chip-dot"></i>${COLOR_LABELS[name] || kindLabel(name)}</button>`).join("")}
        <label class="chip bf-custom ${custom ? "on" : ""}">
          <i class="bf-chip-dot" style="--pour:${custom || previewHex(d)}"></i>Custom
          <input type="color" data-color-custom value="${custom || previewHex(d)}"></label>
        <button class="chip ${d.srm == null && !d.color ? "on" : ""}" data-color-default>Default</button>
      </div>`;
  }

  function logoHTML(b) {
    const src = logoSrc();
    const note = ui.pending?.clear ? "The logo comes off when you save."
      : ui.pending ? "Not saved yet: it goes on when you save."
      : "PNG, JPG, WebP, SVG or GIF, up to 5 MB. Square images look best in the medallion.";
    return `
      <div class="bf-logo">
        <div class="medallion ${src ? "has-logo" : ""}">${src ? `<img class="medallion__logo" src="${esc(src)}" alt="">` : `<div class="medallion__inner">?</div>`}</div>
        <div class="bf-logo-tools">
          <div class="bf-logo-row">
            <label class="btn">Upload image<input type="file" accept="${LOGO_ACCEPT}" data-logo-file hidden></label>
            ${src ? `<button class="btn ghost" data-logo-clear>Remove</button>` : ""}
            ${ui.pending ? `<button class="btn ghost" data-logo-undo>Keep the old one</button>` : ""}
          </div>
          <div class="bf-logo-row">
            <input class="bf-input" data-logo-url placeholder="…or paste an image web address" autocomplete="off">
            <button class="btn" data-logo-use>Use</button>
          </div>
          <small class="bf-note">${note}</small>
        </div>
      </div>`;
  }

  // ---------- form events ----------
  function wireForm(f) {
    const d = ui.draft;
    f.querySelectorAll("[data-f]").forEach((inp) => inp.addEventListener("input", () => {
      d[inp.dataset.f] = inp.value;
      if (inp.dataset.f === "name") {
        $("[data-live=name]", f).textContent = inp.value.trim() || (ui.sel === "new" ? "New beer" : "Untitled");
      }
      paintDirty();
    }));
    f.querySelectorAll("[data-kind]").forEach((c) => c.addEventListener("click", () => {
      const was = d.kind;
      d.kind = c.dataset.kind;
      // a beer's SRM means nothing to a wine and the other way round: start the color over
      if ((was === "beer") !== (d.kind === "beer")) { d.srm = null; d.color = null; }
      paintForm();
    }));
    const range = $("[data-srm]", f);
    range?.addEventListener("input", () => {
      d.srm = Number(range.value);
      d.color = null;
      $("[data-live=srm]", f).textContent = `SRM ${d.srm}`;
      f.querySelectorAll("[data-srm-word], [data-color-default]").forEach((c) => c.classList.toggle("on", Number(c.dataset.srmWord) === d.srm));
      paintPreview(f);
      paintDirty();
    });
    f.querySelectorAll("[data-srm-word]").forEach((c) => c.addEventListener("click", () => { d.srm = Number(c.dataset.srmWord); d.color = null; paintForm(); }));
    f.querySelectorAll("[data-color]").forEach((c) => c.addEventListener("click", () => { d.color = c.dataset.color; d.srm = null; paintForm(); }));
    f.querySelectorAll("[data-color-default]").forEach((c) => c.addEventListener("click", () => { d.color = null; d.srm = null; paintForm(); }));
    $("[data-color-custom]", f)?.addEventListener("change", (e) => { d.color = e.target.value.toLowerCase(); d.srm = null; paintForm(); });
    f.querySelectorAll("[data-bubbles]").forEach((c) => c.addEventListener("click", () => {
      d.bubbles = { auto: null, on: true, off: false }[c.dataset.bubbles];
      paintForm();
    }));

    $("[data-logo-file]", f)?.addEventListener("change", (e) => pickFile(e.target.files[0]));
    $("[data-logo-clear]", f)?.addEventListener("click", () => { ui.pending = current()?.logo_url ? { clear: true } : null; paintForm(); });
    $("[data-logo-undo]", f)?.addEventListener("click", () => { ui.pending = null; paintForm(); });
    const urlIn = $("[data-logo-url]", f);
    const useUrl = () => {
      const url = urlIn.value.trim();
      if (!/^https?:\/\//i.test(url)) return app.toast("That should be a web address starting with http:// or https://", true);
      ui.pending = { url };
      paintForm();
    };
    $("[data-logo-use]", f)?.addEventListener("click", useUrl);
    urlIn?.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); useUrl(); } });
    // Enter in a one-line field saves, like a normal form
    f.querySelectorAll("input[data-f]").forEach((inp) => inp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); save(); }
    }));

    $("#bfSave", f).addEventListener("click", save);
    $("#bfRevert", f)?.addEventListener("click", () => select(ui.sel));
    $("#bfCancel", f)?.addEventListener("click", () => ui.opts.onCancel?.());
    $("#bfRestore", f)?.addEventListener("click", restore);
    $("#bfDelete", f)?.addEventListener("click", remove);
  }

  function paintPreview(f) {
    const p = $("[data-live=preview]", f);
    if (p) p.innerHTML = previewHTML();
  }

  function paintDirty() {
    const f = $("#beerForm", ui.el);
    if (!f) return;
    const changed = dirty();
    const save = $("#bfSave", f);
    if (save) save.disabled = ui.saving || !changed;
    const revert = $("#bfRevert", f);
    if (revert) revert.hidden = !changed;
  }

  function pickFile(file) {
    if (!file) return;
    if (file.size > MAX_LOGO_BYTES) return app.toast("That image is over 5 MB; use something smaller.", true);
    if (!LOGO_ACCEPT.split(",").includes(file.type)) return app.toast("Logo must be a PNG, JPG, WebP, SVG or GIF.", true);
    const reader = new FileReader();
    reader.onload = () => { ui.pending = { dataUrl: reader.result, filename: file.name }; paintForm(); };
    reader.onerror = () => app.toast("Couldn't read that file.", true);
    reader.readAsDataURL(file);
  }

  // ---------- saving ----------
  async function save() {
    if (ui.saving || !dirty()) return;
    const body = norm(ui.draft);
    if (!body.name) return app.toast("It needs a name.", true);
    for (const [k, label, max] of [["abv", "ABV", 100], ["ibu", "IBU", 300]]) {
      if (body[k] != null && !(body[k] >= 0 && body[k] <= max)) return app.toast(`${label} should be between 0 and ${max}.`, true);
    }
    const isNew = ui.sel === "new";
    ui.saving = true;
    paintDirty();
    let beer;
    try {
      beer = await app.consoleApi(isNew ? "/api/beers" : `/api/beers/${ui.sel}`, body);
    } catch (e) {
      ui.saving = false;
      paintDirty();
      return app.toast(e.message, true);
    }
    let logoError = null;
    if (ui.pending) {
      const p = ui.pending;
      const logoBody = p.clear ? { clear: true } : p.url ? { url: p.url } : { data: p.dataUrl, filename: p.filename };
      try {
        beer = await app.consoleApi(`/api/beers/${beer.id}/logo`, logoBody);
      } catch (e) { logoError = e.message; }
    }
    ui.saving = false;
    await load();
    if (!ui.el) return;
    select(beer.id);
    if (logoError) app.toast(`Saved, but the logo didn't take: ${logoError}`, true);
    else app.toast(isNew ? `Added ${beer.name}` : `Saved ${beer.name}`);
    if (isNew && ui.opts.forTap && !logoError) ui.opts.onTapped?.(beer);
  }

  async function remove() {
    const b = current();
    if (!b || b.on_tap) return;
    if (ui.armed !== "delete") {
      ui.armed = "delete";
      paintForm();
      setTimeout(() => { if (ui.armed === "delete" && ui.el) { ui.armed = null; paintForm(); } }, 4000);
      return;
    }
    try {
      const r = await app.consoleApi(`/api/beers/${b.id}/delete`, {});
      app.toast(r.result === "archived" ? `Archived ${b.name} (its keg history is kept; Show archived to restore it)` : `Deleted ${b.name}`);
    } catch (e) { return app.toast(e.message, true); }
    await load();
    if (ui.el) select(ui.beers.find((x) => !x.archived)?.id ?? "new");
  }

  async function restore() {
    const b = current();
    try {
      await app.consoleApi(`/api/beers/${b.id}/restore`, {});
      app.toast(`${b.name} is back in the library`);
    } catch (e) { return app.toast(e.message, true); }
    await load();
    if (ui.el) select(b.id);
  }

  app.beers = { mount, unmount, dirty: () => !!ui.el && !!ui.draft && dirty() };
})();
