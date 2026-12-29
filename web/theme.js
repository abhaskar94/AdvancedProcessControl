// Light/dark view and the section links, shared by every screen.
// Each page sets data-theme in its <head> before drawing (no flash of the wrong view); this module switches it.
const KEY = "apc-theme";
export const theme = () => document.documentElement.dataset.theme === "light" ? "light" : "dark";
export const cssVar = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

/** The stages. Modeling and State estimation run side by side and both feed Simulation testing, which feeds Live control.
 *  `short` is the top bar's label on narrow screens; `from` lists the stages that feed this one. */
export const STAGES = [
  { key: "modeling",   href: "/modeling",   label: "Modeling",           short: "Modeling",     from: [] },
  { key: "estimation", href: "/estimation", label: "State estimation",   short: "Estimation",   from: [] },
  { key: "simulation", href: "/simulation", label: "Simulation testing", short: "Sim testing",  from: ["modeling", "estimation"] },
  { key: "live",       href: "/live",       label: "Live control",       short: "Live control", from: ["simulation"] },
];

/** Started with --live-only: this tool has Live control and nothing else. */
export const liveOnly = () => document.documentElement.hasAttribute("data-live-only");

/** Home, then the stages. `current` is a page key. */
export function siteNav(current) {
  if (liveOnly()) return "";
  const cur = k => k === current ? ' aria-current="page"' : "";
  const stages = STAGES.map(s =>
    `<a href="${s.href}"${cur(s.key)}><span class="long">${s.label}</span><span class="short">${s.short}</span></a>`);
  return `<nav class="site-nav" aria-label="Sections"><a href="/"${cur("home")}>Home</a>${stages.join("")}</nav>`;
}

export const themeButton = () => `<button class="btn theme-btn" id="theme-btn" type="button"></button>`;

/** Wire every theme button on the page; charts redraw through the resize event they already listen to. */
export function wireTheme() {
  const label = () => document.querySelectorAll("#theme-btn").forEach(b => {
    b.textContent = theme() === "dark" ? "☀ Light" : "☾ Dark";
    b.title = theme() === "dark" ? "Switch to the light view" : "Switch to the dark view";
  });
  document.querySelectorAll("#theme-btn").forEach(b => b.onclick = () => {
    const next = theme() === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem(KEY, next); } catch (e) { /* private mode: the switch still works for this page */ }
    label();
    window.dispatchEvent(new Event("resize"));
    window.dispatchEvent(new Event("themechange"));
  });
  label();
}

/** Links from a stage page to the stages that feed it (‹) and the stages it feeds (›). */
export function stageLinks(current) {
  const by = k => STAGES.find(s => s.key === k);
  const back = by(current).from.map(by), on = STAGES.filter(s => s.from.includes(current));
  return back.map(s => `<a class="btn" href="${s.href}">‹ ${s.label}</a>`).join("") +
         on.map(s => `<a class="btn" href="${s.href}">${s.label} ›</a>`).join("");
}

/** Validation fit %, coloured as in Modeling's fit table: amber below 50, red below 0. */
export const fitClass = v => v === null || v === undefined || !Number.isFinite(+v) ? "" : v < 0 ? "fit-bad" : v < 50 ? "fit-poor" : "";
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
const fitText = v => { const a = Math.abs(v); return `${a >= 100 ? (+v).toFixed(1) : a >= 10 ? (+v).toFixed(2) : (+v).toFixed(3)}%`; };
/** The model list's validation fits, one line per output, coloured. */
export const fitLines = m => (m.fit_val || []).map((v, i) => v === null || v === undefined || !Number.isFinite(+v)
  ? `${esc(m.outputs[i])} —` : `${esc(m.outputs[i])} <span class="${fitClass(v)}">${fitText(v)}</span>`).join("<br>");
/** The outputs whose validation fit is below 0, as "name −61.6%". */
export const badFits = m => (m.fit_val || []).map((v, i) => Number.isFinite(+v) && v !== null && v < 0 ? `${m.outputs[i]} ${fitText(v)}` : null).filter(Boolean);

/** A band under the header while the live controller runs, on every page but Live control:
 *  Advisory, Closed loop (with the tags it writes), or why the loop last opened by itself. */
export function watchLoop() {
  const band = document.createElement("div");
  band.className = "loop-band"; band.hidden = true;
  band.setAttribute("role", "status"); band.setAttribute("aria-live", "polite");
  document.querySelector("header").after(band);
  const p2 = n => String(n).padStart(2, "0");
  const hms = ts => { const d = new Date(ts * 1000); return `${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`; };
  let key = "";
  const tick = async () => {
    try {
      const s = await fetch("/api/live/summary").then(r => r.json());
      let cls = "", text = "";
      if (s.loaded && s.mode === "advisory" && s.alert) { cls = "bad"; text = `<b>Live control: loop opened at ${hms(s.alert.t || s.alert.wall)}</b><span>${esc(s.alert.why)} Advisory: nothing written.</span>`; }
      else if (s.loaded && s.mode === "closed") { cls = "closed"; text = `<b>Live control: Closed loop</b><span>Writing ${s.writes.map(esc).join(", ") || "nothing"}</span>`; }
      else if (s.loaded && s.mode === "advisory") { cls = "advisory"; text = `<b>Live control: Advisory</b><span>Moves shown, nothing written</span>`; }
      const k = cls + text;
      if (k !== key) {
        key = k; band.hidden = !cls; band.className = `loop-band ${cls}`;
        band.innerHTML = cls ? `${text}<a href="/live" aria-label="Open Live control">Open ›</a>` : "";
      }
    } catch (e) { /* server away: keep the last state */ }
    setTimeout(tick, 2000);
  };
  tick();
}

/** The estimator choice in the Controller section (Simulation testing, Live control). `s`: the page's snapshot. */
export function renderEstimator(s, locked = false) {
  const sel = document.querySelector("#est"), note = document.querySelector("#est-note"), id = s.config.est || "", list = s.estimators || [];
  const key = JSON.stringify(list);
  if (sel.dataset.key !== key) { sel.dataset.key = key; sel.replaceChildren(new Option("Model only", ""), ...list.map(e => new Option(e.name, e.id))); }
  if (document.activeElement !== sel) sel.value = id;
  sel.disabled = locked; sel.title = locked ? "Switch to Advisory or Off to change it" : sel.selectedOptions[0]?.textContent || "";
  const bad = !s.model.stable && !s.est, link = liveOnly() ? "" : ` <a href="/estimation?model=${encodeURIComponent(s.model.id)}">State estimation ›</a>`;
  note.classList.toggle("warn", bad);
  const html = bad ? `Unstable model: it can't be held without a Kalman filter.${link}` : !list.length ? `No saved filters for this model.${link}` : "";
  if (note.dataset.html !== html) { note.dataset.html = html; note.innerHTML = html; }
  const box = document.querySelector("#filter-box"); box.hidden = !s.est;
  if (!s.est) return;
  if (!box.firstChild) box.innerHTML = `<div><b></b><small></small></div><button class="btn small" type="button" id="filter-open">Q, R and live values</button>`;
  const on = document.body.classList.contains("live-page") ? s.mode !== "off" : s.running;
  box.classList.toggle("on", on);
  box.querySelector("b").textContent = on ? "Kalman filter running" : "Kalman filter not running";
  box.querySelector("small").textContent = `${on ? "Corrects" : "Will correct"} the state every ${s.Ts} s.`;
}
const sig = v => { if (v === null || v === undefined) return "—"; const a = Math.abs(v); return a === 0 ? "0" : a >= 1e5 || a < 1e-3 ? (+v).toExponential(2) : String(+(+v).toPrecision(4)); };
const matrix = (M, rows, cols) => `<div class="mw-table-wrap kf-m"><table><thead><tr><th></th>${cols.map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${M.map((r, i) => `<tr><td>${esc(rows[i])}</td>${r.map(v => `<td>${sig(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
/** Q, R and the gain of a filter as `describe()` gives them. */
export function filterMatrices(f) {
  const sq = v => `${v}²`;
  return `<h3>R: measurement noise covariance</h3><p>From the measurement noise settings: diag(${f.settings.meas.map(sq).join(", ")}).</p>${matrix(f.R, f.outputs, f.outputs)}
    <h3>Q: process noise covariance</h3><p>States: B · diag(${f.settings.proc.map(sq).join(", ")}) · Bᵀ, from the process noise.${f.settings.drift.some(v => v > 0) ? ` Disturbance: diag(${f.settings.drift.filter(v => v > 0).map(sq).join(", ")}), from the drift.` : ""}</p>${matrix(f.Q, f.names, f.names)}
    <h3>L: gain</h3><p>Change in each estimate for one unit of (measured − expected).${f.varying ? " Varies: the values now." : " From Q and R through the discrete Riccati equation."}</p>${matrix(f.L, f.names, f.outputs)}`;
}
/** The window with the filter's live values and matrices. `base`: /api/live or /api/sim. */
export function wireFilterWindow(base, open) {
  let timer = null;
  const tick = async () => {
    const now = document.querySelector("#kf-now"), dlg = document.querySelector("#mw-dialog");
    if (!now || !dlg.open) return;
    try {
      const f = await (await fetch(`${base}/filter`)).json(); if (f.error) throw new Error(f.error);
      now.innerHTML = `<div class="mw-table-wrap kf-m"><table><thead><tr><th>Output</th><th>Measured</th><th>Expected</th><th>Correction from</th></tr></thead><tbody>${f.outputs.map((o, i) => `<tr><td>${esc(o)}</td><td>${sig(f.y[i])}</td><td>${sig(f.expected[i])}</td><td>${f.e ? sig(f.e[i]) : "—"}</td></tr>`).join("")}</tbody></table></div>
        <div class="mw-table-wrap kf-m"><table><thead><tr><th>Estimate</th><th>Now</th></tr></thead><tbody>${f.names.map((n, i) => `<tr><td>${esc(n)}</td><td>${sig(f.x[i])}</td></tr>`).join("")}</tbody></table></div>`;
    } catch (e) { now.textContent = e.message; }
    timer = setTimeout(tick, 250);
  };
  document.addEventListener("click", async e => {
    if (e.target.id !== "filter-open") return;
    const f = await (await fetch(`${base}/filter`)).json(); if (f.error) return;
    open(f.name, `<h3>Now</h3><p>Correction from: measured − expected, just before the last correction.</p><div id="kf-now" class="kf-now"></div>${filterMatrices(f)}`);
    clearTimeout(timer); tick();
  });
}
/** The facts row under it: the estimated disturbances, or the constant bias used without a filter. */
export const biasFact = (s, fmt) => s.est ? ["Disturbance", s.est.d.length ? s.est.d.map(([n, v]) => `${esc(n)} ${fmt(v)}`).join("<br>") : "Not estimated"]
  : ["Bias", s.solve ? s.solve.bias.map((v, i) => `${esc(s.config.cvs[i].name)} ${fmt(v)}`).join("<br>") : "—"];
