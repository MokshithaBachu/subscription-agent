"use strict";
const $ = s => document.querySelector(s);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (c, n) => `${esc(c)} ${Number(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
let token = sessionStorage.getItem("token");
const S = { view: "upload", preview: null, analysis: null, charts: [] };
const SUBCOLS = [["service_name", "Service"], ["category", "Category"], ["plan_name", "Plan"], ["amount", "Amount"], ["currency", "Currency"],
  ["billing_cycle", "Billing"], ["next_renewal_date", "Renewal (YYYY-MM-DD)"], ["purpose", "Purpose"], ["usage_frequency", "Usage"],
  ["usage_units", "Usage unit"], ["usage_period", "Usage period"]];
const USAGECOLS = [["service_name", "Service"], ["metric_name", "Metric"], ["metric_value", "Value"], ["metric_unit", "Unit"], ["period_start", "Period start"], ["period_end", "Period end"]];
const CYCLES = ["monthly", "quarterly", "half_yearly", "yearly", "weekly"];
const TYPE_TAG = { keep: "ok", review: "warn", downgrade: "info", consider_cancelling: "bad" };

function toast(msg, bad) {
  const t = $("#toast"); t.textContent = msg; t.style.display = "block"; t.style.background = bad ? "var(--bad)" : "";
  t.style.color = bad ? "#fff" : ""; clearTimeout(toast.t); toast.t = setTimeout(() => t.style.display = "none", 5000);
}
async function api(path, opt = {}) {
  const headers = { ...(opt.headers || {}) };
  if (token) headers.Authorization = "Bearer " + token;
  if (opt.json !== undefined) { headers["Content-Type"] = "application/json"; opt = { ...opt, body: JSON.stringify(opt.json) }; }
  const r = await fetch("/api" + path, { ...opt, headers });
  if (r.status === 401 && token) { logout(); throw new Error("Your session ended. Sign in again."); }
  if (r.status === 204) return null;
  const data = (r.headers.get("content-type") || "").includes("json") ? await r.json() : await r.text();
  if (!r.ok) {
    const d = data && data.detail;
    const m = typeof d === "string" ? d : d && d.message ? d.message + " " + (d.issues || []).map(i => i.message).join(" ")
      : Array.isArray(d) ? d.map(x => x.msg).join("; ") : "Something went wrong. Try again.";
    throw new Error(m);
  }
  return data;
}
async function download(path, name) {
  const r = await fetch("/api" + path, { headers: { Authorization: "Bearer " + token } });
  if (!r.ok) return toast("Download failed.", true);
  const a = document.createElement("a"); a.href = URL.createObjectURL(await r.blob()); a.download = name; a.click(); URL.revokeObjectURL(a.href);
}
function logout() { token = null; sessionStorage.removeItem("token"); S.preview = null; S.analysis = null; render(); }

function render() {
  S.charts.forEach(c => c.destroy()); S.charts = []; $("#main").onclick = null;
  $("#nav").hidden = !token;
  document.querySelectorAll("#nav [data-view]").forEach(b => b.setAttribute("aria-current", b.dataset.view === S.view));
  if (!token) return viewAuth();
  ({ upload: viewUpload, subs: viewSubs, dash: viewDash, recs: viewRecs, history: viewHistory, settings: viewSettings }[S.view] || viewUpload)();
}
function go(v) { S.view = v; render(); $("#main").focus(); }

// ---------- auth ----------
function viewAuth() {
  $("#main").innerHTML = `<div class="card" style="max-width:440px;margin:2rem auto">
    <h2>Find out which subscriptions are worth keeping</h2>
    <p class="muted">Upload your own subscription list. The app calculates costs, usage, overlaps and renewals, then explains its recommendations. It never cancels anything and never asks for bank or card details.</p>
    <form id="authform"><label for="em">Email</label><input id="em" type="email" required autocomplete="email" style="width:100%">
    <label for="pw">Password (8+ characters)</label><input id="pw" type="password" required minlength="8" autocomplete="current-password" style="width:100%">
    <p class="err" id="autherr" role="alert"></p>
    <div class="row"><button type="submit" data-mode="login">Sign in</button><button type="submit" class="ghost" data-mode="register">Create account</button></div></form></div>`;
  $("#authform").addEventListener("submit", async e => {
    e.preventDefault();
    const mode = e.submitter.dataset.mode;
    try {
      const r = await api(`/auth/${mode}`, { method: "POST", json: { email: $("#em").value, password: $("#pw").value } });
      token = r.token; sessionStorage.setItem("token", token); S.view = "upload"; render();
    } catch (err) { $("#autherr").textContent = err.message; }
  });
}

// ---------- upload & review ----------
function viewUpload() {
  $("#main").innerHTML = `<h2>Upload your subscription records</h2>
  <div class="card"><div class="row"><a class="btn ghost" href="/api/template.csv">Download CSV template</a><a class="btn ghost" href="/api/template.xlsx">Download Excel template</a>
  <a class="btn ghost" href="/api/sample/sample_subscriptions.csv">Sample subscriptions</a><a class="btn ghost" href="/api/sample/sample_usage.csv">Sample usage</a></div>
  <p class="muted">Required columns: service_name, amount, billing_cycle. Add currency, next_renewal_date, category and usage columns for better results. Missing values are flagged, never guessed. Upload subscriptions first, then an optional usage file (service_name, metric_value, metric_unit, period_start, period_end).</p>
  <label for="kind">File contains</label><select id="kind"><option value="subscriptions">Subscriptions</option><option value="usage">Usage records</option></select>
  <div class="drop" id="drop" style="margin-top:.8rem"><p>Drag a .csv or .xlsx file here (max 2 MB), or</p><input id="file" type="file" accept=".csv,.xlsx" aria-label="Choose a file"></div></div>
  <div id="pv"></div>`;
  const drop = $("#drop");
  ["dragover", "dragenter"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", e => e.dataTransfer.files[0] && handleFile(e.dataTransfer.files[0]));
  $("#file").addEventListener("change", e => e.target.files[0] && handleFile(e.target.files[0]));
  if (S.preview) renderPreview();
}
async function handleFile(file) {
  const fd = new FormData(); fd.append("file", file); fd.append("kind", $("#kind").value);
  try {
    const up = await api("/uploads", { method: "POST", body: fd });
    S.preview = await api(`/uploads/${up.file_id}/preview`, { method: "POST" });
    renderPreview();
  } catch (e) { toast(e.message, true); }
}
function renderPreview() {
  const p = S.preview, cols = p.kind === "subscriptions" ? SUBCOLS : USAGECOLS, s = p.summary;
  const cell = (r, i, [f]) => {
    const v = esc(r.values[f]);
    if (f === "billing_cycle") return `<td><select data-i="${i}" data-f="${f}" aria-label="Billing cycle">${[...new Set([r.values[f], ...CYCLES])].map(c => `<option ${c === r.values[f] ? "selected" : ""}>${esc(c)}</option>`).join("")}</select></td>`;
    return `<td><input data-i="${i}" data-f="${f}" value="${v}" aria-label="${f}"></td>`;
  };
  $("#pv").innerHTML = `<div class="card"><h3>Review ${esc(p.filename)}</h3>
  <p>${s.total} rows: <span class="tag ok">${s.ok} ready</span> <span class="tag warn">${s.warnings} need a look</span> <span class="tag bad">${s.errors} must be fixed</span></p>
  ${p.ignored_columns.length ? `<p class="muted">Ignored columns: ${p.ignored_columns.map(esc).join(", ")}</p>` : ""}
  <p class="muted">Edit any value, untick rows you don't want, then import. Rows with errors are rejected until fixed.</p>
  <div class="scroll"><table><thead><tr><th>Import</th><th>Row</th>${cols.map(c => `<th>${c[1]}</th>`).join("")}<th>Notes</th></tr></thead><tbody>
  ${p.rows.map((r, i) => `<tr class="${r.status}"><td><input type="checkbox" data-inc="${i}" ${r.suggest_include ? "checked" : ""} aria-label="Import row ${r.row}"></td><td>${r.row}</td>${cols.map(c => cell(r, i, c)).join("")}
  <td>${r.issues.map(x => `<div class="${x.level === "error" ? "err" : ""}">${x.level === "error" ? "Error: " : ""}${esc(x.message)}</div>`).join("") || "OK"}</td></tr>`).join("")}</tbody></table></div>
  <div class="row" style="margin-top:.8rem"><button id="doimport">Import selected rows</button><button class="ghost" id="cancelpv">Discard</button></div><div id="impres"></div></div>`;
  $("#cancelpv").onclick = async () => { await api(`/uploads/${p.file_id}`, { method: "DELETE" }); S.preview = null; $("#pv").innerHTML = ""; toast("Upload deleted."); };
  $("#doimport").onclick = async () => {
    const sel = [], records = [];
    p.rows.forEach((r, i) => {
      if (!document.querySelector(`[data-inc="${i}"]`).checked) return;
      const vals = { ...r.values };
      document.querySelectorAll(`[data-i="${i}"]`).forEach(el => vals[el.dataset.f] = el.value);
      sel.push(r.row); records.push({ values: vals, inferred: r.inferred, original: r.original });
    });
    if (!records.length) return toast("Select at least one row.", true);
    try {
      const res = await api("/subscriptions/import", { method: "POST", json: { file_id: p.file_id, records } });
      $("#impres").innerHTML = `<p><span class="tag ok">${res.imported} imported</span></p>` +
        res.rejected.map(x => `<p class="err">Row ${sel[x.index]} was not imported: ${x.issues.filter(i => i.level === "error").map(i => esc(i.message)).join(" ")}</p>`).join("") +
        (res.unmatched_services.length ? `<p class="err">No matching subscription for: ${res.unmatched_services.map(esc).join(", ")}. Import subscriptions first.</p>` : "") +
        (res.imported ? `<button id="gosubs">View subscriptions</button>` : "");
      if (res.imported) { S.preview = null; $("#gosubs").onclick = () => go("subs"); }
    } catch (e) { toast(e.message, true); }
  };
}

// ---------- subscriptions ----------
async function viewSubs() {
  $("#main").innerHTML = `<h2>Your subscriptions</h2><div id="sl" class="card">Loading…</div>`;
  const subs = await api("/subscriptions").catch(e => (toast(e.message, true), []));
  const prov = s => s.data_source === "user_entered" ? "entered by you" : (s.provenance.inferred || []).length ? "extracted, some fields inferred" : "extracted from file";
  $("#sl").innerHTML = subs.length ? `<div class="scroll"><table><thead><tr><th>Service</th><th>Plan</th><th>Monthly cost</th><th>Billing</th><th>Renewal</th><th>Usage</th><th>Source</th><th></th></tr></thead><tbody>
  ${subs.map(s => `<tr><td>${esc(s.service_name)}<div class="muted">${esc(s.category || "no category")}</div></td><td>${esc(s.plan_name)}</td>
  <td class="num">${money(s.currency, s.monthly_cost)}${s.cost_is_estimate ? ' <span class="tag warn">estimate</span>' : ""}</td><td>${esc(s.billing_cycle.replace("_", "-"))}</td>
  <td>${esc(s.renewal_date || "missing")}</td><td>${s.usage ? `${esc(s.usage.value)} ${esc(s.usage.unit)} / ${esc(s.usage.period_days ?? "?")}d` : "unknown"}</td>
  <td class="muted">${prov(s)}${s.stale ? ' <span class="tag warn">stale</span>' : ""}</td>
  <td>${s.status === "cancelled" ? '<span class="tag">you marked cancelled</span> ' : ""}<button class="small ghost" data-edit="${s.subscription_id}">Edit</button> <button class="small ghost" data-del="${s.subscription_id}">Delete</button></td></tr>`).join("")}</tbody></table></div>
  <p class="muted">Amounts in different currencies are never added together. Weekly billing is converted to a monthly estimate (×52÷12).</p>`
    : `<p>No subscriptions yet.</p><button id="toup">Upload a file</button>`;
  if (!subs.length) $("#toup").onclick = () => go("upload");
  $("#sl").onclick = async e => {
    const del = e.target.dataset.del, ed = e.target.dataset.edit;
    if (del && confirm("Delete this subscription and its usage records?")) { await api(`/subscriptions/${del}`, { method: "DELETE" }); viewSubs(); }
    if (ed) editDialog(subs.find(s => s.subscription_id == ed));
  };
}
function editDialog(s) {
  const f = [["service_name", "Service", s.service_name], ["category", "Category", s.category], ["plan_name", "Plan", s.plan_name], ["amount", "Amount", s.amount],
    ["currency", "Currency", s.currency], ["billing_cycle", "Billing cycle", s.billing_cycle], ["next_renewal_date", "Renewal date (YYYY-MM-DD)", s.renewal_date],
    ["purpose", "Purpose", s.purpose], ["usage_frequency", "Usage value (optional)", ""], ["usage_units", "Usage unit (e.g. days)", ""], ["usage_period", "Usage period (e.g. 30 days)", ""]];
  $("#dlgform").innerHTML = `<h3>Edit ${esc(s.service_name)}</h3>${f.map(([k, l, v]) => `<label for="e_${k}">${l}</label><input id="e_${k}" value="${esc(v)}" style="width:100%">`).join("")}
  <p class="err" id="eerr" role="alert"></p><div class="row" style="margin-top:.8rem"><button value="save" id="esave">Save changes</button><button value="cancel" class="ghost" formnovalidate>Close</button></div>`;
  $("#dlg").showModal();
  $("#esave").onclick = async e => {
    e.preventDefault();
    const body = {}; f.forEach(([k, , v]) => { const x = $("#e_" + k).value; if (x !== String(v ?? "")) body[k] = x; });
    try { await api(`/subscriptions/${s.subscription_id}`, { method: "PUT", json: body }); $("#dlg").close(); toast("Saved."); viewSubs(); }
    catch (err) { $("#eerr").textContent = err.message; }
  };
}

// ---------- dashboard ----------
async function loadLatest() {
  const h = await api("/analysis").catch(() => []);
  S.analysis = h.length ? await api(`/analysis/${h[0].analysis_id}`) : null;
}
async function runAnalysis() {
  try { S.analysis = await api("/analysis/run", { method: "POST", json: {} }); toast("Analysis updated."); render(); }
  catch (e) { toast(e.message, true); }
}
async function viewDash() {
  $("#main").innerHTML = `<h2>Dashboard</h2><p>Loading…</p>`;
  if (!S.analysis) await loadLatest();
  const A = S.analysis;
  if (!A) { $("#main").innerHTML = `<h2>Dashboard</h2><div class="card"><p>No analysis yet. Run one to see costs, low usage, overlaps and renewals.</p><button id="run">Run analysis</button></div>`; return $("#run").onclick = runAnalysis; }
  const dq = A.data_quality, cur = Object.keys(A.totals);
  const low = A.usage.filter(u => u.status === "low" || u.status === "zero");
  $("#main").innerHTML = `<div class="row" style="justify-content:space-between"><h2>Dashboard <span class="muted">as of ${esc(A.as_of)}</span></h2>
  <div class="row"><button id="run">Re-run analysis</button><button class="ghost" id="exp">Export report (CSV)</button></div></div>
  ${dq.status !== "complete" ? `<div class="card" style="background:var(--warnbg)"><strong>Some data is incomplete, so confidence is lower.</strong>
   <ul>${dq.no_usage_data ? `<li>${dq.no_usage_data} subscription(s) have no usage data. Usage is shown as unknown, not zero.</li>` : ""}${dq.missing_renewal_date ? `<li>${dq.missing_renewal_date} have no renewal date.</li>` : ""}
   ${dq.past_renewal_date ? `<li>${dq.past_renewal_date} have a renewal date in the past. Update them.</li>` : ""}${dq.stale_records ? `<li>${dq.stale_records} records have not been confirmed recently.</li>` : ""}</ul></div>` : ""}
  <div class="grid">${cur.map(c => `<div class="card"><div class="muted">${esc(c)} recurring spend</div><div class="big num">${money(c, A.totals[c].monthly)}<span class="muted" style="font-size:1rem"> /month</span></div>
   <div class="num">${money(c, A.totals[c].annual)} /year across ${A.totals[c].count} subscription(s)</div>${A.totals[c].has_estimates ? '<div class="muted">Includes weekly-billed estimates.</div>' : ""}</div>`).join("")}</div>
  ${cur.length > 1 ? `<p class="muted">Currencies are shown separately. No exchange rate is applied.</p>` : ""}
  <div class="grid">${cur.map(c => `<div class="card"><h3>${esc(c)} spend by category (per month)</h3><canvas id="ch_${esc(c)}" role="img" aria-label="Monthly ${esc(c)} spend by category"></canvas></div>`).join("")}</div>
  <div class="card"><h3>Low usage</h3>${low.length ? `<ul>${low.map(u => `<li><strong>${esc(u.service_name)}</strong> <span class="tag ${u.status === "zero" ? "bad" : "warn"}">${u.status}</span><div class="muted">${esc(u.evidence)}</div></li>`).join("")}</ul>` : "<p>No subscriptions are below the usage threshold in the data supplied.</p>"}
  <p class="muted">Low usage is a prompt to review, not proof you don't need a service.</p></div>
  <div class="card"><h3>Potential overlaps</h3>${A.overlaps.length ? A.overlaps.map(g => `<div style="margin-bottom:1rem"><strong>${g.members.map(m => esc(m.service_name)).join(" + ")}</strong> <span class="tag info">potential overlap</span>
   <div class="muted">${g.reasons.map(esc).join(" ")} ${esc(g.note)}</div>
   <div class="row" style="margin-top:.4rem">${g.members.some(m => m.state === "confirmed") ? '<span class="tag warn">you confirmed this overlap</span>' : ""}
   <button class="small" data-ov="confirmed" data-ids="${g.members.map(m => m.subscription_id)}">Yes, they duplicate each other</button><button class="small ghost" data-ov="dismissed" data-ids="${g.members.map(m => m.subscription_id)}">No, I need both</button></div></div>`).join("") : "<p>No similar services found.</p>"}</div>
  <div class="card"><h3>Renewals</h3><div class="scroll"><table><thead><tr><th>Service</th><th>Date</th><th>Days left</th><th>Estimated charge</th></tr></thead><tbody>
  ${A.renewals.slice(0, 15).map(r => `<tr><td>${esc(r.service_name)}</td><td>${esc(r.renewal_date || "missing")}</td><td>${r.state === "missing" ? "unknown" : r.state === "past" ? '<span class="tag warn">date passed</span>' : `<span class="tag ${r.within_window ? "bad" : ""}">${r.days_remaining}</span>`}</td><td class="num">${money(r.currency, r.estimated_charge)} (${esc(r.billing_cycle.replace("_", "-"))})</td></tr>`).join("")}</tbody></table></div>
  <p class="muted">Reminder window: ${A.settings_used.reminder_days} days. Alerts are only as accurate as the dates you uploaded.</p></div>`;
  $("#run").onclick = runAnalysis;
  $("#exp").onclick = () => download(`/analysis/${A.analysis_id}/export.csv`, `subscription_report_${A.analysis_id}.csv`);
  $("#main").onclick = async e => {
    if (!e.target.dataset.ov) return;
    await api("/overlap", { method: "POST", json: { subscription_ids: e.target.dataset.ids.split(",").map(Number), status: e.target.dataset.ov } });
    await runAnalysis();
  };
  if (window.Chart) cur.forEach(c => {
    const cats = A.totals[c].by_category;
    S.charts.push(new Chart($("#ch_" + c), { type: "bar", data: { labels: Object.keys(cats), datasets: [{ label: c + " per month", data: Object.values(cats).map(x => x.monthly), backgroundColor: "#4C6BC4" }] }, options: { plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true } } } }));
  });
}

// ---------- recommendations ----------
async function viewRecs() {
  $("#main").innerHTML = `<h2>Recommendations</h2><p>Loading…</p>`;
  if (!S.analysis) await loadLatest();
  const A = S.analysis;
  if (!A) { $("#main").innerHTML = `<h2>Recommendations</h2><div class="card"><p>Run an analysis first.</p><button id="run">Run analysis</button></div>`; return $("#run").onclick = async () => { await runAnalysis(); go("recs"); }; }
  $("#main").innerHTML = `<h2>Recommendations <span class="muted">ranked by priority</span></h2>
  <p class="muted">These are suggestions based on the data you supplied. Nothing is cancelled for you, and you make every final decision.</p>
  ${A.recommendations.map((r, i) => `<div class="card rec ${r.type} ${r.snoozed ? "snoozed" : ""}"><div class="row" style="justify-content:space-between"><h3>${i + 1}. ${esc(r.service_name)}${r.plan_name ? ` <span class="muted">${esc(r.plan_name)}</span>` : ""}</h3>
   <div class="row"><span class="tag ${TYPE_TAG[r.type]}">${esc(r.headline)}</span><span class="tag">confidence: ${r.confidence}</span>${r.snoozed ? '<span class="tag">snoozed</span>' : ""}</div></div>
   <p>${esc(r.reason)}</p><ul>${r.evidence.map(x => `<li>${esc(x)}</li>`).join("")}</ul>
   ${r.estimated_savings ? `<p><strong>${r.estimated_savings.amount != null ? `Potential annual saving: ${money(r.estimated_savings.currency, r.estimated_savings.amount)}` : "Saving depends on the lower plan's price."}</strong><br><span class="muted">${esc(r.estimated_savings.assumption)}</span></p>` : ""}
   <p class="muted">${esc(r.confidence_note)}</p>
   <details><summary>Why this priority? Score ${r.priority.score} (${esc(r.priority.scale)})</summary><table><tbody>${r.priority.factors.map(f => `<tr><td>${esc(f.name)}</td><td class="num">${f.points} / ${f.max}</td><td class="muted">${esc(f.detail)}</td></tr>`).join("")}</tbody></table></details>
   <div class="row" style="margin-top:.7rem"><button class="small" data-g="${r.subscription_id}" data-t="${r.type}">${r.type === "downgrade" ? "Downgrade guidance" : "Cancellation guidance"}</button>
   <button class="small ghost" data-a="keep" data-s="${r.subscription_id}">Keep subscription</button><button class="small ghost" data-a="remind_later" data-s="${r.subscription_id}">Remind me later</button>
   <button class="small ghost" data-a="cancelled" data-s="${r.subscription_id}">I cancelled</button>${r.user_decision ? `<button class="small ghost" data-a="clear" data-s="${r.subscription_id}">Undo my choice</button>` : ""}</div>
   <p class="muted">${esc(r.disclaimer)}</p></div>`).join("")}`;
  $("#main").onclick = async e => {
    const d = e.target.dataset;
    if (d.g) return showGuide(d.g, d.t);
    if (d.a) { await act(d.s, d.a); }
  };
}
async function act(sid, choice) {
  try { await api("/user-actions", { method: "POST", json: { subscription_id: +sid, choice } }); toast("Recorded. This status is entered by you; it is not checked with the provider."); await runAnalysis(); }
  catch (e) { toast(e.message, true); }
}
async function showGuide(sid, type) {
  try {
    const g = await api(`/subscriptions/${sid}/cancellation-guide?rec_type=${encodeURIComponent(type)}`);
    $("#dlgform").innerHTML = `<h3>${esc(g.title)}</h3><p><span class="tag ${g.guidance_type === "generic" ? "warn" : "ok"}">${esc(g.label)}</span></p>
    ${g.official_url ? `<p>Official page: <a href="${esc(g.official_url)}" target="_blank" rel="noopener noreferrer">${esc(g.official_url)}</a></p>` : ""}
    <ol>${g.steps.map(s => `<li>${esc(s)}</li>`).join("")}</ol><h3>What to expect</h3><ul>${g.consequences.map(s => `<li>${esc(s)}</li>`).join("")}</ul>
    <p class="muted">${esc(g.disclaimer)}</p><div class="row"><button value="c" data-a="cancelled">I cancelled</button><button value="k" class="ghost" data-a="keep">Keep subscription</button><button value="r" class="ghost" data-a="remind_later">Remind me later</button><button value="x" class="ghost">Close</button></div>`;
    $("#dlg").showModal();
    $("#dlgform").onclick = async e => { if (e.target.dataset.a) { $("#dlg").close(); await act(sid, e.target.dataset.a); } };
  } catch (e) { toast(e.message, true); }
}

// ---------- history & settings ----------
async function viewHistory() {
  $("#main").innerHTML = `<h2>Analysis history</h2><div class="card" id="hl">Loading…</div>`;
  const h = await api("/analysis").catch(() => []);
  $("#hl").innerHTML = h.length ? `<table><thead><tr><th>Run</th><th>When</th><th>Spend per month</th><th>Data</th><th></th></tr></thead><tbody>${h.map(x => `<tr><td>#${x.analysis_id}</td><td>${esc(x.created_at.replace("T", " "))}</td>
   <td class="num">${Object.entries(x.totals).map(([c, v]) => money(c, v.monthly)).join("<br>")}</td><td>${esc(x.data_quality_status)}</td><td><button class="small ghost" data-open="${x.analysis_id}">Open</button> <button class="small ghost" data-csv="${x.analysis_id}">CSV</button></td></tr>`).join("")}</tbody></table>
   <p><button class="ghost" id="wipe">Delete all my uploads and records</button></p>` : "<p>No analyses yet.</p>";
  $("#hl").onclick = async e => {
    if (e.target.dataset.open) { S.analysis = await api(`/analysis/${e.target.dataset.open}`); go("dash"); }
    if (e.target.dataset.csv) download(`/analysis/${e.target.dataset.csv}/export.csv`, `subscription_report_${e.target.dataset.csv}.csv`);
    if (e.target.id === "wipe" && confirm("Delete every upload, subscription and analysis? This cannot be undone.")) { await api("/data", { method: "DELETE" }); S.analysis = null; toast("All your data was deleted."); viewHistory(); }
  };
}
async function viewSettings() {
  const st = await api("/settings");
  const F = [["low_usage_active_day_ratio", "Low usage: share of days active below", "0.2 = active on fewer than 20% of days"], ["low_usage_min_sessions_30d", "Low usage: sessions per 30 days below", ""],
    ["low_usage_min_hours_30d", "Low usage: hours per 30 days below", ""], ["high_cost_monthly", "High monthly cost (in each subscription's own currency)", "Used with low usage to suggest cancelling"],
    ["reminder_days", "Renewal reminder window (days)", "For example 3, 7 or 14"], ["stale_days", "Treat records older than (days) as stale", ""],
    ["display_currency", "Preferred display currency", "Display only; amounts are never converted"], ["retention_days", "Keep my data for (days)", ""]];
  $("#main").innerHTML = `<h2>Settings</h2><form class="card" id="sf">${F.map(([k, l, h]) => `<label for="s_${k}">${l}</label><input id="s_${k}" value="${esc(st[k])}">${h ? `<div class="muted">${h}</div>` : ""}`).join("")}
  <p class="err" id="serr" role="alert"></p><button type="submit">Save settings</button></form>`;
  $("#sf").onsubmit = async e => {
    e.preventDefault();
    const b = {}; F.forEach(([k]) => { const v = $("#s_" + k).value; b[k] = k === "display_currency" ? v : Number(v); });
    try { await api("/settings", { method: "PUT", json: b }); S.analysis = null; toast("Settings saved. Re-run the analysis to apply them."); } catch (err) { $("#serr").textContent = err.message; }
  };
}

document.querySelectorAll("#nav [data-view]").forEach(b => b.onclick = () => go(b.dataset.view));
$("#logout").onclick = logout;
$("#dlg").addEventListener("click", e => { if (e.target === $("#dlg")) $("#dlg").close(); });
render();
