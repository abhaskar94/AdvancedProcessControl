import { LOGO } from "/web/logo.js";
import { badFits, biasFact, cssVar, fitLines, renderEstimator, wireFilterWindow, liveOnly, siteNav, wireTheme } from "/web/theme.js";
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
const brk = s => esc(s).replace(/_/g, "_<wbr>");
const WINDOWS = [[10, "10 s"], [60, "1 min"], [600, "10 min"], [1800, "30 min"], [3600, "1 h"], [14400, "4 h"]];
const EP_KEY = "apc-endpoint", DEFAULT_EP = "opc.tcp://localhost:4840/flowreactor/";

let models = [], snap = null, hist = null, proc = null, modelId = null, viewW = 1800, viewSet = false, timer = null, toastTimer, epTouched = false;

async function api(url, options) {
  const r = await fetch(url, options); const body = await r.json();
  if (!r.ok || body.error) throw new Error(body.error || `Request failed (${r.status})`);
  return body;
}
const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
function toast(msg) { const t = $("#mw-toast"); t.textContent = msg; t.classList.add("on"); clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove("on"), 4500); }
const num = v => v === null || v === undefined || v === "" ? "" : String(+(+v).toPrecision(5));
function fmt(v) { if (v === null || v === undefined || !Number.isFinite(+v)) return "—"; const a = Math.abs(v); return a >= 1000 ? (+v).toFixed(0) : a >= 100 ? (+v).toFixed(1) : a >= 10 ? (+v).toFixed(2) : a >= 1 ? (+v).toFixed(3) : (+v).toPrecision(3); }
function dur(s) { return s >= 7200 ? `${(s / 3600).toFixed(1)} h` : s >= 120 ? `${Math.round(s / 60)} min` : s >= 10 || Number.isInteger(s) ? `${Math.round(s)} s` : `${+s.toFixed(2)} s`; }
const p2 = n => String(n).padStart(2, "0");
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const clockOf = ts => { const d = new Date(ts * 1000); return `${d.getDate()} ${MON[d.getMonth()]} ${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`; };
const fmtV = v => v === null || v === undefined ? "—" : typeof v === "boolean" ? (v ? "True" : "False")
  : typeof v === "number" ? (Math.abs(v) >= 1e5 || (v !== 0 && Math.abs(v) < 1e-3) ? v.toExponential(3) : +v.toFixed(Math.abs(v) >= 100 ? 2 : 4) + "") : String(v);
const span = s => s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;
const RATES = [1, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01], rateText = v => v >= 0.1 ? `${v} s` : `${Math.round(v * 1000)} ms`;
const connected = () => proc?.status === "connected";
const tagOf = id => proc?.tags.find(t => t.id === id);

// ---------------------------------------------------------------- models
async function loadModels() {
  models = (await api("/api/models")).models;
  const sel = $("#model-select");
  sel.replaceChildren(...(models.length ? models.map(m => new Option(m.name, m.id)) : [new Option("No saved models", "")]));
  sel.disabled = !models.length;
  if (modelId && models.some(m => m.id === modelId)) sel.value = modelId;
}
async function useModel(id) {
  if (!id) return;
  try {
    const r = await post("/api/live/load", { model: id });
    modelId = id; hist = null;
    if (r.tuned_from_sim) toast("Tuning from Simulation testing.");
    history.replaceState(null, "", `/live?model=${encodeURIComponent(id)}`);
    await poll(true);
  } catch (e) { toast(e.message); if (modelId) $("#model-select").value = modelId; }
}

// ---------------------------------------------------------------- state from the server
async function poll(full = false) {
  clearTimeout(timer);
  try {
    const since = !full && hist ? hist.k.at(-1) ?? -1 : null;
    const s = await api(`/api/live/state${since !== null ? `?since=${since}` : ""}`);
    ctlList = s.controllers || [];
    if (!s.loaded) { snap = null; render(); timer = setTimeout(poll, 1000); return; }
    const restarted = !hist || s.k < (hist.lastK ?? 0) || s.model.id !== hist.model;
    if (restarted && !full && since !== null) return poll(true);
    if (restarted) hist = { model: s.model.id, k: [], t: [], y: [], est: [], raw: [], u: [], advice: [], sp: [], cv_lo: [], cv_hi: [], mv_lo: [], mv_hi: [] };
    for (const key of Object.keys(s.rows)) if (hist[key]) hist[key].push(...s.rows[key]);
    const keep = 20000; if (hist.k.length > keep) for (const key of Object.keys(hist)) if (Array.isArray(hist[key])) hist[key].splice(0, hist.k.length - keep);
    hist.lastK = s.k;
    const first = !snap || restarted;
    snap = s; modelId = s.model.id;
    if (first) {
      $("#model-select").value = modelId; buildTables();
      if (!viewSet) { viewW = (WINDOWS.find(([v]) => v >= 60 * s.Ts) || WINDOWS.at(-1))[0]; showWindows(); }   // about 60 moves in view
    }
    render();
  } catch (e) { $("#live-state").textContent = e.message; $("#live-state").className = "mw-state error"; }
  timer = setTimeout(poll, snap && snap.mode !== "off" && proc?.poll_s < 1 ? 250 : 1000);
}
async function pollProc() {
  try { proc = await api("/api/process/state"); } catch (e) { proc = null; }
  renderProc();
  if (snap) { renderSignals(); renderModes(); }
}

// ---------------------------------------------------------------- page
const MODE_NOTE = { off: "Nothing runs.", advisory: "Moves shown, nothing written.", closed: "Moves written to the process." };
function render() {
  const s = snap, on = !!s;
  renderController();
  $("#show-steps").disabled = !on;
  $("#download").setAttribute("aria-disabled", String(!on));
  if (on) $("#download").href = `/api/models/${s.model.id}`; else $("#download").removeAttribute("href");
  if (!on) {
    $("#live-state").textContent = models.length ? "No model loaded" : "No saved models"; $("#live-state").className = "mw-state";
    $("#model-facts").innerHTML = models.length ? "" : `<div><dt>Models</dt><dd>None saved. ${liveOnly() ? "Load a controller file below." : '<a href="/modeling">Modeling ›</a>'}</dd></div>`;
    $("#file-save").setAttribute("aria-disabled", "true"); $("#file-save").removeAttribute("href"); $("#file-facts").hidden = true;
    $("#mv-charts").innerHTML = $("#cv-charts").innerHTML = `<div class="mw-chart-empty">No model loaded.</div>`;
    $("#mv-table").innerHTML = $("#cv-table").innerHTML = ""; $("#signals").innerHTML = `<p class="mw-muted">No model loaded.</p>`;
    $("#mv-charts").dataset.key = $("#cv-charts").dataset.key = "";
    $("#fit-note").hidden = true; $("#from-sim").disabled = true; $("#from-sim-note").textContent = "";
    $("#check-sec").hidden = $("#sec-start").hidden = true;
    renderModes();
    return;
  }
  document.body.dataset.mode = s.mode;
  const st = $("#live-state");
  st.textContent = s.mode === "off" ? "Off" : `${s.mode === "closed" ? "Closed loop" : "Advisory"} · ${s.status}`;
  st.className = `mw-state ${/error|refused|no good|no connection|not mapped/i.test(s.status) ? "error" : s.mode === "closed" ? "ready" : "fitting"}`;
  $("#clock").textContent = s.t ? `Process time ${clockOf(s.t)}` : "Process time —";
  renderModes(); renderFacts(); renderSignals(); syncInputs(); renderCharts(); renderChecklist(); renderStart();
}
function unmapped() { if (!snap) return []; return [...snap.config.mvs, ...snap.config.cvs].filter(r => !r.tag).map(r => r.name); }
function renderModes() {
  const mode = snap?.mode || "off", gaps = unmapped();
  $$("#modes [data-mode]").forEach(b => {
    const m = b.dataset.mode, onIt = m === mode;
    b.classList.toggle("on", onIt); b.setAttribute("aria-checked", String(onIt));
    b.disabled = !snap || (m === "advisory" && mode === "off" && (!connected() || gaps.length)) || (m === "closed" && mode !== "closed" && (mode !== "advisory" || todo().length > 0));
    if (m === "closed") b.title = mode === "closed" ? "" : todo().length ? `Finish the checklist first: ${todo().join(", ")}` : mode !== "advisory" ? "Run in Advisory first" : "";
  });
  const al = snap?.alert, note = $("#mode-note");
  note.classList.toggle("bad", !!al); note.title = al ? al.why : "";
  if (al) { note.textContent = `Loop opened at ${clockOf(al.t || al.wall)}: ${al.why}`; return; }
  note.textContent = !snap ? "No model loaded" : mode === "off" && !connected() ? "Not connected" :
    mode === "off" && gaps.length ? `Not mapped: ${gaps.join(", ")}` : MODE_NOTE[mode];
}
function renderFacts() {
  const s = snap, m = models.find(x => x.id === s.model.id) || {}, c = s.config;
  const fit = fitLines(m);
  $("#model-facts").innerHTML = [["Name", esc(m.name || s.model.name || "")], ["From", `${esc(m.library || "File")} ${esc(m.structure || "")}`], ["Sample time", `${s.Ts} s`],
    ["Form", `${m.kind === "ss" ? "State space" : "Transfer functions"}, ${s.model.states} states`], ["Validation fit", fit || "—"]]
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  $("#fit-note").hidden = !badFits(m).length;
  renderFromSim();
  renderFile();
  $("#P-time").textContent = `steps · ${dur(c.P * s.Ts)}`; $("#M-time").textContent = `moves · ${dur(c.M * s.Ts)}`;
  const sv = s.solve;
  renderEstimator(s, s.mode === "closed");
  const sp = s.proc_speed, slow = sp && s.mode !== "off" && sp * (s.poll_s || 1) > s.Ts * 1.05;
  $("#ctrl-facts").innerHTML = [["Move every", slow ? `${dur(sp * (s.poll_s || 1))} of process time (one move per reading; process at ${fmt(sp)}× real time)` : `${s.Ts} s of process time`], ["Settling", s.model.stable ? `${dur(c.settle_steps * s.Ts)} (95%, slowest pair)` : "Does not settle by itself"],
    ["Solver", s.mode === "off" ? "—" : sv && sv.solver ? `${{ qpoases: "qpOASES", daqp: "DAQP", scipy: "SciPy SLSQP" }[sv.solver] || sv.solver} · ${sv.ms} ms` : "—"],
    s.mode === "off" ? [s.est ? "Disturbance" : "Bias", "—"] : biasFact(s, fmt)]
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
}

// ---------------------------------------------------------------- signals: variable → tag
let sigKey = "";
function renderSignals() {
  if (!snap) return;
  const c = snap.config, locked = snap.mode !== "off", tags = (proc?.tags || []).filter(t => t.numeric && t.name !== "ClientHeartbeat");
  const key = JSON.stringify([tags.map(t => t.id), c.mvs.map(r => [r.tag, r.role]), c.cvs.map(r => [r.tag, r.smooth]), locked, snap.model.id]);
  if (key !== sigKey) {
    sigKey = key;
    const opts = (cur, writable) => {
      const list = tags.filter(t => !writable || t.writable);
      const known = !cur || list.some(t => t.id === cur);
      const groups = {};
      for (const t of list) (groups[t.folder || "Tags"] ||= []).push(t);
      return `<option value="">${tags.length ? "Choose a tag" : "No tags: not connected"}</option>${known ? "" : `<option value="${esc(cur)}" selected>${esc(cur)} (not on the server)</option>`}` +
        Object.entries(groups).map(([g, ts]) => `<optgroup label="${esc(g)}">${ts.map(t => `<option value="${esc(t.id)}"${t.id === cur ? " selected" : ""}>${esc(t.name)}${t.unit ? ` [${esc(t.unit)}]` : ""}</option>`).join("")}</optgroup>`).join("");
    };
    const row = (g, i, r, kind) => `<div class="live-sig" data-g="${g}" data-i="${i}">
      <div class="live-sig-name"><span class="mw-chart-tag">${kind}</span><b>${brk(r.name)}</b><span class="live-sig-val" data-v="${g}${i}"></span></div>
      <div class="live-sig-ctl"><select class="sig-tag" aria-label="Tag for ${esc(r.name)}"${locked ? " disabled" : ""}>${opts(r.tag, g === "mvs" && r.role === "mv")}</select>
      ${g === "cvs" ? `<label class="live-smooth" title="Smoothing: first-order filter time constant, seconds. 0: none.">Smoothing <input class="sim-in sig-smooth" type="number" min="0" step="any" value="${num(r.smooth)}" aria-label="Smoothing of ${esc(r.name)}, seconds"><small>s</small></label>` : ""}</div></div>`;
    $("#signals").innerHTML = c.mvs.map((r, i) => row("mvs", i, r, r.role === "dv" ? "DV" : "MV")).join("") + c.cvs.map((r, i) => row("cvs", i, r, "CV")).join("");
    $$(".live-sig").forEach(el => {
      const g = el.dataset.g, i = el.dataset.i;
      el.querySelector(".sig-tag").onchange = e => update({ [g]: { [i]: { tag: e.target.value || null } } });
      const sm = el.querySelector(".sig-smooth");
      if (sm) { sm.onchange = () => update({ cvs: { [i]: { smooth: sm.value.trim() } } }, sm); sm.onkeydown = e => { if (e.key === "Enter") sm.blur(); }; }
    });
    $("#signals-note").textContent = locked ? "Tags locked while the controller runs (switch it off to change them). Smoothing applies at once." : "MV: the setpoint tag the controller writes. CV: the measurement it reads, smoothed by a first-order filter (time constant, s; 0: none).";
  }
  [...c.mvs.map((r, i) => ["mvs", i, r]), ...c.cvs.map((r, i) => ["cvs", i, r])].forEach(([g, i, r]) => {
    const el = $(`[data-v="${g}${i}"]`); if (!el) return;
    const t = tagOf(r.tag), v = r.tag && proc?.values?.[r.tag];
    el.textContent = t && v ? `${fmtV(v.v)}${t.unit ? " " + t.unit : ""}` : "";
  });
}
async function update(patch, field) {
  try { await post("/api/live/update", patch); if (field) field.classList.remove("bad"); sigKey = ""; await poll(); }
  catch (e) { toast(e.message); if (field) field.classList.add("bad"); else { sigKey = ""; renderSignals(); } }
}

// ---------------------------------------------------------------- tuning tables
const MV_COLS = [["lo", "Low"], ["hi", "High"], ["dmax", "Max move"], ["wmove", "Move weight"]];
const CV_COLS = [["sp", "Setpoint"], ["wsp", "SP weight"], ["tau", "Response (s)"], ["lo", "Low"], ["hi", "High"]];
const TIPS = { lo: "Low limit", hi: "High limit", dmax: "Largest change in one control interval. Blank: no limit.", wmove: "Move weight: bigger means the MV moves less.",
  sp: "Setpoint, between Low and High. Blank: no setpoint, limits only.", wsp: "Setpoint weight: bigger means this setpoint has more priority. 0: limits only.",
  tau: "Response time: time constant of the reference path from the measurement to the setpoint. 0: straight to the setpoint." };
function cell(group, i, key, v) { return `<td><input class="sim-in" data-g="${group}" data-i="${i}" data-k="${key}" type="number" step="any" value="${num(v)}" title="${TIPS[key]}" aria-label="${TIPS[key]}"${["lo", "hi", "dmax", "sp"].includes(key) ? ` placeholder="none"` : ""}></td>`; }
function buildTables() {
  const c = snap.config;
  $("#mv-table").innerHTML = `<thead><tr><th>Input</th><th>Mode</th><th title="On the process">Value</th>${MV_COLS.map(([k, n]) => `<th title="${TIPS[k]}">${n}</th>`).join("")}</tr></thead><tbody>${c.mvs.map((mv, i) =>
    `<tr><th>${brk(mv.name)}</th><td><select class="sim-mode" data-i="${i}" aria-label="Mode of ${esc(mv.name)}"><option value="auto">Auto</option><option value="manual">Manual</option><option value="dv">DV</option></select></td><td class="num sim-pv" data-mv="${i}"></td>${MV_COLS.map(([k]) => cell("mvs", i, k, mv[k])).join("")}</tr>`).join("")}</tbody>`;
  $("#cv-table").innerHTML = `<thead><tr><th>Output</th><th title="Measured, smoothed">Value</th>${CV_COLS.map(([k, n]) => `<th title="${TIPS[k]}">${n}</th>`).join("")}</tr></thead><tbody>${c.cvs.map((cv, i) =>
    `<tr><th>${brk(cv.name)}</th><td class="num sim-pv" data-cv="${i}"></td>${CV_COLS.map(([k]) => cell("cvs", i, k, cv[k])).join("")}</tr>`).join("")}</tbody>`;
  $$(".sim-table .sim-in[data-g]").forEach(inp => {
    inp.addEventListener("change", () => commit(inp));
    inp.addEventListener("keydown", e => { if (e.key === "Enter") inp.blur(); if (e.key === "Escape") { inp.dataset.dirty = ""; syncInputs(true); inp.blur(); } });
    inp.addEventListener("input", () => inp.dataset.dirty = "1");
  });
  $$(".sim-mode[data-i]").forEach(s => s.onchange = async () => {
    const v = s.value, patch = v === "dv" ? { role: "dv" } : { role: "mv", auto: v === "auto" };
    try { await post("/api/live/update", { mvs: { [s.dataset.i]: patch } }); sigKey = ""; await poll(); } catch (e) { toast(e.message); syncInputs(true); }
  });
  $("#P").value = c.P; $("#M").value = c.M;
}
async function commit(inp) {
  const g = inp.dataset.g, i = inp.dataset.i, k = inp.dataset.k, v = inp.value.trim();
  try { await post("/api/live/update", { [g]: { [i]: { [k]: v === "" ? null : +v } } }); inp.dataset.dirty = ""; inp.classList.remove("bad"); await poll(); }
  catch (e) { inp.classList.add("bad"); toast(e.message); }
}
function syncInputs(force = false) {
  const c = snap.config;
  const follow = !!snap.tracking;
  $$('.sim-table .sim-in[data-g="cvs"][data-k="sp"]').forEach(inp => {
    inp.readOnly = follow; inp.title = follow ? "Follows the process until the loop closes (Bumpless start)." : TIPS.sp;
    if (follow) inp.dataset.dirty = "";
  });
  $$(".sim-table .sim-in[data-g]").forEach(inp => {
    if (!force && (document.activeElement === inp || inp.dataset.dirty)) return;
    inp.value = num(c[inp.dataset.g][+inp.dataset.i][inp.dataset.k]); inp.classList.remove("bad");
  });
  $$(".sim-mode[data-i]").forEach(s => { if (document.activeElement === s && !force) return; const mv = c.mvs[+s.dataset.i]; s.value = mv.role === "dv" ? "dv" : mv.auto ? "auto" : "manual"; });
  const fresh = snap.mode !== "off";
  $$("[data-mv]").forEach(td => td.textContent = fresh ? fmt(snap.now.u[+td.dataset.mv]) : "—");
  $$("[data-cv]").forEach(td => td.textContent = fresh ? fmt(snap.now.y[+td.dataset.cv]) : "—");
  if (force || document.activeElement !== $("#P")) $("#P").value = c.P;
  if (force || document.activeElement !== $("#M")) $("#M").value = c.M;
}

// ---------------------------------------------------------------- charts
function renderCharts() {
  const c = snap.config;
  for (const [host, rows, kind] of [["#mv-charts", c.mvs, "mv"], ["#cv-charts", c.cvs, "cv"]]) {
    const el = $(host);
    if (el.dataset.key !== `${snap.model.id}/${rows.length}`) {
      el.dataset.key = `${snap.model.id}/${rows.length}`;
      el.innerHTML = rows.map((r, i) => `<article class="mw-chart"><div class="mw-chart-head"><span class="mw-chart-title">${esc(r.name)}</span><span class="mw-chart-tag sim-role" data-role="${kind}${i}"></span><span class="mw-chart-legend sim-readout" data-read="${kind}${i}"></span></div><canvas data-chart="${kind}${i}" aria-label="${esc(r.name)} trend"></canvas></article>`).join("");
      el.style.gridTemplateRows = `repeat(${rows.length}, minmax(60px, 1fr))`;
    }
    const fresh = snap.mode !== "off" && hist.k.length;
    rows.forEach((r, i) => {
      el.querySelector(`[data-role="${kind}${i}"]`).textContent = kind === "cv" ? "CV" : r.role === "dv" ? "DV" : r.auto ? "MV · auto" : "MV · manual";
      const adv = snap.mode === "advisory" && snap.advice && kind === "mv" && r.role === "mv" && r.auto ? `<span>Advised <b>${fmt(snap.advice[i])}</b></span>` : "";
      el.querySelector(`[data-read="${kind}${i}"]`).innerHTML = !fresh ? "" : kind === "cv"
        ? `<span>PV <b>${fmt(snap.now.y[i])}</b></span>${r.sp !== null && r.wsp > 0 ? `<span>SP <b>${fmt(r.sp)}</b></span>` : ""}`
        : `<span>Value <b>${fmt(snap.now.u[i])}</b></span>${adv}`;
      draw(el.querySelector(`[data-chart="${kind}${i}"]`), kind, i);
    });
  }
}
function draw(canvas, kind, i) {
  const dpr = devicePixelRatio || 1, rect = canvas.getBoundingClientRect(); if (!rect.width || !rect.height) return;
  canvas.width = Math.round(rect.width * dpr); canvas.height = Math.round(rect.height * dpr);
  const c = canvas.getContext("2d"); c.scale(dpr, dpr);
  const W = rect.width, H = rect.height, L = 50, R = 8, T = 8, B = 17, pw = W - L - R, ph = H - T - B;
  if (!hist.k.length) { c.fillStyle = cssVar("--muted"); c.font = "12px Segoe UI"; c.textAlign = "center"; c.fillText(snap.mode === "off" ? "Controller off" : "Waiting for a reading", W / 2, H / 2); return; }
  const Ts = snap.Ts, kNow = hist.k.at(-1), now = kNow * Ts, pr = snap.mode === "off" ? null : snap.pred, P = snap.config.P;
  const fut = Math.min(P * Ts, viewW * 0.6), x0 = now - viewW, x1 = now + fut;
  const X = t => L + (t - x0) / (x1 - x0) * pw;
  let j0 = hist.k.length - 1; while (j0 > 0 && hist.k[j0] * Ts >= x0) j0--;         // only the rows in view
  const seen = key => hist[key].slice(j0), ht = seen("k").map(k => k * Ts);
  const row = kind === "cv" ? snap.config.cvs[i] : snap.config.mvs[i];
  const meas = seen(kind === "cv" ? "y" : "u").map(r => r[i]);
  const raw = kind === "cv" && (row.smooth || 0) > 0 ? seen("raw").map(r => r[i]) : null;
  const lo = seen(kind === "cv" ? "cv_lo" : "mv_lo").map(r => r[i]), hi = seen(kind === "cv" ? "cv_hi" : "mv_hi").map(r => r[i]);
  const sp = kind === "cv" ? seen("sp").map(r => r[i]) : null;
  const pt = pr ? pr.k.map(k => k * Ts) : [];
  const fy = pr ? (kind === "cv" ? pr.y[i] : pr.plan[i]) : null, fr = pr && kind === "cv" && row.sp !== null && row.wsp > 0 ? pr.ref[i] : null;
  const nowV = meas.at(-1);
  const vals = [];
  const take = (ts, ys) => ys && ys.forEach((v, j) => { if (v !== null && Number.isFinite(v) && ts[j] >= x0 && ts[j] <= x1) vals.push(v); });
  take(ht, meas); take(ht, raw); take(pt, fy); take(pt, fr); take(ht, sp);
  for (const v of [row.lo, row.hi]) if (v !== null && v !== undefined) vals.push(+v);
  if (!vals.length) return;
  let ymin = Math.min(...vals), ymax = Math.max(...vals);
  if (ymax - ymin < 1e-9) { const p = Math.max(Math.abs(ymax) * 0.01, 1e-3); ymin -= p; ymax += p; }
  const pad = (ymax - ymin) * 0.1; ymin -= pad; ymax += pad;
  const Y = v => T + (ymax - v) / (ymax - ymin) * ph;
  const GRID = cssVar("--grid"), AXIS = cssVar("--axis");
  c.font = "11px Segoe UI"; c.textBaseline = "middle";
  c.fillStyle = cssVar("--panel-2"); c.fillRect(X(now), T, W - R - X(now), ph);
  for (let j = 0; j < 3; j++) { const y = T + ph * j / 2, v = ymax - (ymax - ymin) * j / 2; c.strokeStyle = GRID; c.lineWidth = 1; c.beginPath(); c.moveTo(L, y); c.lineTo(W - R, y); c.stroke(); c.fillStyle = AXIS; c.textAlign = "right"; c.fillText(fmt(v), L - 5, y); }
  c.textAlign = "center"; c.fillStyle = AXIS;
  c.fillText(`−${dur(viewW)}`, L + 18, T + ph + B / 2); c.fillText("now", X(now), T + ph + B / 2); c.textAlign = "right"; if (W - R - X(now) > 55) c.fillText(`+${dur(fut)}`, W - R, T + ph + B / 2);
  c.strokeStyle = AXIS; c.setLineDash([2, 3]); c.beginPath(); c.moveTo(X(now), T); c.lineTo(X(now), T + ph); c.stroke(); c.setLineDash([]);
  const line = (ts, ys, color, { dash = [], width = 1.5, step = false, alpha = 1 } = {}) => {
    if (!ys) return; c.strokeStyle = color; c.lineWidth = width; c.globalAlpha = alpha; c.setLineDash(dash); c.beginPath(); let on = false, py = null;
    for (let j = 0; j < ys.length; j++) {
      const v = ys[j]; if (v === null || v === undefined || !Number.isFinite(v)) { on = false; continue; }
      const x = X(ts[j]), y = Y(v);
      if (!on) { c.moveTo(x, y); on = true; } else { if (step) c.lineTo(x, py); c.lineTo(x, y); }
      py = y;
    }
    c.stroke(); c.setLineDash([]); c.globalAlpha = 1;
  };
  c.save(); c.beginPath(); c.rect(L, T, pw, ph); c.clip();
  const BAD = cssVar("--bad"), OK = cssVar("--ok");
  line([...ht, x1], [...lo, row.lo ?? null], BAD, { dash: [5, 3], width: 1, step: true });
  line([...ht, x1], [...hi, row.hi ?? null], BAD, { dash: [5, 3], width: 1, step: true });
  if (sp) line([...ht, now], [...sp, row.wsp > 0 ? row.sp : null], OK, { width: 1.2, step: true });
  if (fr) line([now, ...pt], [nowV, ...fr], OK, { width: 1.2, dash: [2, 2] });
  if (raw) line(ht, raw, cssVar("--meas"), { width: 1, alpha: 0.35 });
  if (kind === "cv" && snap.est) line(ht, seen("est").map(r => r[i]), cssVar("--est"), { width: 1.4 });
  line(ht, meas, cssVar("--meas"), { step: kind === "mv", width: 1.6 });
  if (fy) line([now, ...pt], [nowV, ...fy], cssVar("--pred"), { dash: [6, 3], width: 1.8, step: kind === "mv" });
  c.restore();
}

// ---------------------------------------------------------------- step responses
async function showSteps() {
  try {
    const s = await api("/api/live/steps");
    $("#dialog-title").textContent = "Step responses";
    const nu = s.inputs.length;
    $("#dialog-body").innerHTML = `<p>Change in each output after a unit step in each input, from the saved model. Horizon ${dur(s.n * s.Ts)}.${s.stable ? "" : " The model is not stable: responses do not settle."}</p>
      <div class="sim-steps" style="grid-template-columns:110px repeat(${nu},minmax(150px,1fr))"><div></div>${s.inputs.map(n => `<div class="sim-steps-h">${esc(n)}</div>`).join("")}
      ${s.outputs.map((o, i) => `<div class="sim-steps-h row">${esc(o)}</div>${s.inputs.map((n, j) => `<div class="sim-step-cell"><small>Gain ${fmt(s.gains[i][j])}</small><canvas data-i="${i}" data-j="${j}"></canvas></div>`).join("")}`).join("")}</div>`;
    $("#mw-dialog").classList.add("wide"); $("#mw-dialog").showModal();
    $$("#dialog-body canvas").forEach(cv => drawStep(cv, s.s[+cv.dataset.i][+cv.dataset.j], s.Ts));
  } catch (e) { toast(e.message); }
}
function drawStep(canvas, ys, Ts) {
  const dpr = devicePixelRatio || 1, rect = canvas.getBoundingClientRect(); canvas.width = rect.width * dpr; canvas.height = rect.height * dpr;
  const c = canvas.getContext("2d"); c.scale(dpr, dpr); const W = rect.width, H = rect.height, L = 4, T = 4, pw = W - 8, ph = H - 18;
  const v = ys.filter(Number.isFinite); let a = Math.min(0, ...v), b = Math.max(0, ...v); if (b - a < 1e-12) { a -= 1; b += 1; }
  const Y = y => T + (b - y) / (b - a) * ph, X = k => L + k / (ys.length - 1) * pw;
  c.strokeStyle = cssVar("--grid"); c.beginPath(); c.moveTo(L, Y(0)); c.lineTo(W - 4, Y(0)); c.stroke();
  c.strokeStyle = cssVar("--meas"); c.lineWidth = 1.6; c.beginPath(); ys.forEach((y, k) => k ? c.lineTo(X(k), Y(y)) : c.moveTo(X(k), Y(y))); c.stroke();
  c.fillStyle = cssVar("--axis"); c.font = "10px Segoe UI"; c.textAlign = "right"; c.fillText(dur((ys.length - 1) * Ts), W - 4, H - 5);
}

// ---------------------------------------------------------------- the process: connection, all tags, recording
const DOT = { connected: "ok", connecting: "warn", error: "bad" };
function renderProc() {
  const s = proc;
  if (!s) { $("#c-dot").className = "dot bad"; $("#c-text").textContent = "The APC tool's server isn't answering."; return; }
  $("#c-dot").className = "dot " + (DOT[s.status] || ""); $("#c-text").textContent = s.message;
  if (s.endpoint && !epTouched && document.activeElement !== $("#ep")) $("#ep").value = s.endpoint;
  renderRate();
  $("#stop").disabled = s.status === "disconnected"; $("#all-tags").disabled = !s.tags.length;
  $("#go").classList.toggle("primary", s.status === "disconnected" || s.status === "error");
  const r = s.recording;
  $("#rec").innerHTML = [["Samples", r.rows > 1 ? `${r.rows.toLocaleString()} over ${span(r.span_s)}` : r.rows ? "1" : "None yet"], ["Tags", r.tags || "—"]]
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  $("#to-mod").disabled = $("#clr").disabled = !r.rows;
  $("#dl").setAttribute("aria-disabled", String(!r.rows));
  if ($("#mw-dialog").open && $("#mw-dialog").dataset.view === "tags") fillTags();
}
function renderRate() {
  const s = proc, sel = $("#rate"), note = $("#rate-note"), t = s.status === "connected" ? s.timing : null;
  if (document.activeElement !== sel) sel.value = String(s.poll_s);
  const behind = t && t.median > 1200 * s.poll_s, sp = snap?.proc_speed || 1;
  const slow = snap && s.status === "connected" && s.poll_s * sp > snap.Ts * 1.05;
  note.classList.toggle("warn", !!(behind || slow));
  note.textContent = behind ? `Can't keep up: a reading every ${t.median.toFixed(1)} ms.`
    : slow ? `Slower than the model's move of ${rateText(snap.Ts)}.`
    : t ? `Measured: ${t.median.toFixed(1)} ms, 99% within ${t.p99.toFixed(1)} ms.` : "";
}
function showWindows() {
  $("#windows").replaceChildren(...WINDOWS.map(([v, t]) => { const b = document.createElement("button"); b.textContent = t; b.classList.toggle("on", v === viewW); b.onclick = () => { viewW = v; viewSet = true; showWindows(); if (snap) renderCharts(); }; return b; }));
}
let tagKey = "";
function showTags() {
  $("#dialog-title").textContent = "All tags";
  $("#dialog-body").innerHTML = `<p class="mw-muted" id="w-msg" role="status" aria-live="polite">Writes are accepted only when the process allows them.</p><div class="live-tagwrap"><table class="pr-table"><thead><tr><th>Tag</th><th class="r">Value</th><th>Unit</th><th>Range</th><th>Write</th></tr></thead><tbody id="tags"></tbody></table></div>`;
  tagKey = ""; fillTags();
  $("#mw-dialog").dataset.view = "tags"; $("#mw-dialog").classList.add("wide"); $("#mw-dialog").showModal();
}
function fillTags() {
  const s = proc, body = $("#tags"); if (!s || !body) return;
  const key = s.tags.map(t => t.id).join("|");
  if (key !== tagKey) {
    tagKey = key;
    const groups = {};
    for (const t of s.tags) (groups[t.folder || "(top)"] ||= []).push(t);
    body.innerHTML = Object.entries(groups).map(([g, list]) => `<tr class="grp"><th colspan="5">${esc(g)}</th></tr>` + list.map(t => `
      <tr data-id="${esc(t.id)}"><td class="tag"><b>${esc(t.name)}</b>${t.desc ? `<small>${esc(t.desc)}</small>` : ""}</td>
      <td class="r num v">—</td><td>${esc(t.unit)}</td><td class="num">${t.lo !== null && t.hi !== null ? `${fmtV(t.lo)} – ${fmtV(t.hi)}` : ""}</td>
      <td>${t.writable ? `<form class="pr-w"><input aria-label="New value for ${esc(t.name)}" autocomplete="off"><button class="btn small" type="submit">Set</button></form>` : `<span class="ro">Read only</span>`}</td></tr>`).join("")).join("");
    body.querySelectorAll("form.pr-w").forEach(f => f.addEventListener("submit", async e => {
      e.preventDefault();
      const id = f.closest("tr").dataset.id, t = s.tags.find(x => x.id === id), inp = f.querySelector("input"), raw = inp.value.trim(), msg = $("#w-msg");
      if (raw === "") { inp.classList.add("bad"); msg.textContent = "Type a value first."; return; }
      try { const r = await post("/api/process/write", { id, value: raw }); inp.value = ""; inp.classList.remove("bad"); msg.textContent = `${t.name} set to ${fmtV(r.value)} ${t.unit}`; }
      catch (err) { inp.classList.add("bad"); msg.textContent = err.message; }
    }));
  }
  for (const tr of body.querySelectorAll("tr[data-id]")) { const v = s.values[tr.dataset.id]; tr.querySelector(".v").textContent = v ? fmtV(v.v) : "—"; }
}

// ---------------------------------------------------------------- wiring
async function setMode(mode) {
  if (!snap || mode === snap.mode) return;
  if (mode === "closed") {
    const mvs = snap.config.mvs.filter(m => m.role === "mv" && m.auto).map(m => `${m.name} → ${tagOf(m.tag)?.name || m.tag}`);
    const bad = badFits(models.find(x => x.id === snap.model.id) || {});
    const warn = bad.length ? `\n\nValidation fit below 0 (predictions worse than the data's mean):\n${bad.join("\n")}` : "";
    const loose = !snap.model.stable && !snap.est ? "\n\nUnstable model without a Kalman filter: the controller can't hold it." : "";
    const sps = snap.config.cvs.filter(c => c.sp !== null && c.wsp > 0).map(c => `${c.name}: ${fmt(c.sp)}`);
    const start = sps.length ? `\n\nSetpoints held at:\n${sps.join("\n")}` : "";
    if (!confirm(`Switch APC on (Closed loop)? Every ${snap.Ts} s the controller writes:\n${mvs.join("\n")}${start}${warn}${loose}`)) return;
  }
  try { await post("/api/live/mode", { mode }); sigKey = ""; await poll(); } catch (e) { toast(e.message); }
}
// ---------------------------------------------------------------- tuning from Simulation testing
function renderFromSim() {
  const i = snap.sim_tuning || {}, b = $("#from-sim"), n = $("#from-sim-note");
  const closed = snap.mode === "closed";
  b.disabled = !i.ok || closed;
  n.textContent = !i.ok ? i.why : i.matches ? "Same as Simulation testing." : closed ? "Differs from Simulation testing. Locked in Closed loop."
    : i.same_model ? "Differs from Simulation testing." : `Differs from Simulation testing (model ${i.from}).`;
  b.title = "Horizons, weights, limits, max moves and response times. Not tags, smoothing or setpoints.";
}
// ---------------------------------------------------------------- the controller file: save, load
// ---------------------------------------------------------------- saved controllers: open, save, start
let ctlList = [];
function renderController() {
  const s = snap, c = s?.controller, off = !s || s.mode === "off", tick = id => s?.checklist?.find(x => x.id === id)?.done;
  $("#ctl-name").textContent = !s ? "No controller open" : c ? c.name : "Controller not saved";
  $("#ctl-name").title = $("#ctl-name").textContent;
  $("#ctl-name").dataset.changed = c?.changed ? "1" : "";
  $("#ctl-open").disabled = !off; $("#ctl-open").title = off ? "" : "Switch the controller off first";
  $("#ctl-save").disabled = !s || (c && !c.changed);
  $("#ctl-save").textContent = c && !c.changed ? "Saved" : c ? "Save changes" : "Save controller";
  $("#ctl-start").hidden = !(c && off);
  const why = !c ? "" : c.changed ? "Save the changes first" : !tick("connect") ? "Not connected to the process" : !tick("tuning") || !tick("signals") ? "Finish the checklist first" : "";
  $("#ctl-start").disabled = !!why || busyStart; $("#ctl-start").title = why;
}
function openList() {
  dlg("Open controller", ctlList.length ? `<div class="live-ctls">${ctlList.map(c => `<div class="live-ctl-row"><div><b>${esc(c.name)}</b>
      <small>${brk(c.endpoint || "No process address")}</small><small>${esc(c.model)}${c.filter ? ` · ${esc(c.filter)}` : " · no Kalman filter"} · saved ${esc(c.saved.replace("T", " ").slice(0, 16))}</small></div>
      <button class="btn small" data-cdel="${c.id}" type="button" aria-label="Delete ${esc(c.name)}">Delete</button><button class="btn primary" data-copen="${c.id}" type="button">Open</button></div>`).join("")}</div>
      <p class="mw-muted">Opens Off and connects to its process. Nothing is written until it is started.</p>` : `<p>No saved controllers. Save controller, at the top of this page, keeps the open one.</p>`);
  $$("[data-copen]").forEach(b => b.onclick = () => openController(b.dataset.copen));
  $$("[data-cdel]").forEach(b => b.onclick = async () => {
    const c = ctlList.find(x => x.id === b.dataset.cdel);
    if (!confirm(`Delete the saved controller "${c.name}"? The file is removed and cannot be recovered. Its model and Kalman filter stay saved.`)) return;
    try { await post("/api/live/controllers/delete", { id: c.id }); await poll(true); openList(); } catch (e) { toast(e.message); }
  });
}
async function openController(id, replace = false) {
  const now = snap?.controller;
  if (!replace && now?.changed && !confirm(`"${now.name}" has changes that are not saved. Open without saving them?`)) return;
  try {
    const r = await post("/api/live/controllers/open", { id, replace: replace || !!now?.changed });
    if (r.ask) { if (confirm(`${r.ask} Continue?`)) await openController(id, true); return; }
    $("#mw-dialog").close(); $("#ep").value = r.endpoint; epTouched = true;
    modelId = r.model; hist = null; sigKey = ""; history.replaceState(null, "", `/live?model=${encodeURIComponent(r.model)}`);
    await loadModels(); await poll(true); syncInputs(true); await pollProc();
    toast(`Opened, Off: ${r.name}`);
  } catch (e) { toast(e.message); }
}
function saveController() {
  const c = snap.controller;
  dlg("Save controller", `<form id="ctl-form" class="mw-save-form"><label for="ctl-new">Name</label><input id="ctl-new" maxlength="120" value="${esc(c ? c.name : snap.model.name || "")}">
    <p class="mw-muted">Keeps the model, Kalman filter, tuning, tags, setpoints, reading rate and process address together.</p><p class="mw-save-msg" id="ctl-msg" role="status"></p>
    <div class="mw-dialog-actions"><button type="button" class="btn" id="ctl-cancel">Cancel</button>${c ? `<button type="button" class="btn" id="ctl-as">Save as new</button>` : ""}<button type="submit" class="btn primary">${c ? "Save changes" : "Save"}</button></div></form>`);
  $("#ctl-new").select(); $("#ctl-cancel").onclick = () => $("#mw-dialog").close();
  const go = async id => { try { const r = await post("/api/live/controllers/save", { name: $("#ctl-new").value, id }); $("#mw-dialog").close(); await poll(); toast(`Saved: ${r.name}`); } catch (e) { $("#ctl-msg").textContent = e.message; } };
  $("#ctl-form").onsubmit = e => { e.preventDefault(); go(c?.id); };
  if (c) $("#ctl-as").onclick = () => go(null);
}
let busyStart = false;
async function startController() {
  const track = snap.track, rows = snap.start.map(r => `<tr><td class="var"><span class="mw-chart-tag">${r.kind}</span> ${brk(r.name)}</td><td>${fmt(r.process)}</td><td>${r.kind === "CV" ? fmt(r.ctrl) : "—"}</td><td class="note">${esc(r.note)}</td></tr>`).join("");
  dlg("Start controller?", `<p><b>${esc(snap.controller.name)}</b> goes to Closed loop and writes the MVs every ${snap.Ts} s.</p>
    <div class="live-review"><table><thead><tr><th>Variable</th><th>On the process</th><th>Setpoint</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>
    <p class="mw-muted">${track ? "Setpoints start at the measurements." : "Setpoints: as saved."}</p>
    <div class="mw-dialog-actions"><button class="btn" id="st-no" type="button">Cancel</button><button class="btn primary" id="st-yes" type="button">Start: Closed loop</button></div>`);
  $("#st-no").onclick = () => $("#mw-dialog").close();
  $("#st-yes").onclick = async () => {
    $("#mw-dialog").close(); busyStart = true; renderController();
    try {
      await post("/api/live/confirm", { step: "start", ok: true });
      await post("/api/live/mode", { mode: "advisory" });
      const k0 = Date.now(); let s;                              // one solved move in Advisory before the first write
      do { await new Promise(r => setTimeout(r, 60)); s = await api("/api/live/state?since=999999999"); } while (!(s.solve?.ok && s.checklist.find(x => x.id === "advisory").done && s.status === "Solved") && Date.now() - k0 < 20000);
      if (s.status !== "Solved") throw new Error(`Stays in Advisory: ${s.status}`);
      await post("/api/live/mode", { mode: "closed" });
    } catch (e) { toast(e.message); }
    busyStart = false; sigKey = ""; await poll();
  };
}
function renderFile() {
  const a = $("#file-save"), f = $("#file-facts"), src = snap.source;
  a.setAttribute("aria-disabled", "false"); a.href = "/api/live/file";
  f.hidden = !src;
  if (src) f.innerHTML = [["Loaded from", brk(src.name)], ["Saved", esc((src.saved || "—").replace("T", " ").slice(0, 16))], ["Process", brk(snap.endpoint || "—")]]
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  $("#file-load").disabled = snap.mode !== "off";
  $("#file-load").title = snap.mode !== "off" ? "Switch the controller off first" : "";
}
async function loadFile(file) {
  try {
    const r = await post("/api/live/file", { text: await file.text() });
    if (r.endpoint) { $("#ep").value = r.endpoint; epTouched = true; }
    modelId = r.model; hist = null; sigKey = ""; history.replaceState(null, "", `/live?model=${encodeURIComponent(r.model)}`);
    await loadModels(); await poll(true); syncInputs(true);
    toast(`Controller loaded, Off.${r.added ? " Model added to the saved models." : ""}`);
  } catch (e) { toast(e.message); }
}
// ---------------------------------------------------------------- Transfer to process: review, then the checklist
const KEPT = "Not changed: tags, smoothing, setpoints, MV/DV roles and Auto/Manual.";
function dlg(title, html) {
  $("#dialog-title").textContent = title; $("#dialog-body").innerHTML = html;
  $("#mw-dialog").dataset.view = "transfer"; if (!$("#mw-dialog").open) $("#mw-dialog").showModal();
}
async function review(id, arrived = false) {
  if (snap && !snap.checklist && !arrived) {
    try { await post("/api/live/from-sim"); toast("Tuning from Simulation testing."); await poll(); syncInputs(true); } catch (e) { toast(e.message); }
    return;
  }
  let r;
  try { r = await api(`/api/live/transfer?model=${encodeURIComponent(id)}`); }
  catch (e) { toast(e.message); if (arrived) await openModel(id); return; }
  if (!r.ok) {
    dlg("Transfer to process", `<p>${esc(r.why)}</p><div class="mw-dialog-actions"><button class="btn primary" id="t-close" type="button">Close</button></div>`);
    $("#t-close").onclick = () => $("#mw-dialog").close();
    if (arrived && /no tuning/i.test(r.why)) await openModel(id);
    return;
  }
  if (!r.exists) return doTransfer(id, true, `Tuning from Simulation testing: ${r.changes.length} settings.`);
  if (!r.changes.length) return doTransfer(id, false, "Live control already has Simulation testing's tuning.");
  const src = r.saved ? `saved ${r.saved.replace("T", " ").slice(0, 16)}` : "open now";
  const show = v => v === null || v === undefined ? "none" : typeof v === "string" ? esc(v) : Number.isInteger(v) ? String(v) : esc(String(+(+v).toPrecision(6)));
  dlg("Overwrite controller settings?", `<p>Live control already has settings for <b>${esc(r.model_name)}</b>. Simulation testing (${esc(src)}${r.same_model ? "" : `, model ${esc(r.from)}`}) changes ${r.changes.length}:</p>
    <div class="live-review"><table><thead><tr><th>Variable</th><th>Setting</th><th>Live control now</th><th>From Simulation testing</th></tr></thead><tbody>
    ${r.changes.map(c => `<tr><td class="var">${c.kind ? `<span class="mw-chart-tag">${c.kind}</span> ` : ""}${brk(c.var)}</td><td>${esc(c.field)}</td><td>${show(c.now)}</td><td class="new">${show(c.new)}</td></tr>`).join("")}
    </tbody></table></div><p>${KEPT}</p>
    <div class="mw-dialog-actions"><button class="btn" id="t-keep" type="button">Keep current settings</button><button class="btn primary" id="t-over" type="button">Overwrite controller settings</button></div>`);
  $("#mw-dialog").classList.add("wide");
  $("#t-keep").onclick = () => doTransfer(id, false, "Current settings kept.");
  $("#t-over").onclick = () => doTransfer(id, true, `Overwritten: ${r.changes.length} settings from Simulation testing.`);
}
async function doTransfer(id, overwrite, msg) {
  try {
    await post("/api/live/transfer", { model: id, overwrite });
    if ($("#mw-dialog").open && $("#mw-dialog").dataset.view === "transfer") $("#mw-dialog").close();
    modelId = id; hist = null; history.replaceState(null, "", `/live?model=${encodeURIComponent(id)}`);
    await loadModels(); await poll(true); syncInputs(true); toast(msg);
  } catch (e) { toast(e.message); }
}
async function openModel(id) {
  const s = await api("/api/live/state");
  if (!s.loaded || s.model.id !== id) await useModel(id); else await poll(true);
}
const todo = () => (snap?.checklist || []).filter(i => !i.done && !["advisory", "closed"].includes(i.id)).map(i => i.label);
const SEC = { tuning: "#sec-tuning", connect: "#sec-connect", signals: "#sec-signals", start: "#sec-start", remote: "#sec-connect", advisory: "#modes", closed: "#modes" };
function goTo(id) {
  const el = $(SEC[id]); if (!el) return;
  el.scrollIntoView({ block: "nearest", behavior: "smooth" });
  el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash");
}
async function confirmStep(step) {
  try { await post("/api/live/confirm", { step }); await poll(); } catch (e) { toast(e.message); }
}
// tuning that did not come from Simulation testing is checked by eye, not reviewed against it
const ownTuning = () => !!snap.source || liveOnly();
const ACTION = {
  tuning: ["Review tuning", () => review(snap.model.id)],
  connect: ["Connect", () => { goTo("connect"); $("#go").focus(); }],
  signals: ["Signals checked", () => confirmStep("signals")],
  start: ["Review start values", () => goTo("start")],
  remote: null,
  advisory: ["Start Advisory", () => setMode("advisory")],
  closed: ["Switch APC on", () => setMode("closed")],
};
let ckKey = "";
function renderChecklist() {
  const list = snap.checklist;
  $("#check-sec").hidden = !list;
  if (!list) return;
  const cur = list.find(i => !i.done), key = JSON.stringify([list, snap.mode]);
  if (key === ckKey) return;
  ckKey = key;
  $("#checklist").innerHTML = list.map(i => {
    const now = i === cur, a = now && (i.id === "signals" && unmapped().length ? ["Map signals", () => goTo("signals")] : i.id === "tuning" && ownTuning() ? ["Tuning checked"] : ACTION[i.id]);
    const blocked = now && i.id === "closed" && snap.mode !== "advisory";
    return `<li class="${i.done ? "done" : ""}${now ? " now" : ""}" data-id="${i.id}"><span class="tick" aria-hidden="true"></span>
      <span class="lbl"><a href="#" data-go="${i.id}">${esc(i.label)}</a><span class="sr">${i.done ? " (done)" : now ? " (next)" : ""}</span></span>
      ${!i.done && i.why ? `<span class="why">${esc(i.why)}</span>` : ""}
      ${a && !blocked ? `<button class="btn small ${i.id === "closed" ? "" : "primary"} act" type="button" data-act="${i.id}">${a[0]}</button>` : ""}</li>`;
  }).join("") + (list.every(i => i.done) ? `<li class="done-all"><span></span><span class="why">APC on: the controller writes the MVs every ${snap.Ts} s.</span></li>` : "");
  $$("#checklist [data-go]").forEach(a => a.onclick = e => { e.preventDefault(); goTo(a.dataset.go); });
  $$("#checklist [data-act]").forEach(b => b.onclick = () => b.dataset.act === "signals" && unmapped().length ? goTo("signals") : b.dataset.act === "tuning" && ownTuning() ? confirmStep("tuning") : ACTION[b.dataset.act][1]());
}
function renderStart() {
  const rows = snap.start;
  $("#sec-start").hidden = !rows;
  if (!rows) return;
  const tr = $("#track"); if (document.activeElement !== tr) tr.checked = !!snap.track;
  const head = `<thead><tr><th>Variable</th><th title="On the process: the MV's setpoint tag, the CV's measurement">Process</th><th title="Where the controller starts: the MV value, the CV setpoint">Controller</th></tr></thead>`;
  $("#start-table").innerHTML = head + "<tbody>" + rows.map(r => `<tr class="${r.note ? "has-note" : ""}"><th><span class="mw-chart-tag">${r.kind}</span> ${brk(r.name)}${r.tag ? `<small>${esc(r.tag)}</small>` : ""}</th>
    <td>${fmt(r.process)}</td><td>${r.kind === "CV" ? (r.ctrl === null ? "none" : `SP ${fmt(r.ctrl)}`) : fmt(r.ctrl)}</td></tr>${r.note ? `<tr class="note"><td colspan="3">${esc(r.note)}</td></tr>` : ""}`).join("") + "</tbody>";
  const st = (snap.checklist || []).find(i => i.id === "start"), ready = (snap.checklist || []).filter(i => ["tuning", "connect", "signals"].includes(i.id)).every(i => i.done);
  const ok = $("#start-ok");
  ok.hidden = !st || st.done || snap.mode === "closed"; ok.disabled = !ready; ok.classList.toggle("primary", ready);
  ok.title = ready ? "The controller starts from these values" : "Finish the steps above it in the checklist first";
  $("#start-state").textContent = !st ? "" : st.done ? (snap.mode === "closed" ? "" : "Confirmed.") : ready ? "" : "After the signals are checked.";
  $("#start-note").textContent = snap.mode === "closed" ? "Loop closed: setpoints held where they were, then as typed." :
    snap.track ? "MV values come from their setpoint tags. CV setpoints follow the measurements; they hold when the loop closes." :
    "MV values come from their setpoint tags. CV setpoints as typed in the tuning table.";
}
function wire() {
  $("#from-sim").onclick = () => snap && review(snap.model.id);
  $("#track").onchange = e => update({ track: e.target.checked });
  $("#start-ok").onclick = () => confirmStep("start");
  showWindows();
  $("#rate").replaceChildren(...RATES.map(v => new Option(rateText(v), String(v))));
  $("#rate").onchange = async e => {
    try { await post("/api/process/rate", { read_every_s: +e.target.value }); } catch (err) { toast(err.message); }
    e.target.blur(); await pollProc();
  };
  $$("#modes [data-mode]").forEach(b => b.onclick = () => setMode(b.dataset.mode));
  $("#model-select").onchange = e => useModel(e.target.value);
  for (const id of ["P", "M"]) $("#" + id).addEventListener("change", async () => {
    try { await post("/api/live/update", { P: +$("#P").value, M: +$("#M").value }); await poll(); } catch (e) { toast(e.message); syncInputs(true); }
  });
  $("#file-save").addEventListener("click", e => { if ($("#file-save").getAttribute("aria-disabled") === "true") e.preventDefault(); });
  $("#ctl-open").onclick = openList; $("#ctl-save").onclick = saveController; $("#ctl-start").onclick = startController;
  $("#file-load").onclick = () => $("#file-in").click();
  $("#file-in").onchange = async e => { const f = e.target.files[0]; e.target.value = ""; if (f) await loadFile(f); };
  $("#est").onchange = async e => { const v = e.target.value; e.target.blur(); await update({ est: v || null }); };
  wireFilterWindow("/api/live", (title, html) => { dlg(title, html); $("#mw-dialog").classList.add("wide"); });
  $("#show-steps").onclick = showSteps;
  $("#all-tags").onclick = showTags;
  $("#ep").value = (() => { try { return localStorage.getItem(EP_KEY) || DEFAULT_EP; } catch { return DEFAULT_EP; } })();
  $("#ep").addEventListener("input", () => { epTouched = true; });
  $("#conn").addEventListener("submit", async e => {
    e.preventDefault(); const ep = $("#ep").value.trim();
    try { await post("/api/process/connect", { endpoint: ep }); try { localStorage.setItem(EP_KEY, ep); } catch { } epTouched = false; }
    catch (err) { $("#c-text").textContent = err.message; $("#c-dot").className = "dot bad"; }
    pollProc();
  });
  $("#stop").onclick = async () => {
    if (snap && snap.mode === "closed" && !confirm("Disconnect while the loop is closed? The controller drops to Advisory and writes nothing.")) return;
    await post("/api/process/disconnect"); pollProc();
  };
  const note = (t, link) => { $("#rec-note").innerHTML = esc(t) + (link ? ' <a href="/modeling">Open Modeling</a>' : ""); };
  $("#clr").onclick = async () => { await post("/api/process/recording/clear"); note("Recording cleared."); pollProc(); };
  $("#to-mod").onclick = async () => { try { const r = await post("/api/process/recording/to-modeling"); note(`Loaded into Modeling: ${r.dataset.rows ?? ""} samples.`, true); } catch (err) { note(err.message); } };
  $("#dl").addEventListener("click", e => { if ($("#dl").getAttribute("aria-disabled") === "true") e.preventDefault(); });
  $("#download").addEventListener("click", e => { if ($("#download").getAttribute("aria-disabled") === "true") e.preventDefault(); });
  $("#mw-dialog").addEventListener("close", () => { $("#mw-dialog").classList.remove("wide"); $("#mw-dialog").dataset.view = ""; });
  $("#mw-dialog").addEventListener("click", e => { const r = e.currentTarget.getBoundingClientRect(); if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) e.currentTarget.close(); });
  const redraw = () => { if (snap) renderCharts(); };
  window.addEventListener("resize", redraw); window.addEventListener("themechange", redraw);
}

async function init() {
  $("#mw-logo").innerHTML = LOGO; $("#site-nav").outerHTML = siteNav("live"); wireTheme(); wire();
  if (liveOnly()) $(".mw-brand").href = "/live", $(".mw-brand").title = "";
  await pollProc(); setInterval(pollProc, 1000);
  try {
    await loadModels();
    const qs = new URLSearchParams(location.search), want = qs.get("model");
    const s = await api("/api/live/state");
    if (want && qs.get("transfer") && models.some(m => m.id === want)) {
      history.replaceState(null, "", `/live?model=${encodeURIComponent(want)}`);
      if (s.loaded) await poll(true);
      await review(want, true);
    }
    else if (want && (!s.loaded || s.model.id !== want) && models.some(m => m.id === want)) await useModel(want);
    else if (s.loaded) await poll(true);
    else if (s.last && models.some(m => m.id === s.last)) await useModel(s.last);
    else if (models.length) await useModel(models[0].id);
    else { await poll(true); }
    if (!want && proc?.status !== "connected" && (!snap || snap.mode === "off") && ctlList.length) openList();   // a fresh start: which controller?
    if (snap?.endpoint && proc?.status === "disconnected" && !epTouched) { $("#ep").value = snap.endpoint; epTouched = true; }
  } catch (e) { toast(e.message); }
}
init();
