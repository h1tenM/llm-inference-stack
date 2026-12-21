// Live metrics page: fetch /api/summary every 3 s and draw it. No framework, no build step.
// Everything that comes from the data (pod, model and user names) is put on the page
// with textContent, never innerHTML.

const REFRESH_MS = 3000;
const SERIES = ["--series-1", "--series-2", "--series-3"];   // one per model, in catalog order
const SVGNS = "http://www.w3.org/2000/svg";
const DASH = "–";
let last = null;   // the latest summary, re-drawn when the window is resized

// ---- Helpers -------------------------------------------------------------

const $ = (id) => document.getElementById(id);

function h(tag, props = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") e.className = v;
    else if (k === "style") e.style.cssText = v;
    else e.setAttribute(k, v);
  }
  for (const c of children) e.append(c instanceof Node ? c : document.createTextNode(c ?? ""));
  return e;
}

function svg(tag, attrs = {}) {
  const e = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  return e;
}

function svgText(attrs, text) {
  const e = svg("text", attrs);
  e.textContent = text;
  return e;
}

const num = (n, digits = 0) => n == null ? DASH
  : Number(n).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
const compact = (n) => n == null ? DASH
  : Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(n);
const seconds = (ms) => ms == null ? DASH : `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} s`;
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const hhmm = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
// Only three colors were validated as a set. A fourth model gets neutral gray until the
// palette is extended (never a generated or reused hue).
const colorOf = (i) => SERIES[i] ? `var(${SERIES[i]})` : "var(--text-secondary)";

function cell(text, cls) {
  return h("td", cls ? { class: cls } : {}, text);
}

function fillTable(id, rows, emptyText, columns) {
  $(id).replaceChildren(...(rows.length ? rows
    : [h("tr", {}, h("td", { class: "empty", colspan: columns }, emptyText))]));
}

// ---- Tiles and tables ----------------------------------------------------

function renderTiles(d) {
  const L = d.last5m;
  const queued = d.models.reduce((sum, m) => sum + m.queued, 0);
  const workers = d.pods.filter((p) => p.role === "worker").length;
  const tiles = [
    ["Queued jobs", num(queued), "waiting for a worker, right now"],
    ["Worker pods", num(workers), `plus ${num(d.pods.length - workers)} gateway pod${d.pods.length - workers === 1 ? "" : "s"}`],
    ["Requests per minute", num(L.requests_per_min, 1), "chat requests, last 5 min"],
    ["p95 chat latency", seconds(L.p95_latency_ms), `average ${seconds(L.avg_latency_ms)}, last 5 min`],
    ["Tokens per second", num(L.tokens_per_sec, 1), "per worker, last 5 min"],
    ["Server errors", num(L.errors), `last 5 min · ${num(L.client_errors)} client errors (4xx)`],
  ];
  $("tiles").replaceChildren(...tiles.map(([label, value, note]) => h("div", { class: "tile" },
    h("div", { class: "label" }, label), h("div", { class: "value" }, value), h("div", { class: "note" }, note))));

  const T = d.totals;
  $("totals").textContent =
    `Last 5 min: ${num(L.jobs)} jobs, ${compact(L.tokens_in)} tokens in, ${compact(L.tokens_out)} tokens out` +
    `${L.expired_jobs ? `, ${num(L.expired_jobs)} jobs expired in the queue` : ""}. ` +
    `All time: ${num(T.requests)} API requests (${num(T.errors)} server errors), ${num(T.jobs)} jobs, ` +
    `${compact(T.tokens_in)} tokens in, ${compact(T.tokens_out)} tokens out.`;
}

function renderModels(d) {
  fillTable("models", d.models.map((m, i) => h("tr", {},
    h("td", {}, h("span", { class: "key", style: `background:${colorOf(i)}` }), h("code", {}, m.model)),
    cell(m.hf_id), cell(num(m.queued), "num"), cell(num(m.pods), "num"), cell(num(m.jobs), "num"),
    cell(num(m.tokens_per_sec, 1), "num"), cell(seconds(m.p95_inference_ms), "num"),
  )), "No models.", 7);
}

function renderPods(d) {
  fillTable("pods", d.pods.map((p) => h("tr", {},
    cell(p.pod), cell(p.role), cell(p.model ?? DASH),
    h("td", {},
      h("span", { class: "meter", role: "img", "aria-label": `${num(p.cpu_percent)}% CPU` },
        h("span", { style: `width:${Math.min(100, p.cpu_percent)}%` })),
      `${num(p.cpu_percent)}%`),
    cell(`${num(p.mem_mb)} MB`, "num"), cell(`${num(p.age_s)} s ago`, "num"),
  )), "No live pods. Are the metrics sidecars running?", 6);
}

function renderRecent(d) {
  fillTable("recent", d.recent.map((e) => e.type === "request"
    ? h("tr", {}, cell(clock(e.ts)), cell(`${e.method} ${e.endpoint}`), cell(e.pod), cell(e.model ?? DASH),
        cell(String(e.status)), cell(seconds(e.latency_ms), "num"), cell(DASH, "num"),
        cell(e.user ? `user ${e.user}, key "${e.key_name}"` : "no valid key"))
    : h("tr", {}, cell(clock(e.ts)), cell("job"), cell(e.pod), cell(e.model), cell(e.status),
        cell(seconds(e.inference_ms), "num"), cell(`${num(e.prompt_tokens)} → ${num(e.completion_tokens)}`, "num"),
        cell(e.status === "expired" ? `waited ${seconds(e.queue_ms)} in the queue, skipped`
          : `${num(e.tokens_per_sec, 1)} tok/s, queued ${seconds(e.queue_ms)}`)),
  ), "No events yet. Send a chat request.", 8);
}

// ---- Line charts ---------------------------------------------------------

function niceTicks(max, integer) {
  if (integer) {
    const top = Math.max(1, Math.ceil(max));
    const step = Math.max(1, Math.ceil(top / 4));
    const ticks = [];
    for (let v = 0; v < top + step; v += step) ticks.push(v);
    return ticks;
  }
  if (!(max > 0)) return [0, 1];
  const raw = max / 4;
  const p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((k) => k * p).find((st) => st >= raw);
  const ticks = [];
  for (let i = 0; i * step < max + step - 1e-9; i++) ticks.push(+(i * step).toFixed(6));
  return ticks;
}

// cfg: { t: [unix seconds], bucket, series: [{ name, color, values }], integer, format }
function lineChart(fig, cfg) {
  const plot = fig.querySelector(".plot");
  const W = Math.max(280, plot.clientWidth), H = plot.clientHeight || 180;
  const multi = cfg.series.length > 1;
  const m = { l: 44, r: multi ? 120 : 14, t: 8, b: 22 };
  const iw = W - m.l - m.r, ih = H - m.t - m.b, n = cfg.t.length;
  const values = cfg.series.flatMap((s) => s.values).filter((v) => v != null);
  const ticks = niceTicks(values.length ? Math.max(...values) : 0, cfg.integer);
  const top = ticks[ticks.length - 1];
  const x = (i) => m.l + (n > 1 ? (i * iw) / (n - 1) : 0);
  const y = (v) => m.t + ih - (v / top) * ih;

  const root = svg("svg", {
    width: W, height: H, viewBox: `0 0 ${W} ${H}`, tabindex: 0, role: "img",
    "aria-label": `${fig.querySelector("figcaption").textContent}. Left and right arrow keys step through the values; the table below lists them all.`,
  });

  // Gridlines with y ticks, and a time label every 5 minutes.
  for (const v of ticks) {
    root.append(svg("line", { class: v === 0 ? "axis" : "grid", x1: m.l, x2: m.l + iw, y1: y(v), y2: y(v) }));
    root.append(svgText({ class: "tick", x: m.l - 6, y: y(v) + 4, "text-anchor": "end" }, cfg.format(v)));
  }
  const span = (cfg.t[n - 1] - cfg.t[0]) || 1;
  const every = [300, 600, 900, 1200, 1800].find((st) => (iw * st) / span >= 70) ?? 3600;   // >= 70 px apart
  cfg.t.forEach((t, i) => {
    if (t % every === 0) root.append(svgText({ class: "tick", x: x(i), y: H - 6, "text-anchor": "middle" }, hhmm(t)));
  });

  // Lines (a gap where there's no data, a dot for a point on its own) and an end dot.
  // The first series is drawn last, so it's on top where lines overlap: that's also the
  // series that gets the direct label when labels would collide.
  const lastIndex = (s) => s.values.findLastIndex((v) => v != null);
  for (const s of [...cfg.series].reverse()) {
    let d = "";
    s.values.forEach((v, i) => {
      if (v == null) return;
      const alone = s.values[i - 1] == null && s.values[i + 1] == null;
      if (alone) root.append(svg("circle", { cx: x(i), cy: y(v), r: 4, fill: s.color }));
      d += `${s.values[i - 1] == null ? "M" : "L"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
    });
    if (d) root.append(svg("path", { class: "line", d, stroke: s.color }));
    const li = lastIndex(s);
    if (li >= 0) root.append(svg("circle", { cx: x(li), cy: y(s.values[li]), r: 4, fill: s.color,
                                             stroke: "var(--surface-1)", "stroke-width": 2 }));
  }
  // Direct labels for several series. One that would collide with a label already placed
  // is left out (the legend and the tooltip still name it), rather than nudged off its line.
  const labelYs = [];
  for (const s of multi ? cfg.series : []) {
    const li = lastIndex(s);
    if (li < 0) continue;
    const ey = y(s.values[li]);
    if (labelYs.every((ly) => Math.abs(ly - ey) >= 13)) {
      labelYs.push(ey);
      root.append(svgText({ class: "end-label", x: x(li) + 9, y: ey + 4 }, `${s.name} ${cfg.format(s.values[li])}`));
    }
  }

  // Hover and keyboard layer: a crosshair that snaps to the nearest step, and one
  // tooltip listing every series at that time.
  const cross = svg("line", { class: "crosshair", y1: m.t, y2: m.t + ih, visibility: "hidden" });
  const hit = svg("rect", { x: m.l, y: m.t, width: iw, height: ih, fill: "transparent" });
  root.append(cross, hit);
  const tip = h("div", { class: "tooltip", hidden: "" });

  const show = (i) => {
    if (i == null) { cross.setAttribute("visibility", "hidden"); tip.hidden = true; return; }
    i = Math.max(0, Math.min(n - 1, i));
    fig._hover = i;
    cross.setAttribute("x1", x(i));
    cross.setAttribute("x2", x(i));
    cross.setAttribute("visibility", "visible");
    tip.replaceChildren(
      h("div", { class: "when" }, `${clock(cfg.t[i])} – ${clock(cfg.t[i] + cfg.bucket)}`),
      ...cfg.series.map((s) => h("div", { class: "row" },
        h("span", { class: "key", style: `background:${s.color}` }),
        h("strong", {}, s.values[i] == null ? "no data" : cfg.format(s.values[i])),
        h("span", { class: "name" }, s.name))),
    );
    tip.hidden = false;
    const width = tip.offsetWidth;
    tip.style.left = `${x(i) + 12 + width > W ? x(i) - 12 - width : x(i) + 12}px`;
    tip.style.top = `${m.t}px`;
  };
  const indexAt = (e) => Math.round(((e.clientX - root.getBoundingClientRect().left - m.l) / iw) * (n - 1));
  hit.addEventListener("pointermove", (e) => show(indexAt(e)));
  hit.addEventListener("pointerleave", () => { fig._hover = null; show(null); });
  root.addEventListener("focus", () => show(fig._hover ?? n - 1));
  root.addEventListener("blur", () => { fig._hover = null; show(null); });
  root.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    show((fig._hover ?? n - 1) + (e.key === "ArrowLeft" ? -1 : 1));
  });

  const hadFocus = plot.contains(document.activeElement);
  plot.replaceChildren(root, tip);
  if (hadFocus) root.focus({ preventScroll: true });
  if (fig._hover != null) show(fig._hover);   // keep the readout steady across refreshes

  // Legend (only with several series) and the table view.
  const legend = fig.querySelector(".legend");
  if (legend) legend.replaceChildren(...cfg.series.map((s) =>
    h("span", {}, h("span", { class: "key", style: `background:${s.color}` }), s.name)));
  const tableView = fig.querySelector(".table-view");
  const scroll = tableView.scrollTop;
  tableView.replaceChildren(h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "From"), ...cfg.series.map((s) => h("th", { class: "num" }, s.name)))),
    h("tbody", {}, ...cfg.t.map((t, i) => h("tr", {}, cell(clock(t)),
      ...cfg.series.map((s) => cell(s.values[i] == null ? DASH : cfg.format(s.values[i]), "num")))).reverse())));
  tableView.scrollTop = scroll;
}

function renderCharts(d) {
  const S = d.series;
  const base = { t: S.t, bucket: S.bucket_s };
  lineChart($("chart-pods"), {
    ...base, integer: true, format: (v) => num(v),
    series: d.models.map((m, i) => ({ name: m.model, color: colorOf(i), values: S.worker_pods[m.model] ?? [] })),
  });
  lineChart($("chart-rpm"), {
    ...base, format: (v) => num(v, v > 0 && v < 10 && v % 1 ? 1 : 0),
    series: [{ name: "requests per minute", color: colorOf(0), values: S.requests_per_min }],
  });
  lineChart($("chart-latency"), {
    ...base, format: (v) => `${num(v, v > 0 && v < 10 && v % 1 ? 1 : 0)} s`,
    series: [{ name: "p95 latency", color: colorOf(0), values: S.p95_latency_s }],
  });
}

// ---- Refresh loop --------------------------------------------------------

function render(d) {
  renderTiles(d);
  renderModels(d);
  renderCharts(d);
  renderPods(d);
  renderRecent(d);
}

async function refresh() {
  try {
    const res = await fetch("/api/summary", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    last = await res.json();
    render(last);
    $("status").textContent = `updated ${clock(last.now)}`;
  } catch (err) {
    // Keep showing the last good data; just say it's stale.
    $("status").textContent = `can't load metrics (${err.message}), retrying`;
  } finally {
    setTimeout(refresh, REFRESH_MS);
  }
}

window.addEventListener("resize", () => { if (last) renderCharts(last); });
refresh();
