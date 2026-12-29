import { LOGO } from "/web/logo.js";
import { cssVar, filterMatrices, siteNav, watchLoop, wireTheme } from "/web/theme.js";
const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
const brk = s => esc(s).replace(/_/g, "_<wbr>");
const ok = v => v !== null && v !== undefined && Number.isFinite(+v);
const fmt = v => { if (!ok(v)) return "—"; const a = Math.abs(v); return a === 0 ? "0" : a >= 1e5 || a < 1e-4 ? (+v).toExponential(1) : a >= 100 ? (+v).toFixed(1) : a >= 10 ? (+v).toFixed(2) : a >= 1 ? (+v).toFixed(3) : String(+(+v).toPrecision(3)); };
const dur = s => s >= 7200 ? `${(s / 3600).toFixed(1)} h` : s >= 120 ? `${Math.round(s / 60)} min` : s >= 10 ? `${Math.round(s)} s` : `${+(+s).toFixed(2)} s`;

let models = [], filters = [], opt = null, result = null, savedId = null, step = "setup", test = "sim", builtKey = "", busy = false, toastTimer;
let lib = "scipy", structure = "fixed", drifts = {};

async function api(url, options) {
  const r = await fetch(url, options), body = await r.json();
  if (!r.ok || body.error) throw new Error(body.error || `Request failed (${r.status})`);
  return body;
}
const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
function toast(msg) { const t = $("#mw-toast"); t.textContent = msg; t.classList.add("on"); clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove("on"), 5000); }
function chip(text, cls) { $("#est-state").textContent = text; $("#est-state").className = `mw-state ${cls || ""}`; }

// ---------------------------------------------------------------- steps
function goStep(s) {
  if (s !== "setup" && !opt) return;
  if (s === "results" && !result) return;
  step = s; document.body.dataset.step = s;
  $$("[data-panel]").forEach(p => p.hidden = p.dataset.panel !== s);
  $$(".mw-steps [data-go]").forEach(b => { b.toggleAttribute("aria-current", false); if (b.dataset.go === s) b.setAttribute("aria-current", "step"); });
  render();
}
function render() {
  $$(".mw-steps [data-go]").forEach(b => b.disabled = b.dataset.go === "tune" ? !opt : b.dataset.go === "results" ? !result : false);
  $("#to-tune").disabled = !opt;
  renderSaved(); renderResults(); renderCharts();
}

// ---------------------------------------------------------------- Setup
async function useModel(id, quiet = false) {
  if (!id) return;
  try { opt = await api(`/api/estimation/options?model=${encodeURIComponent(id)}`); }
  catch (e) { opt = null; toast(e.message); render(); return; }
  $("#model-select").value = id;
  try { localStorage.setItem("apc-est-model", id); } catch { }
  const m = opt.model;
  $("#model-facts").innerHTML = [["Sample time", `${m.Ts} s`], ["States", `${opt.states}${opt.stable ? "" : ", unstable"}`],
    ["Inputs", m.inputs.map(brk).join("<br>")], ["Outputs", m.outputs.map(brk).join("<br>")],
    ["Test data", opt.data ? esc(opt.data) : esc(opt.why)]].map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  drifts = structuredClone(opt.defaults.drift); drifts.none = [];
  $("#disturbance").replaceChildren(...opt.disturbances.map(([v, t]) => new Option(t, v)));
  $("#disturbance").value = opt.defaults.disturbance;
  rows("#meas", "meas", m.outputs, opt.defaults.meas); rows("#proc", "proc", m.inputs, opt.defaults.proc);
  $("#meas-note").textContent = opt.noise_from_data ? "Start values: from the recorded data." : "Start values: 0.5% of each range.";
  rows("#load", "load", m.inputs, opt.defaults.proc.map(v => +(v * 2.5).toPrecision(2)), "Load on ");
  renderDrift(); renderLibs();
  if (result && result.model.id !== id) { result = null; savedId = null; chip("No filter built"); if (!quiet) goStep("setup"); }
  render();
}
function rows(host, key, names, vals, lead = "") {
  $(host).innerHTML = names.map((n, i) => `<div class="mw-param-row"><label for="${key}${i}">${esc(lead)}${brk(n)}</label><input id="${key}${i}" data-key="${key}" type="number" step="any" ${key === "load" ? "" : `min="0"`} value="${vals[i]}"></div>`).join("");
  $$(`${host} input`).forEach(x => x.addEventListener("input", () => { x.classList.remove("bad"); if (key === "drift") drifts[$("#disturbance").value][+x.id.slice(5)] = x.value; renderResults(); }));
}
function renderDrift() {
  const k = $("#disturbance").value, m = opt.model;
  rows("#drift", "drift", k === "input" ? m.inputs : k === "output" ? m.outputs : [], drifts[k], "Drift, ");
  $("#drift-note").textContent = k === "none" ? "No disturbance: outputs can settle away from their setpoints." : "Per move. Higher: follows changes faster, more noise. 0: not estimated.";
}
function renderLibs() {
  $("#library-list").innerHTML = opt.libraries.map(l => `<label class="mw-lib"><input type="radio" name="lib" value="${l.id}"${l.id === lib ? " checked" : ""}> ${esc(l.name)}</label>`).join("");
  $$("#library-list input").forEach(x => x.onchange = () => { lib = x.value; renderResults(); });
  const s = $("#structure-select");
  s.replaceChildren(...opt.structures.map(x => new Option(x.name, x.id))); s.value = structure;
  $("#structure-about").textContent = opt.structures.find(x => x.id === structure).about;
}
function renderSaved() {
  const rows = opt ? filters.filter(f => f.model_sha256 === opt.sha) : [];
  $("#saved-list").innerHTML = rows.length ? rows.map(f => `<div class="row"><b>${esc(f.name)}</b><button class="btn small" data-open="${f.id}" type="button">Open</button><button class="btn small" data-del="${f.id}" type="button" aria-label="Delete ${esc(f.name)}">Delete</button></div>`).join("") : `<span class="mw-muted">None.</span>`;
  $$("[data-open]").forEach(b => b.onclick = () => openSaved(b.dataset.open));
  $$("[data-del]").forEach(b => b.onclick = async () => {
    const f = filters.find(x => x.id === b.dataset.del);
    if (!confirm(`Delete the saved filter "${f.name}"? The file is removed and cannot be recovered. Controllers set to use it will run without a filter the next time they are opened.`)) return;
    try { await post("/api/estimators/delete", { id: f.id }); if (savedId === f.id) savedId = null; await refresh(); toast(`Deleted: ${f.name}`); render(); } catch (e) { toast(e.message); }
  });
}
async function openSaved(id) {
  try {
    const f = await api(`/api/estimators/${id}`);
    lib = f.library; structure = f.structure; fill(f.settings, f.test); renderLibs();
    await build(id);
  } catch (e) { toast(e.message); }
}
function fill(s, t) {
  s.meas.forEach((v, i) => $(`#meas${i}`).value = v); s.proc.forEach((v, i) => $(`#proc${i}`).value = v);
  $("#disturbance").value = s.disturbance; drifts[s.disturbance] = [...s.drift]; renderDrift();
  if (t) { $("#ahead").value = t.ahead; t.load.forEach((v, i) => { if ($(`#load${i}`)) $(`#load${i}`).value = v; }); }
}

// ---------------------------------------------------------------- Tune, build
const read = key => $$(`input[data-key="${key}"]`).map(x => x.value.trim() === "" ? null : +x.value);
const request = () => ({ model: opt.model.id, library: lib, structure, ahead: +$("#ahead").value, load: read("load"),
  settings: { disturbance: $("#disturbance").value, meas: read("meas"), proc: read("proc"), drift: read("drift") } });
async function build(saved = null) {
  const req = request(); let bad = false;
  for (const x of $$(`[data-panel="tune"] input[type=number]`)) {
    const zero = x.dataset.key === "meas" ? +x.value <= 0 : x.dataset.key !== "load" && +x.value < 0, wrong = x.value.trim() === "" || zero;
    x.classList.toggle("bad", wrong); bad ||= wrong;
  }
  if (bad) { goStep("tune"); toast("Marked values need a number: above zero for measurement noise, zero or more for the rest."); return false; }
  busy = true; $("#build").disabled = true; $("#build").textContent = "Building…"; chip("Building and testing…", "fitting");
  try {
    result = await post("/api/estimation/build", { ...req, saved }); savedId = saved; builtKey = JSON.stringify(req);
    if (!result[test]) test = result.data ? "data" : "sim";
    chip("Filter built", "ready"); goStep("results"); return true;
  } catch (e) { chip(result ? "Not built: earlier filter shown" : "Not built", "error"); toast(e.message); return false; }
  finally { busy = false; $("#build").disabled = false; $("#build").textContent = "Build and test"; }
}

// ---------------------------------------------------------------- Results
function renderResults() {
  const r = result, has = !!r, stale = has && opt && JSON.stringify(request()) !== builtKey;
  $("#stale").hidden = !stale; $("#save").disabled = !has || stale; $("#details").disabled = !has;
  $("#save").hidden = !!savedId && !stale; $("#to-sim").hidden = !savedId || stale;
  if (savedId) $("#to-sim").href = `/simulation?model=${encodeURIComponent(r.model.id)}&estimator=${encodeURIComponent(savedId)}`;
  $$("#tests [data-test]").forEach(b => { const on = has && b.dataset.test === test; b.classList.toggle("on", on); b.setAttribute("aria-checked", String(on)); b.disabled = !has || !r[b.dataset.test]; b.title = has && !r[b.dataset.test] ? r[`${b.dataset.test}_why`] || "" : ""; });
  $("#cmp-toggle").hidden = !has;
  if (!has) { $("#results-hint").textContent = "No filter built"; $("#test-note").textContent = ""; return; }
  const name = savedId ? filters.find(f => f.id === savedId)?.name : null;
  $("#results-hint").textContent = name ? `Saved: ${name}` : "Not saved";
  const dn = r.settings.disturbance, S = opt.structures.find(s => s.id === r.structure);
  $("#filter-facts").innerHTML = [["Model", esc(r.model.name)], ["Estimator", esc(S.name)], ["Library", esc(opt.libraries.find(l => l.id === r.library).name)],
    ["States", `${r.check.states} of the model${r.check.disturbances ? ` + ${r.check.disturbances} disturbance${r.check.disturbances > 1 ? "s" : ""} on the ${dn}s` : ""}`],
    ["Settles in", `${dur(r.check.settle_s)} (95%)`]].map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  const t = r[test];
  $("#score-title").textContent = test === "data" ? "Recorded data: prediction error" : "Simulated process, closed loop";
  if (!t) { $("#score").innerHTML = `<p class="mw-muted">${esc(r[`${test}_why`] || "Not run.")}</p>`; $("#test-note").textContent = ""; return; }
  const cell = (v, other) => `<td class="${ok(v) && ok(other) && v < other ? "good" : ""}">${fmt(v)}</td>`;
  if (test === "data") {
    $("#score").innerHTML = `<table class="est-score"><thead><tr><th>Output</th><th>${r.ahead} steps, filter</th><th>${r.ahead} steps, no filter</th><th>1 step, filter</th></tr></thead><tbody>${t.rows.map(x => `<tr><th>${brk(x.name)}</th>${cell(x.with, x.without)}${cell(x.without, x.with)}<td>${fmt(x.one)}</td></tr>`).join("")}</tbody></table>
      <p class="mw-muted mw-note">Steps ahead. Root mean square, in each output's units.</p>`;
    $("#test-note").textContent = `${r.data_name} · ${t.t.length} samples at ${r.Ts} s`;
  } else {
    const end = (v, run) => run.lost !== null ? `<td class="lost">Lost after ${dur(run.lost)}</td>` : `<td>${fmt(v)}</td>`;
    $("#score").innerHTML = `<table class="est-score"><thead><tr><th>Output</th><th>Off setpoint, filter</th><th>Off setpoint, no filter</th></tr></thead><tbody>${t.rows.map(x => `<tr><th>${brk(x.name)}</th>${end(x.end_with, t.with)}${end(x.end_without, t.without)}</tr>`).join("")}</tbody></table>
      <table class="est-score"><thead><tr><th>Output</th><th>Estimate's error</th><th>Sensor's error</th></tr></thead><tbody>${t.rows.map(x => `<tr><th>${brk(x.name)}</th>${cell(x.est, x.noise)}<td>${fmt(x.noise)}</td></tr>`).join("")}</tbody></table>
      <p class="mw-muted mw-note">${t.tuned ? "Tuning from Simulation testing." : "Default controller tuning."} Lost: far outside the output's range.</p>`;
    $("#test-note").textContent = `Load from ${dur(t.on * t.Ts)} · ${t.with.true[0].length} moves of ${t.Ts} s`;
  }
}

// ---------------------------------------------------------------- charts
function series() {
  const r = result, t = r?.[test]; if (!t) return null;
  const C = { meas: cssVar("--meas"), pred: cssVar("--pred"), ok: cssVar("--ok"), bad: cssVar("--bad"), mut: cssVar("--muted"), est: cssVar("--est") }, cmp = $("#show-without").checked;
  const D = r.dist_names.map((n, i) => ({ title: `Disturbance on ${n}`, tag: "Estimated", i }));
  if (test === "data") {
    const x = t.t;
    return { left: [...r.model.inputs.map((n, i) => ({ title: n, tag: "Input", x, lines: [["Recorded", t.u[i], C.meas, { step: true }]] })),
      ...D.map(d => ({ ...d, x, lines: [["Estimated", t.d[d.i], C.est, {}]] }))],
      right: r.model.outputs.map((n, i) => ({ title: n, tag: `${r.ahead} steps ahead`, x, main: 1, lines: [["Measured", t.y[i], C.meas, {}], ["Predicted, filter", t.ahead[i], C.est, { dash: [6, 3] }], ...(cmp ? [["Predicted, no filter", t.without[i], C.bad, { dash: [2, 3], loose: true }]] : [])] })) };
  }
  const a = t.with, b = t.without, xs = l => l.map((_, i) => i * t.Ts), x = xs(a.true[0]);
  return { left: [...r.model.inputs.map((n, i) => ({ title: n, tag: "Input", x, lines: [["With filter", a.u[i], C.meas, { step: true }], ...(cmp ? [["No filter", b.u[i], C.bad, { dash: [2, 3], step: true }]] : [])] })),
    ...D.map(d => ({ ...d, x, lines: [...(t.d_true ? [["Load", t.d_true[d.i], C.mut, { step: true }]] : []), ["Estimated", a.d[d.i], C.est, {}]] }))],
    right: r.model.outputs.map((n, i) => ({ title: n, tag: "Output", x, sp: a.sp[i], lines: [["Measured", a.y[i], C.meas, { alpha: .35, width: 1 }], ["True", a.true[i], C.meas, {}], ["Estimated", a.est[i], C.est, {}], ...(cmp ? [["True, no filter", b.true[i], C.bad, { dash: [2, 3], loose: true }]] : [])] })) };
}
function renderCharts() {
  const s = series();
  $("#left-sub").textContent = !s ? "" : test === "data" ? "As recorded, and the filter's estimate." : "The controller's moves, the unseen load and its estimate.";
  $("#right-sub").textContent = !s ? "" : test === "data" ? "Each prediction starts from the state that many steps earlier." : "True values are known only in simulation.";
  for (const [host, list] of [["#left-charts", s?.left], ["#right-charts", s?.right]]) {
    const el = $(host);
    if (!list) { el.innerHTML = `<div class="mw-chart-empty">${models.length ? "No filter built." : `No saved models. <a href="/modeling">Modeling ›</a>`}</div>`; continue; }
    el.innerHTML = list.map(c => `<article class="mw-chart"><div class="mw-chart-head"><span class="mw-chart-title">${esc(c.title)}</span><span class="mw-chart-tag">${esc(c.tag)}</span><span class="mw-chart-legend">${c.lines.map(l => `<span><i class="est-swatch" style="border-color:${l[2]};border-top-style:${l[3].dash ? "dashed" : "solid"};opacity:${l[3].alpha || 1}"></i>${esc(l[0])}</span>`).join("")}</span></div><canvas aria-label="${esc(c.title)} trend"></canvas></article>`).join("");
    list.forEach((c, i) => draw(el.querySelectorAll("canvas")[i], c));
  }
}
function draw(canvas, ch) {
  const dpr = devicePixelRatio || 1, q = canvas.getBoundingClientRect(); if (!q.width || !q.height) return;
  canvas.width = Math.round(q.width * dpr); canvas.height = Math.round(q.height * dpr);
  const c = canvas.getContext("2d"); c.scale(dpr, dpr);
  const W = q.width, H = q.height, L = 52, R = 8, T = 8, B = 18, pw = W - L - R, ph = H - T - B, xm = ch.x.at(-1) || 1;
  const vals = ch.lines.filter(l => !l[3].loose).flatMap(l => l[1]).filter(ok); if (ok(ch.sp)) vals.push(ch.sp);   // a line that runs away doesn't set the scale
  if (!vals.length) return;
  let lo = Math.min(...vals), hi = Math.max(...vals); if (hi - lo < 1e-9) { const p = Math.max(Math.abs(hi) * .05, 1e-3); lo -= p; hi += p; }
  const loose = ch.lines.filter(l => l[3].loose).flatMap(l => l[1]).filter(ok), room = hi - lo;
  if (loose.length) { lo = Math.max(Math.min(lo, ...loose), lo - room); hi = Math.min(Math.max(hi, ...loose), hi + room); }
  const pad = (hi - lo) * .08; lo -= pad; hi += pad;
  const X = v => L + v / xm * pw, Y = v => T + (hi - v) / (hi - lo) * ph, AX = cssVar("--axis");
  c.font = "11px Segoe UI"; c.textBaseline = "middle"; c.lineWidth = 1;
  for (let i = 0; i < 3; i++) { const y = T + ph * i / 2; c.strokeStyle = cssVar("--grid"); c.beginPath(); c.moveTo(L, y); c.lineTo(W - R, y); c.stroke(); c.fillStyle = AX; c.textAlign = "right"; c.fillText(fmt(hi - (hi - lo) * i / 2), L - 5, y); }
  for (let i = 0; i < 3; i++) { c.textAlign = ["left", "center", "right"][i]; c.fillText(i ? dur(xm * i / 2) : "0 s", L + pw * i / 2, H - B / 2); }
  c.save(); c.beginPath(); c.rect(L, T, pw, ph); c.clip();
  if (ok(ch.sp)) { c.strokeStyle = cssVar("--ok"); c.beginPath(); c.moveTo(L, Y(ch.sp)); c.lineTo(W - R, Y(ch.sp)); c.stroke(); }
  for (const [, ys, color, o] of ch.lines) {
    c.strokeStyle = color; c.lineWidth = o.width || 1.6; c.globalAlpha = o.alpha || 1; c.setLineDash(o.dash || []); c.beginPath(); let on = false, py = 0;
    ys.forEach((v, i) => { if (!ok(v)) { on = false; return; } const x = X(ch.x[i] ?? i), y = Y(v); if (!on) { c.moveTo(x, y); on = true; } else { if (o.step) c.lineTo(x, py); c.lineTo(x, y); } py = y; });
    c.stroke(); c.setLineDash([]); c.globalAlpha = 1;
  }
  c.restore();
}

// ---------------------------------------------------------------- windows
function dlg(title, html) { $("#dialog-title").textContent = title; $("#dialog-body").innerHTML = html; $("#mw-dialog").showModal(); }
function theory() {
  dlg("Linear Kalman filter: theory & equations", `<p>The controller predicts from the model's state. The state is not measured: the filter works it out from the outputs, move by move.</p>
    <h3>Before the measurement</h3><pre>x = A x + B (u − u_op) + Bd d
d = d
y_expected = C x + D (u − u_op) + Cd d + y_op</pre>
    <h3>At the measurement</h3><pre>[x, d] = [x, d] + L (y_measured − y_expected)</pre>
    <p>A, B, C, D: the saved model. d: the estimated disturbance. L: the gain, from the discrete Riccati equation.</p>
    <h3>The settings</h3><ul><li>Measurement noise (R): higher means the sensor is trusted less.</li><li>Process noise (Q): higher means the model is trusted less.</li><li>Drift: how fast the disturbance may change. It is what removes offset.</li></ul>
    <h3>Without a filter</h3><p>The controller adds one constant, measured − model, to its predictions. That works for stable processes. It can't hold an unstable one.</p>`);
}
function gains() { dlg("Q, R and gain", `<p>x1 to x${result.check.states}: the model's states, in its own coordinates.</p>${filterMatrices(result.filter)}`); }
function openSave() {
  dlg("Save filter", `<form id="save-form" class="mw-save-form"><label for="save-name">Name</label><input id="save-name" maxlength="120" value="${esc(`Kalman filter · ${result.model.name}`.slice(0, 120))}">
    <p class="mw-save-msg" id="save-msg" role="status"></p><div class="mw-dialog-actions"><button type="button" class="btn" id="save-cancel">Cancel</button><button type="submit" class="btn primary">Save</button></div></form>`);
  $("#save-name").select(); $("#save-cancel").onclick = () => $("#mw-dialog").close();
  $("#save-form").onsubmit = async e => {
    e.preventDefault(); const name = $("#save-name").value.trim();
    if (!name) { $("#save-msg").textContent = "A name is needed."; return; }
    try { const b = await post("/api/estimation/save", { name }); savedId = b.estimator.id; await refresh(); $("#mw-dialog").close(); render(); toast(`Saved: ${b.estimator.name}`); }
    catch (err) { $("#save-msg").textContent = err.message; }
  };
}

// ---------------------------------------------------------------- wiring
async function refresh() { const s = await api("/api/estimation/state"); models = s.models; filters = s.estimators; return s; }
async function init() {
  $("#mw-logo").innerHTML = LOGO; $("#site-nav").outerHTML = siteNav("estimation"); wireTheme(); watchLoop();
  $$("[data-go]").forEach(b => b.onclick = () => goStep(b.dataset.go));
  $("#to-tune").onclick = () => goStep("tune"); $("#build").onclick = () => build(); $("#theory").onclick = theory; $("#details").onclick = gains; $("#save").onclick = openSave;
  $("#model-select").onchange = e => useModel(e.target.value);
  $("#structure-select").onchange = e => { structure = e.target.value; renderLibs(); renderResults(); };
  $("#disturbance").onchange = () => { renderDrift(); renderResults(); };
  $("#ahead").oninput = renderResults;
  $("#show-without").onchange = renderCharts;
  $$("#tests [data-test]").forEach(b => b.onclick = () => { test = b.dataset.test; renderResults(); renderCharts(); });
  $("#mw-dialog").addEventListener("click", e => { const r = e.currentTarget.getBoundingClientRect(); if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) e.currentTarget.close(); });
  window.addEventListener("resize", renderCharts); window.addEventListener("themechange", renderCharts);
  goStep("setup");
  try {
    const s = await refresh();
    $("#model-select").replaceChildren(...(models.length ? models.map(m => new Option(m.name, m.id)) : [new Option("No saved models", "")]));
    $("#model-select").disabled = !models.length;
    if (!models.length) { render(); return; }
    let want = new URLSearchParams(location.search).get("model");
    try { want ||= s.result?.model.id || localStorage.getItem("apc-est-model"); } catch { }
    if (!models.some(m => m.id === want)) want = models[0].id;
    if (s.result?.model.id === want) { result = s.result; savedId = s.saved; lib = result.library; structure = result.structure; }
    await useModel(want, true);
    if (result) { fill(result.settings, result); renderLibs(); builtKey = JSON.stringify(request()); test = result.data ? "data" : "sim"; chip("Filter built", "ready"); goStep("results"); }
  } catch (e) { toast(e.message); }
}
init();
