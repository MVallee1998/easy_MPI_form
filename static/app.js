"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const HDR = { "X-Requested-With": "easy-mpi-form" };

let S = null;               // server state
let filenameEdited = false;

async function api(method, url, body, raw = false) {
  const opts = { method, headers: { ...HDR, ...(S?.claimId ? { "X-Claim": S.claimId } : {}) } };
  if (body instanceof FormData || body instanceof Blob) opts.body = body;
  else if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const r = await fetch(url, opts);
  if (raw) { if (!r.ok) throw new Error(await errText(r)); return r; }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `${r.status} ${r.statusText}`);
  return data;
}
async function errText(r) { try { return (await r.json()).error; } catch { return `${r.status} ${r.statusText}`; } }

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

/* ======================================================================= steps */

function show(step) {
  $$(".panel").forEach(p => (p.hidden = p.id !== `step${step}`));
  $$("#steps button").forEach(b => b.classList.toggle("active", b.dataset.step == step));
  if (step == 3) refreshChecklist();
  window.scrollTo({ top: 0 });
}
$$("#steps button").forEach(b => b.addEventListener("click", () => show(b.dataset.step)));
$$("[data-goto]").forEach(b => b.addEventListener("click", () => show(b.dataset.goto)));
const currentStep = () => +($(".panel:not([hidden])")?.id.slice(-1) || 1);

/* ======================================================================= step 1: form */

function pct(v) { return `${v}%`; }

function renderSheet() {
  const sheet = $("#sheet");
  sheet.style.backgroundImage = "url(/api/form.png)";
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

const queueDraft = debounce(async (claimId, values) => {
  try {
    const r = await api("POST", `/api/draft?claim=${claimId}`, { values });
    if (claimId !== S.claimId) return;
    S.defaultFilename = r.defaultFilename;
    if (!filenameEdited) $("#filename").value = S.defaultFilename;
  } catch (e) { toast("Could not save draft: " + e.message, true); }
}, 500);
const saveDraft = () => { showClaimLabel(); queueDraft(S.claimId, collect()); };

function showClaimLabel() {
  const dest = ($(`#sheet .f[data-name="Reiseziel"]`)?.value || "").trim();
  $("#claimLabel").textContent = dest ? `· ${dest}` : "· new claim";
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

function load(state) {
  S = state;
  filenameEdited = false;
  renderAll();
  show(1);
}

$("#newClaim").addEventListener("click", async () => {
  try {
    await queueDraft.flush();
    load(await api("POST", "/api/claims/new"));
    toast("New claim started. Earlier claims are under History.");
  } catch (e) { toast(e.message, true); }
});

/* ======================================================================= history */

const hist = $("#histDialog");
$("#historyBtn").addEventListener("click", async () => {
  try {
    await queueDraft.flush();
    await renderClaims();
    hist.showModal();
  } catch (e) { toast(e.message, true); }
});
$("#histClose").addEventListener("click", () => hist.close());

async function renderClaims() {
  const { claims } = await api("GET", "/api/claims");
  const list = $("#claimList");
  list.innerHTML = "";
  $("#noClaims").hidden = claims.length > 0;
  for (const c of claims) {
    const li = document.createElement("li");
    li.className = "claim" + (c.active ? " active" : "");
    li.innerHTML = `
      <div class="meta">
        <div class="title"><b></b>${c.active ? '<span class="badge">open now</span>' : ""}</div>
        <div class="purpose muted small"></div>
        <div class="facts muted small"></div>
      </div>
      <div class="tools">
        ${c.active ? "" : '<button class="primary" data-act="open">Edit</button>'}
        ${c.pdf ? '<button data-act="pdf" title="Open its PDF">PDF</button>' : ""}
        <button class="danger" data-act="del" title="Delete this claim">✕</button>
      </div>`;
    $(".title b", li).textContent = c.destination || "(no destination)";
    $(".purpose", li).textContent = c.purpose;
    const facts = [];
    if (c.dates) facts.push(`Trip ${c.dates}`);
    facts.push(`${c.receipts} receipt${c.receipts === 1 ? "" : "s"}`);
    facts.push(c.pdf
      ? `PDF created ${fmtDate(c.pdf.built)}${c.pdf.changedSince ? ", changed since" : ""}`
      : `draft, last edited ${fmtDate(c.edited)}`);
    $(".facts", li).textContent = facts.join(" · ");
    li.addEventListener("click", e => {
      const act = e.target.closest("button")?.dataset.act;
      if (act) claimAction(act, c);
    });
    list.append(li);
  }
}

async function claimAction(act, c) {
  const name = c.destination || "(no destination)";
  try {
    if (act === "open") {
      load(await api("POST", `/api/claims/${c.id}/open`));
      hist.close();
      toast(`Editing: ${name}`);
    } else if (act === "pdf") {
      await api("POST", `/api/open?claim=${c.id}`, { what: "file" });
    } else if (act === "del") {
      const keep = c.pdf ? `\nThe PDF ${c.pdf.name} in the output folder is kept.` : "";
      if (!confirm(`Delete the claim “${name}”?\n\nIts form values and receipts are removed from History.${keep}`)) return;
      await api("DELETE", `/api/claims/${c.id}`);
      if (c.active) load(await api("GET", "/api/state"));
      await renderClaims();
      toast(`Deleted: ${name}`);
    }
  } catch (e) { toast(e.message, true); }
}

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
    applySignature(await api("POST", "/api/signature/scale", { scale }), false);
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
    applySignature(await api("POST", "/api/signature", blob));
    dlg.close();
    toast("Signature saved — it will be reused for future claims");
  } catch (e) { sigMsg(e.message, true); }
});
$("#sigDelete").addEventListener("click", async () => {
  try {
    applySignature(await api("DELETE", "/api/signature"));
    strokes = []; redraw();
    dlg.close();
    toast("Saved signature removed");
  } catch (e) { sigMsg(e.message, true); }
});

/* ======================================================================= step 2: receipts */

function wireDrop(zone, onFiles) {
  zone.addEventListener("dragover", e => { e.preventDefault(); zone.classList.add("over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", e => {
    e.preventDefault(); zone.classList.remove("over");
    if (e.dataTransfer.files.length) onFiles([...e.dataTransfer.files]);
  });
}

async function uploadFiles(files) {
  const status = $("#uploading"), claimId = S.claimId;
  for (const f of files) {
    status.hidden = false; status.textContent = `Adding ${f.name}…`;
    const fd = new FormData(); fd.append("file", f, f.name);
    try {
      const a = await api("POST", `/api/attachments?claim=${claimId}`, fd);
      if (claimId === S.claimId) { S.attachments.push(a); renderReceipts(); }
    } catch (e) { toast(`${f.name}: ${e.message}`, true, 6000); }
  }
  status.hidden = true;
}

$("#fileInput").addEventListener("change", e => { uploadFiles([...e.target.files]); e.target.value = ""; });
$("#drop").addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#fileInput").click(); } });
wireDrop($("#drop"), uploadFiles);

document.addEventListener("paste", e => {
  if (currentStep() !== 2 || dlg.open) return;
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
    $(".thumb", li).src = `/api/attachments/${a.id}/thumb?claim=${S.claimId}&r=${a.rotation}`;
    $(".fname", li).textContent = `${a.name}${a.kind === "pdf" ? ` · PDF, ${a.pages} page${a.pages > 1 ? "s" : ""}` : " · image"}`;
    const cap = $(".caption", li);
    cap.value = a.caption || "";
    const claimId = S.claimId;
    const saveCap = debounce(async text => {
      try { await api("PATCH", `/api/attachments/${a.id}?claim=${claimId}`, { caption: text }); }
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
      await api("DELETE", `/api/attachments/${a.id}`);
      S.attachments.splice(i, 1);
    } else if (act === "rot") {
      const r = await api("PATCH", `/api/attachments/${a.id}`, { rotation: (a.rotation + 90) % 360 });
      a.rotation = r.rotation;
    } else {
      const j = act === "up" ? i - 1 : i + 1;
      [S.attachments[i], S.attachments[j]] = [S.attachments[j], S.attachments[i]];
      await api("POST", "/api/attachments/order", { ids: S.attachments.map(x => x.id) });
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
  items.push(S.hasSignature ? ["ok", "Signed"] : ["warn", "Not signed yet — click the signature line in step 1"]);
  const pages = S.attachments.reduce((n, a) => n + a.pages, 0);
  items.push(S.attachments.length
    ? ["ok", `${S.attachments.length} receipt${S.attachments.length > 1 ? "s" : ""} (${pages} page${pages > 1 ? "s" : ""}) appended after the form`]
    : ["warn", "No receipts added (step 2)"]);
  const place = (v[S.placeDateField] || "").split(",")[0].trim();
  items.push(["ok", `Dated today: “${place ? place + ", " : ""}${new Date().toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" }).replaceAll(".", "-")}”`]);
  const ul = $("#checklist");
  ul.innerHTML = "";
  for (const [cls, text] of items) { const li = document.createElement("li"); li.className = cls; li.textContent = text; ul.append(li); }
}

$("#filename").addEventListener("input", () => (filenameEdited = true));

$("#buildBtn").addEventListener("click", async () => {
  const btn = $("#buildBtn"), msg = $("#buildMsg");
  btn.disabled = true; msg.className = ""; msg.textContent = "Creating PDF…";
  try {
    const r = await api("POST", "/api/build", { values: collect(), filename: $("#filename").value });
    msg.textContent = "";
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
  $("#preview").src = `/api/output.pdf?claim=${S.claimId}&t=${Date.now()}`;
  $("#result").hidden = false;
  $('#steps button[data-step="3"]').classList.add("done");
}

$("#openFile").addEventListener("click", () => api("POST", "/api/open", { what: "file" }).catch(e => toast(e.message, true)));
$("#openFolder").addEventListener("click", () => api("POST", "/api/open", { what: "folder" }).catch(e => toast(e.message, true)));

/* ======================================================================= boot */

function renderAll() {
  renderSheet();
  renderReceipts();
  $("#filename").value = S.defaultFilename;
  $("#outDirHint").textContent = `A plain file name is saved in ${S.outputDir}/ — or type a full path.`;
  $("#result").hidden = true;
  $("#buildMsg").textContent = "";
  $('#steps button[data-step="3"]').classList.remove("done");
  if (S.lastBuild) showResult(S.lastBuild);
  showClaimLabel();
}

(async () => {
  try {
    S = await api("GET", "/api/state");
    renderAll();
  } catch (e) { toast("Could not load: " + e.message, true, 10000); }
})();
