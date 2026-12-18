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

/** Home, then the stages. `current` is a page key. */
export function siteNav(current) {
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
