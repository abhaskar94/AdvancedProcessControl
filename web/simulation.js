import { LOGO } from "/web/logo.js";
import { badFits, biasFact, cssVar, fitLines, renderEstimator, wireFilterWindow, siteNav, watchLoop, wireTheme } from "/web/theme.js";
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
const brk = s => esc(s).replace(/_/g, "_<wbr>");
const SPEEDS = [[1, "1×"], [5, "5×"], [20, "20×"], [60, "60×"], [0, "Max"]];
const WINDOWS = [[10, "10 s"], [60, "1 min"], [600, "10 min"], [1800, "30 min"], [3600, "1 h"], [14400, "4 h"]];

let models = [], snap = null, hist = null, modelId = null, plantId = null, viewW = 1800, viewFor = null, timer = null, toastTimer;

async function api(url, options) {
  const r = await fetch(url, options); const body = await r.json();
  if (!r.ok || body.error) throw new Error(body.error || `Request failed (${r.status})`);
  return body;
}
const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
function toast(msg) { const t = $("#mw-toast"); t.textContent = msg; t.classList.add("on"); clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove("on"), 3500); }
const num = v => v === null || v === undefined || v === "" ? "" : String(+(+v).toPrecision(5));
function fmt(v) { if (v === null || v === undefined || !Number.isFinite(+v)) return "—"; const a = Math.abs(v); return a >= 1000 ? (+v).toFixed(0) : a >= 100 ? (+v).toFixed(1) : a >= 10 ? (+v).toFixed(2) : a >= 1 ? (+v).toFixed(3) : (+v).toPrecision(3); }
function clock(s) { s = Math.max(0, Math.round(s)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60; return `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}`; }
function dur(s) { return s >= 7200 ? `${(s / 3600).toFixed(1)} h` : s >= 120 ? `${Math.round(s / 60)} min` : s >= 10 || Number.isInteger(s) ? `${Math.round(s)} s` : `${+s.toFixed(2)} s`; }

// ---------------------------------------------------------------- models
async function loadModels() {
  models = (await api("/api/models")).models;
  const sel = $("#model-select");
  sel.replaceChildren(...(models.length ? models.map(m => new Option(m.name, m.id)) : [new Option("No saved models", "")]));
  sel.disabled = !models.length;
  if (modelId && models.some(m => m.id === modelId)) sel.value = modelId;
  renderPlantSelect();
}
function renderPlantSelect() {
  const sel = $("#plant-select"), m = models.find(x => x.id === modelId);
  const fits = models.filter(x => x.id !== modelId && m && [...m.inputs, ...m.outputs].every(n => [...x.inputs, ...x.outputs].includes(n)));
  sel.replaceChildren(new Option("Controller's model", ""), ...fits.map(x => new Option(x.name, x.id)));
  sel.value = plantId || ""; sel.disabled = !m;
  sel.title = fits.length ? "" : "No other saved model has the same variables.";
}
async function useModel(id, plant = null) {
  if (!id) return;
  try {
    await post("/api/sim/load", { model: id, plant });
    modelId = id; plantId = plant; hist = null;
    history.replaceState(null, "", `/simulation?model=${encodeURIComponent(id)}`);
    renderPlantSelect(); await poll(true);
  } catch (e) { toast(e.message); }
}

// ---------------------------------------------------------------- state from the server
async function poll(full = false) {
  clearTimeout(timer);
  try {
    const since = !full && hist ? hist.k.at(-1) ?? -1 : null;
    const s = await api(`/api/sim/state${since !== null ? `?since=${since}` : ""}`);
    if (!s.loaded) { snap = null; render(); return; }
    const restarted = !hist || s.k < (hist.lastK ?? 0) || s.model.id !== hist.model || s.plant.id !== hist.plant;
    if (restarted && !full && since !== null) return poll(true);
    if (restarted) hist = { model: s.model.id, plant: s.plant.id, k: [], y: [], est: [], u: [], sp: [], cv_lo: [], cv_hi: [], mv_lo: [], mv_hi: [] };
    for (const key of Object.keys(s.rows)) hist[key].push(...s.rows[key]);
    const keep = 20000; if (hist.k.length > keep) for (const key of Object.keys(s.rows)) hist[key].splice(0, hist.k.length - keep);
    hist.lastK = s.k;
    const first = !snap || restarted;
    snap = s; modelId = s.model.id; plantId = s.plant.id === s.model.id ? null : s.plant.id;
    if (first && viewFor !== modelId) {                          // about 60 moves in view when a model is opened
      viewFor = modelId; viewW = (WINDOWS.find(([v]) => v >= 60 * s.Ts) || WINDOWS.at(-1))[0]; showWindows();
    }
    if (first) { $("#model-select").value = modelId; renderPlantSelect(); buildTables(); }
    render();
  } catch (e) { $("#sim-state").textContent = e.message; $("#sim-state").className = "mw-state error"; }
  timer = setTimeout(poll, snap?.running ? 300 : 1500);
}

// ---------------------------------------------------------------- page
function render() {
  const s = snap, on = !!s;
  ["#run", "#step", "#reset", "#show-steps", "#delete-model"].forEach(id => $(id).disabled = !on);
  $("#download").setAttribute("aria-disabled", String(!on));
  if (on) $("#download").href = `/api/models/${s.model.id}`; else $("#download").removeAttribute("href");
  if (!on) { $("#to-live").setAttribute("aria-disabled", "true"); $("#to-live").removeAttribute("href"); $("#fit-note").hidden = true; }
  const st = $("#sim-state");
  if (!on) {
    st.textContent = models.length ? "No model loaded" : "No saved models"; st.className = "mw-state";
    $("#model-facts").innerHTML = models.length ? "" : `<div><dt>Models</dt><dd>None saved. <a href="/modeling">Modeling ›</a></dd></div>`;
    $("#mv-charts").innerHTML = $("#cv-charts").innerHTML = `<div class="mw-chart-empty">No model loaded.</div>`;
    $("#mv-table").innerHTML = $("#cv-table").innerHTML = $("#plant-table").innerHTML = $("#load-table").innerHTML = "";
    $("#mv-charts").dataset.key = $("#cv-charts").dataset.key = "";
    return;
  }
  st.textContent = `${s.running ? "Running" : "Paused"} · ${s.mode === "closed" ? "closed loop" : "open loop"} · ${s.status}`;
  st.className = `mw-state ${/error|failed/i.test(s.status) ? "error" : s.running ? "fitting" : "ready"}`;
  $("#run").textContent = s.running ? "❚❚ Pause" : "▶ Run";
  $("#clock").textContent = `Time ${clock(s.k * s.Ts)}`;
  $$("#loop [data-mode]").forEach(b => { const o = b.dataset.mode === s.mode; b.classList.toggle("on", o); b.setAttribute("aria-checked", String(o)); });
  $$("#speeds button").forEach(b => b.classList.toggle("on", +b.dataset.speed === s.speed));
  renderFacts(); syncInputs(); renderCharts();
}
function renderFacts() {
  const s = snap, m = models.find(x => x.id === s.model.id) || {}, c = s.config;
  const fit = fitLines(m);
  $("#model-facts").innerHTML = [["Name", esc(m.name || s.model.name || "")], ["From", `${esc(m.library || "File")} ${esc(m.structure || "")}`], ["Sample time", `${s.Ts} s`],
    ["Form", `${m.kind === "ss" ? "State space" : "Transfer functions"}, ${s.model.states} states`], ["Validation fit", fit || "—"],
    ...(m.note ? [["Note", esc(m.note)]] : [])].map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  $("#fit-note").hidden = !badFits(m).length;
  $("#to-live").href = `/live?model=${encodeURIComponent(s.model.id)}&transfer=1`; $("#to-live").setAttribute("aria-disabled", "false");
  $("#P-time").textContent = `steps · ${dur(c.P * s.Ts)}`; $("#M-time").textContent = `moves · ${dur(c.M * s.Ts)}`;
  const sv = s.solve;
  renderEstimator(s);
  $("#ctrl-facts").innerHTML = [["Move every", `${s.Ts} s (the model's sample time)`], ["Settling", s.model.stable ? `${dur(c.settle_steps * s.Ts)} (95%, slowest pair)` : "Does not settle by itself"],
    ["Solver", snap.mode === "open" ? "None: open loop" : sv && sv.solver ? `${{ qpoases: "qpOASES", daqp: "DAQP", scipy: "SciPy SLSQP" }[sv.solver] || sv.solver} · ${sv.ms} ms` : "—"],
    biasFact(s, fmt)]
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
}

// ---------------------------------------------------------------- tuning tables
const MV_COLS = [["value", "Value"], ["lo", "Low"], ["hi", "High"], ["dmax", "Max move"], ["wmove", "Move weight"]];
const CV_COLS = [["sp", "Setpoint"], ["wsp", "SP weight"], ["tau", "Response (s)"], ["lo", "Low"], ["hi", "High"]];
const PLANT_COLS = [["gain", "Gain ×"], ["dist", "Disturbance"], ["noise", "Noise"]];
const TIPS = { value: "Value applied. Typed values apply in manual, open loop and for disturbance variables; MV values stay between Low and High.", lo: "Low limit", hi: "High limit",
  dmax: "Largest change in one control interval. Blank: no limit.", wmove: "Move weight: bigger means the MV moves less.",
  sp: "Setpoint, between Low and High. Blank: no setpoint, limits only.", wsp: "Setpoint weight: bigger means this setpoint has more priority. 0: limits only.",
  tau: "Response time: time constant of the reference path from the measurement to the setpoint. 0: straight to the setpoint.",
  gain: "Plant gain over the controller model's gain, for this output.", dist: "Step added to the measured value.", noise: "Standard deviation of measurement noise.", load: "Added to the input on its way to the plant. The controller does not see it." };
function cell(group, i, key, v) { return `<td><input class="sim-in" data-g="${group}" data-i="${i}" data-k="${key}" type="number" step="any" value="${num(v)}" title="${TIPS[key]}" aria-label="${TIPS[key]}"${["lo", "hi", "dmax", "sp"].includes(key) ? ` placeholder="none"` : ""}></td>`; }
function buildTables() {
  const c = snap.config;
  $("#mv-table").innerHTML = `<thead><tr><th>Input</th><th>Mode</th>${MV_COLS.map(([k, n]) => `<th title="${TIPS[k]}">${n}</th>`).join("")}</tr></thead><tbody>${c.mvs.map((mv, i) =>
    `<tr><th>${brk(mv.name)}</th><td><select class="sim-mode" data-i="${i}" aria-label="Mode of ${esc(mv.name)}"><option value="auto">Auto</option><option value="manual">Manual</option><option value="dv">DV</option></select></td>${MV_COLS.map(([k]) => cell("mvs", i, k, mv[k])).join("")}</tr>`).join("")}</tbody>`;
  $("#cv-table").innerHTML = `<thead><tr><th>Output</th><th>Value</th>${CV_COLS.map(([k, n]) => `<th title="${TIPS[k]}">${n}</th>`).join("")}</tr></thead><tbody>${c.cvs.map((cv, i) =>
    `<tr><th>${brk(cv.name)}</th><td class="num sim-pv" data-i="${i}"></td>${CV_COLS.map(([k]) => cell("cvs", i, k, cv[k])).join("")}</tr>`).join("")}</tbody>`;
  $("#plant-table").innerHTML = `<thead><tr><th>Output</th>${PLANT_COLS.map(([k, n]) => `<th title="${TIPS[k]}">${n}</th>`).join("")}</tr></thead><tbody>${c.cvs.map((cv, i) =>
    `<tr><th>${brk(cv.name)}</th>${PLANT_COLS.map(([k]) => cell("cvs", i, k, cv[k])).join("")}</tr>`).join("")}</tbody>`;
  $("#load-table").innerHTML = `<thead><tr><th>Input</th><th title="${TIPS.load}">Load</th></tr></thead><tbody>${c.mvs.map((mv, i) => `<tr><th>${brk(mv.name)}</th>${cell("mvs", i, "load", mv.load)}</tr>`).join("")}</tbody>`;
  $$(".sim-in[data-g]").forEach(inp => {
    inp.addEventListener("change", () => commit(inp));
    inp.addEventListener("keydown", e => { if (e.key === "Enter") inp.blur(); if (e.key === "Escape") { inp.dataset.dirty = ""; syncInputs(true); inp.blur(); } });
    inp.addEventListener("input", () => inp.dataset.dirty = "1");
  });
  $$(".sim-mode[data-i]").forEach(s => s.onchange = async () => {
    const v = s.value, patch = v === "dv" ? { role: "dv" } : { role: "mv", auto: v === "auto" };
    try { await post("/api/sim/update", { mvs: { [s.dataset.i]: patch } }); await poll(); } catch (e) { toast(e.message); syncInputs(true); }
  });
  $("#P").value = c.P; $("#M").value = c.M;
}
async function commit(inp) {
  const g = inp.dataset.g, i = inp.dataset.i, k = inp.dataset.k, v = inp.value.trim();
  try { await post("/api/sim/update", { [g]: { [i]: { [k]: v === "" ? null : +v } } }); inp.dataset.dirty = ""; inp.classList.remove("bad"); await poll(); }
  catch (e) { inp.classList.add("bad"); toast(e.message); }
}
function syncInputs(force = false) {
  const c = snap.config, closed = snap.mode === "closed";
  $$(".sim-in[data-g]").forEach(inp => {
    if (!force && (document.activeElement === inp || inp.dataset.dirty)) return;
    const row = c[inp.dataset.g][+inp.dataset.i], v = row[inp.dataset.k];
    inp.value = num(v); inp.classList.remove("bad");
    if (inp.dataset.k === "value" && inp.dataset.g === "mvs") {
      const ro = closed && row.role === "mv" && row.auto;
      inp.readOnly = ro; inp.classList.toggle("ro", ro); if (ro) inp.value = fmt(v);
      inp.title = ro ? "Set by the controller" : TIPS.value;
    }
  });
  $$(".sim-mode[data-i]").forEach(s => { if (document.activeElement === s && !force) return; const mv = c.mvs[+s.dataset.i]; s.value = mv.role === "dv" ? "dv" : mv.auto ? "auto" : "manual"; });
  $$(".sim-pv").forEach(td => td.textContent = fmt(snap.now.y[+td.dataset.i]));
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
    rows.forEach((r, i) => {
      const role = kind === "cv" ? "CV" : r.role === "dv" ? "DV" : r.auto ? "MV · auto" : "MV · manual";
      el.querySelector(`[data-role="${kind}${i}"]`).textContent = role;
      el.querySelector(`[data-read="${kind}${i}"]`).innerHTML = kind === "cv"
        ? `<span>PV <b>${fmt(snap.now.y[i])}</b></span>${r.sp !== null && r.wsp > 0 ? `<span>SP <b>${fmt(r.sp)}</b></span>` : ""}`
        : `<span>Value <b>${fmt(snap.now.u[i])}</b></span>`;
      draw(el.querySelector(`[data-chart="${kind}${i}"]`), kind, i);
    });
  }
}
function draw(canvas, kind, i) {
  const dpr = devicePixelRatio || 1, rect = canvas.getBoundingClientRect(); if (!rect.width || !rect.height) return;
  canvas.width = Math.round(rect.width * dpr); canvas.height = Math.round(rect.height * dpr);
  const c = canvas.getContext("2d"); c.scale(dpr, dpr);
  const W = rect.width, H = rect.height, L = 50, R = 8, T = 8, B = 17, pw = W - L - R, ph = H - T - B;
  const Ts = snap.Ts, now = snap.k * Ts, pr = snap.pred, P = snap.config.P;
  const fut = Math.min(P * Ts, viewW * 0.6), x0 = now - viewW, x1 = now + fut;
  const X = t => L + (t - x0) / (x1 - x0) * pw;
  const ht = hist.k.map(k => k * Ts);
  const row = kind === "cv" ? snap.config.cvs[i] : snap.config.mvs[i];
  const meas = kind === "cv" ? hist.y.map(r => r[i]) : hist.u.map(r => r[i]);
  const lo = (kind === "cv" ? hist.cv_lo : hist.mv_lo).map(r => r[i]), hi = (kind === "cv" ? hist.cv_hi : hist.mv_hi).map(r => r[i]);
  const sp = kind === "cv" ? hist.sp.map(r => r[i]) : null;
  const pt = pr ? pr.k.map(k => k * Ts) : [];
  const fy = pr ? (kind === "cv" ? pr.y[i] : pr.plan[i]) : null, fr = pr && kind === "cv" && snap.mode === "closed" && row.sp !== null && row.wsp > 0 ? pr.ref[i] : null;
  // the latest point: the measurement now, and the input now
  const nowV = kind === "cv" ? snap.now.y[i] : snap.now.u[i];
  const vals = [];
  const take = (ts, ys) => ys && ys.forEach((v, j) => { if (v !== null && Number.isFinite(v) && ts[j] >= x0 && ts[j] <= x1) vals.push(v); });
  take(ht, meas); take(pt, fy); take(pt, fr); take(ht, sp); vals.push(nowV);
  for (const v of [row.lo, row.hi]) if (v !== null && v !== undefined) vals.push(+v);
  if (!vals.length) return;
  let ymin = Math.min(...vals), ymax = Math.max(...vals);
  if (ymax - ymin < 1e-9) { const p = Math.max(Math.abs(ymax) * 0.01, 1e-3); ymin -= p; ymax += p; }
  const pad = (ymax - ymin) * 0.1; ymin -= pad; ymax += pad;
  const Y = v => T + (ymax - v) / (ymax - ymin) * ph;
  const GRID = cssVar("--grid"), AXIS = cssVar("--axis");
  c.font = "11px Segoe UI"; c.textBaseline = "middle";
  // future region
  c.fillStyle = cssVar("--panel-2"); c.fillRect(X(now), T, W - R - X(now), ph);
  for (let j = 0; j < 3; j++) { const y = T + ph * j / 2, v = ymax - (ymax - ymin) * j / 2; c.strokeStyle = GRID; c.lineWidth = 1; c.beginPath(); c.moveTo(L, y); c.lineTo(W - R, y); c.stroke(); c.fillStyle = AXIS; c.textAlign = "right"; c.fillText(fmt(v), L - 5, y); }
  c.textAlign = "center"; c.fillStyle = AXIS;
  c.fillText(`−${dur(viewW)}`, L + 18, T + ph + B / 2); c.fillText("now", X(now), T + ph + B / 2); c.textAlign = "right"; if (W - R - X(now) > 55) c.fillText(`+${dur(fut)}`, W - R, T + ph + B / 2);
  c.strokeStyle = AXIS; c.setLineDash([2, 3]); c.beginPath(); c.moveTo(X(now), T); c.lineTo(X(now), T + ph); c.stroke(); c.setLineDash([]);
  const line = (ts, ys, color, { dash = [], width = 1.5, step = false, extend = null } = {}) => {
    if (!ys) return; c.strokeStyle = color; c.lineWidth = width; c.setLineDash(dash); c.beginPath(); let on = false, py = null;
    for (let j = 0; j < ys.length; j++) {
      const v = ys[j]; if (v === null || v === undefined || !Number.isFinite(v)) { on = false; continue; }
      const x = X(ts[j]), y = Y(v);
      if (!on) { c.moveTo(x, y); on = true; } else { if (step) c.lineTo(x, py); c.lineTo(x, y); }
      py = y;
    }
    if (extend !== null && on) { if (step) c.lineTo(X(extend), py); }
    c.stroke(); c.setLineDash([]);
  };
  c.save(); c.beginPath(); c.rect(L, T, pw, ph); c.clip();
  const BAD = cssVar("--bad"), OK = cssVar("--ok");
  // limits: history, then the current limits across the future
  line([...ht, now, x1], [...lo, row.lo ?? null, row.lo ?? null], BAD, { dash: [5, 3], width: 1, step: true });
  line([...ht, now, x1], [...hi, row.hi ?? null, row.hi ?? null], BAD, { dash: [5, 3], width: 1, step: true });
  if (sp) line([...ht, now], [...sp, row.wsp > 0 ? row.sp : null], OK, { width: 1.2, step: true });
  if (fr) line([now, ...pt], [nowV, ...fr], OK, { width: 1.2, dash: [2, 2] });
  line([...ht, now], [...meas, nowV], cssVar("--meas"), { step: kind === "mv", width: 1.6 });
  if (kind === "cv" && snap.est) line(ht, hist.est.map(r => r[i]), cssVar("--est"), { width: 1.4 });
  if (fy) line([now, ...pt], [nowV, ...fy], cssVar("--pred"), { dash: [6, 3], width: 1.8, step: kind === "mv" });
  c.restore();
}

// ---------------------------------------------------------------- step responses
async function showSteps() {
  try {
    const s = await api("/api/sim/steps");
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

// ---------------------------------------------------------------- wiring
function showWindows() {
  $("#windows").replaceChildren(...WINDOWS.map(([v, t]) => { const b = document.createElement("button"); b.textContent = t; b.classList.toggle("on", v === viewW); b.onclick = () => { viewW = v; showWindows(); if (snap) renderCharts(); }; return b; }));
}
function wire() {
  $("#speeds").replaceChildren(...SPEEDS.map(([v, t]) => { const b = document.createElement("button"); b.textContent = t; b.dataset.speed = v; b.title = v ? `${v} times real time` : "As fast as the solver allows"; b.onclick = () => act({ speed: v }); return b; }));
  showWindows();
  $("#run").onclick = () => act({ action: snap?.running ? "pause" : "run" });
  $("#step").onclick = () => act({ action: "step" });
  $("#reset").onclick = () => act({ action: "reset" });
  $$("#loop [data-mode]").forEach(b => b.onclick = async () => { try { await post("/api/sim/update", { mode: b.dataset.mode }); await poll(); } catch (e) { toast(e.message); } });
  $("#model-select").onchange = e => useModel(e.target.value);
  $("#plant-select").onchange = e => useModel(modelId, e.target.value || null);
  for (const id of ["P", "M"]) $("#" + id).addEventListener("change", async () => {
    try { await post("/api/sim/update", { P: +$("#P").value, M: +$("#M").value }); await poll(); } catch (e) { toast(e.message); syncInputs(true); }
  });
  $("#est").onchange = async e => { try { await post("/api/sim/update", { est: e.target.value || null }); } catch (err) { toast(err.message); } e.target.blur(); await poll(); };
  wireFilterWindow("/api/sim", (title, html) => { $("#dialog-title").textContent = title; $("#dialog-body").innerHTML = html; $("#mw-dialog").classList.add("wide"); $("#mw-dialog").showModal(); });
  $("#show-steps").onclick = showSteps;
  $("#model-file").onchange = async e => {
    const f = e.target.files[0]; e.target.value = ""; if (!f) return;
    try { const b = await post("/api/models/import", { text: await f.text() }); await loadModels(); await useModel(b.model.id); toast(`Loaded: ${b.model.name}`); }
    catch (err) { toast(err.message); }
  };
  $("#delete-model").onclick = async () => {
    const m = models.find(x => x.id === modelId); if (!m) return;
    if (!confirm(`Delete the saved model "${m.name}"? The file is removed and cannot be recovered.`)) return;
    try { await post("/api/sim/control", { action: "pause" }); await post("/api/models/delete", { id: m.id }); toast(`Deleted: ${m.name}`); await loadModels(); if (models.length) await useModel(models[0].id); else { snap = null; render(); } }
    catch (e) { toast(e.message); }
  };
  $("#mw-dialog").addEventListener("close", () => $("#mw-dialog").classList.remove("wide"));
  $("#mw-dialog").addEventListener("click", e => { const r = e.currentTarget.getBoundingClientRect(); if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) e.currentTarget.close(); });
  const redraw = () => { if (snap) renderCharts(); };
  window.addEventListener("resize", redraw); window.addEventListener("themechange", redraw);
}
async function act(body) { try { await post("/api/sim/control", body); await poll(); } catch (e) { toast(e.message); } }

async function init() {
  $("#mw-logo").innerHTML = LOGO; $("#site-nav").outerHTML = siteNav("simulation"); wireTheme(); watchLoop(); wire();
  try {
    await loadModels();
    const qs = new URLSearchParams(location.search), want = qs.get("model"), est = qs.get("estimator");
    const s = await api("/api/sim/state");
    if (want && (!s.loaded || s.model.id !== want) && models.some(m => m.id === want)) await useModel(want);
    else if (s.loaded) await poll(true);
    else if (s.last && models.some(m => m.id === s.last)) await useModel(s.last);
    else if (models.length) await useModel(models[0].id);
    else render();
    if (est && snap?.model.id === want) {                      // arrived from State estimation with a filter
      history.replaceState(null, "", `/simulation?model=${encodeURIComponent(want)}`);
      await post("/api/sim/update", { est }); await poll(); toast(`Model state from: ${snap.est?.name || "filter"}`);
    }
  } catch (e) { toast(e.message); }
}
init();
