// Generic renderer: knows only the common result format (see screeners/base.py).
// New screeners appear automatically via data/manifest.json.
"use strict";

const DATA = "data/";
const REFRESH_MS = 10 * 60 * 1000;               // re-fetch every 10 minutes
const ICON = { ok: "✓", caution: "!", no: "✕", error: "✕", info: "i" };
const SERIES = ["--series-1", "--series-2", "--series-3"];  // fixed order, max 3 per chart

// ------------------------------------------------------------- helpers ----
const esc = s => String(s ?? "").replace(/[&<>"']/g,
  c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function fmt(v, f = "num2") {
  if (v === null || v === undefined || (typeof v === "number" && !isFinite(v))) return "–";
  if (typeof v !== "number") return esc(v);
  const n = (d) => v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  switch (f) {
    case "int":  return Math.round(v).toLocaleString("en-US");
    case "num0": return n(0);
    case "num1": return n(1);
    case "num3": return n(3);
    case "pct0": return (100 * v).toFixed(0) + "%";
    case "pct1": return (100 * v).toFixed(1) + "%";
    case "pct2": return (100 * v).toFixed(2) + "%";
    case "signed1": return (v > 0 ? "+" : "") + v.toFixed(1);
    default: return n(2);
  }
}

function ago(iso) {
  if (!iso) return "never";
  const min = Math.round((Date.now() - new Date(iso)) / 60000);
  if (min < 1) return "just now";
  if (min < 60) return `${min} min ago`;
  if (min < 48 * 60) return `${Math.round(min / 60)} h ago`;
  return `${Math.round(min / 1440)} days ago`;
}
const local = iso => iso ? new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";

async function getJSON(name) {
  // no-store + timestamp: GitHub Pages caches for ~10 minutes otherwise
  const r = await fetch(`${DATA}${name}?t=${Date.now()}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`${name}: HTTP ${r.status}`);
  return r.json();
}

// --------------------------------------------------------------- chart ----
// Minimal SVG line chart: one y-axis, 2px lines, recessive grid,
// crosshair + tooltip on hover, legend + end labels.
// Drawn at the container's real pixel width (no stretched text) and
// redrawn by a ResizeObserver when the width changes.
function lineChart(ch) {
  const wrap = document.createElement("div");
  wrap.className = "chart";
  const series = ch.series.slice(0, SERIES.length);
  const color = i => getComputedStyle(document.documentElement).getPropertyValue(SERIES[i]).trim();
  wrap.innerHTML = `<h3>${esc(ch.title)}</h3>` + (series.length > 1
    ? `<div class="legend">${series.map((s, i) =>
        `<span><span class="sw${s.dashed ? " dashed" : ""}" style="border-color:var(${SERIES[i]})"></span>${esc(s.name)}</span>`).join("")}</div>`
    : "");
  const plot = document.createElement("div");
  plot.className = "plot";
  wrap.appendChild(plot);
  let lastW = 0;
  new ResizeObserver(() => {
    const w = Math.round(plot.clientWidth);
    if (w > 0 && w !== lastW) { lastW = w; drawChart(plot, ch, series, color, w); }
  }).observe(plot);
  return wrap;
}

function drawChart(plot, ch, series, color, W) {
  // right margin sized to the longest end label / reference label
  const labels = series.length > 1 ? series.map(s => s.name) : [];
  const longest = Math.max(4, ...labels.concat((ch.refs || []).map(r => r.label)).map(t => t.length));
  const H = 220, m = { l: 48, r: Math.min(130, 12 + 6.5 * longest), t: 10, b: 22 };
  const xs = ch.x, n = xs.length;
  const vals = series.flatMap(s => s.values).concat((ch.refs || []).map(r => r.value))
                     .filter(v => v !== null && isFinite(v));
  if (!n || !vals.length) { plot.innerHTML = "<p class='tnote'>No data</p>"; return; }
  let lo = Math.min(...vals), hi = Math.max(...vals);
  const pad = (hi - lo) * 0.06 || 1; lo -= pad; hi += pad;
  const X = i => m.l + (i / Math.max(n - 1, 1)) * (W - m.l - m.r);
  const Y = v => m.t + (1 - (v - lo) / (hi - lo)) * (H - m.t - m.b);

  // "nice" y ticks (about 4-5 of them)
  const raw = (hi - lo) / 4, p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(k => k * p).find(s => s >= raw);
  const ticks = []; for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) ticks.push(v);
  const dec = step < 1 ? 2 : step < 10 ? 1 : 0;

  let svg = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(ch.title)}">`;
  svg += `<g class="axis">`;
  for (const t of ticks) svg += `<line class="gridline" x1="${m.l}" x2="${W - m.r}" y1="${Y(t)}" y2="${Y(t)}"/>
    <text x="${m.l - 6}" y="${Y(t) + 4}" text-anchor="end">${t.toFixed(dec)}</text>`;
  for (const i of [0, Math.floor(n / 2), n - 1])
    svg += `<text x="${X(i)}" y="${H - 4}" text-anchor="${i === 0 ? "start" : i === n - 1 ? "end" : "middle"}">${xs[i]}</text>`;
  svg += `</g>`;
  for (const r of ch.refs || [])
    svg += `<line class="ref" x1="${m.l}" x2="${W - m.r}" y1="${Y(r.value)}" y2="${Y(r.value)}"/>
            <text class="reflabel" x="${W - m.r + 4}" y="${Y(r.value) + 4}">${esc(r.label)}</text>`;
  series.forEach((s, k) => {
    let d = "", pen = false;
    s.values.forEach((v, i) => {
      if (v === null) { pen = false; return; }            // gap where a series has no value
      d += `${pen ? "L" : "M"}${X(i).toFixed(1)},${Y(v).toFixed(1)}`; pen = true;
    });
    svg += `<path d="${d}" fill="none" stroke="${color(k)}" stroke-width="2"
             stroke-linejoin="round" ${s.dashed ? 'stroke-dasharray="5 4"' : ""}/>`;
    // direct label at the last valid point (text ink; the colored line carries identity)
    const li = s.values.map((v, i) => v === null ? -1 : i).filter(i => i >= 0).pop();
    if (li !== undefined && series.length > 1)
      svg += `<text class="reflabel" x="${X(li) + 4}" y="${Y(s.values[li]) + 4}">${esc(s.name)}</text>`;
  });
  svg += `<line class="cross" y1="${m.t}" y2="${H - m.b}" visibility="hidden"/>`;
  svg += `<rect x="${m.l}" y="0" width="${W - m.l - m.r}" height="${H}" fill="transparent"/></svg>`;
  plot.innerHTML = svg + `<div class="tip"></div>`;

  // hover: nearest index -> crosshair + tooltip with every series' value
  const el = plot.querySelector("svg"), tip = plot.querySelector(".tip"), cross = plot.querySelector(".cross");
  el.addEventListener("pointermove", e => {
    const sx = e.clientX - el.getBoundingClientRect().left;
    const i = Math.max(0, Math.min(n - 1, Math.round((sx - m.l) / (W - m.l - m.r) * (n - 1))));
    cross.setAttribute("x1", X(i)); cross.setAttribute("x2", X(i));
    cross.setAttribute("visibility", "visible");
    tip.innerHTML = `<b>${xs[i]}</b><br>` + series.map((s, k) =>
      `<span class="sw${s.dashed ? " dashed" : ""}" style="border-color:${color(k)}"></span>${esc(s.name)}: ${fmt(s.values[i])}`).join("<br>");
    tip.style.display = "block";
    tip.style.left = (X(i) > W / 2 ? X(i) - tip.offsetWidth - 10 : X(i) + 10) + "px";
    tip.style.top = "8px";
  });
  el.addEventListener("pointerleave", () => {
    tip.style.display = "none"; cross.setAttribute("visibility", "hidden");
  });
}

// --------------------------------------------------------------- table ----
function tableBlock(t) {
  const d = document.createElement("details");
  if (t.open) d.open = true;
  const head = t.columns.map(c => `<th>${esc(c.label)}</th>`).join("");
  const body = (t.rows || []).map(r =>
    `<tr class="${r.cell === "BASELINE" ? "base" : ""}">` +
    t.columns.map(c => `<td class="${c.fmt === "text" ? "text" : ""}">${fmt(r[c.key], c.fmt)}</td>`).join("") +
    `</tr>`).join("");
  d.innerHTML = `<summary>${esc(t.title)}</summary>
    <div class="tablewrap"><table><thead><tr>${head}</tr></thead><tbody>${body ||
      `<tr><td colspan="${t.columns.length}">no rows</td></tr>`}</tbody></table></div>
    ${t.note ? `<p class="tnote">${esc(t.note)}</p>` : ""}`;
  return d;
}

// ---------------------------------------------------------------- card ----
function card(r) {
  const c = document.createElement("section");
  c.className = "card"; c.id = r.id;
  const v = r.verdict || { level: "info", text: "–" };
  const tags = [
    r.provisional ? `<span class="tag warn">provisional (intraday)</span>` : "",
    r.stale ? `<span class="tag crit">stale</span>` : "",
  ].join("");
  c.innerHTML = `
    <h2>${esc(r.title)}${tags}</h2>
    <p class="meta">Data as of ${esc(r.data_as_of || "–")} · computed ${esc(local(r.generated_at))}
      (${ago(r.generated_at)})${r.period ? ` · sample ${esc(r.period)}` : ""}</p>
    <div class="verdict lvl-${esc(v.level)}"><span class="icon" aria-hidden="true">${ICON[v.level] || "i"}</span>
      <span>${esc(v.text)}</span></div>
    ${r.error ? `<p class="error">Last run failed${r.failed_at ? ` (${esc(local(r.failed_at))})` : ""}: ${esc(r.error)}
      ${r.error_only ? "" : " – showing the last good result."}</p>` : ""}
    <div class="metrics">${(r.metrics || []).map(m => `
      <div class="metric${m.fmt === "text" && String(m.value).length > 28 ? " wide" : ""}">
        <div class="l">${esc(m.label)}</div><div class="val">${fmt(m.value, m.fmt)}</div>
        ${m.hint ? `<div class="h">${esc(m.hint)}</div>` : ""}</div>`).join("")}</div>`;
  if ((r.charts || []).length) {
    const g = document.createElement("div"); g.className = "charts";
    r.charts.forEach(ch => g.appendChild(lineChart(ch)));
    c.appendChild(g);
  }
  if ((r.notes || []).length)
    c.insertAdjacentHTML("beforeend", `<ul class="notes">${r.notes.map(n => `<li>${esc(n)}</li>`).join("")}</ul>`);
  (r.tables || []).forEach(t => c.appendChild(tableBlock(t)));
  return c;
}

// ---------------------------------------------------------------- main ----
let lastGen = null;                               // skip re-render if nothing changed

async function load(force = false) {
  const upd = document.getElementById("updated");
  try {
    const man = await getJSON("manifest.json");
    upd.textContent = `Last update ${local(man.generated_at)} (${ago(man.generated_at)})`;
    if (!force && man.generated_at === lastGen) return;   // keeps open tables + scroll
    lastGen = man.generated_at;

    document.getElementById("summary").innerHTML = man.screeners.map(s => {
      const v = s.verdict || { level: "info", text: "–" };
      return `<a class="chip lvl-${esc(v.level)}" href="#${esc(s.id)}">
        <div class="t">${esc(s.title)}</div>
        <div class="v">${ICON[v.level] || ""} ${esc(v.text)}</div>
        <div class="d">${esc(s.data_as_of || "")}${s.provisional ? " · intraday" : ""}${s.error ? " · last run failed" : ""}</div></a>`;
    }).join("");

    const results = await Promise.all(man.screeners.map(s =>
      getJSON(`${s.id}.json`).catch(e => ({ ...s, error: String(e), error_only: true }))));
    const main = document.getElementById("cards");
    main.innerHTML = "";
    let group = null;
    for (const r of results) {
      if (r.group !== group) {
        group = r.group;
        main.insertAdjacentHTML("beforeend", `<h2 class="group">${esc(group)}</h2>`);
      }
      main.appendChild(card(r));
    }
    if (location.hash) document.querySelector(location.hash)?.scrollIntoView();
  } catch (e) {
    upd.textContent = `Could not load data: ${e.message}`;
  }
}

document.getElementById("reload").addEventListener("click", () => load(true));
load();
setInterval(load, REFRESH_MS);
