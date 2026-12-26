"use strict";

const STATUS_LABEL = {
  new: "Nuovo", generating: "Generazione…", draft: "Bozza", ready: "Pronto",
  uploading: "Upload…", uploaded: "Pubblicato", error: "Errore",
};
const TITLE_MAX = 60;
const DESC_MAX = 2000;

const state = { meta: null, filter: "all", selected: new Set(), pollTimer: null };
const view = document.getElementById("view");

// ------------------------------------------------------------------ utils
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const fmtPrice = (p) => (p == null ? "—" : `${Number(p).toFixed(2).replace(".", ",")} €`);
const photoUrl = (p, name) => `/photos/${p.id}/${name}?v=${p.rev}`;

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers = { "Content-Type": "application/json" };
  }
  const res = await fetch(path, init);
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) throw new Error((data && data.detail) || `HTTP ${res.status}`);
  return data;
}

let toastTimer;
function toast(msg, isError = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = "toast" + (isError ? " error" : "");
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), isError ? 7000 : 3000);
}

function debounce(fn, ms = 300) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

// ------------------------------------------------------------------ router
async function updateInboxBadge() {
  const badge = $("#inbox-badge");
  if (!badge) return;
  try {
    const data = await api("/api/inbox");
    if (data.total > 0) {
      badge.textContent = data.total;
      badge.hidden = false;
    } else {
      badge.hidden = true;
    }
  } catch (e) {
    badge.hidden = true;
  }
}

async function route() {
  clearInterval(state.pollTimer);
  const hash = location.hash || "#/";
  $$("[data-nav]").forEach((a) => {
    if (a.dataset.nav === "settings") a.classList.toggle("active", hash.startsWith("#/settings"));
    else if (a.dataset.nav === "wardrobe") a.classList.toggle("active", hash.startsWith("#/wardrobe"));
    else if (a.dataset.nav === "inbox") a.classList.toggle("active", hash.startsWith("#/inbox"));
    else if (a.dataset.nav === "list") a.classList.toggle("active", hash === "#/" || (!hash.startsWith("#/settings") && !hash.startsWith("#/inbox") && !hash.startsWith("#/wardrobe") && !hash.startsWith("#/p/")));
  });
  if (!state.meta) state.meta = await api("/api/meta");
  updateInboxBadge();
  if (hash.startsWith("#/p/")) return renderEditor(decodeURIComponent(hash.slice(4)));
  if (hash.startsWith("#/settings")) return renderSettings();
  if (hash.startsWith("#/inbox")) return renderInbox();
  if (hash.startsWith("#/wardrobe")) return renderWardrobe();
  return renderList();
}
window.addEventListener("hashchange", route);

// ------------------------------------------------------------------ lista
async function renderList() {
  view.innerHTML = `
    <div class="toolbar">
      <h1>Catalogo</h1>
      <div class="filters" id="filters"></div>
      <span class="spacer"></span>
      <label class="inline-check" title="Se disattivato, dopo il raggruppamento i prodotti restano “Nuovo”: sistemi i gruppi a mano e poi premi “Genera descrizioni”"><input type="checkbox" id="auto-gen"> genera descrizioni subito</label>
      <a href="#/inbox" class="btn primary" title="Carica foto dallo smartphone o dal PC" style="text-decoration:none;display:inline-flex;align-items:center;gap:6px">📷 Carica Foto</a>
      <button id="btn-import" title="Importa le foto presenti nel catalogo e raggruppale per articolo">Importa foto</button>
      <button id="btn-generate-new" hidden title="Genera le descrizioni di tutti i prodotti ancora in stato “Nuovo”">Genera descrizioni</button>
      <button id="btn-retry-failed" hidden title="Rimette in coda i prodotti la cui generazione è fallita o è stata interrotta">Riprova falliti</button>
      <button id="btn-upload-ready" class="primary">Carica tutti i pronti</button>
    </div>
    <div class="selbar">
      <label><input type="checkbox" id="sel-all"> Seleziona tutti</label>
      <span id="sel-count" class="muted"></span>
      <button id="btn-regroup-selected" class="small" disabled title="Unisce le foto dei prodotti selezionati e le fa raggruppare di nuovo dall'AI">Ri-raggruppa con AI</button>
      <button id="btn-generate-selected" class="small" disabled title="(Ri)genera con l'AI le descrizioni dei prodotti selezionati">Genera selezionati</button>
      <button id="btn-upload-selected" class="small" disabled>Carica selezionati</button>
      <button id="btn-mark-selected" class="small" disabled title="Per articoli già messi su Vinted a mano">Segna pubblicati</button>
      <button id="btn-delete-selected" class="small danger" disabled>Elimina selezionati</button>
      <button id="btn-clear-selected" class="small" disabled>Annulla selezione</button>
    </div>
    <div class="dropzone" id="drop">
      Trascina qui le foto (o <label style="display:inline;margin:0;font-weight:600;color:var(--accent);cursor:pointer">scegli file<input id="file-new" type="file" accept="image/*" multiple hidden></label>):
      vengono <strong>raggruppate per articolo</strong> in automatico <span id="drop-gen">e le schede generate dall'AI</span>.
      <label style="display:inline-flex;gap:6px;align-items:center;font-weight:400;margin:8px 0 0"><input type="checkbox" id="single" style="width:auto"> sono tutte dello stesso articolo</label>
    </div>
    <div id="grid" class="grid"></div>`;

  const drop = $("#drop");
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, () => drop.classList.remove("over")));
  drop.addEventListener("drop", (e) => { e.preventDefault(); createProduct(e.dataTransfer.files); });
  $("#file-new").addEventListener("change", (e) => createProduct(e.target.files));

  const autoGen = $("#auto-gen");
  const syncAutoGen = () => { $("#drop-gen").textContent = autoGen.checked ? "e le schede generate dall'AI" : "(le schede le generi dopo, con “Genera descrizioni”)"; };
  api("/api/jobs").then((j) => { autoGen.checked = !!j.auto_generate; syncAutoGen(); }).catch(() => {});
  autoGen.onchange = async () => {
    syncAutoGen();
    try { await api("/api/settings/auto-generate", { method: "PUT", json: { enabled: autoGen.checked } }); }
    catch (e) { toast(e.message, true); }
  };
  $("#btn-import").onclick = async () => {
    try {
      const r = await api("/api/inbox/import", { method: "POST" });
      toast(r.started ? `Import avviato: raggruppamento${autoGen.checked ? " e generazione" : ""} in corso (vedi Attività)` : `Nessuna foto trovata in ${r.inbox}`);
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-generate-new").onclick = () => startGeneration(null);
  $("#btn-retry-failed").onclick = () => startGeneration(null, "failed");
  $("#btn-regroup-selected").onclick = () => regroupSelected();
  $("#btn-generate-selected").onclick = () => startGeneration([...state.selected]);
  $("#btn-upload-ready").onclick = () => startUpload(null);
  $("#btn-upload-selected").onclick = () => startUpload([...state.selected]);
  $("#btn-mark-selected").onclick = () => markSelectedPublished();
  $("#btn-delete-selected").onclick = () => deleteSelected();
  $("#btn-clear-selected").onclick = () => { state.selected.clear(); loadList(); };
  $("#sel-all").onchange = (e) => {
    $$("#grid .card").forEach((c) => (e.target.checked ? state.selected.add(c.dataset.id) : state.selected.delete(c.dataset.id)));
    loadList();
  };

  await loadList();
  clearInterval(state.pollTimer);
  if (!location.hash.startsWith("#/p/") && !location.hash.startsWith("#/settings")) {
    state.pollTimer = setInterval(loadList, 4000);
  }
}

async function createProduct(files) {
  if (!files || !files.length) return;
  const fd = new FormData();
  [...files].forEach((f) => fd.append("files", f));
  const single = files.length === 1 || ($("#single") && $("#single").checked);
  if (!single) {
    fd.append("mtimes", JSON.stringify([...files].map((f) => f.lastModified || null)));
    try {
      const r = await api("/api/products/batch", { method: "POST", body: fd });
      toast(`${r.photos} foto ricevute: raggruppamento${$("#auto-gen")?.checked ? " e generazione" : ""} in corso (vedi Attività)`);
    } catch (e) { toast(e.message, true); }
    return;
  }
  try {
    const p = await api("/api/products", { method: "POST", body: fd });
    toast("Prodotto creato, generazione in corso…");
    location.hash = `#/p/${p.id}`;
  } catch (e) { toast(e.message, true); }
}

function generationFailed(p) {
  return p.status === "error" && (p.last_error || "").startsWith("Generazione");
}

async function regroupSelected() {
  const ids = [...state.selected];
  if (ids.length === 0) return;
  const photos = (state.lastProducts || []).filter((p) => state.selected.has(p.id)).reduce((n, p) => n + p.photos.length, 0);
  if (!confirm(`Unire le ${photos} foto di ${ids.length} ${ids.length === 1 ? "prodotto" : "prodotti"} e farle raggruppare di nuovo dall'AI?

`
    + "I prodotti selezionati verranno sostituiti da quelli nuovi (titoli e descrizioni già generati si perdono). "
    + "Se l'AI fallisce restano come sono.")) return;
  try {
    const r = await api("/api/products/regroup", { method: "POST", json: { ids } });
    const skipped = Object.keys(r.skipped);
    toast(`Ri-raggruppamento avviato (vedi Attività)` + (skipped.length ? ` — saltati ${skipped.length}` : ""), skipped.length > 0);
    state.selected.clear();
    loadList();
  } catch (e) { toast(e.message, true); }
}

async function startGeneration(ids, scope = "new") {
  const n = ids ? ids.length : (state.lastProducts || []).filter(scope === "failed" ? generationFailed : (p) => p.status === "new" && !p.title).length;
  if (!n) return;
  if (ids && (state.lastProducts || []).some((p) => ids.includes(p.id) && p.title)
      && !confirm(`Rigenerare con l'AI ${n} ${n === 1 ? "prodotto" : "prodotti"}? Titolo, descrizione e campi verranno sovrascritti.`)) return;
  try {
    const r = await api("/api/generate", { method: "POST", json: { ids, scope } });
    const skipped = Object.entries(r.skipped);
    toast(`Generazione avviata: ${r.started.length}` + (skipped.length ? ` — saltati ${skipped.length}: ${skipped.map(([k, v]) => `${k} (${v})`).join("; ")}` : ""), skipped.length > 0);
    if (ids) state.selected.clear();
    loadList();
  } catch (e) { toast(e.message, true); }
}

async function startUpload(ids) {
  const what = ids ? `${ids.length} prodotti selezionati` : "tutti i prodotti pronti";
  if (!confirm(`Pubblicare su Vinted ${what}? Gli upload partono in sequenza con una pausa tra l'uno e l'altro.`)) return;
  try {
    const r = await api("/api/upload", { method: "POST", json: { product_ids: ids } });
    const skipped = Object.entries(r.skipped);
    toast(`In coda: ${r.queued.length}` + (skipped.length ? ` — saltati ${skipped.length}: ${skipped.map(([k, v]) => `${k} (${v})`).join("; ")}` : ""), skipped.length > 0);
    state.selected.clear();
    loadList();
  } catch (e) { toast(e.message, true); }
}

async function markPublished(ids, published, vintedUrl = "") {
  const r = await api("/api/products/mark-published", { method: "POST", json: { ids, published, vinted_url: vintedUrl } });
  const skipped = Object.entries(r.skipped);
  if (skipped.length) toast(`Non aggiornati ${skipped.length}: ${skipped.map(([k, v]) => `${k} (${v})`).join("; ")}`, true);
  return r;
}

async function markSelectedPublished() {
  const ids = [...state.selected];
  if (!ids.length) return;
  if (!confirm(`Segnare ${ids.length} ${ids.length === 1 ? "prodotto" : "prodotti"} come già pubblicat${ids.length === 1 ? "o" : "i"} su Vinted?`)) return;
  try {
    const r = await markPublished(ids, true);
    r.updated.forEach((id) => state.selected.delete(id));
    if (r.updated.length) toast(`Segnati come pubblicati: ${r.updated.length}`);
    loadList();
  } catch (e) { toast(e.message, true); }
}

async function deleteSelected() {
  const ids = [...state.selected];
  if (!ids.length) return;
  const uploaded = (state.lastProducts || []).filter((p) => state.selected.has(p.id) && p.status === "uploaded").length;
  const msg = `Eliminare definitivamente ${ids.length} ${ids.length === 1 ? "prodotto" : "prodotti"} e le relative foto?`
    + (uploaded ? `\n\n${uploaded} già pubblicati: verranno rimossi solo da qui, gli annunci su Vinted restano online.` : "");
  if (!confirm(msg)) return;
  try {
    const r = await api("/api/products/delete", { method: "POST", json: { ids } });
    const skipped = Object.entries(r.skipped);
    r.deleted.forEach((id) => state.selected.delete(id));
    toast(`Eliminati: ${r.deleted.length}` + (skipped.length ? ` — non eliminati ${skipped.length}: ${skipped.map(([k, v]) => `${k} (${v})`).join("; ")}` : ""), skipped.length > 0);
    loadList();
  } catch (e) { toast(e.message, true); }
}

function updateSelectionBar(shown) {
  const n = state.selected.size;
  $("#sel-count").textContent = n ? `${n} selezionat${n === 1 ? "o" : "i"}` : "";
  ["#btn-regroup-selected", "#btn-generate-selected", "#btn-upload-selected", "#btn-mark-selected", "#btn-delete-selected", "#btn-clear-selected"].forEach((s) => ($(s).disabled = n === 0));
  const all = $("#sel-all");
  const visibleSelected = shown.filter((p) => state.selected.has(p.id)).length;
  all.checked = shown.length > 0 && visibleSelected === shown.length;
  all.indeterminate = visibleSelected > 0 && visibleSelected < shown.length;
}

async function loadList() {
  const grid = $("#grid");
  if (!grid) return;
  let products;
  try { products = await api("/api/products"); } catch (e) { return; }
  state.lastProducts = products;
  const pending = products.filter((p) => p.status === "new" && !p.title).length;
  const genBtn = $("#btn-generate-new");
  if (genBtn) { genBtn.hidden = pending === 0; genBtn.textContent = `Genera descrizioni (${pending})`; }
  const failed = products.filter(generationFailed).length;
  const retryBtn = $("#btn-retry-failed");
  if (retryBtn) { retryBtn.hidden = failed === 0; retryBtn.textContent = `Riprova falliti (${failed})`; }
  const existing = new Set(products.map((p) => p.id));
  [...state.selected].forEach((id) => { if (!existing.has(id)) state.selected.delete(id); });

  const counts = products.reduce((acc, p) => ((acc[p.status] = (acc[p.status] || 0) + 1), acc), {});
  const filters = [["all", `Tutti (${products.length})`], ...Object.keys(STATUS_LABEL).filter((s) => counts[s]).map((s) => [s, `${STATUS_LABEL[s]} (${counts[s]})`])];
  $("#filters").innerHTML = filters.map(([k, l]) => `<button class="small ${state.filter === k ? "active" : ""}" data-f="${k}">${esc(l)}</button>`).join("");
  $$("#filters button").forEach((b) => (b.onclick = () => { state.filter = b.dataset.f; loadList(); }));

  const shown = products.filter((p) => state.filter === "all" || p.status === state.filter);
  if (!shown.length) {
    grid.innerHTML = `<div class="empty" style="grid-column:1/-1">Nessun prodotto. Metti le foto in <code>inbox/</code> e premi “Importa da inbox”, oppure trascinale qui sopra.</div>`;
    updateSelectionBar(shown);
    return;
  }
  grid.innerHTML = shown.map((p) => `
    <div class="card ${state.selected.has(p.id) ? "selected" : ""}" data-id="${esc(p.id)}">
      <label class="card-sel" title="Seleziona"><input type="checkbox" class="sel" ${state.selected.has(p.id) ? "checked" : ""}></label>
      ${p.photos[0] ? `<img loading="lazy" src="${photoUrl(p, p.photos[0])}" alt="">` : `<img alt="">`}
      <div class="body">
        <div class="title" title="${esc(p.title)}">${esc(p.title || "(senza titolo)")}</div>
        <div class="row"><span class="price">${fmtPrice(p.price)}</span><span class="badge ${p.status}">${STATUS_LABEL[p.status]}</span></div>
        <div class="row muted">
          <span>${p.photos.length} foto${p.errors.length && p.status !== "uploaded" ? ` · ${p.errors.length} campi mancanti` : ""}</span>
          ${p.vinted_url ? `<a href="${esc(p.vinted_url)}" target="_blank" rel="noopener">Vinted ↗</a>` : ""}
        </div>
        ${(!p.brand_id && p.brand) || (!p.size_id && p.size_label) ? `
        <div class="row" style="gap:4px;flex-wrap:wrap;margin-top:3px">
          ${!p.brand_id && p.brand ? `<span class="badge warn" style="font-size:10px;padding:1px 6px" title="Brand '${esc(p.brand)}' da associare a un brand ufficiale Vinted">⚠️ Brand: ${esc(p.brand)}</span>` : ""}
          ${!p.size_id && p.size_label ? `<span class="badge warn" style="font-size:10px;padding:1px 6px" title="Taglia '${esc(p.size_label)}' da associare a una taglia ufficiale Vinted">⚠️ Taglia: ${esc(p.size_label)}</span>` : ""}
        </div>` : ""}
        ${p.status === "generating" ? `<div class="card-progress" data-progress="${esc(p.id)}">${progressHtml(p.id, true)}</div>` : ""}
        ${p.status === "error" ? `<div class="card-error" title="${esc(p.last_error)}">${
          (p.vinted_errors || []).length
            ? "Vinted: " + esc(p.vinted_errors.map((e) => `${e.label} – ${e.message}`).join("; "))
            : esc(p.last_error || "Errore")}</div>` : ""}
      </div>
    </div>`).join("");

  $$(".card", grid).forEach((card) => {
    card.onclick = (e) => {
      if (e.target.closest(".card-sel") || e.target.tagName === "A") return;
      // con una selezione attiva, il clic sulla card seleziona/deseleziona invece di aprire
      if (state.selected.size > 0) { toggleSelected(card); return; }
      location.hash = `#/p/${card.dataset.id}`;
    };
    $(".sel", card).onchange = () => toggleSelected(card, $(".sel", card).checked);
  });
  updateSelectionBar(shown);
}

function toggleSelected(card, on) {
  const id = card.dataset.id;
  const select = on === undefined ? !state.selected.has(id) : on;
  select ? state.selected.add(id) : state.selected.delete(id);
  card.classList.toggle("selected", select);
  $(".sel", card).checked = select;
  updateSelectionBar((state.lastProducts || []).filter((p) => state.filter === "all" || p.status === state.filter));
}

// ------------------------------------------------------------------ editor
async function renderEditor(id) {
  clearInterval(state.pollTimer);  // mai più di un timer di aggiornamento attivo
  let p;
  try { p = await api(`/api/products/${id}`); } catch (e) { view.innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
  const m = state.meta;
  const busy = p.status === "generating" || p.status === "uploading";

  view.innerHTML = `
    <div class="toolbar">
      <a href="#/">← Catalogo</a>
      <h1 style="margin-left:8px">${esc(p.title || "Nuovo prodotto")}</h1>
      <span class="badge ${p.status}">${STATUS_LABEL[p.status]}</span>
      ${p.vinted_url ? `<a href="${esc(p.vinted_url)}" target="_blank" rel="noopener">Apri su Vinted ↗</a>` : ""}
      ${p.status === "uploaded" || p.vinted_item_id ? `<button id="btn-republish-top" class="small primary" style="background:#0288d1;border-color:#0288d1;margin-left:8px" ${busy ? "disabled" : ""} title="Elimina il vecchio annuncio da Vinted e pubblica questo nuovo">🔄 Ripubblica articolo</button>` : ""}
    </div>
    ${p.status === "generating" ? `<div class="progress-box" data-progress="${esc(p.id)}">${progressHtml(p.id)}</div>` : ""}
    ${(p.vinted_errors || []).length ? `
      <div class="error-box">
        <strong>Vinted ha rifiutato l'annuncio.</strong> Correggi questi campi e ripubblica:
        <ul>${p.vinted_errors.map((e) => `<li><strong>${esc(e.label)}</strong>: ${esc(e.message)}</li>`).join("")}</ul>
      </div>` : p.last_error ? `<div class="error-box">${esc(p.last_error)}</div>` : ""}
    <div class="editor">
      <div>
        <div class="panel">
          <h2>Foto <span class="muted" style="font-weight:400">— trascina per riordinare, la prima è la copertina</span></h2>
          <p class="muted" style="margin:-4px 0 8px;font-size:12px">Clic sulla foto per anteprima · Spunta la casella per selezionare · Trascina per riordinare</p>
          <div class="photos" id="photos"></div>
          <div class="inline" id="move-bar" style="margin-top:10px;flex-wrap:wrap;gap:6px" hidden>
            <span id="move-count" class="muted" style="white-space:nowrap"></span>
            <select id="move-target"></select>
            <button id="btn-move">Sposta</button>
            <button id="btn-frame-vinted-picked" class="small primary" style="background:#0288d1;border-color:#0288d1" title="Incornicia le foto selezionate nel formato verticale 3:4 di Vinted con scala 85% anti-taglio">🖼️ Adatta a Vinted (3:4)</button>
            <button id="btn-square-picked" class="small" title="Aggiunge cornice bianca 1:1 alle foto selezionate">⬜ Rendi 1:1</button>
            <button id="btn-restore-picked" class="small" title="Ripristina le foto selezionate allo stato originale (rimuove cornice/tagli/rotazioni)">↺ Ripristina originali</button>
            <button id="btn-del-picked" class="danger">Elimina</button>
            <button id="btn-pick-all" class="small">Tutte</button>
            <button id="btn-pick-none" class="small">Annulla selezione</button>
          </div>
        </div>
        <div class="panel">
          ${p.ai_notes.length ? `<div class="notes"><strong>Da verificare</strong><ul>${p.ai_notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></div>` : ""}
          <label>Titolo <span class="counter" id="title-count"></span></label>
          <input id="f-title" value="${esc(p.title)}" maxlength="100">
          <label>Descrizione <span class="counter" id="desc-count"></span></label>
          <textarea id="f-description">${esc(p.description)}</textarea>
          <label>Note per l'AI <span class="hint">— informazioni che le foto non mostrano (taglia, misure, difetti…), usate quando rigeneri</span></label>
          <textarea id="f-user_notes" style="min-height:70px">${esc(p.user_notes)}</textarea>
          <div style="margin-top:10px"><button id="btn-generate" ${busy ? "disabled" : ""}>${p.status === "new" ? "Genera con AI" : "Rigenera con AI"}</button>
          <span class="muted">sovrascrive i campi con una nuova proposta</span></div>
        </div>
      </div>

      <div>
        <div class="panel">
          <h2>Dettagli Vinted</h2>
          <label>Categoria</label>
          <input id="cat-search" placeholder="Cerca categoria (es. jeans donna, sneakers uomo)…">
          <div id="cat-results"></div>
          <div class="current" id="cat-current"></div>

          <label>Brand</label>
          <div class="inline"><input id="f-brand" value="${esc(p.brand)}" placeholder="Nome brand"><button id="btn-brand">Cerca</button></div>
          <div id="brand-results"></div>
          <div class="current" id="brand-current"></div>

          <label>Taglia</label>
          <div class="inline">
            <select id="f-size"><option value="">—</option></select>
            <button id="btn-sizes" title="Carica le taglie disponibili da Vinted per questa categoria">Carica taglie</button>
          </div>
          <div class="current muted" id="size-current"></div>
          <div id="extra-attrs"></div>

          <div class="two">
            <div><label>Condizioni</label>
              <select id="f-condition">${[["", "—"], ...m.conditions.map((c) => [c.id, c.title])].map(([v, t]) => `<option value="${v}" ${p.condition_id == v && v !== "" ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></div>
            <div><label>Pacco</label>
              <select id="f-package">${[["", "—"], ...m.package_sizes.map((c) => [c.id, c.title])].map(([v, t]) => `<option value="${v}" ${p.package_size_id == v && v !== "" ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></div>
          </div>

          <label>Colori <span class="hint">— massimo 2</span></label>
          <div class="chips" id="colors">${m.colors.map((c) => `<span class="chip ${p.color_ids.includes(c.id) ? "on" : ""}" data-id="${c.id}">${esc(c.title)}</span>`).join("")}</div>

          <label style="display:flex;gap:8px;align-items:center;font-weight:400"><input type="checkbox" id="f-unisex" style="width:auto" ${p.is_unisex ? "checked" : ""}> Unisex</label>
        </div>

        <div class="panel">
          <h2>Prezzo</h2>
          <div class="inline"><input id="f-price" type="number" min="1" step="0.5" value="${p.price ?? ""}" style="max-width:140px"> <span>${esc(p.currency)}</span></div>
          <div class="current" id="vinted-price"></div>
          ${p.price_min != null ? `<div class="current">Forbice suggerita: <strong>${fmtPrice(p.price_min)} – ${fmtPrice(p.price_max)}</strong></div>` : ""}
          ${p.price_reasoning ? `<div class="current muted">${esc(p.price_reasoning)}</div>` : ""}
          <div class="inline" style="margin-top:12px">
            <input id="market-q" value="${esc(p.title)}" placeholder="Ricerca annunci simili">
            <button id="btn-market">Confronta su Vinted</button>
          </div>
          <div class="market" id="market"></div>
        </div>

        ${p.errors.length ? `<div class="panel"><strong>Mancano prima della pubblicazione:</strong><ul class="errors">${p.errors.map((e) => `<li>${esc(e)}</li>`).join("")}</ul></div>` : ""}

        <div class="actions">
          <button id="btn-save" class="primary">Salva</button>
          <button id="btn-ready" ${p.status === "uploaded" ? "disabled" : ""}>Salva e segna “Pronto”</button>
          ${p.status === "uploaded" || p.vinted_item_id
            ? `<button id="btn-republish" class="primary" style="background:#0288d1;border-color:#0288d1" ${busy ? "disabled" : ""} title="Elimina il vecchio annuncio da Vinted e ne pubblica uno nuovo con le foto e i testi aggiornati">🔄 Ripubblica articolo</button>`
            : `<button id="btn-upload" ${busy ? "disabled" : ""}>Pubblica ora</button>`}
          ${p.status === "uploaded"
            ? `<button id="btn-unmark" title="Riporta l'articolo in bozza (non tocca l'annuncio su Vinted)">Segna come non pubblicato</button>`
            : `<button id="btn-mark" ${busy ? "disabled" : ""} title="Per articoli già messi su Vinted a mano">Segna come pubblicato</button>`}
          <span class="spacer" style="flex:1"></span>
          <button id="btn-delete" class="danger">Elimina</button>
        </div>
      </div>
    </div>`;

  // ---- stato modificabile locale
  const edit = {
    catalog_id: p.catalog_id, catalog_path: p.catalog_path, brand_id: p.brand_id,
    size_id: p.size_id, size_label: p.size_label, color_ids: [...p.color_ids], photos: [...p.photos],
    extra_attributes: { ...(p.extra_attributes || {}) },
    picked: new Set(),
    anchor: null,  // ultima foto cliccata, per la selezione a intervallo
  };

  renderPhotos(p, edit);

  // sposta foto selezionate in un altro prodotto (per correggere il raggruppamento automatico)
  $("#btn-move").onclick = async () => {
    const names = [...edit.picked];
    const target = $("#move-target").value || null;
    if (!names.length) return;
    try {
      await save();  // non perdere modifiche non salvate
      const r = await api(`/api/products/${p.id}/photos/move`, { method: "POST", json: { names, target_id: target } });
      toast(`${names.length} foto spostate`);
      if (names.length === edit.photos.length) location.hash = `#/p/${r.target_id}`;  // sorgente rimasta vuota
      else renderEditor(p.id);
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-frame-vinted-picked").onclick = async () => {
    const names = edit.photos.filter((n) => edit.picked.has(n));
    if (!names.length) return;
    if (!confirm(`Incorniciare le ${names.length} foto selezionate in formato 3:4 verticale per Vinted (con cornice bianca e scala 85% anti-taglio nel feed)?`)) return;
    try {
      const updated = await api(`/api/products/${p.id}/photos/frame-batch`, {
        method: "POST",
        json: { names, aspect_ratio: "3:4", scale: 0.85 },
      });
      p.rev = updated.rev;
      renderPhotos(p, edit);
      toast(`${names.length} foto adattate a Vinted (3:4)!`);
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-square-picked").onclick = async () => {
    const names = edit.photos.filter((n) => edit.picked.has(n));
    if (!names.length) return;
    try {
      const updated = await api(`/api/products/${p.id}/photos/square-batch`, { method: "POST", json: { names } });
      p.rev = updated.rev;
      renderPhotos(p, edit);
      toast(`Cornice bianca 1:1 applicata a ${names.length} foto!`);
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-restore-picked").onclick = async () => {
    const names = edit.photos.filter((n) => edit.picked.has(n));
    if (!names.length) return;
    if (!confirm(`Ripristinare le ${names.length} foto selezionate allo stato originale (eliminando cornici, ritagli e rotazioni)?`)) return;
    try {
      const updated = await api(`/api/products/${p.id}/photos/restore-batch`, { method: "POST", json: { names } });
      p.rev = updated.rev;
      renderPhotos(p, edit);
      toast(`${names.length} foto ripristinate all'originale!`);
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-del-picked").onclick = async () => {
    const names = edit.photos.filter((n) => edit.picked.has(n));
    if (!names.length) return;
    const all = names.length === edit.photos.length;
    if (!confirm(`Eliminare definitivamente ${names.length} foto?` + (all ? "\n\nIl prodotto resterà senza foto." : ""))) return;
    try {
      const updated = await api(`/api/products/${p.id}/photos/delete`, { method: "POST", json: { names } });
      edit.photos = edit.photos.filter((n) => updated.photos.includes(n));
      edit.picked.clear();
      edit.anchor = null;
      p.rev = updated.rev;
      renderPhotos(p, edit);
      toast(`${names.length} foto eliminate`);
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-pick-all").onclick = () => { edit.photos.forEach((n) => edit.picked.add(n)); renderPhotos(p, edit); };
  $("#btn-pick-none").onclick = () => { edit.picked.clear(); edit.anchor = null; renderPhotos(p, edit); };
  const counters = () => {
    const t = $("#f-title").value.length, d = $("#f-description").value.length;
    $("#title-count").textContent = `${t}/${TITLE_MAX}`;
    $("#title-count").classList.toggle("over", t > TITLE_MAX);
    $("#desc-count").textContent = `${d}/${DESC_MAX}`;
    $("#desc-count").classList.toggle("over", d > DESC_MAX);
  };
  $("#f-title").oninput = counters;
  $("#f-description").oninput = counters;
  counters();

  // categoria
  const showCat = () => ($("#cat-current").innerHTML = edit.catalog_id
    ? `Selezionata: <strong>${esc(edit.catalog_path)}</strong> <span class="muted">(#${edit.catalog_id})</span>`
    : `<span style="color:var(--danger)">Nessuna categoria selezionata</span>`);
  showCat();
  $("#cat-search").oninput = debounce(async (e) => {
    const q = e.target.value.trim();
    const box = $("#cat-results");
    if (!q) { box.innerHTML = ""; return; }
    const res = await api(`/api/meta/catalogs?q=${encodeURIComponent(q)}`);
    box.innerHTML = res.length ? `<div class="search-results">${res.map((c) => `<div data-id="${c.id}" data-path="${esc(c.path)}">${esc(c.path)}</div>`).join("")}</div>` : `<div class="muted">Nessun risultato</div>`;
    $$("[data-id]", box).forEach((d) => (d.onclick = () => {
      edit.catalog_id = Number(d.dataset.id); edit.catalog_path = d.dataset.path;
      edit.size_id = null; edit.size_label = "";
      box.innerHTML = ""; $("#cat-search").value = "";
      showCat(); fillSizes([]); showSize();
      edit.extra_attributes = {};
      loadSizes(false);
      loadExtraAttrs();
    }));
  }, 250);

  // brand
  const showBrand = () => {
    const typed = $("#f-brand").value.trim();
    $("#brand-current").innerHTML = edit.brand_id
      ? `ID Vinted: <strong>${edit.brand_id}</strong> <button class="small" id="btn-nobrand">Senza brand</button>`
      : typed
        ? `<span class="muted">“${esc(typed)}” non è associato a un brand Vinted: premi Cerca per selezionarlo, altrimenti verrà pubblicato <strong>senza brand</strong>.</span>`
        : `<span class="muted">Annuncio <strong>senza brand</strong>.</span>`;
    const nb = $("#btn-nobrand");
    if (nb) nb.onclick = () => { edit.brand_id = null; $("#f-brand").value = ""; $("#brand-results").innerHTML = ""; showBrand(); };
  };
  showBrand();
  $("#f-brand").oninput = () => { edit.brand_id = null; showBrand(); };
  $("#btn-brand").onclick = async () => {
    const q = $("#f-brand").value.trim();
    if (!q) return;
    const box = $("#brand-results");
    box.innerHTML = `<div class="muted">Ricerca…</div>`;
    try {
      const r = await api(`/api/meta/brands?q=${encodeURIComponent(q)}${edit.catalog_id ? `&catalog_id=${edit.catalog_id}` : ""}`);
      box.innerHTML = (r.results.length ? `<div class="search-results">${r.results.map((b) => `<div data-id="${b.id}" data-title="${esc(b.title)}">${esc(b.title)} <span class="muted">#${b.id} · ${b.source}</span></div>`).join("")}</div>` : `<div class="muted">Nessun brand trovato</div>`)
        + (r.live_error ? `<div class="muted">Ricerca live Vinted non disponibile: ${esc(r.live_error)}</div>` : "");
      $$("[data-id]", box).forEach((d) => (d.onclick = () => {
        edit.brand_id = Number(d.dataset.id); $("#f-brand").value = d.dataset.title;
        box.innerHTML = ""; showBrand();
      }));
    } catch (e) { box.innerHTML = `<div class="muted">${esc(e.message)}</div>`; }
  };

  // taglia
  const showSize = () => ($("#size-current").textContent = edit.size_id
    ? `ID taglia: ${edit.size_id}`
    : (edit.size_label ? `Taglia proposta “${edit.size_label}” non associata: carica le taglie e selezionala` : "Nessuna taglia (ok per categorie senza taglia)"));
  function fillSizes(options) {
    const sel = $("#f-size");
    const opts = options.slice();
    if (edit.size_id && !opts.some((o) => o.id === edit.size_id)) opts.unshift({ id: edit.size_id, title: edit.size_label || `#${edit.size_id}` });
    let lastGroup = null;
    sel.innerHTML = `<option value="">—</option>` + opts.map((o) => {
      const grp = o.group && o.group !== lastGroup ? `<option disabled>── ${esc(o.group)}</option>` : "";
      lastGroup = o.group || lastGroup;
      return `${grp}<option value="${o.id}" ${o.id === edit.size_id ? "selected" : ""}>${esc(o.title)}</option>`;
    }).join("");
  }
  async function loadSizes(refresh) {
    if (!edit.catalog_id) { toast("Seleziona prima una categoria", true); return; }
    $("#size-current").textContent = "Caricamento taglie…";
    try {
      const opts = await api(`/api/meta/sizes?catalog_id=${edit.catalog_id}${refresh ? "&refresh=true" : ""}`);
      fillSizes(opts);
      showSize();
      if (!opts.length) $("#size-current").textContent = "Questa categoria non ha taglie su Vinted";
    } catch (e) { $("#size-current").textContent = e.message; }
  }
  fillSizes([]);
  showSize();
  $("#f-size").onchange = (e) => {
    const opt = e.target.selectedOptions[0];
    edit.size_id = e.target.value ? Number(e.target.value) : null;
    edit.size_label = edit.size_id ? opt.textContent : "";
    showSize();
  };
  $("#btn-sizes").onclick = () => loadSizes(true);
  if (edit.catalog_id) loadSizes(false);

  // altri campi obbligatori del form Vinted per la categoria (es. lunghezza della gonna)
  async function loadExtraAttrs() {
    const box = $("#extra-attrs");
    if (!edit.catalog_id) { box.innerHTML = ""; return; }
    let attrs;
    try { attrs = await api(`/api/meta/attributes?catalog_id=${edit.catalog_id}`); }
    catch (e) { box.innerHTML = `<div class="current muted">Campi aggiuntivi Vinted non verificabili: ${esc(e.message)}</div>`; return; }
    const codes = new Set(attrs.map((a) => a.code));
    Object.keys(edit.extra_attributes).forEach((c) => { if (!codes.has(c)) delete edit.extra_attributes[c]; });
    box.innerHTML = attrs.map((a) => {
      const cur = (edit.extra_attributes[a.code] || [])[0];
      return `<label>${esc(a.title)} <span class="hint">— richiesto da Vinted per questa categoria</span></label>
        <select data-attr="${esc(a.code)}"><option value="">—</option>${a.options.map((o) =>
          `<option value="${o.id}" ${o.id === cur ? "selected" : ""}>${esc(o.group ? `${o.group} · ${o.title}` : o.title)}</option>`).join("")}</select>`;
    }).join("");
    $$("[data-attr]", box).forEach((sel) => (sel.onchange = () => {
      if (sel.value) edit.extra_attributes[sel.dataset.attr] = [Number(sel.value)];
      else delete edit.extra_attributes[sel.dataset.attr];
    }));
  }
  loadExtraAttrs();

  // colori
  $$("#colors .chip").forEach((chip) => (chip.onclick = () => {
    const cid = Number(chip.dataset.id);
    if (edit.color_ids.includes(cid)) edit.color_ids = edit.color_ids.filter((x) => x !== cid);
    else if (edit.color_ids.length < 2) edit.color_ids.push(cid);
    else { toast("Massimo 2 colori", true); return; }
    $$("#colors .chip").forEach((c) => c.classList.toggle("on", edit.color_ids.includes(Number(c.dataset.id))));
  }));

  // prezzo suggerito da Vinted (stessi dati del form di vendita: prezzi di vendita reali)
  const showVintedPrice = (s, note = "") => {
    const box = $("#vinted-price");
    const refresh = `<button class="small" id="vp-refresh" title="Ricalcola con categoria, brand, condizioni e taglia attuali">Aggiorna</button>`;
    if (!s) { box.innerHTML = `<span class="muted">${esc(note || "Prezzo suggerito da Vinted: non ancora calcolato")}</span> ${refresh}`; }
    else {
      const label = s.source === "market" ? "Stima dal mercato (Vinted non ha un suggerimento)" : "Suggerito da Vinted";
      box.innerHTML = `${label}: <strong>${fmtPrice(s.price)}</strong> <span class="muted">(${fmtPrice(s.min)} – ${fmtPrice(s.max)} · ${esc(s.basis)}${s.sold_items ? ", da articoli venduti" : ""})</span>
        <button class="small" id="vp-use">Usa</button> ${refresh}`;
      $("#vp-use").onclick = () => ($("#f-price").value = s.price);
    }
    $("#vp-refresh").onclick = async () => {
      if (!edit.catalog_id) { toast("Seleziona prima una categoria", true); return; }
      box.innerHTML = `<span class="muted">Richiesta a Vinted…</span>`;
      const q = new URLSearchParams({ catalog_id: edit.catalog_id });
      if (edit.brand_id) q.set("brand_id", edit.brand_id);
      if ($("#f-condition").value) q.set("condition_id", $("#f-condition").value);
      if (edit.size_id) q.set("size_id", edit.size_id);
      try {
        const r = await api(`/api/price-suggestion?${q}`);
        showVintedPrice(r.suggestion, edit.brand_id ? "Vinted non ha un prezzo suggerito per questa combinazione" : "Vinted suggerisce il prezzo solo se è indicato un brand, e non ci sono abbastanza annunci simili per una stima");
      } catch (e) { showVintedPrice(null, e.message); }
    };
  };
  showVintedPrice(p.vinted_suggestion);

  // mercato
  $("#btn-market").onclick = async () => {
    const box = $("#market");
    box.innerHTML = `<div class="muted" style="margin-top:8px">Ricerca annunci…</div>`;
    try {
      const r = await api(`/api/products/${p.id}/market?q=${encodeURIComponent($("#market-q").value)}`);
      if (!r.items.length) { box.innerHTML = `<div class="muted" style="margin-top:8px">Nessun annuncio simile trovato. Prova una ricerca più generica.</div>`; return; }
      const s = r.summary;
      box.innerHTML = `
        <div class="stats">
          <div><span class="muted">Mediana</span><strong>${fmtPrice(s.median)}</strong></div>
          <div><span class="muted">25°–75°</span><strong>${fmtPrice(s.p25)} – ${fmtPrice(s.p75)}</strong></div>
          <div><span class="muted">Annunci</span><strong>${s.count}</strong></div>
          <button class="small" id="use-median">Usa mediana</button>
        </div>
        <table>${r.items.map((i) => `<tr><td><a href="${esc(i.url)}" target="_blank" rel="noopener">${esc(i.title)}</a><br><span class="muted">${esc(i.brand)} ${i.size ? "· " + esc(i.size) : ""}</span></td><td class="num">${fmtPrice(i.price)}</td></tr>`).join("")}</table>`;
      $("#use-median").onclick = () => ($("#f-price").value = Math.round(s.median * 2) / 2);
    } catch (e) { box.innerHTML = `<div class="muted" style="margin-top:8px">${esc(e.message)}</div>`; }
  };

  // salvataggio
  const collect = () => ({
    title: $("#f-title").value.trim(),
    description: $("#f-description").value,
    user_notes: $("#f-user_notes").value,
    brand: edit.brand_id ? $("#f-brand").value.trim() : "",  // senza ID Vinted -> senza brand
    brand_id: edit.brand_id,
    catalog_id: edit.catalog_id,
    size_id: edit.size_id,
    size_label: edit.size_label,
    condition_id: $("#f-condition").value ? Number($("#f-condition").value) : null,
    package_size_id: $("#f-package").value ? Number($("#f-package").value) : null,
    color_ids: edit.color_ids,
    is_unisex: $("#f-unisex").checked,
    extra_attributes: edit.extra_attributes,
    price: $("#f-price").value ? Number($("#f-price").value) : null,
    photos: edit.photos,
  });
  async function save(extra = {}) {
    const saved = await api(`/api/products/${p.id}`, { method: "PUT", json: { ...collect(), ...extra } });
    return saved;
  }
  $("#btn-save").onclick = async () => {
    try { await save(); toast("Salvato"); renderEditor(p.id); } catch (e) { toast(e.message, true); }
  };
  $("#btn-ready").onclick = async () => {
    try {
      const saved = await save();
      if (saved.errors.length) { toast("Salvato, ma mancano: " + saved.errors.join(", "), true); renderEditor(p.id); return; }
      await save({ status: "ready" });
      toast("Segnato come pronto"); renderEditor(p.id);
    } catch (e) { toast(e.message, true); }
  };
  const handleRepublish = async () => {
    try {
      const saved = await save();
      if (saved.errors && saved.errors.length) {
        toast("Impossibile ripubblicare, mancano: " + saved.errors.join(", "), true);
        renderEditor(p.id);
        return;
      }
      const msg = p.vinted_item_id
        ? "Ripubblicare questo articolo su Vinted?\n\nIl vecchio annuncio verrà eliminato e ne verrà caricato uno nuovo fresco con le foto e i dati aggiornati."
        : "Pubblicare questo annuncio su Vinted adesso?";
      if (!confirm(msg)) return;

      const btns = [$("#btn-republish"), $("#btn-republish-top")].filter(Boolean);
      btns.forEach((b) => {
        b.disabled = true;
        b.dataset.origText = b.textContent;
        b.textContent = "Ripubblicazione in corso…";
      });
      toast("Ripubblicazione su Vinted in corso…");

      const r = await api(`/api/products/${p.id}/republish`, { method: "POST" });
      toast("Articolo ripubblicato con successo su Vinted!");
      renderEditor(p.id);
    } catch (e) {
      toast("Ripubblicazione fallita: " + e.message, true);
      renderEditor(p.id);
    }
  };
  if ($("#btn-republish")) $("#btn-republish").onclick = handleRepublish;
  if ($("#btn-republish-top")) $("#btn-republish-top").onclick = handleRepublish;

  if ($("#btn-upload")) $("#btn-upload").onclick = async () => {
    try {
      const saved = await save();
      if (saved.errors.length) { toast("Mancano: " + saved.errors.join(", "), true); renderEditor(p.id); return; }
      if (!confirm("Pubblicare questo annuncio su Vinted adesso?")) return;
      const r = await api("/api/upload", { method: "POST", json: { product_ids: [p.id] } });
      if (Object.keys(r.skipped).length) toast(Object.values(r.skipped).join("; "), true);
      else toast("Upload in coda");
      renderEditor(p.id);
    } catch (e) { toast(e.message, true); }
  };
  if ($("#btn-mark")) $("#btn-mark").onclick = async () => {
    const url = prompt("Segnare l'articolo come già pubblicato su Vinted?\n\nLink all'annuncio (facoltativo):", "");
    if (url === null) return;
    try {
      await save();
      const r = await markPublished([p.id], true, url.trim());
      if (r.updated.length) toast("Segnato come pubblicato");
      renderEditor(p.id);
    } catch (e) { toast(e.message, true); }
  };
  if ($("#btn-unmark")) $("#btn-unmark").onclick = async () => {
    if (!confirm("Riportare l'articolo in bozza? L'annuncio su Vinted (se esiste) non viene toccato.")) return;
    try {
      const r = await markPublished([p.id], false);
      if (r.updated.length) toast("Riportato in bozza");
      renderEditor(p.id);
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-generate").onclick = async () => {
    try {
      await save();
      await api(`/api/products/${p.id}/generate`, { method: "POST" });
      toast("Generazione avviata…");
      renderEditor(p.id);
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-delete").onclick = async () => {
    const extra = p.status === "uploaded" ? "\n\nVerrà rimosso solo da qui: l'annuncio su Vinted resta online." : "";
    if (!confirm("Eliminare definitivamente questo prodotto e le sue foto?" + extra)) return;
    try {
      await api(`/api/products/${p.id}`, { method: "DELETE" });
      location.hash = "#/";
    } catch (e) { toast(e.message, true); }
  };

  // aggiorna automaticamente mentre l'AI lavora / l'upload è in corso.
  // Un solo timer alla volta: si ferma da solo al primo cambio di stato, prima di ridisegnare
  // (prima restava attivo per sempre e ridisegnava l'editor ogni 2,5 s, togliendo il focus).
  if (busy) {
    const timer = setInterval(async () => {
      if (location.hash !== `#/p/${p.id}`) { clearInterval(timer); return; }
      const cur = await api(`/api/products/${p.id}`).catch(() => null);
      if (cur && cur.status !== p.status) {
        clearInterval(timer);
        renderEditor(p.id);
      }
    }, 2500);
    state.pollTimer = timer;
  }
}

function renderPhotos(p, edit) {
  const box = $("#photos");
  box.innerHTML = edit.photos.map((name, i) => `
    <div class="photo ${edit.picked.has(name) ? "picked" : ""}" draggable="true" data-name="${esc(name)}">
      <div class="photo-thumb" data-thumb="${i}" title="Clic per ingrandire · Trascina per riordinare">
        <img src="${photoUrl(p, name)}" alt="">
        ${i === 0 ? `<span class="cover">Copertina</span>` : ""}
        <label class="pick-wrap" title="Seleziona foto (Ctrl/Shift+clic per intervallo)">
          <input type="checkbox" class="pick" data-pick="${esc(name)}" ${edit.picked.has(name) ? "checked" : ""}>
        </label>
        <button class="del" title="Elimina foto" data-del="${esc(name)}">×</button>
      </div>
      <div class="photo-actions">
        <button class="btn-frame" title="Incornicia per Vinted (3:4 verticale, 1:1, scala libera)" data-frame="${esc(name)}">🖼️</button>
        <button class="btn-sq" title="Cornice bianca 1:1 rapida" data-sq="${esc(name)}">⬜</button>
        <button class="btn-crop" title="Ritaglia foto" data-crop="${esc(name)}">✂️</button>
        <button class="rot" title="Ruota di 90° in senso orario" data-rot="${esc(name)}">↻</button>
        <button class="btn-restore" title="Ripristina foto originale (rimuove cornice e ritaglio)" data-restore="${esc(name)}">↺</button>
      </div>
    </div>`).join("") + `<label class="photo add">+ Aggiungi<input type="file" accept="image/*" multiple hidden id="add-photos"></label>`;

  const rotate = async (name, degrees) => {
    const updated = await api(`/api/products/${p.id}/photos/${encodeURIComponent(name)}/rotate`, { method: "POST", json: { degrees } });
    p.rev = updated.rev;  // cambia l'URL delle immagini -> niente cache vecchia
    renderPhotos(p, edit);
  };

  const makeSquare = async (name) => {
    const updated = await api(`/api/products/${p.id}/photos/${encodeURIComponent(name)}/square`, { method: "POST" });
    p.rev = updated.rev;
    toast("Cornice bianca 1:1 applicata!");
    renderPhotos(p, edit);
  };

  const restore = async (name) => {
    const updated = await api(`/api/products/${p.id}/photos/${encodeURIComponent(name)}/restore`, { method: "POST" });
    p.rev = updated.rev;
    toast("Foto originale ripristinata!");
    renderPhotos(p, edit);
  };

  const crop = (name) => {
    openCropModal(p, name, (updated) => {
      p.rev = updated.rev;
      renderPhotos(p, edit);
    });
  };

  const frame = (name) => {
    openFrameModal(p, name, (updated) => {
      p.rev = updated.rev;
      renderPhotos(p, edit);
    });
  };

  const lightboxOpts = {
    urls: () => edit.photos.map((name) => photoUrl(p, name)),
    rotate: (i, degrees) => rotate(edit.photos[i], degrees),
    makeSquare: async (i) => {
      await makeSquare(edit.photos[i]);
    },
    frame: (i) => {
      frame(edit.photos[i]);
    },
    crop: (i) => {
      crop(edit.photos[i]);
    },
    restore: async (i) => {
      await restore(edit.photos[i]);
    },
  };
  $$("[data-restore]", box).forEach((b) => (b.onclick = async (e) => {
    e.stopPropagation();
    b.disabled = true;
    try { await restore(b.dataset.restore); } catch (err) { toast(err.message, true); b.disabled = false; }
  }));
  $$("[data-rot]", box).forEach((b) => (b.onclick = async (e) => {
    e.stopPropagation();
    b.disabled = true;
    try { await rotate(b.dataset.rot, 90); } catch (err) { toast(err.message, true); b.disabled = false; }
  }));
  $$("[data-frame]", box).forEach((b) => (b.onclick = (e) => {
    e.stopPropagation();
    frame(b.dataset.frame);
  }));
  $$("[data-sq]", box).forEach((b) => (b.onclick = async (e) => {
    e.stopPropagation();
    b.disabled = true;
    try { await makeSquare(b.dataset.sq); } catch (err) { toast(err.message, true); b.disabled = false; }
  }));
  $$("[data-crop]", box).forEach((b) => (b.onclick = (e) => {
    e.stopPropagation();
    crop(b.dataset.crop);
  }));

  // Clic su foto mostra l'anteprima (non seleziona)
  let isDragging = false;
  let dragTimer = null;

  $$(".photo-thumb", box).forEach((thumb) => {
    thumb.onclick = (e) => {
      if (e.target.closest("button") || e.target.closest(".pick") || e.target.closest(".pick-wrap")) return;
      if (isDragging) return;
      e.stopPropagation();
      openLightbox(lightboxOpts, Number(thumb.dataset.thumb));
    };
  });

  // Selezione: richiede di cliccare sulla casella di selezione
  const pick = (name, range) => {
    const from = edit.photos.indexOf(edit.anchor);
    const to = edit.photos.indexOf(name);
    if (range && from !== -1 && to !== -1) {
      const [a, b] = from < to ? [from, to] : [to, from];
      edit.photos.slice(a, b + 1).forEach((n) => edit.picked.add(n));
    } else {
      edit.picked.has(name) ? edit.picked.delete(name) : edit.picked.add(name);
    }
    edit.anchor = name;
    $$(".photo[draggable]", box).forEach((el) => {
      const on = edit.picked.has(el.dataset.name);
      el.classList.toggle("picked", on);
      const cb = $(".pick", el);
      if (cb) cb.checked = on;
    });
    updateMoveBar(p, edit);
  };

  $$(".pick", box).forEach((cb) => {
    cb.onclick = (e) => {
      e.stopPropagation();
      pick(cb.dataset.pick, e.ctrlKey || e.metaKey || e.shiftKey);
    };
  });
  $$(".pick-wrap", box).forEach((pw) => {
    pw.onclick = (e) => {
      e.stopPropagation();
      if (e.target.tagName !== "INPUT") {
        const cb = $(".pick", pw);
        if (cb) {
          cb.checked = !cb.checked;
          pick(cb.dataset.pick, e.ctrlKey || e.metaKey || e.shiftKey);
        }
      }
    };
  });
  updateMoveBar(p, edit);

  // Riordino con drag & drop: l'ordine viene salvato subito sul server al rilascio,
  // così nessun ricaricamento successivo dell'editor può riportare l'ordine vecchio.
  let dragged = null;
  const domOrder = () => $$(".photo[draggable]", box).map((x) => x.dataset.name);
  const persistOrder = async () => {
    const order = domOrder();
    if (order.join("|") === edit.photos.join("|")) return;
    edit.photos = order;
    try {
      const saved = await api(`/api/products/${p.id}`, { method: "PUT", json: { photos: order } });
      edit.photos = saved.photos;
      toast("Ordine foto salvato");
    } catch (err) { toast(err.message, true); }
    renderPhotos(p, edit);
  };
  $$(".photo[draggable]", box).forEach((el) => {
    el.addEventListener("dragstart", (e) => {
      isDragging = true;
      dragged = el; el.classList.add("dragging");
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", el.dataset.name);  // necessario per Firefox
    });
    el.addEventListener("dragend", () => {
      el.classList.remove("dragging");
      dragged = null;
      persistOrder();
      clearTimeout(dragTimer);
      dragTimer = setTimeout(() => { isDragging = false; }, 100);
    });
    el.addEventListener("dragover", (e) => {
      if (!dragged) return;
      e.preventDefault();
      if (dragged === el) return;
      const rect = el.getBoundingClientRect();
      const after = e.clientX > rect.left + rect.width / 2;
      el.parentNode.insertBefore(dragged, after ? el.nextSibling : el);
    });
  });
  // accetta il rilascio ovunque nella griglia (niente animazione di "ritorno" del browser)
  box.ondragover = (e) => { if (dragged) { e.preventDefault(); e.dataTransfer.dropEffect = "move"; } };
  box.ondrop = (e) => { if (dragged) e.preventDefault(); };
  $$("[data-del]", box).forEach((b) => (b.onclick = async (e) => {
    e.stopPropagation();
    if (!confirm("Eliminare questa foto?")) return;
    const updated = await api(`/api/products/${p.id}/photos/${encodeURIComponent(b.dataset.del)}`, { method: "DELETE" });
    edit.photos = edit.photos.filter((n) => n !== b.dataset.del && updated.photos.includes(n));
    p.rev = updated.rev;
    renderPhotos(p, edit);
  }));
  $("#add-photos").onchange = async (e) => {
    const fd = new FormData();
    [...e.target.files].forEach((f) => fd.append("files", f));
    try {
      const updated = await api(`/api/products/${p.id}/photos`, { method: "POST", body: fd });
      const added = updated.photos.filter((n) => !edit.photos.includes(n));
      edit.photos.push(...added);
      p.rev = updated.rev;
      renderPhotos(p, edit);
    } catch (err) { toast(err.message, true); }
  };
}

// ------------------------------------------------------------------ anteprima foto (lightbox)
// opts: { urls: () => string[], rotate?: (index, degrees) => Promise, makeSquare?: (index) => Promise, crop?: (index) => void }
function openLightbox(opts, index) {
  let urls = opts.urls();
  if (!urls.length) return;
  let i = index;
  const lb = document.createElement("div");
  lb.className = "lightbox";
  lb.innerHTML = `
    <img alt="">
    <button class="lb-close" title="Chiudi (Esc)">×</button>
    ${urls.length > 1 ? `<button class="lb-prev" title="Precedente (←)">‹</button><button class="lb-next" title="Successiva (→)">›</button>` : ""}
    <div class="lb-bar">
      ${opts.rotate ? `<button class="lb-rot" data-deg="-90" title="Ruota in senso antiorario (Q)">↺</button>` : ""}
      ${opts.rotate ? `<button class="lb-rot" data-deg="90" title="Ruota in senso orario (E)">↻</button>` : ""}
      ${opts.frame ? `<button class="lb-btn-text lb-frame" title="Incornicia / Rimpicciolisci per Vinted (3:4, 1:1, scala libera)">🖼️ Incornicia</button>` : ""}
      ${opts.makeSquare ? `<button class="lb-btn-text lb-sq" title="Aggiungi cornice bianca 1:1">⬜ 1:1</button>` : ""}
      ${opts.crop ? `<button class="lb-btn-text lb-crop" title="Ritaglia foto">✂️ Ritaglia</button>` : ""}
      ${opts.restore ? `<button class="lb-btn-text lb-restore" title="Ripristina foto originale (rimuove cornice/tagli)">↺ Ripristina originale</button>` : ""}
      <span class="lb-count"></span>
    </div>`;
  const img = $("img", lb);
  const show = () => {
    img.src = urls[i];
    $(".lb-count", lb).textContent = `${i + 1} / ${urls.length}${i === 0 ? " · copertina" : ""}`;
  };
  const step = (d) => { i = (i + d + urls.length) % urls.length; show(); };
  let rotating = false;
  const rotate = async (deg) => {
    if (!opts.rotate || rotating) return;
    rotating = true;
    $$(".lb-rot", lb).forEach((b) => (b.disabled = true));
    try {
      await opts.rotate(i, deg);
      urls = opts.urls();  // nuovi URL (cache-busting)
      show();
    } catch (err) { toast(err.message, true); }
    rotating = false;
    $$(".lb-rot", lb).forEach((b) => (b.disabled = false));
  };
  const close = () => { lb.remove(); document.removeEventListener("keydown", onKey); };
  const onKey = (e) => {
    if (e.key === "Escape") close();
    else if (e.key === "ArrowLeft") step(-1);
    else if (e.key === "ArrowRight") step(1);
    else if (e.key === "q" || e.key === "Q") rotate(-90);
    else if (e.key === "e" || e.key === "E") rotate(90);
  };
  lb.onclick = (e) => { if (e.target === lb) close(); };
  $(".lb-close", lb).onclick = close;
  if (urls.length > 1) {
    $(".lb-prev", lb).onclick = () => step(-1);
    $(".lb-next", lb).onclick = () => step(1);
  }
  $$(".lb-rot", lb).forEach((b) => (b.onclick = () => rotate(Number(b.dataset.deg))));
  $(".lb-frame", lb)?.addEventListener("click", () => {
    if (!opts.frame) return;
    const curIdx = i;
    close();
    opts.frame(curIdx);
  });
  $(".lb-sq", lb)?.addEventListener("click", async () => {
    if (!opts.makeSquare) return;
    try {
      await opts.makeSquare(i);
      urls = opts.urls();
      show();
    } catch (err) { toast(err.message, true); }
  });
  $(".lb-crop", lb)?.addEventListener("click", () => {
    if (!opts.crop) return;
    const curIdx = i;
    close();
    opts.crop(curIdx);
  });
  $(".lb-restore", lb)?.addEventListener("click", async () => {
    if (!opts.restore) return;
    try {
      await opts.restore(i);
      urls = opts.urls();
      show();
    } catch (err) { toast(err.message, true); }
  });
  img.onclick = () => img.classList.toggle("full");  // clic sull'immagine: dimensione reale / adatta
  document.addEventListener("keydown", onKey);
  document.body.appendChild(lb);
  show();
}

// ------------------------------------------------------------------ strumento ritaglio (crop modal)
function openCropModal(p, name, onDone) {
  let modal = $("#crop-modal");
  if (modal) modal.remove();

  modal = document.createElement("div");
  modal.id = "crop-modal";
  modal.className = "modal-backdrop";
  modal.innerHTML = `
    <div class="modal-dialog crop-dialog">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <h3 style="margin:0;display:flex;align-items:center;gap:8px">✂️ Ritaglia foto: <span style="font-size:14px;color:var(--muted)">${esc(name)}</span></h3>
        <button class="btn small" id="crop-x" style="font-size:16px;padding:2px 8px">✕</button>
      </div>
      <p class="muted" style="margin:0 0 10px;font-size:13px">
        Trascina il riquadro per spostarlo o i pallini agli angoli per ridimensionarlo. Scegli un formato per bloccare il rapporto di aspetto.
      </p>

      <!-- Rapporti di aspetto -->
      <div class="crop-ratios" style="display:flex;gap:6px;margin-bottom:10px;flex-wrap:wrap;align-items:center">
        <span style="font-size:12px;font-weight:600;margin-right:2px">Formato:</span>
        <button class="btn small ratio-btn active" data-ratio="free">Libero</button>
        <button class="btn small ratio-btn" data-ratio="1:1" title="Quadrato 1:1 perfetto per il feed e la copertina Vinted">1:1 Quadrato (Feed)</button>
        <button class="btn small ratio-btn" data-ratio="3:4" title="Verticale 3:4 proporzione standard Vinted">3:4 Verticale</button>
        <button class="btn small ratio-btn" data-ratio="4:3" title="Orizzontale 4:3">4:3 Orizzontale</button>
        <span class="spacer" style="flex:1"></span>
        <button class="btn small" id="crop-reset" title="Ripristina su tutta la foto">↺ Tutta la foto</button>
        <button class="btn small" id="crop-use-orig" title="Ripristina e carica la foto originale non modificata prima di ritagliare">↺ Foto originale</button>
        <button class="btn small primary" id="crop-to-frame" style="background:#0288d1;border-color:#0288d1" title="Aggiungi cornice bianca e rimpicciolisci invece di ritagliare">🖼️ Incornicia per Vinted</button>
      </div>

      <!-- Area di ritaglio -->
      <div class="crop-viewport" id="crop-viewport">
        <img id="crop-target-img" src="${photoUrl(p, name)}" alt="">
        <div id="crop-box">
          <div class="crop-handle handle-nw" data-dir="nw"></div>
          <div class="crop-handle handle-ne" data-dir="ne"></div>
          <div class="crop-handle handle-sw" data-dir="sw"></div>
          <div class="crop-handle handle-se" data-dir="se"></div>
          <div class="crop-grid-line h-line" style="top:33.33%"></div>
          <div class="crop-grid-line h-line" style="top:66.66%"></div>
          <div class="crop-grid-line v-line" style="left:33.33%"></div>
          <div class="crop-grid-line v-line" style="left:66.66%"></div>
        </div>
      </div>

      <!-- Footer bottoni -->
      <div style="display:flex;justify-content:space-between;align-items:center;margin-top:12px">
        <span id="crop-info" class="muted" style="font-size:12px"></span>
        <div style="display:flex;gap:10px">
          <button class="btn" id="crop-cancel-btn">Annulla</button>
          <button class="btn primary" id="crop-apply-btn">Applica ritaglio</button>
        </div>
      </div>
    </div>`;

  document.body.appendChild(modal);

  const img = $("#crop-target-img", modal);
  const viewport = $("#crop-viewport", modal);
  const cropBox = $("#crop-box", modal);
  const infoEl = $("#crop-info", modal);

  let activeRatio = "free"; // "free", "1:1", "3:4", "4:3"
  let box = { x: 0, y: 0, w: 100, h: 100 }; // coordinate in px rispetto all'immagine renderizzata
  let imgBounds = { left: 0, top: 0, width: 0, height: 0, naturalW: 1, naturalH: 1 };

  function updateBounds() {
    if (!img.complete || img.naturalWidth === 0) return;
    const vRect = viewport.getBoundingClientRect();
    const iRect = img.getBoundingClientRect();
    imgBounds = {
      left: iRect.left - vRect.left,
      top: iRect.top - vRect.top,
      width: iRect.width,
      height: iRect.height,
      naturalW: img.naturalWidth,
      naturalH: img.naturalHeight,
    };
  }

  function setRatio(ratioKey) {
    activeRatio = ratioKey;
    $$(".ratio-btn", modal).forEach((b) => b.classList.toggle("active", b.dataset.ratio === ratioKey));
    if (ratioKey === "free") {
      updateUI();
      return;
    }
    const r = ratioKey === "1:1" ? 1.0 : ratioKey === "3:4" ? 3 / 4 : 4 / 3;
    let newW = imgBounds.width;
    let newH = newW / r;
    if (newH > imgBounds.height) {
      newH = imgBounds.height;
      newW = newH * r;
    }
    box.w = Math.max(30, newW);
    box.h = Math.max(30, newH);
    box.x = Math.max(0, (imgBounds.width - box.w) / 2);
    box.y = Math.max(0, (imgBounds.height - box.h) / 2);
    updateUI();
  }

  function resetBox(full = false) {
    updateBounds();
    if (full || activeRatio === "free") {
      box = {
        x: 0,
        y: 0,
        w: imgBounds.width,
        h: imgBounds.height,
      };
    } else {
      const r = activeRatio === "1:1" ? 1.0 : activeRatio === "3:4" ? 3 / 4 : 4 / 3;
      let w = imgBounds.width;
      let h = w / r;
      if (h > imgBounds.height) {
        h = imgBounds.height;
        w = h * r;
      }
      box = {
        x: Math.max(0, (imgBounds.width - w) / 2),
        y: Math.max(0, (imgBounds.height - h) / 2),
        w: w,
        h: h,
      };
    }
    updateUI();
  }

  function updateUI() {
    cropBox.style.left = `${imgBounds.left + box.x}px`;
    cropBox.style.top = `${imgBounds.top + box.y}px`;
    cropBox.style.width = `${box.w}px`;
    cropBox.style.height = `${box.h}px`;

    const actualW = Math.round((box.w / imgBounds.width) * imgBounds.naturalW);
    const actualH = Math.round((box.h / imgBounds.height) * imgBounds.naturalH);
    infoEl.textContent = `Dimensioni ritaglio: ${actualW} × ${actualH} px (${actualW > actualH ? "Orizzontale" : actualW < actualH ? "Verticale" : "1:1 Quadrato"})`;
  }

  img.onload = () => {
    updateBounds();
    resetBox(false);
  };
  if (img.complete) {
    updateBounds();
    resetBox(false);
  }

  $$(".ratio-btn", modal).forEach((btn) => {
    btn.onclick = () => setRatio(btn.dataset.ratio);
  });
  $("#crop-reset", modal).onclick = () => resetBox(true);
  $("#crop-use-orig", modal).onclick = async () => {
    try {
      const updated = await api(`/api/products/${p.id}/photos/${encodeURIComponent(name)}/restore`, { method: "POST" });
      p.rev = updated.rev;
      img.src = photoUrl(p, name);
      toast("Foto originale ripristinata!");
      if (onDone) onDone(updated);
    } catch (err) {
      toast(err.message, true);
    }
  };

  let dragState = null;

  function onPointerDown(e) {
    const handle = e.target.closest(".crop-handle");
    const isBox = e.target === cropBox || e.target.closest("#crop-box");
    if (!handle && !isBox) return;

    e.preventDefault();
    updateBounds();

    dragState = {
      type: handle ? "resize" : "move",
      dir: handle ? handle.dataset.dir : null,
      startX: e.clientX,
      startY: e.clientY,
      initBox: { ...box },
    };

    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
  }

  function onPointerMove(e) {
    if (!dragState) return;
    const dx = e.clientX - dragState.startX;
    const dy = e.clientY - dragState.startY;

    if (dragState.type === "move") {
      let nx = dragState.initBox.x + dx;
      let ny = dragState.initBox.y + dy;
      nx = Math.max(0, Math.min(nx, imgBounds.width - box.w));
      ny = Math.max(0, Math.min(ny, imgBounds.height - box.h));
      box.x = nx;
      box.y = ny;
    } else if (dragState.type === "resize") {
      const dir = dragState.dir;
      const ib = dragState.initBox;
      let nw = ib.w;
      let nh = ib.h;
      let nx = ib.x;
      let ny = ib.y;

      const r = activeRatio === "free" ? null : activeRatio === "1:1" ? 1.0 : activeRatio === "3:4" ? 3 / 4 : 4 / 3;

      if (dir === "se") {
        nw = Math.max(30, ib.w + dx);
        nh = r ? nw / r : Math.max(30, ib.h + dy);
        if (nx + nw > imgBounds.width) {
          nw = imgBounds.width - nx;
          if (r) nh = nw / r;
        }
        if (ny + nh > imgBounds.height) {
          nh = imgBounds.height - ny;
          if (r) nw = nh * r;
        }
      } else if (dir === "sw") {
        nw = Math.max(30, ib.w - dx);
        nh = r ? nw / r : Math.max(30, ib.h + dy);
        nx = ib.x + (ib.w - nw);
        if (nx < 0) {
          nx = 0;
          nw = ib.x + ib.w;
          if (r) nh = nw / r;
        }
        if (ny + nh > imgBounds.height) {
          nh = imgBounds.height - ny;
          if (r) {
            nw = nh * r;
            nx = ib.x + (ib.w - nw);
          }
        }
      } else if (dir === "ne") {
        nw = Math.max(30, ib.w + dx);
        nh = r ? nw / r : Math.max(30, ib.h - dy);
        ny = ib.y + (ib.h - nh);
        if (nx + nw > imgBounds.width) {
          nw = imgBounds.width - nx;
          if (r) nh = nw / r;
        }
        if (ny < 0) {
          ny = 0;
          nh = ib.y + ib.h;
          if (r) nw = nh * r;
        }
      } else if (dir === "nw") {
        nw = Math.max(30, ib.w - dx);
        nh = r ? nw / r : Math.max(30, ib.h - dy);
        nx = ib.x + (ib.w - nw);
        ny = ib.y + (ib.h - nh);
        if (nx < 0) {
          nx = 0;
          nw = ib.x + ib.w;
          if (r) nh = nw / r;
        }
        if (ny < 0) {
          ny = 0;
          nh = ib.y + ib.h;
          if (r) nw = nh * r;
        }
      }

      box = { x: Math.max(0, nx), y: Math.max(0, ny), w: nw, h: nh };
    }

    updateUI();
  }

  function onPointerUp() {
    dragState = null;
    window.removeEventListener("pointermove", onPointerMove);
    window.removeEventListener("pointerup", onPointerUp);
  }

  cropBox.addEventListener("pointerdown", onPointerDown);

  const close = () => {
    window.removeEventListener("pointermove", onPointerMove);
    window.removeEventListener("pointerup", onPointerUp);
    modal.remove();
  };

  $("#crop-x", modal).onclick = close;
  $("#crop-cancel-btn", modal).onclick = close;
  modal.onclick = (e) => {
    if (e.target === modal) close();
  };
  $("#crop-to-frame", modal).onclick = () => {
    close();
    openFrameModal(p, name, onDone);
  };

  $("#crop-apply-btn", modal).onclick = async () => {
    updateBounds();
    const relX = box.x / imgBounds.width;
    const relY = box.y / imgBounds.height;
    const relW = box.w / imgBounds.width;
    const relH = box.h / imgBounds.height;

    $("#crop-apply-btn", modal).disabled = true;
    $("#crop-apply-btn", modal).textContent = "Salvataggio…";

    try {
      const updated = await api(`/api/products/${p.id}/photos/${encodeURIComponent(name)}/crop`, {
        method: "POST",
        json: {
          x: relX,
          y: relY,
          width: relW,
          height: relH,
          relative: true,
        },
      });
      p.rev = updated.rev;
      toast("Foto ritagliata con successo!");
      close();
      if (onDone) onDone(updated);
    } catch (err) {
      toast(`Errore ritaglio: ${err.message}`, true);
      $("#crop-apply-btn", modal).disabled = false;
      $("#crop-apply-btn", modal).textContent = "Applica ritaglio";
    }
  };
}

// ------------------------------------------------------------------ strumento incornicia / scala per Vinted
function openFrameModal(p, name, onDone) {
  let modal = $("#frame-modal");
  if (modal) modal.remove();

  modal = document.createElement("div");
  modal.id = "frame-modal";
  modal.className = "modal-backdrop";
  modal.innerHTML = `
    <div class="modal-dialog frame-dialog">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <h3 style="margin:0;display:flex;align-items:center;gap:8px">🖼️ Incornicia foto per Vinted: <span style="font-size:14px;color:var(--muted)">${esc(name)}</span></h3>
        <button class="btn small" id="frame-x" style="font-size:16px;padding:2px 8px">✕</button>
      </div>
      <p class="muted" style="margin:0 0 10px;font-size:13px">
        Le anteprime del feed di Vinted sono <strong>verticali (3:4)</strong>. Rimpicciolisci la foto dentro la cornice bianca per evitare che Vinted tagli i lati del capo. Trascina la foto con il mouse per posizionarla dove preferisci.
      </p>

      <!-- Formato cornice -->
      <div class="crop-ratios" style="display:flex;gap:6px;margin-bottom:10px;flex-wrap:wrap;align-items:center">
        <span style="font-size:12px;font-weight:600;margin-right:2px">Formato cornice:</span>
        <button class="btn small ratio-btn active" data-ratio="3:4" title="3:4 Verticale: rapporto identico alle schede di Vinted per evitare ogni taglio">3:4 Verticale (Feed Vinted) ⭐</button>
        <button class="btn small ratio-btn" data-ratio="1:1" title="Quadrato 1:1">1:1 Quadrato</button>
        <button class="btn small ratio-btn" data-ratio="4:5" title="Verticale 4:5">4:5 Verticale</button>
        <button class="btn small ratio-btn" data-ratio="original" title="Mantieni le proporzioni attuali della foto aggiungendo margine attorno">Originale</button>
        <span class="spacer" style="flex:1"></span>
        <button class="btn small" id="frame-restore-orig" style="color:var(--danger,#e53935);border-color:var(--danger,#e53935)" title="Rimuove la cornice e ripristina la foto originale non modificata">↺ Rimuovi cornice / Ripristina</button>
        <button class="btn small" id="frame-to-crop" title="Passa allo strumento di ritaglio">✂️ Ritaglia invece</button>
      </div>

      <!-- Area di lavoro / Canvas -->
      <div class="frame-workspace" id="frame-workspace">
        <div class="frame-canvas-container" id="frame-canvas">
          <img id="frame-target-img" class="frame-img" src="${photoUrl(p, name)}" alt="">
          <div id="vinted-sim-badge" style="display:none;position:absolute;bottom:8px;left:8px;right:8px;background:rgba(20,20,20,0.88);color:#fff;padding:6px 12px;border-radius:6px;font-size:12px;pointer-events:none;justify-content:space-between;align-items:center">
            <span>In elaborazione</span>
            <span style="font-weight:700">Simulazione card Vinted</span>
          </div>
        </div>
      </div>

      <!-- Barra Scala & Allineamento -->
      <div class="frame-controls-row">
        <div class="frame-slider-wrap">
          <span style="font-size:12px;font-weight:600;white-space:nowrap">Scala foto:</span>
          <input type="range" id="frame-scale-slider" min="30" max="115" step="1" value="85">
          <span id="frame-scale-val" style="font-size:13px;font-weight:700;min-width:44px">85%</span>
        </div>

        <div style="display:flex;gap:4px;align-items:center">
          <button class="btn small preset-btn" data-scale-preset="100">100% Pieno</button>
          <button class="btn small preset-btn" data-scale-preset="90">90%</button>
          <button class="btn small preset-btn active" data-scale-preset="85">85% (Consigliato)</button>
          <button class="btn small preset-btn" data-scale-preset="75">75%</button>
          <button class="btn small preset-btn" data-scale-preset="60">60%</button>
        </div>

        <div style="display:flex;gap:4px;align-items:center">
          <button class="btn small" id="frame-align-center" title="Centra orizzontalmente e verticalmente">✛ Centra</button>
          <button class="btn small" id="frame-align-top" title="Allinea verso l'alto">⬆ Alto</button>
          <button class="btn small" id="frame-align-bottom" title="Allinea verso il basso">⬇ Basso</button>
        </div>

        <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;cursor:pointer;margin-left:auto;user-select:none">
          <input type="checkbox" id="frame-sim-vinted">
          <span>👁️ Simula card Vinted</span>
        </label>
      </div>

      <!-- Footer bottoni -->
      <div style="display:flex;justify-content:space-between;align-items:center;margin-top:12px">
        <span id="frame-info" class="muted" style="font-size:12px"></span>
        <div style="display:flex;gap:10px">
          <button class="btn" id="frame-cancel-btn">Annulla</button>
          <button class="btn primary" id="frame-apply-btn">Applica cornice</button>
        </div>
      </div>
    </div>`;

  document.body.appendChild(modal);

  const img = $("#frame-target-img", modal);
  const canvas = $("#frame-canvas", modal);
  const workspace = $("#frame-workspace", modal);
  const slider = $("#frame-scale-slider", modal);
  const scaleVal = $("#frame-scale-val", modal);
  const infoEl = $("#frame-info", modal);
  const simCheckbox = $("#frame-sim-vinted", modal);
  const simBadge = $("#vinted-sim-badge", modal);

  let activeRatioKey = "3:4";
  let scale = 85;
  let curX = 0, curY = 0, curW = 100, curH = 100;
  let canvasW = 300, canvasH = 400;
  let baseW = 300, baseH = 400;
  let imgNaturalW = 1, imgNaturalH = 1, imgRatio = 1.0;

  function getTargetRatio() {
    if (activeRatioKey === "3:4") return 3.0 / 4.0;
    if (activeRatioKey === "1:1") return 1.0;
    if (activeRatioKey === "4:5") return 4.0 / 5.0;
    if (activeRatioKey === "original") return imgRatio;
    return 3.0 / 4.0;
  }

  function recalculateCanvas() {
    if (!img.naturalWidth) return;
    imgNaturalW = img.naturalWidth;
    imgNaturalH = img.naturalHeight;
    imgRatio = imgNaturalW / imgNaturalH;

    const wsRect = workspace.getBoundingClientRect();
    const maxW = Math.max(200, wsRect.width - 40);
    const maxH = Math.max(200, wsRect.height - 40);

    const tRatio = getTargetRatio();
    if (maxW / maxH > tRatio) {
      canvasH = Math.round(maxH);
      canvasW = Math.round(canvasH * tRatio);
    } else {
      canvasW = Math.round(maxW);
      canvasH = Math.round(canvasW / tRatio);
    }

    canvas.style.width = `${canvasW}px`;
    canvas.style.height = `${canvasH}px`;

    // Dimensioni base a scala 100% (fit)
    if (imgRatio > tRatio) {
      baseW = canvasW;
      baseH = canvasW / imgRatio;
    } else {
      baseH = canvasH;
      baseW = canvasH * imgRatio;
    }

    recalculatePhoto(true);
  }

  function recalculatePhoto(center = false) {
    const s = scale / 100;
    const oldW = curW;
    const oldH = curH;
    curW = Math.round(baseW * s);
    curH = Math.round(baseH * s);

    if (center || oldW === 0) {
      curX = Math.round((canvasW - curW) / 2);
      curY = Math.round((canvasH - curH) / 2);
    } else {
      const centerX = curX + oldW / 2;
      const centerY = curY + oldH / 2;
      curX = Math.round(centerX - curW / 2);
      curY = Math.round(centerY - curH / 2);
    }

    updateUI();
  }

  function updateUI() {
    img.style.width = `${curW}px`;
    img.style.height = `${curH}px`;
    img.style.left = `${curX}px`;
    img.style.top = `${curY}px`;

    slider.value = scale;
    scaleVal.textContent = `${scale}%`;

    $$(".preset-btn", modal).forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.scalePreset) === scale);
    });

    const ratioLabel = activeRatioKey === "3:4" ? "3:4 Verticale (Feed Vinted)"
      : activeRatioKey === "1:1" ? "1:1 Quadrato"
      : activeRatioKey === "4:5" ? "4:5 Verticale"
      : "Originale";

    const marginH = Math.max(0, Math.round(((canvasW - curW) / canvasW) * 100));
    const marginV = Math.max(0, Math.round(((canvasH - curH) / canvasH) * 100));
    infoEl.textContent = `Formato: ${ratioLabel} · Scala: ${scale}% · Margine: ${marginH}% orizz. / ${marginV}% vert. (anti-taglio)`;
  }

  img.onload = () => recalculateCanvas();
  if (img.complete) recalculateCanvas();

  $$(".ratio-btn", modal).forEach((btn) => {
    btn.onclick = () => {
      activeRatioKey = btn.dataset.ratio;
      $$(".ratio-btn", modal).forEach((b) => b.classList.toggle("active", b === btn));
      recalculateCanvas();
    };
  });

  slider.oninput = () => {
    scale = Number(slider.value);
    recalculatePhoto(false);
  };

  $$(".preset-btn", modal).forEach((btn) => {
    btn.onclick = () => {
      scale = Number(btn.dataset.scalePreset);
      recalculatePhoto(false);
    };
  });

  $("#frame-align-center", modal).onclick = () => {
    curX = Math.round((canvasW - curW) / 2);
    curY = Math.round((canvasH - curH) / 2);
    updateUI();
  };
  $("#frame-align-top", modal).onclick = () => {
    curX = Math.round((canvasW - curW) / 2);
    curY = Math.round(canvasH * 0.04);
    updateUI();
  };
  $("#frame-align-bottom", modal).onclick = () => {
    curX = Math.round((canvasW - curW) / 2);
    curY = Math.round(canvasH - curH - (canvasH * 0.04));
    updateUI();
  };

  simCheckbox.onchange = () => {
    const on = simCheckbox.checked;
    canvas.classList.toggle("vinted-preview-card", on);
    simBadge.style.display = on ? "flex" : "none";
  };

  let dragState = null;
  function onPointerDown(e) {
    e.preventDefault();
    dragState = {
      startX: e.clientX,
      startY: e.clientY,
      initX: curX,
      initY: curY,
    };
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
  }

  function onPointerMove(e) {
    if (!dragState) return;
    const dx = e.clientX - dragState.startX;
    const dy = e.clientY - dragState.startY;
    curX = dragState.initX + dx;
    curY = dragState.initY + dy;
    updateUI();
  }

  function onPointerUp() {
    dragState = null;
    window.removeEventListener("pointermove", onPointerMove);
    window.removeEventListener("pointerup", onPointerUp);
  }

  canvas.addEventListener("pointerdown", onPointerDown);

  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    const delta = e.deltaY > 0 ? -3 : 3;
    scale = Math.max(30, Math.min(115, scale + delta));
    recalculatePhoto(false);
  }, { passive: false });

  const close = () => {
    window.removeEventListener("pointermove", onPointerMove);
    window.removeEventListener("pointerup", onPointerUp);
    modal.remove();
  };

  $("#frame-x", modal).onclick = close;
  $("#frame-cancel-btn", modal).onclick = close;
  modal.onclick = (e) => { if (e.target === modal) close(); };

  $("#frame-to-crop", modal).onclick = () => {
    close();
    openCropModal(p, name, onDone);
  };

  $("#frame-restore-orig", modal).onclick = async () => {
    try {
      const updated = await api(`/api/products/${p.id}/photos/${encodeURIComponent(name)}/restore`, { method: "POST" });
      p.rev = updated.rev;
      toast("Cornice rimossa e foto originale ripristinata!");
      close();
      if (onDone) onDone(updated);
    } catch (err) {
      toast(err.message, true);
    }
  };

  $("#frame-apply-btn", modal).onclick = async () => {
    const relX = curX / canvasW;
    const relY = curY / canvasH;
    const relW = curW / canvasW;
    const relH = curH / canvasH;

    $("#frame-apply-btn", modal).disabled = true;
    $("#frame-apply-btn", modal).textContent = "Salvataggio…";

    try {
      const updated = await api(`/api/products/${p.id}/photos/${encodeURIComponent(name)}/frame`, {
        method: "POST",
        json: {
          aspect_ratio: activeRatioKey,
          rel_x: relX,
          rel_y: relY,
          rel_w: relW,
          rel_h: relH,
          scale: scale / 100,
          background: "#ffffff",
        },
      });
      p.rev = updated.rev;
      toast("Cornice applicata con successo!");
      close();
      if (onDone) onDone(updated);
    } catch (err) {
      toast(`Errore salvataggio cornice: ${err.message}`, true);
      $("#frame-apply-btn", modal).disabled = false;
      $("#frame-apply-btn", modal).textContent = "Applica cornice";
    }
  };
}

let productsCache = null;
async function updateMoveBar(p, edit) {
  const bar = $("#move-bar");
  if (!bar) return;
  edit.picked.forEach((n) => { if (!edit.photos.includes(n)) edit.picked.delete(n); });
  bar.hidden = edit.picked.size === 0;
  if (bar.hidden) return;
  $("#move-count").textContent = `${edit.picked.size} foto selezionate →`;
  const sel = $("#move-target");
  if (!sel.dataset.loaded) {
    sel.dataset.loaded = "1";
    productsCache = await api("/api/products").catch(() => []);
    sel.innerHTML = `<option value="">Nuovo prodotto</option>` + productsCache
      .filter((o) => o.id !== p.id && o.status !== "uploaded")
      .map((o) => `<option value="${esc(o.id)}">${esc(o.title || o.id)}</option>`).join("");
  }
}

// ------------------------------------------------------------------ inbox
async function renderInbox() {
  const [inbox, settings] = await Promise.all([
    api("/api/inbox").catch(() => ({ total: 0, loose: 0, folders: [], inbox_dir: "" })),
    api("/api/settings").catch(() => ({ local_ip: "127.0.0.1", port: 8000, lan_url: "" })),
  ]);

  let selectedFiles = [];

  view.innerHTML = `
    <div class="toolbar">
      <h1>Carica Foto</h1>
      <span class="spacer"></span>
      <button id="btn-inbox-import" class="${inbox.total > 0 ? "primary" : ""}" ${inbox.total === 0 ? "disabled" : ""} title="Importa le foto nel catalogo">Importa foto (${inbox.total})</button>
      <a href="#/" class="btn" style="text-decoration:none">← Catalogo</a>
    </div>

    <div class="inbox-layout">
      <div>
        <div class="panel">
          <h2>Carica foto (da Smartphone o PC)</h2>
          <p class="muted">Scatta direttamente dalla fotocamera o seleziona dal rullino. Le foto vengono caricate sul server e raggruppate per articolo in automatico.</p>

          <div class="upload-card" id="inbox-drop">
            <label class="btn-huge">
              <span>📷 Scatta o scegli foto</span>
              <input type="file" id="inbox-file-input" accept="image/*" multiple hidden>
            </label>
            <p class="muted" style="margin:4px 0 0">oppure trascina qui i file dal PC</p>
          </div>

          <div id="inbox-preview-wrap" hidden>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;flex-wrap:wrap;gap:6px">
              <strong>Foto selezionate: <span id="inbox-files-count">0</span></strong>
              <button id="btn-inbox-clear" class="small danger">Rimuovi tutte</button>
            </div>
            <div class="previews-grid" id="inbox-previews"></div>

            <div style="margin:16px 0;padding:12px;background:var(--surface-2);border-radius:8px;min-width:0;max-width:100%">
              <label style="margin:0 0 8px;font-weight:600">Organizzazione foto:</label>
              <div style="display:flex;flex-direction:column;gap:8px;min-width:0">
                <label style="font-weight:normal;display:flex;align-items:flex-start;gap:8px;margin:0;cursor:pointer;min-width:0">
                  <input type="radio" name="inbox-mode" value="loose" checked style="width:auto;margin-top:3px;flex-shrink:0">
                  <div style="min-width:0;flex:1">
                    <strong>Foto sciolte (consigliato per lotti)</strong>
                    <div class="muted" style="font-size:12px;overflow-wrap:break-word">L'AI esaminerà le foto e le suddividerà automaticamente per articolo.</div>
                  </div>
                </label>
                <label style="font-weight:normal;display:flex;align-items:flex-start;gap:8px;margin:0;cursor:pointer;min-width:0">
                  <input type="radio" name="inbox-mode" value="folder" style="width:auto;margin-top:3px;flex-shrink:0">
                  <div style="min-width:0;flex:1">
                    <strong>Singolo articolo (cartella dedicata)</strong>
                    <div class="muted" style="font-size:12px;overflow-wrap:break-word">Tutte le foto appartengono allo stesso capo.</div>
                  </div>
                </label>
              </div>

              <div id="inbox-folder-input-wrap" hidden style="margin-top:10px;min-width:0">
                <label style="margin:0 0 4px;font-size:12px">Nome cartella / articolo:</label>
                <input type="text" id="inbox-folder-name" placeholder="es. camicia-burberry, scarpe-nike" style="max-width:100%;box-sizing:border-box">
              </div>

              <div style="margin-top:12px;border-top:1px solid var(--border);padding-top:10px;min-width:0">
                <label class="inline-check" style="min-width:0">
                  <input type="checkbox" id="inbox-import-now" checked style="flex-shrink:0">
                  <span style="min-width:0;flex:1;overflow-wrap:break-word"><strong>Importa subito dopo il caricamento</strong> (avvia raggruppamento e bozze)</span>
                </label>
              </div>
            </div>

            <div id="inbox-progress" hidden style="margin:12px 0">
              <div class="pg-bar"><span id="inbox-progress-bar" style="width:0%"></span></div>
              <div id="inbox-progress-text" class="muted" style="font-size:12px;margin-top:4px">Caricamento in corso...</div>
            </div>

            <button id="btn-inbox-submit" class="primary" style="width:100%;font-size:15px;padding:12px">
              Carica foto
            </button>
          </div>
        </div>
      </div>

      <div>
        <div class="panel">
          <h2>Foto in attesa di importazione</h2>
          <div style="font-size:18px;font-weight:bold;margin:8px 0 12px">
            ${inbox.total === 0 ? "Nessuna foto in attesa" : `${inbox.total} foto pronte per l'importazione`}
          </div>
          ${inbox.loose > 0 ? `<p style="margin:4px 0">• <strong>${inbox.loose}</strong> foto sciolte</p>` : ""}
          ${inbox.folders && inbox.folders.length > 0 ? `
            <p style="margin:4px 0">• <strong>${inbox.folders.length}</strong> cartelle per articolo:</p>
            <ul style="margin:6px 0 12px 18px;padding:0;font-size:13px">
              ${inbox.folders.map((f) => `<li><code>${esc(f.name)}/</code> (${f.count} foto)</li>`).join("")}
            </ul>` : ""}

          ${inbox.total > 0 ? `
            <button id="btn-inbox-import-side" class="primary" style="width:100%;margin-top:8px">
              Avvia importazione nel catalogo
            </button>` : ""}
        </div>

        <div class="panel">
          <h2>Accesso da Smartphone (Wi-Fi)</h2>
          <p class="muted">Per collegarti con il telefono mentre scatti, usa questo indirizzo nel browser dello smartphone (stesso Wi-Fi):</p>
          <div style="display:flex;gap:6px;margin:8px 0;align-items:center;max-width:100%">
            <input type="text" readonly value="${esc(settings.lan_url ? `${settings.lan_url}/#/inbox` : `http://${settings.local_ip || "127.0.0.1"}:8000/#/inbox`)}" id="inbox-lan-url" style="font-weight:600;color:var(--accent);min-width:0;flex:1">
            <button type="button" id="btn-copy-inbox-lan" class="small" style="flex-shrink:0">Copia</button>
          </div>
          <p class="muted" style="font-size:12px;margin:4px 0 0">Consiglio: puoi aggiungere la pagina alla schermata Home del telefono per aprirla al volo come un'app.</p>
        </div>
      </div>
    </div>
  `;

  const drop = $("#inbox-drop");
  const fileInput = $("#inbox-file-input");
  const previewWrap = $("#inbox-preview-wrap");
  const previews = $("#inbox-previews");
  const filesCount = $("#inbox-files-count");
  const submitBtn = $("#btn-inbox-submit");
  const clearBtn = $("#btn-inbox-clear");
  const folderInputWrap = $("#inbox-folder-input-wrap");
  const folderNameInput = $("#inbox-folder-name");

  $$("input[name='inbox-mode']").forEach((r) => {
    r.onchange = () => {
      folderInputWrap.hidden = r.value !== "folder";
      if (r.value === "folder") folderNameInput.focus();
    };
  });

  function updatePreviews() {
    if (!selectedFiles.length) {
      previewWrap.hidden = true;
      previews.innerHTML = "";
      return;
    }
    previewWrap.hidden = false;
    filesCount.textContent = selectedFiles.length;
    submitBtn.textContent = `Carica ${selectedFiles.length} foto`;
    submitBtn.disabled = false;

    previews.innerHTML = "";
    selectedFiles.forEach((file, index) => {
      const thumb = document.createElement("div");
      thumb.className = "preview-thumb";
      const img = document.createElement("img");
      img.src = URL.createObjectURL(file);
      const del = document.createElement("button");
      del.className = "del-btn";
      del.innerHTML = "×";
      del.title = "Rimuovi foto";
      del.onclick = (e) => {
        e.stopPropagation();
        selectedFiles.splice(index, 1);
        updatePreviews();
      };
      thumb.appendChild(img);
      thumb.appendChild(del);
      previews.appendChild(thumb);
    });
  }

  function addFiles(files) {
    if (!files || !files.length) return;
    for (const f of files) {
      if (f.type.startsWith("image/") || /\.(jpe?g|png|webp|heic|heif)$/i.test(f.name)) {
        selectedFiles.push(f);
      }
    }
    updatePreviews();
  }

  fileInput.onchange = (e) => { addFiles(e.target.files); fileInput.value = ""; };
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, () => drop.classList.remove("over")));
  drop.addEventListener("drop", (e) => { e.preventDefault(); addFiles(e.dataTransfer.files); });

  clearBtn.onclick = () => { selectedFiles = []; updatePreviews(); };

  $("#btn-copy-inbox-lan").onclick = () => {
    navigator.clipboard.writeText($("#inbox-lan-url").value);
    toast("Link copiato negli appunti");
  };

  const runImportAction = async () => {
    try {
      const r = await api("/api/inbox/import", { method: "POST" });
      toast(r.started ? "Import avviato: raggruppamento e generazione in corso (vedi Attività)" : `Nessuna foto trovata in ${r.inbox}`);
      renderInbox();
    } catch (e) { toast(e.message, true); }
  };

  if ($("#btn-inbox-import")) $("#btn-inbox-import").onclick = runImportAction;
  if ($("#btn-inbox-import-side")) $("#btn-inbox-import-side").onclick = runImportAction;

  submitBtn.onclick = async () => {
    if (!selectedFiles.length) return;
    submitBtn.disabled = true;
    const isFolder = $("input[name='inbox-mode']:checked").value === "folder";
    const folderName = isFolder ? folderNameInput.value.trim() : "";
    const importNow = $("#inbox-import-now").checked;

    const fd = new FormData();
    selectedFiles.forEach((f) => fd.append("files", f));
    if (folderName) fd.append("folder", folderName);
    fd.append("import_now", importNow ? "true" : "false");
    fd.append("mtimes", JSON.stringify(selectedFiles.map((f) => f.lastModified || null)));

    const progWrap = $("#inbox-progress");
    const progBar = $("#inbox-progress-bar");
    const progText = $("#inbox-progress-text");
    progWrap.hidden = false;
    progBar.style.width = "0%";
    progText.textContent = "Inizio caricamento...";

    try {
      await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", "/api/inbox/upload");
        xhr.upload.onprogress = (e) => {
          if (e.lengthComputable) {
            const pct = Math.round((e.loaded / e.total) * 100);
            progBar.style.width = pct + "%";
            progText.textContent = `Caricamento: ${pct}% (${Math.round(e.loaded / 1024)} KB di ${Math.round(e.total / 1024)} KB)`;
          }
        };
        xhr.onload = () => {
          if (xhr.status >= 200 && xhr.status < 300) {
            try { resolve(JSON.parse(xhr.responseText)); }
            catch (err) { resolve({}); }
          } else {
            let msg = xhr.statusText;
            try { msg = JSON.parse(xhr.responseText).detail || msg; } catch (_) {}
            reject(new Error(msg || `Errore HTTP ${xhr.status}`));
          }
        };
        xhr.onerror = () => reject(new Error("Errore di rete durante l'upload"));
        xhr.send(fd);
      });

      toast(`${selectedFiles.length} foto caricate con successo${importNow ? " — Import e raggruppamento avviati!" : ""}`);
      selectedFiles = [];
      updatePreviews();
      updateInboxBadge();
      if (importNow) {
        setTimeout(() => { location.hash = "#/"; }, 1200);
      } else {
        renderInbox();
      }
    } catch (err) {
      toast(err.message, true);
      submitBtn.disabled = false;
      progWrap.hidden = true;
    }
  };
}

// ------------------------------------------------------------------ impostazioni
async function renderSettings() {
  const [s, styleData] = await Promise.all([
    api("/api/settings"),
    api("/api/settings/style-prompt").catch(() => ({ filename: "description_style.txt", content: "", available_files: [] })),
  ]);
  view.innerHTML = `
    <div class="toolbar"><h1>Impostazioni</h1></div>
    <div class="editor">
      <div>
        ${s.upload_mode === "browser" ? `
        <div class="panel">
          <h2>Account Vinted (${esc(s.domain)})</h2>
          <p class="muted">Gli annunci vengono pubblicati tramite una finestra di Chrome dedicata, con un profilo separato
          (<code>data/browser-profile</code>). Il login si fa <strong>una volta sola</strong>: premi il pulsante, accedi a Vinted nella finestra
          di Chrome che si apre (va bene anche con Google/Apple), poi <strong>chiudi quella finestra</strong>: la connessione viene verificata da sola.</p>
          <div class="actions" style="position:static">
            <button id="b-login" class="primary">Apri browser per login</button>
            <button id="s-test">Verifica connessione</button>
          </div>
          <div id="s-result"></div>
        </div>` : `
        <div class="panel">
          <h2>Account Vinted (${esc(s.domain)})</h2>
          <p class="muted">Apri ${esc(s.domain)} nel browser da loggato → DevTools (F12) → Application → Cookies → copia i valori di
          <code>access_token_web</code> e <code>refresh_token_web</code>. Vengono salvati in <code>data/session.json</code> (solo su questo computer).</p>
          <p>Attuale: access <code>${esc(s.access_token || "non impostato")}</code> · refresh <code>${esc(s.refresh_token || "non impostato")}</code></p>
          <label>access_token_web</label><input id="s-access" autocomplete="off">
          <label>refresh_token_web</label><input id="s-refresh" autocomplete="off">
          <div class="actions" style="position:static">
            <button id="s-save" class="primary">Salva token</button>
            <button id="s-test">Verifica connessione</button>
          </div>
          <div id="s-result"></div>
        </div>`}

        <div class="panel">
          <h2>🎨 Stile Descrizioni AI (Personalizzabile)</h2>
          <p class="muted">
            Personalizza il tono di voce, la formula per il titolo e la struttura delle descrizioni generate.
            Il <em>system prompt</em> (logica tecnica, campi Vinted e prezzi) rimane protetto, mentre puoi scegliere tra diversi stili o modificarli liberamente qui sotto.
          </p>

          <label style="margin:12px 0 6px;font-weight:600;font-size:13px;display:block">Selettore Stile Rapido:</label>
          <div class="crop-ratios" style="display:flex;gap:6px;margin-bottom:10px;flex-wrap:wrap">
            ${(styleData.presets || [
              { key: "professionale", label: "Professionale", icon: "💼", description: "Curato, trasparente e oggettivo" },
              { key: "simpatico", label: "Simpatico", icon: "😊", description: "Caloroso, informale ed empatico" },
              { key: "entusiasta", label: "Entusiasta", icon: "🔥", description: "Vivace, energico e orientato al look" },
              { key: "sintetico", label: "Sintetico", icon: "⚡", description: "Minimale, essenziale e telegrafico" },
            ]).map((p) => `
              <button type="button" class="btn small style-preset-btn ${p.key === 'professionale' ? 'active' : ''}" data-preset="${esc(p.key)}" title="${esc(p.description || p.label)}" style="display:inline-flex;align-items:center;gap:5px">
                <span>${p.icon || ''}</span> <span>${esc(p.label)}</span>
              </button>
            `).join("")}
          </div>
          <p class="muted" id="preset-hint" style="font-size:12px;margin:0 0 10px">Stile: <strong>Professionale</strong> — Curato, trasparente e oggettivo (consigliato).</p>

          <div style="display:flex;justify-content:space-between;align-items:center;margin:8px 0 6px">
            <label style="margin:0;font-weight:600;font-size:13px">Testo del prompt di stile:</label>
            <button type="button" id="btn-reset-style" class="small" title="Ripristina il testo predefinito">↺ Ripristina predefinito</button>
          </div>
          <textarea id="txt-style-prompt" rows="18" style="width:100%;font-family:Consolas, 'Cascadia Code', monospace;font-size:12.5px;line-height:1.45;resize:vertical" spellcheck="false">${esc(styleData.content)}</textarea>
          <div class="actions" style="position:static;margin-top:10px">
            <button id="btn-save-style" class="primary">Salva Stile Descrizioni</button>
          </div>
          <p class="muted" style="font-size:12px;margin-top:6px">Salvato in <code>prompts/style/${esc(styleData.filename)}</code>. Le modifiche hanno effetto immediato alla prossima generazione.</p>
        </div>
      </div>
      <div>
        <div class="panel">
          <h2>Generazione AI</h2>
          <p class="muted">Le modifiche valgono subito e vengono salvate nel <code>.env</code>.</p>
          <label>Backend AI</label>
          <select id="g-backend">
            <option value="agy">Antigravity CLI (agy)</option>
            <option value="cli">Claude Code CLI locale</option>
            <option value="api">API Anthropic (serve ANTHROPIC_API_KEY)</option>
          </select>
          <label>Generazioni in parallelo</label>
          <input id="g-workers" type="number" min="1" max="8" style="width:90px">
          <p class="muted" style="margin-top:4px">Con connessione instabile o agy usa 1: richieste più leggere, meno timeout.</p>
          <label class="inline-check" style="margin-top:8px"><input type="checkbox" id="g-auto"> genera le descrizioni subito dopo il raggruppamento</label>
          <p class="muted">Timeout per singola chiamata AI: ${Math.round(s.ai_timeout)}s</p>
          <div class="actions" style="position:static"><button id="g-save" class="primary">Salva</button></div>
        </div>
        <div class="panel">
          <h2>Configurazione (.env)</h2>
          <p>Backend AI: <strong>${esc(s.ai_backend)}</strong> <span class="muted">(AI_BACKEND)</span></p>
          <p>Modello AI: <code>${esc(s.model)}</code></p>
          <p>Modalità upload: <strong>${s.upload_mode === "browser" ? "browser (Chrome)" : "HTTP (cookie)"}</strong> <span class="muted">(UPLOAD_MODE)</span></p>
          ${s.upload_mode === "browser" ? "" : `<p>CapSolver (DataDome): ${s.capsolver ? "configurato" : "non configurato"}</p>`}
          <p>Proxy: ${s.proxies ? "proxies.txt presente" : "nessuno (connessione diretta)"}</p>
          <p>Pausa tra upload: ${s.delay}s + jitter fino a ${s.delay_jitter}s</p>
        </div>
        <div class="panel">
          <h2>Accesso da Smartphone / Rete Locale</h2>
          <p class="muted">Per accedere alla web app dal telefono sulla stessa rete Wi-Fi:</p>
          <div style="display:flex;gap:8px;align-items:center;margin:10px 0">
            <input type="text" readonly value="${esc(s.lan_url || `http://${s.local_ip || "127.0.0.1"}:${s.port}`)}" id="s-lan-url" style="font-weight:600;color:var(--accent)">
            <button type="button" id="btn-copy-lan">Copia</button>
          </div>
          <p class="muted" style="font-size:12px">Server in ascolto su <code>${esc(s.host)}:${s.port}</code></p>
        </div>
      </div>
    </div>`;
  $("#g-backend").value = s.ai_backend_key;
  $("#g-workers").value = s.generation_workers;
  $("#g-auto").checked = !!s.auto_generate;
  $("#g-save").onclick = async () => {
    try {
      await api("/api/settings/generation", { method: "PUT", json: {
        ai_backend: $("#g-backend").value, workers: parseInt($("#g-workers").value, 10) || 1, auto_generate: $("#g-auto").checked,
      } });
      toast("Impostazioni di generazione salvate");
      renderSettings();
    } catch (e) { toast(e.message, true); }
  };
  if ($("#b-login")) $("#b-login").onclick = startLogin;
  if ($("#s-save")) $("#s-save").onclick = async () => {
    const access = $("#s-access").value.trim();
    if (!access) { toast("Inserisci almeno access_token_web", true); return; }
    try { await api("/api/settings/tokens", { method: "PUT", json: { access_token: access, refresh_token: $("#s-refresh").value.trim() } }); toast("Token salvati"); renderSettings(); }
    catch (e) { toast(e.message, true); }
  };
  $("#s-test").onclick = verifyLogin;
  if ($("#btn-copy-lan")) $("#btn-copy-lan").onclick = () => {
    navigator.clipboard.writeText($("#s-lan-url").value);
    toast("Indirizzo copiato negli appunti");
  };
  $$(".style-preset-btn").forEach((btn) => {
    btn.onclick = async () => {
      $$(".style-preset-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const key = btn.dataset.preset;
      try {
        const res = await api(`/api/settings/style-prompt/preset/${encodeURIComponent(key)}`);
        if (res && res.content) {
          $("#txt-style-prompt").value = res.content;
          const hints = {
            professionale: "Stile: <strong>Professionale</strong> — Curato, trasparente e oggettivo (consigliato).",
            simpatico: "Stile: <strong>Simpatico</strong> — Caloroso, informale ed empatico (community Vinted).",
            entusiasta: "Stile: <strong>Entusiasta</strong> — Vivace, dinamico e orientato a valorizzare i look.",
            sintetico: "Stile: <strong>Sintetico</strong> — Minimale, essenziale e telegrafico (zero fronzoli).",
          };
          if ($("#preset-hint")) $("#preset-hint").innerHTML = hints[key] || `Stile: <strong>${esc(key)}</strong>`;
          toast(`Caricato stile ${btn.textContent.trim()}`);
        }
      } catch (e) {
        toast(e.message, true);
      }
    };
  });
  if ($("#btn-save-style")) $("#btn-save-style").onclick = async () => {
    const content = $("#txt-style-prompt").value;
    try {
      const res = await api("/api/settings/style-prompt", {
        method: "PUT",
        json: { filename: styleData.filename, content: content }
      });
      toast(res.message || "Stile descrizioni salvato");
    } catch (e) {
      toast(e.message, true);
    }
  };
  if ($("#btn-reset-style")) $("#btn-reset-style").onclick = async () => {
    if (!confirm("Ripristinare le istruzioni di stile predefinite?")) return;
    try {
      const res = await api("/api/settings/style-prompt/reset", { method: "POST" });
      $("#txt-style-prompt").value = res.content;
      toast("Stile descrizioni ripristinato");
    } catch (e) {
      toast(e.message, true);
    }
  };
}

// ------------------------------------------------------------------ login Vinted
// Esito nel pannello delle Impostazioni se è aperto, altrimenti come toast.
function showLoginResult(message, color = "var(--muted)", isError = false) {
  const box = $("#s-result");
  if (box) box.innerHTML = `<p style="color:${color}">${esc(message)}</p>`;
  else toast(message, isError);
}

async function verifyLogin() {
  if ($("#s-result")) showLoginResult("Verifica in corso…");
  try {
    const r = await api("/api/settings/test", { method: "POST" });
    const extra = (r.status ? ` (HTTP ${r.status})` : "") + (r.datadome ? " — challenge DataDome rilevata" : "");
    showLoginResult((r.message || "") + extra, r.ok ? "var(--ok)" : "var(--danger)", !r.ok);
  } catch (e) {
    showLoginResult(e.message, "var(--danger)", true);
  }
  checkLogin();
}

// Apre Chrome per il login e, appena l'utente chiude la finestra, verifica la connessione da solo.
let loginPoll = null;
async function startLogin() {
  clearInterval(loginPoll);
  if ($("#s-result")) showLoginResult("Apertura di Chrome…");
  try {
    await api("/api/browser/login", { method: "POST" });
  } catch (e) {
    showLoginResult(e.message, "var(--danger)", true);
    return;
  }
  showLoginResult("Chrome è aperto: accedi a Vinted, poi chiudi la finestra. La verifica parte da sola.");
  const poll = setInterval(async () => {
    try {
      const { open } = await api("/api/browser/login-window");
      if (open || loginPoll !== poll) return;
      clearInterval(poll);
      loginPoll = null;
      verifyLogin();
    } catch (e) { /* server non raggiungibile: riprova al prossimo giro */ }
  }, 2000);
  loginPoll = poll;
}

// ------------------------------------------------------------------ banner login
// Rosso in alto quando la sessione Vinted non è loggata; il server mette in cache il risultato (10 min).
async function checkLogin(refresh = false) {
  const banner = document.getElementById("login-banner");
  try {
    const r = await api(`/api/login-status${refresh ? "?refresh=1" : ""}`);
    if (r.ok === false) {
      banner.innerHTML = `<span>Non sei loggato a Vinted: gli annunci non possono essere pubblicati.</span>
        <a href="#/settings">Vai alle Impostazioni per accedere</a>
        <span class="muted">${esc(r.message || "")}</span>`;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  } catch (e) { /* server non raggiungibile: lascia il banner com'è */ }
}
setInterval(checkLogin, 60000);
checkLogin();

// ------------------------------------------------------------------ fasi in corso
// Fase corrente di generazione / raggruppamento (dal server, /api/jobs → progress): niente testo del
// ragionamento, solo in che fase si è, cosa sta facendo il modello e da quanto.
const fmtSecs = (s) => (s >= 60 ? `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s` : `${s}s`);

function progressHtml(key, compact = false) {
  const pr = (state.progress || {})[key];
  if (!pr) return `<span class="muted">In coda…</span>`;
  // la barra arriva a metà della fase corrente: si vede che è in corso, non già finita
  const pct = pr.steps ? Math.round(((Math.max(pr.step, 1) - 0.5) / pr.steps) * 100) : 0;
  const stepTxt = pr.steps ? `Fase ${pr.step}/${pr.steps} · ` : "";
  const act = pr.activity ? `<div class="pg-activity">${esc(pr.activity)} · ${fmtSecs(pr.activity_elapsed)}</div>` : "";
  return `${pr.steps ? `<div class="pg-bar"><span style="width:${pct}%"></span></div>` : ""}
    <div class="pg-phase">${esc(stepTxt + pr.phase)}${compact ? "" : ` <span class="muted">(${fmtSecs(pr.phase_elapsed)})</span>`}</div>
    ${act}${compact ? "" : `<div class="muted pg-total">Totale: ${fmtSecs(pr.elapsed)}</div>`}`;
}

function renderProgress() {
  const entries = Object.entries(state.progress || {});
  const list = document.getElementById("progress-list");
  if (list) {
    list.innerHTML = entries.map(([key, pr]) => `
      <li><strong>${esc(key === "grouping" ? (pr.title || "Raggruppamento") : (pr.title || key))}</strong>${progressHtml(key)}</li>`).join("");
    list.hidden = entries.length === 0;
  }
  $$("[data-progress]").forEach((el) => {
    el.innerHTML = progressHtml(el.dataset.progress, el.classList.contains("card-progress"));
  });
}

// ------------------------------------------------------------------ vetrina Vinted
const wardrobeState = {
  items: [],
  summary: {},
  filter: "all",
  search: "",
  selected: new Set(),
  loading: false,
};

async function renderWardrobe(forceReload = false) {
  if (wardrobeState.loading) return;

  if (!wardrobeState.items.length || forceReload) {
    wardrobeState.loading = true;
    view.innerHTML = `
      <div class="toolbar">
        <h1>Vetrina Vinted</h1>
      </div>
      <div class="upload-card">
        <p>Caricamento articoli e statistiche dal tuo profilo Vinted…</p>
        <span class="muted">Potrebbe richiedere qualche secondo per scaricare tutte le pagine.</span>
      </div>`;
    try {
      const res = await api("/api/wardrobe");
      wardrobeState.items = res.items || [];
      wardrobeState.summary = res.summary || {};
      wardrobeState.selected.clear();
    } catch (e) {
      view.innerHTML = `
        <div class="toolbar">
          <h1>Vetrina Vinted</h1>
        </div>
        <div class="upload-card" style="border-color:var(--danger)">
          <p style="color:var(--danger);font-weight:600">Impossibile caricare la vetrina da Vinted</p>
          <p class="muted">${esc(e.message)}</p>
          <button id="btn-retry-wardrobe" class="btn primary" style="margin-top:10px">Riprova</button>
        </div>`;
      $("#btn-retry-wardrobe")?.addEventListener("click", () => renderWardrobe(true));
      return;
    } finally {
      wardrobeState.loading = false;
    }
  }

  const s = wardrobeState.summary;
  const filter = wardrobeState.filter;
  const searchNorm = wardrobeState.search.toLowerCase().trim();

  // Filtraggio intelligente
  const filtered = wardrobeState.items.filter((it) => {
    if (filter === "low_views") {
      const isLow = it.view_count < 5 || it.favourite_count === 0;
      if (!isLow) return false;
    } else if (filter === "high_favs") {
      if ((it.favourite_count || 0) < 3) return false;
    } else if (filter === "not_in_catalog") {
      if (it.in_catalog) return false;
    } else if (filter === "in_catalog") {
      if (!it.in_catalog) return false;
    }

    if (searchNorm) {
      const matchTitle = (it.title || "").toLowerCase().includes(searchNorm);
      const matchBrand = (it.brand || "").toLowerCase().includes(searchNorm);
      const matchSize = (it.size || "").toLowerCase().includes(searchNorm);
      if (!matchTitle && !matchBrand && !matchSize) return false;
    }
    return true;
  });

  const allVisibleSelected = filtered.length > 0 && filtered.every((it) => wardrobeState.selected.has(String(it.id)));
  const selCount = wardrobeState.selected.size;

  view.innerHTML = `
    <div class="toolbar">
      <h1>Vetrina Vinted</h1>
      <span class="spacer"></span>
      <button id="btn-refresh-wardrobe" class="btn" title="Ricarica tutti gli annunci da Vinted">🔄 Aggiorna Vetrina</button>
    </div>

    <!-- Statistiche Vetrina -->
    <div class="wardrobe-summary">
      <div class="wardrobe-chip">
        <span class="chip-label">Totale Articoli</span>
        <span class="chip-value">${s.total_items || 0}</span>
      </div>
      <div class="wardrobe-chip highlight">
        <span class="chip-label">Totale Preferiti ❤️</span>
        <span class="chip-value" style="color:#e91e63">${s.total_favourites || 0}</span>
      </div>
      <div class="wardrobe-chip">
        <span class="chip-label">Visualizzazioni 👁️</span>
        <span class="chip-value" style="color:#0288d1">${s.total_views || 0}</span>
      </div>
      <div class="wardrobe-chip">
        <span class="chip-label">Nel Catalogo</span>
        <span class="chip-value" style="color:var(--ok)">${s.in_catalog || 0}</span>
      </div>
      <div class="wardrobe-chip">
        <span class="chip-label">Non nel Catalogo</span>
        <span class="chip-value" style="color:var(--muted)">${s.not_in_catalog || 0}</span>
      </div>
    </div>

    ${s.total_views === 0 ? `
    <div class="views-notice" style="background:var(--surface);border:1px solid var(--border);border-left:4px solid var(--accent);padding:10px 14px;border-radius:6px;margin-bottom:14px;font-size:13px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">
      <div>
        <strong>ℹ️ Perché le visualizzazioni risultano 0?</strong><br>
        <span class="muted">Vinted protegge le views e le mostra solo al proprietario dell'account. Se non hai ancora fatto il login nel browser dedicato, accedi per sincronizzare le visualizzazioni reali.</span>
      </div>
      <button id="btn-wardrobe-login" class="btn small primary" style="white-space:nowrap">🔑 Apri browser per login</button>
    </div>` : ""}

    <!-- Filtri Intelligenti e Ricerca -->
    <div class="smart-filters">
      <button class="smart-btn ${filter === 'all' ? 'active' : ''}" data-filter="all">
        Tutti <span class="pill-count">${s.total_items || 0}</span>
      </button>
      <button class="smart-btn ${filter === 'low_views' ? 'active' : ''}" data-filter="low_views" title="Articoli con 0 preferiti o poche visualizzazioni: candidati perfetti per essere ripubblicati">
        Poche views / 0 ❤️ <span class="pill-count">${s.low_views || 0}</span>
      </button>
      <button class="smart-btn ${filter === 'high_favs' ? 'active' : ''}" data-filter="high_favs" title="Articoli con molti preferiti (≥3): ottimi per sconti o promozioni">
        Tanti preferiti (≥3) ❤️ <span class="pill-count">${s.high_favourites || 0}</span>
      </button>
      <button class="smart-btn ${filter === 'not_in_catalog' ? 'active' : ''}" data-filter="not_in_catalog" title="Articoli presenti su Vinted ma non ancora salvati nel catalogo locale">
        Non nel catalogo <span class="pill-count">${s.not_in_catalog || 0}</span>
      </button>
      <button class="smart-btn ${filter === 'in_catalog' ? 'active' : ''}" data-filter="in_catalog" title="Articoli già sincronizzati con il catalogo locale">
        Nel catalogo <span class="pill-count">${s.in_catalog || 0}</span>
      </button>
      <span class="spacer"></span>
      <input type="text" id="wardrobe-search" placeholder="Cerca titolo o brand…" value="${esc(wardrobeState.search)}" style="padding:6px 12px;border:1px solid var(--border);border-radius:20px;font-size:13px;width:220px">
    </div>

    <!-- Barra Azioni Selezione Multipla -->
    <div class="selbar">
      <label><input type="checkbox" id="w-sel-all" ${allVisibleSelected ? "checked" : ""}> Seleziona visibili</label>
      <span id="w-sel-count" class="muted">${selCount ? `${selCount} selezionati` : ""}</span>
      <button id="btn-batch-save" class="small" ${selCount ? "" : "disabled"} title="Scarica foto e dettagli e salva nel catalogo locale">
        📥 Salva nel catalogo (${selCount})
      </button>
      <button id="btn-batch-republish" class="small" ${selCount ? "" : "disabled"} title="Salva in catalogo (se assente), elimina il vecchio e ricarica fresco">
        🔄 Ripubblica (${selCount})
      </button>
      <button id="btn-batch-delete" class="small danger" ${selCount ? "" : "disabled"} title="Elimina definitivamente da Vinted gli articoli selezionati">
        🗑️ Elimina da Vinted (${selCount})
      </button>
      ${selCount ? `<button id="btn-clear-wsel" class="small">Annulla</button>` : ""}
    </div>

    <!-- Griglia Articoli -->
    <div class="wardrobe-grid" id="wardrobe-grid">
      ${filtered.length === 0 ? `<p class="muted" style="grid-column:1/-1;padding:30px;text-align:center">Nessun articolo corrisponde ai filtri selezionati.</p>` : ""}
      ${filtered.map((it) => {
        const isSel = wardrobeState.selected.has(String(it.id));
        const priceFmt = it.price != null ? `${Number(it.price).toFixed(2).replace(".", ",")} €` : "—";
        const isHighFav = (it.favourite_count || 0) >= 3;
        return `
          <div class="wardrobe-card ${isSel ? "selected" : ""}" data-id="${it.id}">
            <div class="wardrobe-thumb-wrap">
              <input type="checkbox" class="wardrobe-select-check" data-id="${it.id}" ${isSel ? "checked" : ""}>
              ${it.is_closed ? `<span class="wardrobe-status-tag" style="background:#2e7d32">Venduto</span>` : (it.is_reserved ? `<span class="wardrobe-status-tag" style="background:#e65100">Riservato</span>` : "")}
              <img src="${esc(it.cover_thumb || it.photos[0]?.url || "")}" alt="${esc(it.title)}" loading="lazy">
            </div>

            <div class="wardrobe-card-content">
              <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px">
                <span class="wardrobe-card-price">${priceFmt}</span>
                ${it.in_catalog
                  ? `<a href="#/p/${esc(it.catalog_id)}" class="catalog-tag in-catalog" title="Apri scheda nel catalogo locale">✓ Nel catalogo</a>`
                  : `<span class="catalog-tag not-in-catalog" title="Non ancora presente nel catalogo locale">+ Non nel catalogo</span>`}
              </div>

              <a href="${esc(it.url)}" target="_blank" rel="noopener" class="wardrobe-card-title" title="Apri annuncio su Vinted">
                ${esc(it.title)}
              </a>

              <div class="wardrobe-meta-row">
                ${it.brand ? `<span class="wardrobe-meta-item">${esc(it.brand)}</span>` : ""}
                ${it.size ? `<span class="wardrobe-meta-item">${esc(it.size)}</span>` : ""}
                ${it.status ? `<span class="wardrobe-meta-item">${esc(it.status)}</span>` : ""}
              </div>

              <!-- Insights -->
              <div class="wardrobe-insights">
                <span class="insight-item fav ${isHighFav ? 'high' : ''}" title="${it.favourite_count} utenti hanno aggiunto questo articolo ai preferiti">
                  ❤️ ${it.favourite_count || 0}
                </span>
                <span class="insight-item views" title="${it.view_count} visualizzazioni">
                  👁️ ${it.view_count || 0}
                </span>
                <span class="insight-item date" title="Caricato ${esc(it.created_at_human)}">
                  📅 ${esc(it.created_at_human)}
                </span>
              </div>

              <!-- Azioni -->
              <div class="wardrobe-card-actions">
                ${!it.in_catalog
                  ? `<button class="btn-save-cat" data-action="save" data-id="${it.id}" title="Scarica foto e compila la scheda prodotto nel catalogo">📥 Salva</button>`
                  : `<a href="#/p/${esc(it.catalog_id)}" class="btn-save-cat" title="Apri scheda nel catalogo locale">📁 Scheda</a>`}
                <button class="btn-save-cat" data-action="edit" data-id="${it.id}" data-title="${esc(it.title)}" data-price="${it.price || ''}" data-url="${esc(it.url)}" title="Modifica prezzo o titolo direttamente su Vinted senza ricaricare">✏️ Modifica</button>
                <button class="btn-republish" data-action="republish" data-id="${it.id}" data-title="${esc(it.title)}" data-price="${it.price || ''}" title="Ricarica l'annuncio con una nuova data per riattivare le visualizzazioni">🔄 Ripubblica</button>
                <a href="${esc(it.url)}" target="_blank" rel="noopener" class="btn-save-cat" title="Vedi su Vinted" style="flex:0 0 auto;padding:6px 8px">🔗</a>
                <button class="btn-del-vinted" data-action="delete" data-id="${it.id}" data-title="${esc(it.title)}" title="Elimina definitivamente questo annuncio da Vinted">🗑️</button>
              </div>
            </div>
          </div>`;
      }).join("")}
    </div>

    <!-- Modal Modifica Diretta su Vinted -->
    <div id="edit-modal" class="modal-backdrop" hidden>
      <div class="modal-dialog">
        <h3>✏️ Modifica Annuncio su Vinted</h3>
        <p class="muted">Aggiorna l'annuncio direttamente su Vinted (senza ricaricarlo o perdere l'URL corrente).</p>
        
        <div>
          <label style="display:block;margin-bottom:4px;font-weight:600">Nuovo Prezzo (€)</label>
          <input type="number" id="edit-price" step="0.50" min="1" style="width:140px;padding:8px 10px;border:1px solid var(--border);border-radius:6px;font-size:14px">
          <p class="muted" style="font-size:12px;margin:4px 0 0">
            💡 Abbassare il prezzo notifica automaticamente tutti gli utenti che hanno aggiunto l'articolo ai preferiti ❤️!
          </p>
        </div>

        <div>
          <label style="display:block;margin-bottom:4px;font-weight:600">Titolo annuncio</label>
          <input type="text" id="edit-title" maxlength="60" style="width:100%;padding:8px 10px;border:1px solid var(--border);border-radius:6px;font-size:14px">
        </div>

        <div style="display:flex;justify-content:space-between;align-items:center;margin-top:10px;border-top:1px solid var(--border);padding-top:12px">
          <a href="#" id="edit-open-vinted" target="_blank" rel="noopener" style="font-size:13px;font-weight:600;color:var(--accent);text-decoration:none">
            ↗️ Modulo completo su Vinted.it
          </a>
          <div class="modal-actions" style="margin:0">
            <button id="edit-cancel" class="btn">Annulla</button>
            <button id="edit-confirm" class="btn primary">Salva su Vinted</button>
          </div>
        </div>
      </div>
    </div>

    <!-- Modal Ripubblica -->
    <div id="republish-modal" class="modal-backdrop" hidden>
      <div class="modal-dialog">
        <h3>🔄 Ripubblica Annuncio</h3>
        <p class="muted">L'articolo verrà salvato nel catalogo locale (se non già presente), eliminato da Vinted e ripubblicato da zero con un nuovo ID per ottenere massima visibilità.</p>
        
        <div>
          <label style="display:block;margin-bottom:4px;font-weight:600">Titolo annuncio</label>
          <input type="text" id="rep-title" maxlength="60" style="width:100%;padding:8px 10px;border:1px solid var(--border);border-radius:6px;font-size:14px">
        </div>

        <div>
          <label style="display:block;margin-bottom:4px;font-weight:600">Prezzo (€)</label>
          <input type="number" id="rep-price" step="0.50" min="1" style="width:140px;padding:8px 10px;border:1px solid var(--border);border-radius:6px;font-size:14px">
          <span class="muted" style="font-size:12px;margin-left:8px">(Puoi abbassare il prezzo per attirare chi ha messo preferito)</span>
        </div>

        <div class="modal-actions">
          <button id="rep-cancel" class="btn">Annulla</button>
          <button id="rep-confirm" class="btn primary">Conferma e Ripubblica</button>
        </div>
      </div>
    </div>`;

  // Listener Aggiorna
  $("#btn-refresh-wardrobe")?.addEventListener("click", () => renderWardrobe(true));

  // Listener Login Browser
  $("#btn-wardrobe-login")?.addEventListener("click", startLogin);

  // Listener Filtri Intelligenti
  $$(".smart-btn", view).forEach((btn) => {
    btn.addEventListener("click", () => {
      wardrobeState.filter = btn.dataset.filter;
      renderWardrobe();
    });
  });

  // Listener Ricerca
  const searchInput = $("#wardrobe-search");
  if (searchInput) {
    searchInput.addEventListener("input", debounce((e) => {
      wardrobeState.search = e.target.value;
      renderWardrobe();
    }, 250));
  }

  // Listener Seleziona Tutti Visibili
  $("#w-sel-all")?.addEventListener("change", (e) => {
    if (e.target.checked) {
      filtered.forEach((it) => wardrobeState.selected.add(String(it.id)));
    } else {
      filtered.forEach((it) => wardrobeState.selected.delete(String(it.id)));
    }
    renderWardrobe();
  });

  // Listener Checkbox Singole
  $$(".wardrobe-select-check", view).forEach((cb) => {
    cb.addEventListener("change", (e) => {
      const id = String(cb.dataset.id);
      if (e.target.checked) wardrobeState.selected.add(id);
      else wardrobeState.selected.delete(id);
      renderWardrobe();
    });
  });

  // Annulla selezione
  $("#btn-clear-wsel")?.addEventListener("click", () => {
    wardrobeState.selected.clear();
    renderWardrobe();
  });

  // Azione Salva Singolo nel Catalogo
  $$('button[data-action="save"]', view).forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.id;
      btn.disabled = true;
      btn.textContent = "Salvataggio…";
      try {
        const res = await api(`/api/wardrobe/${id}/save`, { method: "POST" });
        toast("Articolo salvato nel catalogo locale!");
        renderWardrobe(true);
      } catch (err) {
        toast(`Errore salvataggio: ${err.message}`, true);
        btn.disabled = false;
        btn.textContent = "📥 Salva";
      }
    });
  });

  // Azione Elimina Singolo da Vinted
  $$('button[data-action="delete"]', view).forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.id;
      const title = btn.dataset.title;
      if (!confirm(`Sei sicuro di voler ELIMINARE definitivamente da Vinted l'annuncio:\n\n"${title}"?`)) return;

      btn.disabled = true;
      try {
        await api(`/api/wardrobe/${id}`, { method: "DELETE" });
        toast("Articolo eliminato da Vinted!");
        wardrobeState.selected.delete(String(id));
        renderWardrobe(true);
      } catch (err) {
        toast(`Errore eliminazione: ${err.message}`, true);
        btn.disabled = false;
      }
    });
  });

  // Modal Ripubblica Singolo
  const modal = $("#republish-modal");
  let activeRepublishId = null;

  $$('button[data-action="republish"]', view).forEach((btn) => {
    btn.addEventListener("click", () => {
      activeRepublishId = btn.dataset.id;
      $("#rep-title").value = btn.dataset.title || "";
      $("#rep-price").value = btn.dataset.price || "";
      modal.hidden = false;
    });
  });

  $("#rep-cancel")?.addEventListener("click", () => {
    modal.hidden = true;
    activeRepublishId = null;
  });

  $("#rep-confirm")?.addEventListener("click", async () => {
    if (!activeRepublishId) return;
    const newTitle = $("#rep-title").value.trim();
    const newPrice = parseFloat($("#rep-price").value);
    modal.hidden = true;

    toast("Ripubblicazione in corso: salvataggio, eliminazione vecchio e ricaricamento…");
    try {
      const res = await api(`/api/wardrobe/${activeRepublishId}/republish`, {
        method: "POST",
        json: { title: newTitle, price: isNaN(newPrice) ? null : newPrice },
      });
      toast(`Annuncio ripubblicato con successo! Nuovo ID: ${res.new_vinted_item_id}`);
      renderWardrobe(true);
    } catch (err) {
      toast(`Ripubblicazione fallita: ${err.message}`, true);
    } finally {
      activeRepublishId = null;
    }
  });

  // Modal Modifica Diretta su Vinted
  const editModal = $("#edit-modal");
  let activeEditId = null;

  $$('button[data-action="edit"]', view).forEach((btn) => {
    btn.addEventListener("click", () => {
      activeEditId = btn.dataset.id;
      $("#edit-title").value = btn.dataset.title || "";
      $("#edit-price").value = btn.dataset.price || "";
      const openVintedLink = $("#edit-open-vinted");
      if (openVintedLink) {
        openVintedLink.href = `https://www.vinted.it/items/${activeEditId}/edit`;
      }
      editModal.hidden = false;
    });
  });

  $("#edit-cancel")?.addEventListener("click", () => {
    editModal.hidden = true;
    activeEditId = null;
  });

  $("#edit-confirm")?.addEventListener("click", async () => {
    if (!activeEditId) return;
    const newTitle = $("#edit-title").value.trim();
    const newPrice = parseFloat($("#edit-price").value);
    editModal.hidden = true;

    toast("Aggiornamento annuncio su Vinted in corso…");
    try {
      await api(`/api/wardrobe/${activeEditId}`, {
        method: "PUT",
        json: { title: newTitle, price: isNaN(newPrice) ? null : newPrice },
      });
      toast("Annuncio modificato con successo su Vinted!");
      renderWardrobe(true);
    } catch (err) {
      toast(`Modifica fallita: ${err.message}`, true);
    } finally {
      activeEditId = null;
    }
  });

  // Azione Batch Salva nel Catalogo
  $("#btn-batch-save")?.addEventListener("click", async () => {
    const ids = [...wardrobeState.selected];
    if (!ids.length) return;
    toast(`Salvataggio di ${ids.length} articoli nel catalogo in corso…`);
    try {
      const res = await api("/api/wardrobe/batch", {
        method: "POST",
        json: { action: "save", item_ids: ids },
      });
      const okCount = res.results.filter((r) => r.ok).length;
      toast(`Salvati nel catalogo ${okCount}/${ids.length} articoli!`);
      wardrobeState.selected.clear();
      renderWardrobe(true);
    } catch (err) {
      toast(`Errore salvataggio batch: ${err.message}`, true);
    }
  });

  // Azione Batch Ripubblica
  $("#btn-batch-republish")?.addEventListener("click", async () => {
    const ids = [...wardrobeState.selected];
    if (!ids.length) return;
    if (!confirm(`Vuoi ripubblicare i ${ids.length} articoli selezionati?\n\nVerranno salvati nel catalogo locale (se non già presenti), eliminati da Vinted e ricaricati come annunci nuovi.`)) return;

    toast(`Ripubblicazione di ${ids.length} articoli avviata…`);
    try {
      const res = await api("/api/wardrobe/batch", {
        method: "POST",
        json: { action: "republish", item_ids: ids },
      });
      const okCount = res.results.filter((r) => r.ok).length;
      toast(`Ripubblicati ${okCount}/${ids.length} articoli!`);
      wardrobeState.selected.clear();
      renderWardrobe(true);
    } catch (err) {
      toast(`Errore ripubblicazione batch: ${err.message}`, true);
    }
  });

  // Azione Batch Elimina da Vinted
  $("#btn-batch-delete")?.addEventListener("click", async () => {
    const ids = [...wardrobeState.selected];
    if (!ids.length) return;
    if (!confirm(`ATTENZIONE:\n\nVuoi davvero ELIMINARE definitivamente da Vinted tutti i ${ids.length} articoli selezionati?`)) return;

    toast(`Eliminazione di ${ids.length} articoli in corso…`);
    try {
      const res = await api("/api/wardrobe/batch", {
        method: "POST",
        json: { action: "delete", item_ids: ids },
      });
      const okCount = res.results.filter((r) => r.ok).length;
      toast(`Eliminati ${okCount}/${ids.length} articoli da Vinted.`);
      wardrobeState.selected.clear();
      renderWardrobe(true);
    } catch (err) {
      toast(`Errore eliminazione batch: ${err.message}`, true);
    }
  });
}

// ------------------------------------------------------------------ attività
async function pollJobs() {
  try {
    const j = await api("/api/jobs");
    const parts = [];
    if (j.current_upload) parts.push(`upload in corso: ${j.current_upload}`);
    if (j.queued_uploads.length) parts.push(`in coda: ${j.queued_uploads.length}`);
    if (j.next_upload_in) parts.push(`prossimo tra ${j.next_upload_in}s`);
    const g = j.generation || { running: [], queued: [] };
    if (g.running.length || g.queued.length) {
      const fmt = (s) => (s >= 60 ? `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s` : `${s}s`);
      const times = g.running.map((id) => fmt((g.elapsed || {})[id] || 0)).join(", ");
      parts.unshift(`AI: ${g.running.length} in corso${times ? ` (${times})` : ""}, ${g.queued.length} in coda (max ${g.workers})`);
    }
    const info = document.getElementById("queue-info");
    info.innerHTML = esc(parts.join(" · ")) + (g.queued.length ? ` <a href="#" id="gen-cancel">svuota coda</a>` : "");
    const cancel = document.getElementById("gen-cancel");
    if (cancel) cancel.onclick = async (ev) => {
      ev.preventDefault();
      if (!confirm(`Togliere dalla coda ${g.queued.length} prodotti in attesa? Quelli già in corso finiscono normalmente.`)) return;
      const r = await api("/api/generation/cancel", { method: "POST" });
      toast(`Tolti dalla coda: ${r.cancelled.length}`);
      if (typeof loadList === "function") loadList();
    };
    state.progress = j.progress || {};
    renderProgress();
    document.getElementById("events").innerHTML = j.events.map((e) =>
      `<li class="${e.level}">${esc(e.time)} ${esc(e.message)}</li>`).join("") || `<li class="muted">Nessuna attività</li>`;
  } catch (e) { /* server non raggiungibile */ }
}
setInterval(pollJobs, 2000);
pollJobs();
route();
