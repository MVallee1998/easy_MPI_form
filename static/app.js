"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const HDR = { "X-Requested-With": "easy-mpi-form" };
const FORM_NAMES = { request: "Trip request", claim: "Reimbursement" };

let S = null;               // the form being edited (server state), null on the list of trips
let filenameEdited = false;

async function api(method, url, body, raw = false) {
  const opts = { method, headers: { ...HDR } };
  if (body instanceof FormData || body instanceof Blob) opts.body = body;
  else if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const r = await fetch(url, opts);
  if (raw) { if (!r.ok) throw new Error(await errText(r)); return r; }
  const data = await r.json().catch(() => ({}));
  if (r.status === 409 && data.setup && location.hash !== "#/setup") location.hash = "#/setup";
  if (!r.ok) throw new Error(data.error || `${r.status} ${r.statusText}`);
  return data;
}
async function errText(r) { try { return (await r.json()).error; } catch { return `${r.status} ${r.statusText}`; } }

// URLs of the form being edited; captured before an await, they keep late answers out of another form
const partUrl = (suffix = "") => `/api/missions/${S.missionId}/${S.form}${suffix}`;
const receiptsUrl = (suffix = "") => `/api/missions/${S.missionId}/claim/receipts${suffix}`;

function toast(msg, isError = false, ms = 3200) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (isError ? " error" : ""); t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), ms);
}
// debounced fn; .flush() runs a pending call right away (and returns its promise)
const debounce = (fn, ms) => {
  let t, pending = null;
  const run = () => { clearTimeout(t); if (!pending) return; const a = pending; pending = null; return fn(...a); };
  const d = (...a) => { pending = a; clearTimeout(t); t = setTimeout(run, ms); };
  d.flush = run;
  return d;
};
const fmtDate = iso => (iso ? `${iso.slice(8, 10)}-${iso.slice(5, 7)}-${iso.slice(0, 4)}` : "");

/* ======================================================================= views */

function showView(name) {
  $("#setup").hidden = name !== "setup";
  $("#home").hidden = name !== "home";
  $("#editor").hidden = name !== "editor";
  $("#steps").hidden = name !== "editor";
  $("#backBtn").hidden = name !== "editor";
  if (name === "home") $("#claimLabel").textContent = "";
}

async function route() {
  await queueDraft.flush();
  if (location.hash === "#/setup") return showSetup();
  const m = location.hash.match(/^#\/m\/([\w-]+)\/(request|claim)$/);
  if (m) await openEditor(m[1], m[2]);
  else await showHome();
}
window.addEventListener("hashchange", route);
$("#backBtn").addEventListener("click", () => (location.hash = "#/"));

/* ======================================================================= setup: the blank forms */

const FORM_ROLE = { request: "Before the trip", claim: "After the trip" };

async function showSetup() {
  S = null;
  showView("setup");
  $("#setupMsg").innerHTML = "";
  try { renderSetup(await api("GET", "/api/setup")); }
  catch (e) { toast(e.message, true, 10000); }
}

function renderSetup(state) {
  const ul = $("#setupForms");
  ul.innerHTML = "";
  for (const f of state.forms) {
    const li = document.createElement("li");
    li.className = f.ok ? "ok" : "todo";
    li.append(`${FORM_ROLE[f.kind]}: ${f.title} `);
    const file = document.createElement("span");
    file.className = "file";
    file.textContent = f.ok ? "— added" : `— ${f.file}`;
    li.append(file);
    ul.append(li);
  }
  $("#setupDone").hidden = !state.ready;
}

async function addForms(files) {
  const fd = new FormData();
  for (const f of files) fd.append("file", f);
  const msgs = $("#setupMsg");
  msgs.innerHTML = "";
  try {
    const state = await api("POST", "/api/setup", fd);
    for (const r of state.results) {
      const li = document.createElement("li");
      li.className = r.ok ? "ok" : "warn";
      li.textContent = r.ok ? r.message : `${r.name}: ${r.message}`;
      msgs.append(li);
    }
    renderSetup(state);
  } catch (e) { toast(e.message, true, 10000); }
}

$("#formInput").addEventListener("change", e => { addForms([...e.target.files]); e.target.value = ""; });
wireDrop($("#formDrop"), addForms);
$("#setupDone").addEventListener("click", () => (location.hash = "#/"));

/* ======================================================================= list of trips */

async function showHome() {
  S = null;
  showView("home");
  try {
    const { missions } = await api("GET", "/api/missions");
    renderMissions(missions);
  } catch (e) { toast("Could not load the trips: " + e.message, true, 10000); }
}

async function newMission(form) {
  try {
    const { id } = await api("POST", "/api/missions");
    location.hash = `#/m/${id}/${form}`;
  } catch (e) { toast(e.message, true); }
}

function renderMissions(rows) {
  const box = $("#missions");
  box.innerHTML = `
    <div class="mhead">Trip request <span>before the trip</span></div>
    <div class="mhead">Reimbursement <span>after the trip</span></div>
    <button class="mcell mnew" data-new="request"><b>＋ New trip request</b>
      <span class="muted small">Ask for permission before you travel</span></button>
    <button class="mcell mnew alt" data-new="claim"><b>＋ Reimbursement only</b>
      <span class="muted small">For a trip without a request in this list</span></button>`;
  $$("[data-new]", box).forEach(b => b.addEventListener("click", () => newMission(b.dataset.new)));
  for (const r of rows) box.append(requestCell(r), claimCell(r));
  if (!rows.length) box.insertAdjacentHTML("beforeend", '<p class="muted empty mempty">No trips yet.</p>');
}

// the text bits of a cell, set with textContent (never as HTML)
function fillTrip(el, part) {
  $(".mdest", el).textContent = part.destination || "(no destination)";
  $(".mpurpose", el).textContent = part.purpose;
  $(".mdates", el).textContent = part.dates ? `Trip ${part.dates}` : "";
}
const TRIP_HTML = `
  <div class="mtop"><b class="mdest"></b><button class="ghost mdel" data-act="del" title="Delete this trip">✕</button></div>
  <div class="muted small mpurpose"></div>
  <div class="small mdates"></div>`;

function requestCell(r) {
  const q = r.request, el = document.createElement("div");
  if (!q) {
    el.className = "mcell mnone";
    el.innerHTML = '<span class="muted small">No trip request</span>';
    return el;
  }
  el.className = "mcell mreq";
  el.innerHTML = `${TRIP_HTML}
    <div class="mfoot">
      <span class="small muted mstatus"></span>
      <span class="tools">${q.pdf ? '<button data-act="pdf">PDF</button>' : ""}<button data-act="edit">Edit</button></span>
    </div>`;
  fillTrip(el, q);
  $(".mstatus", el).textContent = q.pdf
    ? `PDF of ${fmtDate(q.pdf.built)}${q.pdf.changedSince ? ", changed since" : ""}`
    : `Draft, last edited ${fmtDate(q.edited)}`;
  wireCell(el, r, "request");
  return el;
}

function claimCell(r) {
  const c = r.claim, el = document.createElement("div");
  if (!c) {
    el.className = "mcell mcreate";
    el.innerHTML = `<b>Create the reimbursement form →</b>
      <span class="muted small">Starts from what the request says</span>`;
    el.addEventListener("click", () => (location.hash = `#/m/${r.id}/claim`));
    return el;
  }
  const receipts = `${c.receipts} receipt${c.receipts === 1 ? "" : "s"}`;
  el.className = "mcell " + (c.pdf ? "mdone" : "mdraft");
  el.innerHTML = `${r.request ? "" : TRIP_HTML}
    ${c.pdf
      ? '<div class="okline"><span class="okbadge">✓</span><b>Complete</b></div>'
      : '<div class="draftline"><b>Reimbursement in progress</b></div>'}
    <div class="small muted mstatus"></div>
    <div class="mfoot">
      <span></span>
      <span class="tools">${c.pdf ? '<button data-act="pdf">PDF</button><button data-act="edit">Edit</button>'
                                  : '<button class="primary" data-act="edit">Continue</button>'}</span>
    </div>`;
  if (!r.request) fillTrip(el, c);
  $(".mstatus", el).textContent = c.pdf
    ? `PDF created ${fmtDate(c.pdf.built)} · ${receipts}${c.pdf.changedSince ? " · changed since" : ""}`
    : `${receipts} · last edited ${fmtDate(c.edited)}`;
  wireCell(el, r, "claim");
  return el;
}

function wireCell(el, r, form) {
  el.addEventListener("click", async e => {
    const act = e.target.closest("button")?.dataset.act || "edit";
    try {
      if (act === "edit") location.hash = `#/m/${r.id}/${form}`;
      else if (act === "pdf") await api("POST", `/api/missions/${r.id}/${form}/open`, { what: "file" });
      else if (act === "del") await deleteMission(r);
    } catch (e) { toast(e.message, true); }
  });
}

async function deleteMission(r) {
  const name = (r.request || r.claim).destination || "(no destination)";
  const parts = [r.request && "its request", r.claim && "its reimbursement and receipts"].filter(Boolean).join(" and ");
  if (!confirm(`Delete the trip “${name}”?\n\nThis removes ${parts} from the list. PDFs already created are kept.`)) return;
  await api("DELETE", `/api/missions/${r.id}`);
  await showHome();
  toast(`Deleted: ${name}`);
}

/* ======================================================================= editor: steps */

function show(step) {
  $$(".panel").forEach(p => (p.hidden = p.id !== `step${step}`));
  $$("#steps button").forEach(b => b.classList.toggle("active", b.dataset.step == step));
  if (step == 3) refreshChecklist();
  window.scrollTo({ top: 0 });
}
$$("#steps button").forEach(b => b.addEventListener("click", () => show(b.dataset.step)));
$$("[data-goto]").forEach(b => b.addEventListener("click", () => show(b.dataset.goto)));
const currentStep = () => +($(".panel:not([hidden])")?.id.slice(-1) || 1);

async function openEditor(id, form) {
  try {
    S = await api("GET", `/api/missions/${id}/${form}`);
  } catch (e) {
    toast("Could not open this form: " + e.message, true, 8000);
    location.hash = "#/";
    return;
  }
  filenameEdited = false;
  showView("editor");
  // a trip request has no receipts: its steps are 1 Form & signature, 2 Create PDF
  const claim = S.form === "claim";
  $('#steps button[data-step="2"]').hidden = !claim;
  $('#steps button[data-step="3"] span').textContent = claim ? "3" : "2";
  Object.assign($("#next1"), { textContent: claim ? "Next: receipts →" : "Next: create PDF →" }).dataset.goto = claim ? 2 : 3;
  Object.assign($("#back3"), { textContent: claim ? "← Receipts" : "← Form" }).dataset.goto = claim ? 2 : 1;
  renderAll();
  show(1);
}

/* ======================================================================= step 1: form */

function pct(v) { return `${v}%`; }

function renderSheet() {
  const sheet = $("#sheet");
  sheet.style.backgroundImage = `url(/api/forms/${S.form}.png)`;
  $$(".f", sheet).forEach(e => e.remove());
  const W = S.pageWidthPt;
  const sigbox = $("#sigbox");

  for (const f of S.fields) {
    let el;
    if (f.type === "checkbox") {
      el = document.createElement("input"); el.type = "checkbox";
      el.checked = !!S.values[f.name];
    } else if (f.type === "combobox") {
      el = document.createElement("select");
      for (const c of f.choices) el.add(new Option(c, c));
      el.value = S.values[f.name] ?? f.choices[0];
    } else {
      el = document.createElement(f.multiline ? "textarea" : "input");
      if (!f.multiline) el.type = "text";
      el.value = S.values[f.name] ?? "";
      el.spellcheck = false;
    }
    el.className = "f";
    el.dataset.name = f.name;
    el.title = f.name;
    Object.assign(el.style, { left: pct(f.x), top: pct(f.y), width: pct(f.w), height: pct(f.h) });
    if (f.type !== "checkbox") {
      // readable on screen: clamp between the field's own size and what the box height allows
      const pt = Math.min(f.hPt * (f.multiline && f.hPt > 18 ? 0.42 : 0.74), Math.max(f.fontsize || 9, 7.5));
      el.style.fontSize = `${(pt / W) * 100}cqw`;
    }
    if (f.name === S.placeDateField) {
      el.classList.add("auto");
      el.title = "Place, Date — the date is set to today automatically when the PDF is created";
    }
    sheet.insertBefore(el, sigbox);
  }

  const b = S.signatureBox;
  Object.assign(sigbox.style, { left: pct(b.x), top: pct(b.y), width: pct(b.w), height: pct(b.h) });
  applySignature(S);
}

function collect() {
  const v = {};
  for (const el of $$("#sheet .f")) v[el.dataset.name] = el.type === "checkbox" ? el.checked : el.value;
  return v;
}

const queueDraft = debounce(async (url, values) => {
  try {
    const r = await api("POST", `${url}/draft`, { values });
    if (!S || url !== partUrl()) return;
    S.defaultFilename = r.defaultFilename;
    if (!filenameEdited) $("#filename").value = S.defaultFilename;
  } catch (e) { toast("Could not save draft: " + e.message, true); }
}, 500);
const saveDraft = () => { showLabel(); queueDraft(partUrl(), collect()); };

function showLabel() {
  const dest = ($(`#sheet .f[data-name="Reiseziel"]`)?.value || "").trim();
  $("#claimLabel").textContent = `· ${FORM_NAMES[S.form]}${dest ? ` — ${dest}` : ""}`;
}

$("#sheet").addEventListener("input", saveDraft);
$("#sheet").addEventListener("change", e => {
  const el = e.target;
  if (el.type === "checkbox" && el.checked) {
    for (const [a, b] of S.exclusivePairs) {
      const other = el.dataset.name === a ? b : el.dataset.name === b ? a : null;
      if (other) { const o = $(`#sheet .f[data-name="${CSS.escape(other)}"]`); if (o) o.checked = false; }
    }
  }
  saveDraft();
});

/* ======================================================================= signature */

// info = {hasSignature, signaturePlacement (exact spot in the PDF, in %), signatureScale}
function applySignature(info, reloadImage = true) {
  S.hasSignature = info.hasSignature;
  S.signaturePlacement = info.signaturePlacement;
  S.signatureScale = info.signatureScale;
  const box = $("#sigbox"), img = $("#sigimg"), p = info.signaturePlacement;
  box.classList.toggle("signed", info.hasSignature);
  box.title = info.hasSignature ? "Change signature" : "Sign";
  img.hidden = !p;
  if (p) {
    Object.assign(img.style, { left: pct(p.x), top: pct(p.y), width: pct(p.w), height: pct(p.h) });
    if (reloadImage) img.src = `/api/signature.png?t=${Date.now()}`;
  }
  $("#sigSize").hidden = !info.hasSignature;
  $("#sigPct").textContent = `${Math.round(info.signatureScale * 100)} %`;
}

async function resizeSignature(delta) {
  try {
    const scale = Math.round((S.signatureScale + delta) * 100) / 100;
    applySignature(await api("POST", `/api/signature/scale?form=${S.form}`, { scale }), false);
  } catch (e) { toast(e.message, true); }
}
$("#sigSmaller").addEventListener("click", () => resizeSignature(-0.1));
$("#sigBigger").addEventListener("click", () => resizeSignature(0.1));

const dlg = $("#sigDialog");
const pad = $("#pad");
let ctx = null, strokes = [], cur = null, sigTab = "draw", uploadBlob = null;

$("#sigbox").addEventListener("click", () => {
  sigMsg("");
  dlg.showModal();
  setTab(sigTab);
});
$("#sigClose").addEventListener("click", () => dlg.close());

function setTab(tab) {
  sigTab = tab;
  $$(".tabs button", dlg).forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
  $$("[data-pane]", dlg).forEach(p => (p.hidden = p.dataset.pane !== tab));
  if (tab === "draw") requestAnimationFrame(sizePad);
}
$$(".tabs button", dlg).forEach(b => b.addEventListener("click", () => setTab(b.dataset.tab)));

function sigMsg(text, err = false) { const m = $("#sigMsg"); m.textContent = text; m.className = "small" + (err ? " error" : ""); }

/* --- drawing pad with pen pressure --- */
const ink = () => $('input[name="ink"]:checked').value;
const BASE = 2.6;

function sizePad() {
  const r = pad.getBoundingClientRect();
  if (!r.width) return;
  const k = Math.max(2, window.devicePixelRatio || 1);
  pad.width = Math.round(r.width * k);
  pad.height = Math.round(r.height * k);
  ctx = pad.getContext("2d");
  ctx.setTransform(k, 0, 0, k, 0, 0);
  ctx.lineCap = "round"; ctx.lineJoin = "round";
  redraw();
}
window.addEventListener("resize", () => dlg.open && sigTab === "draw" && sizePad());

const mid = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
function seg(a, b, c) {
  const m1 = mid(a, b), m2 = mid(b, c);
  ctx.beginPath(); ctx.moveTo(m1.x, m1.y); ctx.quadraticCurveTo(b.x, b.y, m2.x, m2.y);
  ctx.lineWidth = b.w; ctx.stroke();
}
function line(a, b, w) { ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.lineWidth = w; ctx.stroke(); }
function dot(p) { ctx.beginPath(); ctx.arc(p.x, p.y, p.w / 2, 0, Math.PI * 2); ctx.fillStyle = ink(); ctx.fill(); }

function drawStroke(pts) {
  ctx.strokeStyle = ink();
  if (pts.length === 1) return dot(pts[0]);
  line(pts[0], mid(pts[0], pts[1]), pts[0].w);
  for (let i = 2; i < pts.length; i++) seg(pts[i - 2], pts[i - 1], pts[i]);
  const n = pts.length; line(mid(pts[n - 2], pts[n - 1]), pts[n - 1], pts[n - 1].w);
}
function redraw() {
  if (!ctx) return;
  ctx.clearRect(0, 0, pad.width, pad.height);
  strokes.forEach(drawStroke);
}

function pointOf(e, prev) {
  const r = pad.getBoundingClientRect();
  const p = e.pointerType === "pen" ? (e.pressure || 0.05) : 0.5;
  const target = BASE * (0.3 + 1.4 * p);
  const w = prev ? prev.w * 0.65 + target * 0.35 : target;
  return { x: e.clientX - r.left, y: e.clientY - r.top, w };
}

pad.addEventListener("pointerdown", e => {
  if (e.button !== 0 && e.pointerType === "mouse") return;
  pad.setPointerCapture(e.pointerId);
  cur = [pointOf(e)];
  strokes.push(cur);
  ctx.strokeStyle = ink();
  dot(cur[0]);
  e.preventDefault();
});
pad.addEventListener("pointermove", e => {
  if (!cur) return;
  const evs = e.getCoalescedEvents ? e.getCoalescedEvents() : [e];
  for (const ev of (evs.length ? evs : [e])) {
    const p = pointOf(ev, cur[cur.length - 1]);
    const last = cur[cur.length - 1];
    if (Math.hypot(p.x - last.x, p.y - last.y) < 0.6) continue;
    cur.push(p);
    ctx.strokeStyle = ink();
    const n = cur.length;
    if (n === 2) line(cur[0], mid(cur[0], cur[1]), cur[0].w);
    else seg(cur[n - 3], cur[n - 2], cur[n - 1]);
  }
});
const endStroke = () => {
  if (!cur) return;
  const n = cur.length;
  if (n >= 2) { ctx.strokeStyle = ink(); line(mid(cur[n - 2], cur[n - 1]), cur[n - 1], cur[n - 1].w); }
  cur = null;
};
pad.addEventListener("pointerup", endStroke);
pad.addEventListener("pointercancel", endStroke);
$("#padUndo").addEventListener("click", () => { strokes.pop(); redraw(); });
$("#padClear").addEventListener("click", () => { strokes = []; redraw(); });
$$('input[name="ink"]').forEach(r => r.addEventListener("change", redraw));

/* --- upload a signature image --- */
async function previewSignature(file) {
  uploadBlob = file;
  sigMsg("Removing background…");
  try {
    const r = await api("POST", "/api/signature?dry=1", file, true);
    const blob = await r.blob();
    $("#sigPreview").src = URL.createObjectURL(blob);
    $("#sigPreviewWrap").hidden = false;
    sigMsg("Preview with the background removed (checkerboard = transparent).");
  } catch (e) { uploadBlob = null; $("#sigPreviewWrap").hidden = true; sigMsg(e.message, true); }
}
$("#sigFile").addEventListener("change", e => e.target.files[0] && previewSignature(e.target.files[0]));
wireDrop($("#sigDrop"), files => files[0] && previewSignature(files[0]));

$("#sigSave").addEventListener("click", async () => {
  let blob;
  if (sigTab === "draw") {
    if (!strokes.length) return sigMsg("Draw your signature first.", true);
    blob = await new Promise(res => pad.toBlob(res, "image/png"));
  } else {
    if (!uploadBlob) return sigMsg("Choose an image first.", true);
    blob = uploadBlob;
  }
  try {
    applySignature(await api("POST", `/api/signature?form=${S.form}`, blob));
    dlg.close();
    toast("Signature saved — it will be reused on your next forms");
  } catch (e) { sigMsg(e.message, true); }
});
$("#sigDelete").addEventListener("click", async () => {
  try {
    applySignature(await api("DELETE", `/api/signature?form=${S.form}`));
    strokes = []; redraw();
    dlg.close();
    toast("Saved signature removed");
  } catch (e) { sigMsg(e.message, true); }
});

/* ======================================================================= step 2: receipts (claims only) */

function wireDrop(zone, onFiles) {
  zone.addEventListener("dragover", e => { e.preventDefault(); zone.classList.add("over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", e => {
    e.preventDefault(); zone.classList.remove("over");
    if (e.dataTransfer.files.length) onFiles([...e.dataTransfer.files]);
  });
}

async function uploadFiles(files) {
  const status = $("#uploading"), url = receiptsUrl(), missionId = S.missionId;
  for (const f of files) {
    status.hidden = false; status.textContent = `Adding ${f.name}…`;
    const fd = new FormData(); fd.append("file", f, f.name);
    try {
      const a = await api("POST", url, fd);
      if (S?.missionId === missionId && S.form === "claim") { S.attachments.push(a); renderReceipts(); }
    } catch (e) { toast(`${f.name}: ${e.message}`, true, 6000); }
  }
  status.hidden = true;
}

$("#fileInput").addEventListener("change", e => { uploadFiles([...e.target.files]); e.target.value = ""; });
$("#drop").addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#fileInput").click(); } });
wireDrop($("#drop"), uploadFiles);

document.addEventListener("paste", e => {
  if (S?.form !== "claim" || currentStep() !== 2 || dlg.open) return;
  const files = [...(e.clipboardData?.files || [])].filter(f => f.type.startsWith("image/") || f.type === "application/pdf");
  if (!files.length) return;
  e.preventDefault();
  const stamp = new Date().toTimeString().slice(0, 8).replaceAll(":", "");
  uploadFiles(files.map((f, i) => new File([f], `screenshot-${stamp}${i ? "-" + i : ""}.${f.type.split("/")[1] || "png"}`, { type: f.type })));
});

function renderReceipts() {
  const list = $("#receipts");
  list.innerHTML = "";
  $("#noReceipts").hidden = S.attachments.length > 0;
  S.attachments.forEach((a, i) => {
    const li = document.createElement("li");
    li.className = "receipt";
    li.innerHTML = `
      <div class="num">${i + 1}</div>
      <img class="thumb" alt="" loading="lazy">
      <div class="meta">
        <div class="fname"></div>
        <input class="caption" placeholder="Caption (optional), e.g. Train ticket Leipzig – Berlin" maxlength="200">
      </div>
      <div class="tools">
        <button title="Move up" data-act="up" ${i === 0 ? "disabled" : ""}>↑</button>
        <button title="Move down" data-act="down" ${i === S.attachments.length - 1 ? "disabled" : ""}>↓</button>
        <button title="Rotate 90° clockwise" data-act="rot">⟳</button>
        <button title="Remove" data-act="del" class="danger">✕</button>
      </div>`;
    $(".thumb", li).src = receiptsUrl(`/${a.id}/thumb?r=${a.rotation}`);
    $(".fname", li).textContent = `${a.name}${a.kind === "pdf" ? ` · PDF, ${a.pages} page${a.pages > 1 ? "s" : ""}` : " · image"}`;
    const cap = $(".caption", li);
    cap.value = a.caption || "";
    const url = receiptsUrl(`/${a.id}`);
    const saveCap = debounce(async text => {
      try { await api("PATCH", url, { caption: text }); }
      catch (e) { toast(e.message, true); }
    }, 400);
    cap.addEventListener("input", () => { a.caption = cap.value; saveCap(cap.value); });
    li.addEventListener("click", e => {
      const act = e.target.closest("button")?.dataset.act;
      if (act) receiptAction(act, i);
    });
    list.append(li);
  });
}

async function receiptAction(act, i) {
  const a = S.attachments[i];
  try {
    if (act === "del") {
      await api("DELETE", receiptsUrl(`/${a.id}`));
      S.attachments.splice(i, 1);
    } else if (act === "rot") {
      const r = await api("PATCH", receiptsUrl(`/${a.id}`), { rotation: (a.rotation + 90) % 360 });
      a.rotation = r.rotation;
    } else {
      const j = act === "up" ? i - 1 : i + 1;
      [S.attachments[i], S.attachments[j]] = [S.attachments[j], S.attachments[i]];
      await api("POST", receiptsUrl("/order"), { ids: S.attachments.map(x => x.id) });
    }
    renderReceipts();
  } catch (e) { toast(e.message, true); }
}

/* ======================================================================= step 3: build */

function refreshChecklist() {
  const v = collect();
  const items = [];
  const name = (v["Name, Vorname"] || "").trim(), dest = (v["Reiseziel"] || "").trim();
  items.push(name ? ["ok", `Form filled for ${name}${dest ? ` — trip to ${dest}` : ""}`] : ["warn", "Name is empty (step 1)"]);
  const dates = S.spanFields.map(k => (v[k] || "").trim()).filter(Boolean);
  items.push(dates.length
    ? ["ok", `Trip ${dates[0]}${dates.length > 1 ? ` – ${dates.at(-1)}` : ""}`]
    : ["warn", "No trip dates yet (step 1)"]);
  items.push(S.hasSignature ? ["ok", "Signed"] : ["warn", "Not signed yet — click the signature line in step 1"]);
  if (S.form === "claim") {
    const pages = S.attachments.reduce((n, a) => n + a.pages, 0);
    items.push(S.attachments.length
      ? ["ok", `${S.attachments.length} receipt${S.attachments.length > 1 ? "s" : ""} (${pages} page${pages > 1 ? "s" : ""}) appended after the form`]
      : ["warn", "No receipts added (step 2)"]);
  }
  const pd = v[S.placeDateField] || "";
  const place = pd.includes(",") ? pd.split(",")[0].trim() : "";  // "Leipzig, 15-12-2026", or just the date
  items.push(["ok", `Dated today: “${place ? place + ", " : ""}${new Date().toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" }).replaceAll(".", "-")}”`]);
  const ul = $("#checklist");
  ul.innerHTML = "";
  for (const [cls, text] of items) { const li = document.createElement("li"); li.className = cls; li.textContent = text; ul.append(li); }
}

$("#filename").addEventListener("input", () => (filenameEdited = true));

$("#buildBtn").addEventListener("click", async () => {
  const btn = $("#buildBtn"), msg = $("#buildMsg"), url = partUrl();
  btn.disabled = true; msg.className = ""; msg.textContent = "Creating PDF…";
  try {
    const r = await api("POST", `${url}/build`, { values: collect(), filename: $("#filename").value });
    msg.textContent = "";
    if (!S || url !== partUrl()) return;
    S.lastBuild = r;
    showResult(r);
    toast("PDF created");
  } catch (e) {
    msg.className = "error"; msg.textContent = e.message;
  } finally { btn.disabled = false; }
});
function showResult(r) {
  const info = [];
  if (r.pages) info.push(`${r.pages} page${r.pages > 1 ? "s" : ""}`);
  if (r.bytes) info.push(`${(r.bytes / 1024 / 1024).toFixed(r.bytes > 1e6 ? 1 : 2)} MB`);
  if (r.date) info.push(`dated “${r.date}”`);
  $("#resPath").textContent = r.path;
  $("#resInfo").textContent = info.join(" · ");
  $("#preview").src = partUrl(`/pdf?t=${Date.now()}`);
  $("#result").hidden = false;
  $('#steps button[data-step="3"]').classList.add("done");
}

$("#openFile").addEventListener("click", () => api("POST", partUrl("/open"), { what: "file" }).catch(e => toast(e.message, true)));
$("#openFolder").addEventListener("click", () => api("POST", partUrl("/open"), { what: "folder" }).catch(e => toast(e.message, true)));

/* ======================================================================= boot */

function renderAll() {
  renderSheet();
  if (S.form === "claim") renderReceipts();
  $("#filename").value = S.defaultFilename;
  $("#outDirHint").textContent = `A plain file name is saved in ${S.outputDir}/ — or type a full path.`;
  $("#result").hidden = true;
  $("#preview").removeAttribute("src");
  $("#buildMsg").textContent = "";
  $('#steps button[data-step="3"]').classList.remove("done");
  if (S.lastBuild) showResult(S.lastBuild);
  showLabel();
}

// the blank forms come first
api("GET", "/api/setup")
  .then(s => { if (!s.ready && location.hash !== "#/setup") history.replaceState(null, "", "#/setup"); })
  .catch(() => {})
  .finally(route);
