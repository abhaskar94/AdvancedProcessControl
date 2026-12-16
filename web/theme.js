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
