/* Invoice assistant front end. Plain JS, no build step. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const view = $("#view");
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v, cur) => (v == null ? "" : (cur ? cur + " " : "") + Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const SOURCE = { text: "the PDF text layer", ocr: "OCR (no text layer)", image: "the page image", mixed: "text layer and OCR", none: "nothing (no text found)" };
const LABELS = {
  supplier_name: "Supplier name", supplier_tax_id: "Supplier tax id (GSTIN / VAT)", invoice_number: "Invoice number",
  invoice_date: "Invoice date", due_date: "Due date", po_number: "PO number", currency: "Currency",
  line_items: "Line items", subtotal: "Subtotal", tax_lines: "Tax", total: "Total",
};
const CHECK_LABELS = {
  required_fields: "missing field", line_maths: "line maths", lines_sum: "lines do not add up", tax_maths: "tax maths",
  total_matches: "total does not add up", date_sanity: "dates", date_order_ambiguous: "day/month order", duplicate: "duplicate",
  tax_id_format: "tax id format", empty_fields: "empty fields", confidence: "low confidence", currency: "currency",
};
const HEAD_FIELDS = ["supplier_name", "supplier_tax_id", "invoice_number", "po_number", "invoice_date", "due_date", "currency"];

let INFO = null;
const who = $("#who");
who.value = localStorage.getItem("ia_who") || "";
who.addEventListener("input", () => localStorage.setItem("ia_who", who.value.trim()));
const engineChoice = () => localStorage.getItem("ia_engine") || (INFO && INFO.default_engine) || "offline";

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  let body = null;
  try { body = await r.json(); } catch (e) { body = null; }
  return { ok: r.ok, status: r.status, body };
}
const post = (path, data) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data || {}) });

function pill(status) {
  return `<span class="pill ${esc(status.split(" ")[0])}">${esc(status)}</span>`;
}
function setNav(name) {
  $$(".top nav a").forEach((a) => a.classList.toggle("on", a.dataset.nav === name));
}
function needName() {
  if (who.value.trim()) return true;
  who.focus();
  who.style.outline = "3px solid #3DDC97";
  setTimeout(() => (who.style.outline = ""), 1500);
  return false;
}

/* ------------------------------------------------------------------ list */

let listFilter = "All";

async function showList() {
  setNav("list");
  const [inv, samples] = await Promise.all([api("/api/invoices"), api("/api/samples")]);
  const rows = inv.body.invoices;
  const counts = inv.body.counts;
  const tabs = ["All", "New", "Read", "Needs review", "Approved", "Sent back"];
  const shown = listFilter === "All" ? rows : rows.filter((r) => r.status === listFilter);
  view.innerHTML = `
  <h1>Invoices</h1>
  <p class="sub">Add an invoice. The assistant reads it and fills the entry. Nothing is exported until a person approves it.</p>
  <section class="add">
    <div class="drop" id="drop">
      <h2>Add an invoice</h2>
      <p>Drop a PDF, PNG or JPG here, or choose a file.</p>
      <div class="row">
        <label class="btn" for="file">Choose file</label>
        <input id="file" type="file" accept=".pdf,.png,.jpg,.jpeg" hidden>
        <span class="engine">Reading engine
          <select id="engine"><option value="offline">Offline (no key)</option><option value="model">Language model</option></select></span>
      </div>
    </div>
    <div class="card samplepick">
      <h2>Or try a sample invoice</h2>
      <select id="sample">${samples.body.map((s) => `<option value="${esc(s.id)}">${esc(s.id)}: ${esc(s.tags.join(", "))}</option>`).join("")}</select>
      <div class="row"><button class="btn ghost" id="addsample">Add sample</button>
      <span class="engine" id="samplenote"></span></div>
    </div>
  </section>
  <div class="tabs">${tabs.map((t) => `<button class="tab ${t === listFilter ? "on" : ""}" data-t="${esc(t)}">${esc(t)}<b>${t === "All" ? rows.length : counts[t] || 0}</b></button>`).join("")}</div>
  <div class="card" style="padding:4px 8px">
  ${shown.length ? `<table class="list"><thead><tr><th>#</th><th>File</th><th>Supplier</th><th>Invoice no.</th><th class="num">Total</th><th>Status</th><th>Checks</th></tr></thead><tbody>
    ${shown.map((r) => `<tr class="click" data-id="${r.id}"><td>${r.id}</td><td>${esc(r.file_name)}</td><td>${esc(r.supplier_name || "")}</td>
      <td>${esc(r.invoice_number || "")}</td><td class="num">${esc(money(r.total, r.currency))}</td><td>${pill(r.status)}</td>
      <td>${r.status === "New" ? "" : r.flag_count ? `${r.flag_count} to look at` : "All passed"}</td></tr>`).join("")}
    </tbody></table>` : `<div class="empty">No invoices here yet.</div>`}
  </div>`;

  const eng = $("#engine");
  eng.value = engineChoice();
  eng.addEventListener("change", () => localStorage.setItem("ia_engine", eng.value));
  const note = () => { const s = samples.body.find((x) => x.id === $("#sample").value); $("#samplenote").textContent = s ? s.note : ""; };
  $("#sample").addEventListener("change", note); note();
  $("#addsample").addEventListener("click", async () => {
    const r = await post(`/api/samples/${$("#sample").value}?who=${encodeURIComponent(who.value || "Reviewer")}`);
    if (r.ok) location.hash = `#/invoice/${r.body.id}`;
  });
  const upload = async (file) => {
    const fd = new FormData();
    fd.append("file", file);
    const r = await api(`/api/invoices?who=${encodeURIComponent(who.value || "Reviewer")}`, { method: "POST", body: fd });
    if (r.ok) location.hash = `#/invoice/${r.body.id}`;
    else alert((r.body && r.body.detail) || "Upload failed.");
  };
  $("#file").addEventListener("change", (e) => e.target.files[0] && upload(e.target.files[0]));
  const drop = $("#drop");
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); e.dataTransfer.files[0] && upload(e.dataTransfer.files[0]); });
  $$(".tab").forEach((b) => b.addEventListener("click", () => { listFilter = b.dataset.t; showList(); }));
  $$("tr.click").forEach((tr) => tr.addEventListener("click", () => (location.hash = `#/invoice/${tr.dataset.id}`)));
}

/* ------------------------------------------------------------------ review */

let R = null; // current review state

async function showInvoice(id) {
  setNav("list");
  let r = await api(`/api/invoices/${id}`);
  if (!r.ok) { view.innerHTML = `<div class="empty">Invoice not found. <a href="#/">Back to the list</a></div>`; return; }
  let inv = r.body;
  renderShell(inv);
  if (inv.status === "New") {
    $("#formside").innerHTML = `<div class="card reading"><span class="spin"></span> Reading the invoice with the ${esc(engineChoice())} engine…</div>`;
    const t0 = performance.now();
    const rr = await post(`/api/invoices/${id}/read?engine=${encodeURIComponent(engineChoice())}`);
    const wait = 900 - (performance.now() - t0);
    if (wait > 0) await new Promise((ok) => setTimeout(ok, wait));
    if (!rr.ok) {
      $("#formside").innerHTML = `<div class="ack"><b>Reading failed.</b><br>${esc(rr.body && rr.body.detail)}<br><br>
        <a class="btn ghost small" href="#/">Back to the list</a></div>`;
      return;
    }
    inv = rr.body;
    renderShell(inv);
    renderForm(inv, true);
  } else {
    renderForm(inv, false);
  }
}

function renderShell(inv) {
  const pages = Array.from({ length: inv.pages || 1 }, (_, i) => i + 1);
  const rd = inv.read || {};
  const meta = rd.engine ? `Read by the ${esc(rd.engine)} engine from ${esc(SOURCE[rd.source] || rd.source)} in ${Number(rd.seconds).toFixed(2)} s` : "Not read yet";
  view.innerHTML = `
  <div class="rhead">
    <a class="btn ghost small" href="#/">← Invoices</a>
    <h1 title="${esc(inv.file_name)}">${esc(inv.file_name)}</h1>
    <span id="statuspill">${pill(inv.status)}</span>
    <span class="meta">${meta}</span>
  </div>
  <div class="review">
    <div class="pagebox" id="pagebox">
      <div class="pgnav">${pages.map((p) => `<button class="btn ghost small pg" data-p="${p}">Page ${p}</button>`).join("")}
        <span class="meta">Invoice #${inv.id}</span></div>
      ${pages.map((p) => `<img id="pg${p}" src="/api/invoices/${inv.id}/page/${p}.png" alt="Invoice page ${p}">`).join("")}
    </div>
    <div id="formside"></div>
  </div>
  <div class="actions" id="actions" hidden></div>`;
  $$(".pg").forEach((b) => b.addEventListener("click", () => { const img = $("#pg" + b.dataset.p); $("#pagebox").scrollTo({ top: img.offsetTop - 44, behavior: "smooth" }); }));
}

function numStr(v) { return v == null ? "" : String(v); }
function amt(v) { return v == null ? "" : Number(v).toFixed(2); }

function renderForm(inv, animate) {
  const locked = inv.status === "Approved" || inv.status === "Sent back";
  const e = JSON.parse(JSON.stringify(inv.entry || {}));
  e.line_items = e.line_items || [];
  e.tax_lines = e.tax_lines || [];
  R = { inv, entry: e, confirmed: new Set(), checks: inv.checks, locked, timer: null };
  const rd = inv.read || {};
  const ev = rd.evidence || {};
  const dis = locked ? "disabled" : "";
  const field = (f, type = "text") => `
    <div class="f" data-f="${f}">
      <label for="in_${f}">${esc(LABELS[f])}</label>
      <input id="in_${f}" data-k="${f}" type="${type}" value="${esc(["subtotal", "total"].includes(f) ? money(e[f]).replace(/,/g, "") : e[f] ?? "")}" ${dis}
        autocomplete="off" ${f.endsWith("_date") ? 'placeholder="YYYY-MM-DD"' : ""}>
      <div class="slot"></div>
      ${ev[f] ? `<div class="from" title="${esc(ev[f])}">Read from: ${esc(ev[f])}</div>` : ""}
    </div>`;
  $("#formside").innerHTML = `
    <div id="banner"></div>
    <div class="card checks" id="checks"></div>
    <div class="card form ${animate ? "fill" : ""}">
      <h2>Accounts entry</h2>
      <div class="grid">${HEAD_FIELDS.map((f) => field(f)).join("")}</div>
      <div class="sect" data-f="line_items"><h2>Line items</h2><div class="slot"></div><div id="items"></div></div>
      <div class="sect" data-f="tax_lines"><h2>Tax</h2><div class="slot"></div><div id="taxes"></div></div>
      <div class="totals">${field("subtotal", "text")}${field("total", "text")}</div>
      ${(rd.notes || []).length ? `<p class="meta" style="margin-top:14px">Notes: ${esc(rd.notes.join(" "))}</p>` : ""}
    </div>
    <div class="card audit" id="audit"></div>`;
  renderItems();
  renderTaxes();
  $$("#formside .f input").forEach((inp) => inp.addEventListener("input", () => {
    const k = inp.dataset.k;
    R.entry[k] = ["subtotal", "total"].includes(k) ? numOrNull(inp.value) : inp.value.trim() || null;
    recheckSoon();
  }));
  renderChecks(R.checks);
  renderAudit(inv.audit || []);
  renderActions();
  if (locked) renderDone(inv);
}

function numOrNull(s) {
  const t = String(s).replace(/,/g, "").trim();
  if (!t) return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : null;
}

function renderItems() {
  const dis = R.locked ? "disabled" : "";
  $("#items").innerHTML = `<table class="items"><thead><tr><th style="width:38%">Description</th><th>HSN/SAC/code</th><th>Qty</th><th>Rate</th><th>Amount</th><th class="x"></th></tr></thead><tbody>
    ${R.entry.line_items.map((li, i) => `<tr>
      <td><input data-i="${i}" data-k="description" value="${esc(li.description ?? "")}" ${dis}></td>
      <td><input data-i="${i}" data-k="code" value="${esc(li.code ?? "")}" ${dis}></td>
      <td><input data-i="${i}" data-k="quantity" value="${esc(numStr(li.quantity))}" ${dis}></td>
      <td><input data-i="${i}" data-k="rate" value="${esc(amt(li.rate))}" ${dis}></td>
      <td><input data-i="${i}" data-k="amount" value="${esc(amt(li.amount))}" ${dis}></td>
      <td class="x">${R.locked ? "" : `<button class="rm" data-rm="${i}" title="Remove line" aria-label="Remove line">×</button>`}</td></tr>`).join("")}
    </tbody></table>
    ${R.locked ? "" : `<button class="btn ghost small" id="addline" style="margin-top:8px">+ Add line</button>`}`;
  $$("#items input").forEach((inp) => inp.addEventListener("input", () => {
    const li = R.entry.line_items[+inp.dataset.i], k = inp.dataset.k;
    li[k] = ["quantity", "rate", "amount"].includes(k) ? numOrNull(inp.value) : inp.value.trim() || null;
    recheckSoon();
  }));
  $$("#items .rm").forEach((b) => b.addEventListener("click", () => { R.entry.line_items.splice(+b.dataset.rm, 1); renderItems(); recheckSoon(); }));
  const add = $("#addline");
  if (add) add.addEventListener("click", () => { R.entry.line_items.push({ description: null, code: null, quantity: null, rate: null, amount: null }); renderItems(); recheckSoon(); });
}

function renderTaxes() {
  const dis = R.locked ? "disabled" : "";
  $("#taxes").innerHTML = `<table class="items"><thead><tr><th>Type (CGST, SGST, IGST, VAT…)</th><th>Rate %</th><th>Amount</th><th class="x"></th></tr></thead><tbody>
    ${R.entry.tax_lines.map((t, i) => `<tr>
      <td><input data-i="${i}" data-k="type" value="${esc(t.type ?? "")}" ${dis}></td>
      <td><input data-i="${i}" data-k="rate" value="${esc(numStr(t.rate))}" ${dis}></td>
      <td><input data-i="${i}" data-k="amount" value="${esc(amt(t.amount))}" ${dis}></td>
      <td class="x">${R.locked ? "" : `<button class="rm" data-rm="${i}" title="Remove tax line" aria-label="Remove tax line">×</button>`}</td></tr>`).join("")}
    </tbody></table>
    ${R.locked ? "" : `<button class="btn ghost small" id="addtax" style="margin-top:8px">+ Add tax line</button>`}`;
  $$("#taxes input").forEach((inp) => inp.addEventListener("input", () => {
    const t = R.entry.tax_lines[+inp.dataset.i], k = inp.dataset.k;
    t[k] = k === "type" ? inp.value.trim() || null : numOrNull(inp.value);
    recheckSoon();
  }));
  $$("#taxes .rm").forEach((b) => b.addEventListener("click", () => { R.entry.tax_lines.splice(+b.dataset.rm, 1); renderTaxes(); recheckSoon(); }));
  const add = $("#addtax");
  if (add) add.addEventListener("click", () => { R.entry.tax_lines.push({ type: null, rate: null, amount: null }); renderTaxes(); recheckSoon(); });
}

function payloadEntry() {
  return { ...R.entry, _confirmed: [...R.confirmed] };
}

function recheckSoon() {
  clearTimeout(R.timer);
  R.timer = setTimeout(async () => {
    const r = await post(`/api/invoices/${R.inv.id}/check`, { entry: payloadEntry() });
    if (r.ok) { R.checks = r.body; renderChecks(r.body); $("#ackbox") && ($("#ackbox").innerHTML = ""); }
  }, 300);
}

function renderChecks(ck) {
  if (!ck) { $("#checks").innerHTML = ""; return; }
  const list = ck.checks.filter((c) => c.status !== "skip");
  const open = list.filter((c) => c.status === "warn" || c.status === "fail");
  const passed = list.filter((c) => c.status === "pass");
  const order = { fail: 0, warn: 1, pass: 2 };
  const word = { fail: "Problem", warn: "Check", pass: "Passed" };
  $("#checks").innerHTML = `
    <div class="checksum"><span class="big">${passed.length}</span><span>checks passed</span>
      <span class="big" style="margin-left:12px">${open.length}</span><span>${open.length === 1 ? "needs" : "need"} a look</span></div>
    <ul>${open.sort((a, b) => order[a.status] - order[b.status]).map((c) => `<li><span class="tag ${c.status}">${word[c.status]}</span>
      <span><b>${esc(c.label)}.</b> ${esc(c.message)}</span></li>`).join("")}</ul>
    ${passed.length ? `<div class="passline"><span class="tag pass">Passed</span>${esc(passed.map((c) => c.label).join(" · "))}</div>` : ""}`;
  // field flags
  $$("#formside [data-f]").forEach((w) => {
    const f = w.dataset.f;
    const msgs = (ck.flags || {})[f] || [];
    const low = msgs.some((m) => m.id === "confidence");
    const other = msgs.filter((m) => m.id !== "confidence");
    w.classList.toggle("flag", other.length > 0);
    w.classList.toggle("low", low && !other.length);
    const slot = $(".slot", w);
    const lines = [];
    other.forEach((m) => lines.push(`<div class="why"><span>${esc(m.message)}</span></div>`));
    if (low) lines.push(`<div class="why"><span>Low confidence. Compare with the page.</span></div>`);
    const confirmable = msgs.length && msgs.every((m) => ["confidence", "date_order_ambiguous", "empty_fields"].includes(m.id));
    if (confirmable && !R.locked) {
      lines.push(`<div class="confirmrow"><button class="lk" data-confirm="${f}">I checked this, it is right</button></div>`);
    }
    slot.innerHTML = lines.join("");
  });
  $$("[data-confirm]").forEach((b) => b.addEventListener("click", () => { R.confirmed.add(b.dataset.confirm); recheckSoon(); }));
  renderActions();
}

function renderActions() {
  const bar = $("#actions");
  if (!bar || !R) return;
  if (R.locked) { bar.hidden = true; return; }
  bar.hidden = false;
  const open = R.checks ? R.checks.checks.filter((c) => c.status === "warn" || c.status === "fail").length : 0;
  bar.innerHTML = `<div class="state">${open ? `<b>${open}</b> ${open === 1 ? "check needs" : "checks need"} a look before you approve.` : "All checks passed. Review the entry, then approve."}</div>
    <button class="btn ghost" id="sendback">Send back</button>
    <button class="btn big" id="approve">Approve</button>`;
  $("#approve").addEventListener("click", () => approve(false));
  $("#sendback").addEventListener("click", sendBackPanel);
}

async function approve(ack) {
  if (!needName()) { banner(`<div class="ack"><b>Type your name</b> in the box at the top before you approve. It goes into the audit log.</div>`); return; }
  const r = await post(`/api/invoices/${R.inv.id}/approve`, { entry: payloadEntry(), who: who.value.trim(), acknowledge_flags: ack });
  if (r.status === 409 && r.body && r.body.needs_ack) {
    banner(`<div class="ack" id="ackbox"><b>${r.body.open_flags.length} ${r.body.open_flags.length === 1 ? "check is" : "checks are"} still open:</b>
      <ul>${r.body.open_flags.map((c) => `<li><b>${esc(c.label)}.</b> ${esc(c.message)}</li>`).join("")}</ul>
      <div class="row"><button class="btn" id="ackyes">Approve anyway</button><button class="btn ghost" id="ackno">Keep editing</button></div></div>`);
    $("#ackyes").addEventListener("click", () => approve(true));
    $("#ackno").addEventListener("click", () => banner(""));
    return;
  }
  if (!r.ok) { banner(`<div class="ack">${esc((r.body && r.body.detail) || "Could not approve.")}</div>`); return; }
  const fresh = await api(`/api/invoices/${R.inv.id}`);
  renderShell(fresh.body);
  renderForm(fresh.body, false);
  renderDone(fresh.body, r.body);
}

function banner(html) { $("#banner").innerHTML = html; if (html) $("#banner").scrollIntoView({ behavior: "smooth", block: "nearest" }); }

function renderDone(inv, res) {
  const a = (inv.audit || []).filter((x) => x.action === "approved" || x.action === "sent back").pop();
  if (inv.status === "Approved") {
    const ch = a && a.detail ? Object.keys(a.detail.changed_by_hand || {}) : [];
    const ex = res ? res.export : null;
    banner(`<div class="done"><b>Approved by ${esc(inv.decided_by)}</b> at ${esc((inv.decided_at || "").replace("T", " "))}.
      ${ch.length ? `Changed by hand: ${esc(ch.map((f) => LABELS[f].toLowerCase()).join(", "))}.` : "No fields changed by hand."}
      ${a && a.detail && (a.detail.open_flags_acknowledged || []).length ? `Approved with open checks: ${esc(a.detail.open_flags_acknowledged.map((f) => CHECK_LABELS[f] || f).join(", "))}.` : ""}<br>
      ${ex ? `Exported to the data folder: <code>${esc(ex.csv_display)}</code> now holds ${ex.entries} approved ${ex.entries === 1 ? "entry" : "entries"} (${ex.csv_rows} CSV rows).`
        : `In the export: <a href="/api/export.csv">approved_entries.csv</a> and <a href="/api/export.json">.json</a>.`}</div>`);
  } else if (inv.status === "Sent back") {
    banner(`<div class="ack"><b>Sent back by ${esc(inv.decided_by)}</b> at ${esc((inv.decided_at || "").replace("T", " "))}. Note: ${esc(inv.note || "")}<br>Not exported.</div>`);
  }
}

function sendBackPanel() {
  if (!needName()) { banner(`<div class="ack"><b>Type your name</b> in the box at the top first.</div>`); return; }
  banner(`<div class="ack"><b>Send back</b>: say what is wrong. The entry will not be exported.
    <textarea id="sbnote" rows="2" style="width:100%;margin:8px 0;padding:8px;border:1.5px solid #14213D;border-radius:6px"></textarea>
    <div class="row"><button class="btn" id="sbyes">Send back</button><button class="btn ghost" id="sbno">Cancel</button></div></div>`);
  $("#sbno").addEventListener("click", () => banner(""));
  $("#sbyes").addEventListener("click", async () => {
    const r = await post(`/api/invoices/${R.inv.id}/send-back`, { who: who.value.trim(), note: $("#sbnote").value });
    if (r.ok) { const fresh = await api(`/api/invoices/${R.inv.id}`); renderShell(fresh.body); renderForm(fresh.body, false); }
  });
}

function renderAudit(items) {
  const el = $("#audit");
  if (!items.length) { el.innerHTML = ""; return; }
  const line = (a) => {
    const d = a.detail || {};
    let extra = "";
    if (a.action === "read") extra = `engine ${d.engine}, ${d.status}`;
    if (a.action === "approved") {
      const ch = Object.keys(d.changed_by_hand || {});
      extra = ch.length ? `changed by hand: ${ch.join(", ")}` : "no changes by hand";
      if ((d.open_flags_acknowledged || []).length) extra += `; approved with open checks: ${d.open_flags_acknowledged.join(", ")}`;
    }
    if (a.action === "sent back") extra = d.note || "";
    if (a.action === "added") extra = d.file || "";
    return `<li>${esc(a.at.replace("T", " "))} · <b>${esc(a.who)}</b> · ${esc(a.action)}${extra ? ` · ${esc(extra)}` : ""}</li>`;
  };
  el.innerHTML = `<h2>Audit log</h2><ul style="margin:0;padding-left:18px">${items.map(line).join("")}</ul>`;
}

/* ------------------------------------------------------------------ batch */

async function showBatch() {
  setNav("batch");
  const samples = await api("/api/samples");
  view.innerHTML = `
    <h1>Batch test on the sample invoices</h1>
    <p class="sub">Runs the reading engine and the checks on all ${samples.body.length} invented sample invoices and compares every field with the known right answer.</p>
    <div class="row"><button class="btn big" id="run">Run all ${samples.body.length} samples</button>
      <span class="engine">Engine <select id="beng"><option value="offline">Offline (no key)</option><option value="model">Language model</option></select></span>
      <button class="btn ghost" id="saved">Show the last saved run</button>
      <span id="runstate" class="meta"></span></div>
    <div id="result"></div>`;
  $("#beng").value = engineChoice();
  $("#run").addEventListener("click", async () => {
    $("#run").disabled = true;
    $("#runstate").innerHTML = `<span class="spin"></span> Running…`;
    const r = await post(`/api/evaluate?engine=${encodeURIComponent($("#beng").value)}`);
    $("#run").disabled = false;
    if (!r.ok) { $("#runstate").textContent = (r.body && r.body.detail) || "Failed."; return; }
    $("#runstate").textContent = `Ran ${r.body.summary.invoices} invoices in ${r.body.summary.seconds_total} s with the ${r.body.summary.engine_detail} engine.`;
    renderBatch(r.body);
  });
  $("#saved").addEventListener("click", async () => {
    const r = await api(`/api/reports/latest?engine=${encodeURIComponent($("#beng").value)}`);
    if (!r.ok) { $("#runstate").textContent = (r.body && r.body.detail) || "No saved run."; return; }
    const s = r.body.summary;
    $("#runstate").textContent = `Saved run from ${s.run_at.replace("T", " ").replace("+00:00", " UTC").replace("+05:30", " IST")}: ${s.invoices} invoices, ${s.engine_detail} engine.`;
    renderBatch(r.body);
  });
}

function renderBatch(rep) {
  const s = rep.summary;
  const out = s.invoices;
  $("#result").innerHTML = `
    <div class="stats">
      <div class="stat"><div class="n">${s.all_fields_right}<small>/${out}</small></div><div class="l">invoices with every field right</div></div>
      <div class="stat"><div class="n">${s.flagged}<small>/${out}</small></div><div class="l">flagged for a person to look at</div></div>
      <div class="stat dark"><div class="n">${s.wrong_and_not_flagged}</div><div class="l">wrong and NOT flagged</div></div>
      <div class="stat"><div class="n">${s.known_problems_caught}<small>/${s.known_problems}</small></div><div class="l">planted problems caught</div></div>
    </div>
    <p class="meta">${s.engine === "offline" ? "These rules were written while looking at these same sample layouts, so this is a best case. Invoices from other suppliers will do worse."
      : "The model was not tuned on these samples. 17 invented invoices is a small test, and answers can change between runs."}</p>
    <p class="meta">Fields right: ${s.fields_right} of ${s.fields_total}. Seconds per invoice: ${s.seconds_per_invoice}.${s.cost_usd ? ` Cost: $${s.cost_usd.toFixed(4)} for the run, $${(s.cost_usd / s.invoices).toFixed(5)} per invoice.` : ""} OCR installed: ${s.ocr_available ? "yes" : "no"}.</p>
    <div class="card" style="padding:4px 8px"><table class="res"><thead><tr><th>Invoice</th><th>What is hard</th><th>Fields right</th><th>Flags raised</th><th>Result</th></tr></thead><tbody>
    ${rep.invoices.map((r, i) => `<tr class="rowin" style="animation-delay:${i * 90}ms"><td><b>${esc(r.id)}</b></td><td>${esc(r.tags.join(", "))}</td>
      <td>${r.fields_right}/${r.fields_total}</td><td>${r.flags.length ? esc(r.flags.map((f) => CHECK_LABELS[f] || f).join(", ")) : "none"}</td>
      <td><span class="tag ${r.pass ? "pass" : "fail"}">${r.pass ? "Pass" : "Fail"}</span> ${esc(r.outcome)}
      ${r.reasons.length ? `<div class="why2">${r.reasons.slice(0, 3).map(esc).join("<br>")}${r.reasons.length > 3 ? `<br>and ${r.reasons.length - 3} more` : ""}</div>` : ""}</td></tr>`).join("")}
    </tbody></table></div>`;
}

/* ------------------------------------------------------------------ router + demo pointer */

async function route() {
  if (!INFO) INFO = (await api("/api/info")).body;
  const h = location.hash || "#/";
  const m = h.match(/^#\/invoice\/(\d+)/);
  window.scrollTo(0, 0);
  if (m) return showInvoice(m[1]);
  if (h.startsWith("#/batch")) return showBatch();
  return showList();
}
window.addEventListener("hashchange", route);
route();

if (new URLSearchParams(location.search).has("demo")) {
  document.body.classList.add("demo");
  const p = $("#pointer");
  document.addEventListener("mousemove", (e) => { p.style.transform = `translate(${e.clientX}px, ${e.clientY}px)`; });
  document.addEventListener("mousedown", (e) => {
    const d = document.createElement("div");
    d.className = "ripple"; d.style.left = e.clientX + "px"; d.style.top = e.clientY + "px";
    document.body.appendChild(d); setTimeout(() => d.remove(), 600);
  });
}
