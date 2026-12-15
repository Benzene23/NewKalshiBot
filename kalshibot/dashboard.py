"""Build a self-contained HTML dashboard (data/site/index.html) from the SQLite store."""
import json
from datetime import datetime, timezone
from pathlib import Path

from .bot import gate_status
from .changelog import CHANGELOG, RULE_VERSION
from .review import calibration, summarize_calibration


def _rows(db, sql, args=()):
    return [dict(r) for r in db.q(sql, args)]


def collect(db, cfg) -> dict:
    trades = _rows(db, "SELECT * FROM trades WHERE status != 'cancelled' ORDER BY ts DESC")
    for t in trades:
        t["context"] = json.loads(t["context"]) if t.get("context") else {}
    last_run = db.one("SELECT MAX(id) FROM runs")
    board = []
    if last_run:
        for f in _rows(db, "SELECT * FROM forecasts WHERE run_id=? ORDER BY event", (last_run,)):
            f["notes"] = json.loads(f["notes"]) if f.get("notes") else {}
            f["buckets"] = _rows(db, """SELECT s.label, s.model_p, s.yes_bid, s.yes_ask FROM snapshots s
                JOIN (SELECT ticker, MAX(id) mid FROM snapshots WHERE event=? GROUP BY ticker) l ON s.id=l.mid
                ORDER BY COALESCE(s.floor, -999), COALESCE(s.cap, 999)""", (f["event"],))
            board.append(f)
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    mode = "live" if cfg.live else "paper"
    reviews = _rows(db, "SELECT * FROM reviews ORDER BY id DESC LIMIT 14")
    for r in reviews:
        r["summary"], r["advice"] = json.loads(r["summary"]), json.loads(r["advice"])
    latest_bt = db.one("SELECT MAX(ts) FROM backtests")
    backtests = _rows(db, """SELECT variant, params, is_current, n_trades, wins, staked, pnl, roi, avg_return
                             FROM backtests WHERE ts=? ORDER BY is_current DESC, avg_return DESC""", (latest_bt,)) \
        if latest_bt else []
    backtests = [b for b in backtests if b["is_current"] or b["n_trades"] >= 5][:16]
    return {
        "generated": datetime.now(timezone.utc).isoformat(),
        "rule_version": RULE_VERSION,
        "mode": mode,
        "config": {k: getattr(cfg, k) for k in ("monthly_budget", "max_per_trade", "max_per_event", "max_per_day",
                                                 "min_edge", "market_weight", "kelly_fraction", "max_disagreement", "max_event_divergence",
                                                 "min_hours_left", "max_lead_hours", "min_price", "max_price")},
        "month_spent": db.spent(mode, month + "-01"),
        "gate": gate_status(db, cfg),
        "trades": trades,
        "decisions": _rows(db, "SELECT * FROM decisions ORDER BY id DESC LIMIT 400"),
        "runs": _rows(db, "SELECT * FROM runs ORDER BY id DESC LIMIT 120"),
        "board": board,
        "calibration": summarize_calibration(calibration(db)),
        "biases": _rows(db, """SELECT * FROM biases WHERE ts=(SELECT MAX(ts) FROM biases)
                               ORDER BY ABS(value) DESC"""),
        "bias_history": _rows(db, "SELECT ts, station, kind, source, value FROM biases ORDER BY ts"),
        "changelog": CHANGELOG,
        "reviews": reviews,
        "backtests": backtests,
        "arb": _rows(db, "SELECT id, ts, n_events, n_brackets, best_yes_margin, best_yes_event, best_no_margin, "
                         "best_no_event, n_opportunities FROM arb_scans ORDER BY id DESC LIMIT 200"),
        "arb_total": dict(db.q("SELECT COUNT(*) scans, COALESCE(SUM(n_brackets),0) brackets, "
                               "COALESCE(SUM(n_opportunities),0) opps FROM arb_scans")[0]),
    }


def build(db, cfg) -> Path:
    data = collect(db, cfg)
    out = cfg.data_dir / "site" / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    out.write_text(TEMPLATE.replace("/*__DATA__*/null", payload))
    print(f"Dashboard written to {out}")
    return out


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kalshi Weather Bot</title>
<style>
.viz-root {
  color-scheme: light;
  --page: #f9f9f9; --surface-1: #ffffff; --text-primary: #191919; --text-secondary: #666666;
  --grid: #e7e7e7; --axis: #c2c2c2; --border: rgba(11,11,11,0.10);
  --series-1: #257de0; --series-2: #f47230;
  --good: #0aac23; --good-text: #006c10; --warning: #fbb315; --critical: #dc3c3d;
}
@media (prefers-color-scheme: dark) {
  :root:where(:not([data-theme="light"])) .viz-root {
    color-scheme: dark;
    --page: #0b0b0b; --surface-1: #191919; --text-primary: #efefef; --text-secondary: #9c9c9c;
    --grid: #303030; --axis: #474747; --border: rgba(255,255,255,0.10);
    --series-1: #338ced; --series-2: #e76624; --good-text: #53c556;
  }
}
:root[data-theme="dark"] .viz-root {
  color-scheme: dark;
  --page: #0b0b0b; --surface-1: #191919; --text-primary: #efefef; --text-secondary: #9c9c9c;
  --grid: #303030; --axis: #474747; --border: rgba(255,255,255,0.10);
  --series-1: #338ced; --series-2: #e76624; --good-text: #53c556;
}
* { box-sizing: border-box; }
body { margin: 0; }
.viz-root { font: 14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; background: var(--page);
  color: var(--text-primary); min-height: 100vh; padding: 20px; }
.wrap { max-width: 1180px; margin: 0 auto; }
header { display: flex; flex-wrap: wrap; align-items: baseline; gap: 12px; margin-bottom: 16px; }
h1 { font-size: 22px; margin: 0; }
h2 { font-size: 16px; margin: 0 0 4px; }
.sub { color: var(--text-secondary); font-size: 13px; }
.pill { display: inline-flex; align-items: center; gap: 6px; padding: 2px 10px; border-radius: 999px;
  border: 1px solid var(--border); font-size: 12px; background: var(--surface-1); }
.dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
nav { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0 16px; }
nav button { font: inherit; padding: 6px 12px; border-radius: 8px; border: 1px solid var(--border);
  background: var(--surface-1); color: var(--text-primary); cursor: pointer; }
nav button[aria-selected="true"] { border-color: var(--series-1); box-shadow: inset 0 -2px 0 var(--series-1); }
.grid { display: grid; gap: 12px; }
.tiles { grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); margin-bottom: 12px; }
.card { background: var(--surface-1); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }
.tile .v { font-size: 26px; font-weight: 600; margin-top: 2px; }
.tile .l { color: var(--text-secondary); font-size: 12px; }
.tile .s { color: var(--text-secondary); font-size: 12px; margin-top: 2px; }
.good { color: var(--good-text); } .bad { color: var(--critical); }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--grid); vertical-align: top; }
th { color: var(--text-secondary); font-weight: 500; font-size: 12px; }
td.n, th.n { text-align: right; font-variant-numeric: tabular-nums; }
tr.click { cursor: pointer; } tr.click:hover td { background: var(--page); }
.reason { color: var(--text-secondary); font-size: 13px; margin: 6px 0 10px; max-width: 900px; }
.detail td { background: var(--page); }
.legend { display: flex; gap: 14px; font-size: 12px; color: var(--text-secondary); margin: 4px 0; }
.legend i { display: inline-block; width: 12px; height: 10px; border-radius: 2px; margin-right: 5px; vertical-align: -1px; }
.legend i.line { height: 2px; vertical-align: 3px; }
svg text { fill: var(--text-secondary); font-size: 11px; }
.tip { position: fixed; pointer-events: none; background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 8px; padding: 6px 9px; font-size: 12px; box-shadow: 0 4px 14px rgba(0,0,0,.12); display: none; z-index: 9; }
.tip b { display: block; font-size: 13px; }
.timeline { border-left: 2px solid var(--grid); margin-left: 6px; padding-left: 16px; }
.timeline .item { margin-bottom: 14px; position: relative; }
.timeline .item::before { content: ""; position: absolute; left: -22px; top: 5px; width: 10px; height: 10px;
  border-radius: 50%; background: var(--series-1); border: 2px solid var(--surface-1); }
.muted { color: var(--text-secondary); }
.status { display: inline-flex; gap: 5px; align-items: center; font-size: 12px; }
details summary { cursor: pointer; color: var(--text-secondary); font-size: 12px; margin-top: 6px; }
.scroll { overflow-x: auto; }
.theme { margin-left: auto; }
section[hidden] { display: none; }
</style>
</head>
<body>
<div class="viz-root">
<div class="wrap">
  <header>
    <h1>🌡️ Kalshi Weather Bot</h1>
    <span id="modepill" class="pill"></span>
    <span id="healthpill" class="pill"></span>
    <span class="sub" id="gen"></span>
    <button class="pill theme" id="themebtn" type="button">Toggle theme</button>
  </header>
  <div class="grid tiles" id="tiles"></div>
  <nav id="tabs" role="tablist"></nav>
  <section id="tab-overview"></section>
  <section id="tab-trades" hidden></section>
  <section id="tab-board" hidden></section>
  <section id="tab-decisions" hidden></section>
  <section id="tab-learning" hidden></section>
  <section id="tab-improvements" hidden></section>
  <section id="tab-health" hidden></section>
</div>
<div class="tip" id="tip"></div>
</div>
<script>
const D = /*__DATA__*/null;
const $ = (s) => document.querySelector(s);
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k != null) e.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return e;
}
const NS = "http://www.w3.org/2000/svg";
function s(tag, attrs = {}) { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); return e; }
const money = (x) => (x == null ? "–" : (x < 0 ? "−$" : "$") + Math.abs(x).toFixed(2));
const smoney = (x) => (x == null ? "–" : (x >= 0 ? "+" : "−") + "$" + Math.abs(x).toFixed(2));
const pct = (x, d = 0) => (x == null ? "–" : (x * 100).toFixed(d) + "%");
const spct = (x, d = 1) => (x == null ? "–" : (x >= 0 ? "+" : "−") + Math.abs(x * 100).toFixed(d) + "%");
const when = (t) => t ? new Date(t).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"}) : "–";
const tip = $("#tip");
function showTip(ev, title, lines) {
  tip.replaceChildren(el("b", {text: title}), ...lines.map((l) => el("div", {text: l})));
  tip.style.display = "block";
  const x = Math.min(ev.clientX + 14, innerWidth - tip.offsetWidth - 8), y = Math.min(ev.clientY + 14, innerHeight - tip.offsetHeight - 8);
  tip.style.left = x + "px"; tip.style.top = y + "px";
}
const hideTip = () => (tip.style.display = "none");

// ---------- theme
$("#themebtn").onclick = () => {
  const r = document.documentElement, dark = r.dataset.theme ? r.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  r.dataset.theme = dark ? "light" : "dark";
};

// ---------- header + tiles
const lastRun = D.runs[0];
const ageH = lastRun ? (Date.now() - new Date(lastRun.ts)) / 3.6e6 : Infinity;
$("#modepill").append(el("span", {class: "dot", style: `background:${D.mode === "live" ? "var(--critical)" : "var(--series-1)"}`}),
  `${D.mode.toUpperCase()} · rules ${D.rule_version}`);
const healthy = ageH < 3 && !(lastRun && lastRun.warnings);
$("#healthpill").append(el("span", {class: "dot", style: `background:${ageH < 3 ? (healthy ? "var(--good)" : "var(--warning)") : "var(--critical)"}`}),
  ageH < 3 ? (healthy ? "✓ Healthy" : "⚠ Running with warnings") : "✕ Stale: no run in " + (isFinite(ageH) ? ageH.toFixed(0) + "h" : "ever"));
$("#gen").textContent = "Updated " + when(D.generated) + (lastRun ? ` · last run ${when(lastRun.ts)}` : "");

const settled = D.trades.filter((t) => t.status === "settled" && t.mode === D.mode);
const open = D.trades.filter((t) => t.status === "open" && t.mode === D.mode);
const pnl = settled.reduce((a, t) => a + t.pnl, 0), staked = settled.reduce((a, t) => a + t.cost, 0);
const wins = settled.filter((t) => t.pnl > 0).length;
const g = D.gate;
function tile(l, v, sub, cls) { return el("div", {class: "card tile"}, el("div", {class: "l", text: l}), el("div", {class: "v " + (cls || ""), text: v}), sub ? el("div", {class: "s", text: sub}) : null); }
$("#tiles").append(
  tile(`${D.mode} P&L (settled)`, smoney(pnl), staked ? `${spct(pnl / staked)} on ${money(staked)} staked` : "nothing settled yet", pnl > 0 ? "good" : pnl < 0 ? "bad" : ""),
  tile("Win rate", settled.length ? pct(wins / settled.length) : "–", `${settled.length} settled · ${open.length} open`),
  tile("Spent this month", money(D.month_spent), `of ${money(D.config.monthly_budget)} hard cap`),
  tile("Review gate", g.passed ? "✓ Passed" : `${g.n}/${g.need}`, `avg return ${spct(g.avg_return)} (need ≥ ${pct(g.min_avg_return)})`, g.passed ? "good" : ""),
  tile("Brier: model vs market", D.calibration.n ? `${D.calibration.brier_model.toFixed(3)} / ${D.calibration.brier_market.toFixed(3)}` : "–",
       D.calibration.n ? (D.calibration.brier_model < D.calibration.brier_market ? `model sharper · ${D.calibration.n} buckets` : `market sharper · ${D.calibration.n} buckets`) : "waiting for settlements"),
);

// ---------- tabs
const TABS = [["overview", "Overview"], ["trades", "Trades & why"], ["board", "Market board"], ["decisions", "All decisions"],
              ["learning", "Learning"], ["improvements", "Improvements"], ["health", "Monitoring"]];
for (const [id, label] of TABS) {
  $("#tabs").append(el("button", {role: "tab", "aria-selected": id === "overview" ? "true" : "false", text: label, onclick: () => {
    for (const [o] of TABS) { $("#tab-" + o).hidden = o !== id; }
    document.querySelectorAll("#tabs button").forEach((b) => b.setAttribute("aria-selected", b.textContent === label ? "true" : "false"));
  }}));
}

// ---------- charts
function lineChart(series, {height = 220, yfmt = (v) => v.toFixed(2), zero = true, xfmt = when} = {}) {
  // series: [{name, color, points:[{x:Date, y}]}]
  const W = 760, H = height, m = {l: 54, r: 70, t: 12, b: 26};
  const all = series.flatMap((s) => s.points);
  const root = el("div");
  if (!all.length) { root.append(el("p", {class: "muted", text: "No data yet."})); return root; }
  let xs = all.map((p) => +p.x), ys = all.map((p) => p.y);
  let x0 = Math.min(...xs), x1 = Math.max(...xs); if (x0 === x1) { x0 -= 3.6e6; x1 += 3.6e6; }
  let y0 = Math.min(...ys, zero ? 0 : Infinity), y1 = Math.max(...ys, zero ? 0 : -Infinity); if (y0 === y1) { y0 -= 1; y1 += 1; }
  const pad = (y1 - y0) * 0.08; if (y0 < 0 || !zero) y0 -= pad; y1 += pad;
  const X = (x) => m.l + (x - x0) / (x1 - x0) * (W - m.l - m.r), Y = (y) => H - m.b - (y - y0) / (y1 - y0) * (H - m.t - m.b);
  const svg = s("svg", {viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img"});
  for (let i = 0; i <= 4; i++) {
    const v = y0 + (y1 - y0) * i / 4;
    svg.append(s("line", {x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), stroke: "var(--grid)"}));
    const t = s("text", {x: m.l - 6, y: Y(v) + 4, "text-anchor": "end"}); t.textContent = yfmt(v); svg.append(t);
  }
  if (zero && y0 < 0 && y1 > 0) svg.append(s("line", {x1: m.l, x2: W - m.r, y1: Y(0), y2: Y(0), stroke: "var(--axis)"}));
  for (const xv of [x0, (x0 + x1) / 2, x1]) { const t = s("text", {x: X(xv), y: H - 8, "text-anchor": "middle"}); t.textContent = xfmt(new Date(xv)); svg.append(t); }
  for (const se of series) {
    if (!se.points.length) continue;
    const d = se.points.map((p, i) => (i ? "L" : "M") + X(+p.x).toFixed(1) + "," + Y(p.y).toFixed(1)).join("");
    svg.append(s("path", {d, fill: "none", stroke: se.color, "stroke-width": 2, "stroke-linejoin": "round"}));
    const lp = se.points[se.points.length - 1];
    svg.append(s("circle", {cx: X(+lp.x), cy: Y(lp.y), r: 4, fill: se.color, stroke: "var(--surface-1)", "stroke-width": 2}));
    const t = s("text", {x: X(+lp.x) + 8, y: Y(lp.y) + 4}); t.textContent = se.name; svg.append(t);
  }
  const cross = s("line", {y1: m.t, y2: H - m.b, stroke: "var(--axis)", visibility: "hidden"}); svg.append(cross);
  const hit = s("rect", {x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent"}); svg.append(hit);
  hit.addEventListener("pointermove", (ev) => {
    const r = svg.getBoundingClientRect(), xv = x0 + ((ev.clientX - r.left) * W / r.width - m.l) / (W - m.l - m.r) * (x1 - x0);
    let best = null;
    for (const p of all) if (!best || Math.abs(+p.x - xv) < Math.abs(+best.x - xv)) best = p;
    cross.setAttribute("x1", X(+best.x)); cross.setAttribute("x2", X(+best.x)); cross.setAttribute("visibility", "visible");
    const lines = series.map((se) => { const q = se.points.filter((p) => +p.x <= +best.x).pop(); return `${q ? yfmt(q.y) : "–"}  ${se.name}`; });
    showTip(ev, xfmt(best.x), lines.concat(best.label ? [best.label] : []));
  });
  hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); hideTip(); });
  if (series.length > 1) root.append(el("div", {class: "legend"}, ...series.map((se) => el("span", {}, el("i", {class: "line", style: `background:${se.color}`}), se.name))));
  root.append(svg);
  return root;
}

function bucketChart(buckets, chosen) {
  // grouped bars: model probability vs market (ask) per bucket; chosen bucket outlined
  const W = 760, H = 190, m = {l: 40, r: 10, t: 10, b: 34};
  const root = el("div");
  root.append(el("div", {class: "legend"}, el("span", {}, el("i", {style: "background:var(--series-1)"}), "Model probability"),
    el("span", {}, el("i", {style: "background:var(--series-2)"}), "Market price (YES ask)")));
  const svg = s("svg", {viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img"});
  const n = buckets.length, gw = (W - m.l - m.r) / Math.max(n, 1), bw = Math.min(26, gw / 2 - 6);
  const Y = (v) => H - m.b - v * (H - m.t - m.b);
  for (const v of [0, 0.25, 0.5, 0.75, 1]) {
    svg.append(s("line", {x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), stroke: v ? "var(--grid)" : "var(--axis)"}));
    const t = s("text", {x: m.l - 6, y: Y(v) + 4, "text-anchor": "end"}); t.textContent = pct(v); svg.append(t);
  }
  buckets.forEach((b, i) => {
    const cx = m.l + gw * i + gw / 2;
    const vals = [[b.model_p, "var(--series-1)", "Model"], [b.yes_ask, "var(--series-2)", "Market ask"]];
    vals.forEach(([v, c, name], j) => {
      if (v == null) return;
      const x = cx - bw - 1 + j * (bw + 2), h = Math.max(1, Y(0) - Y(v));
      const r = s("path", {d: `M${x},${Y(0)} V${Y(0) - h + 4} q0,-4 4,-4 h${bw - 8} q4,0 4,4 V${Y(0)} Z`, fill: c});
      if (h < 5) r.setAttribute("d", `M${x},${Y(0)} h${bw} v${-h} h${-bw} Z`);
      const hitr = s("rect", {x: x - 1, y: m.t, width: bw + 2, height: Y(0) - m.t, fill: "transparent"});
      const lines = [`Model ${pct(b.model_p, 1)}`, `Market bid ${b.yes_bid ?? "–"} / ask ${b.yes_ask ?? "–"}`];
      hitr.addEventListener("pointermove", (ev) => { r.setAttribute("opacity", 0.8); showTip(ev, b.label, lines); });
      hitr.addEventListener("pointerleave", () => { r.removeAttribute("opacity"); hideTip(); });
      svg.append(r, hitr);
    });
    if (chosen && b.ticker === chosen) svg.append(s("rect", {x: cx - bw - 5, y: m.t - 4, width: 2 * bw + 10, height: Y(0) - m.t + 8, fill: "none", stroke: "var(--text-primary)", "stroke-dasharray": "4 3", rx: 6}));
    const t = s("text", {x: cx, y: H - 14, "text-anchor": "middle"}); t.textContent = b.label; svg.append(t);
  });
  root.append(svg);
  return root;
}

function reliability(bins) {
  const W = 360, H = 300, m = {l: 44, r: 12, t: 12, b: 34};
  const X = (v) => m.l + v * (W - m.l - m.r), Y = (v) => H - m.b - v * (H - m.t - m.b);
  const root = el("div");
  root.append(el("div", {class: "legend"}, el("span", {}, el("i", {style: "background:var(--series-1);border-radius:50%"}), "Model"),
    el("span", {}, el("i", {style: "background:var(--series-2);border-radius:50%"}), "Market"), el("span", {}, "dashed = perfect calibration")));
  const svg = s("svg", {viewBox: `0 0 ${W} ${H}`, width: "100%", style: "max-width:420px", role: "img"});
  for (const v of [0, .25, .5, .75, 1]) {
    svg.append(s("line", {x1: X(0), x2: X(1), y1: Y(v), y2: Y(v), stroke: "var(--grid)"}));
    let t = s("text", {x: m.l - 6, y: Y(v) + 4, "text-anchor": "end"}); t.textContent = pct(v); svg.append(t);
    t = s("text", {x: X(v), y: H - 16, "text-anchor": "middle"}); t.textContent = pct(v); svg.append(t);
  }
  let t = s("text", {x: (W + m.l) / 2, y: H - 2, "text-anchor": "middle"}); t.textContent = "predicted probability"; svg.append(t);
  svg.append(s("line", {x1: X(0), y1: Y(0), x2: X(1), y2: Y(1), stroke: "var(--axis)", "stroke-dasharray": "4 4"}));
  for (const b of bins) {
    const c = b.source === "model" ? "var(--series-1)" : "var(--series-2)";
    const r = Math.max(4, Math.min(10, 3 + Math.sqrt(b.n)));
    const dot = s("circle", {cx: X(b.pred), cy: Y(b.obs), r, fill: c, stroke: "var(--surface-1)", "stroke-width": 2});
    const hit = s("circle", {cx: X(b.pred), cy: Y(b.obs), r: 12, fill: "transparent"});
    hit.addEventListener("pointermove", (ev) => showTip(ev, `${b.source}: predicted ${pct(b.pred)}`, [`happened ${pct(b.obs)}`, `${b.n} buckets`]));
    hit.addEventListener("pointerleave", hideTip);
    svg.append(dot, hit);
  }
  root.append(svg);
  return root;
}

function table(cols, rows, {onclick, detail} = {}) {
  const tb = el("tbody");
  for (const r of rows) {
    const tr = el("tr", detail ? {class: "click"} : {}, ...cols.map(([, f, cls]) => el("td", cls ? {class: cls} : {}, f(r))));
    tb.append(tr);
    if (detail) {
      let open = null;
      tr.addEventListener("click", () => { if (open) { open.remove(); open = null; return; }
        open = el("tr", {class: "detail"}, el("td", {colspan: cols.length}, detail(r))); tr.after(open); });
    }
  }
  return el("div", {class: "scroll"}, el("table", {}, el("thead", {}, el("tr", {}, ...cols.map(([h, , cls]) => el("th", cls ? {class: cls} : {}, h)))), tb));
}
const card = (title, sub, ...kids) => el("div", {class: "card", style: "margin-bottom:12px"}, el("h2", {text: title}), sub ? el("div", {class: "sub", text: sub}) : null, ...kids);
const resultCell = (t) => t.status === "settled" ? el("span", {class: t.pnl > 0 ? "good" : "bad", text: (t.pnl > 0 ? "✓ won " : "✕ lost ") + smoney(t.pnl)}) : el("span", {class: "muted", text: "open"});

function tradeDetail(t) {
  const c = t.context || {}, n = c.notes || {};
  const box = el("div");
  box.append(el("div", {class: "reason", text: t.reason}));
  if (c.buckets && c.buckets.length) box.append(bucketChart(c.buckets, t.ticker));
  const facts = ["nws", "det", "ens"].filter((k) => n[k] != null).map((k) => `${k.toUpperCase()} ${n[k]}°F`);
  if (n.biases) facts.push("bias " + Object.entries(n.biases).map(([k, v]) => `${k} ${v > 0 ? "+" : ""}${v}`).join(", "));
  if (n.six_hr != null) facts.push(`exact 6-h extreme ${n.six_hr}°F`);
  box.append(el("div", {class: "sub", text: facts.join(" · ")}));
  return box;
}

// ---------- overview
(function () {
  const sec = $("#tab-overview");
  const pts = (mode) => {
    let cum = 0;
    return D.trades.filter((t) => t.mode === mode && t.status === "settled").sort((a, b) => (a.settled_ts > b.settled_ts ? 1 : -1))
      .map((t) => ({x: new Date(t.settled_ts), y: (cum += t.pnl), label: `${t.ticker} ${smoney(t.pnl)}`}));
  };
  const series = [{name: "Paper", color: "var(--series-1)", points: pts("paper")}];
  if (D.trades.some((t) => t.mode === "live")) series.push({name: "Live", color: "var(--series-2)", points: pts("live")});
  sec.append(card("Cumulative P&L", "Settled trades only. Hover for values.", lineChart(series, {yfmt: (v) => smoney(v)})));
  const rv = D.reviews[0];
  if (rv) sec.append(card("Latest daily review", "Advice only: nothing changes automatically. " + when(rv.ts),
    el("ul", {}, ...rv.summary.map((x) => el("li", {text: x}))), el("h2", {text: "Advice", style: "margin-top:8px"}),
    el("ul", {}, ...rv.advice.map((x) => el("li", {text: x})))));
  const recent = D.trades.slice(0, 8);
  sec.append(card("Recent trades", "Click a row to see why it was made.", recent.length ? table([
    ["When", (t) => when(t.ts)], ["Market", (t) => t.ticker], ["Bet", (t) => `${t.side.toUpperCase()} ${t.label}`],
    ["Price", (t) => money(t.price), "n"], ["Model", (t) => pct(t.model_p), "n"], ["Edge", (t) => (t.edge * 100).toFixed(1) + "¢", "n"],
    ["Result", resultCell]], recent, {detail: tradeDetail}) : el("p", {class: "muted", text: "No trades yet."})));
})();

// ---------- trades
(function () {
  const sec = $("#tab-trades");
  sec.append(card("Every trade and the reasoning behind it", `${D.trades.length} trades. Click a row for the forecast vs market chart of that city-day; the dashed box marks the bucket traded.`,
    table([["When", (t) => when(t.ts)], ["Mode", (t) => t.mode], ["Strategy", (t) => t.strategy], ["Market", (t) => t.ticker],
      ["Bet", (t) => `${t.side.toUpperCase()} ${t.label}`], ["Qty", (t) => t.count, "n"], ["Price", (t) => money(t.price), "n"],
      ["Cost", (t) => money(t.cost), "n"], ["Model", (t) => pct(t.model_p), "n"], ["Edge", (t) => (t.edge * 100).toFixed(1) + "¢", "n"],
      ["Lead", (t) => (t.lead_h != null ? t.lead_h + "h" : "–"), "n"], ["Result", resultCell]], D.trades, {detail: tradeDetail})));
})();

// ---------- market board
(function () {
  const sec = $("#tab-board");
  sec.append(el("p", {class: "sub", text: "What the model thinks right now for every open city-day, and whether it's tradable. Click to compare against the market."}));
  sec.append(table([["Event", (f) => f.event], ["Kind", (f) => f.kind], ["Centre", (f) => (f.center != null ? f.center.toFixed(1) + "°F" : "–"), "n"],
    ["Observed", (f) => (f.observed != null ? f.observed + "°F" : "–"), "n"], ["Lead", (f) => (f.notes.lead_h ?? "–") + "h", "n"],
    ["Status", (f) => el("span", {class: "status"}, f.notes.status === "tradable" ? "✓" : "–", f.notes.status)]], D.board,
    {detail: (f) => el("div", {}, bucketChart(f.buckets.map((b) => ({...b, ticker: b.label})), null),
      el("div", {class: "sub", text: Object.entries(f.notes).filter(([k]) => !["status", "biases"].includes(k)).map(([k, v]) => `${k}: ${v}`).join(" · ")}))}));
})();

// ---------- decisions
(function () {
  const sec = $("#tab-decisions");
  const counts = {};
  for (const d of D.decisions) counts[d.action] = (counts[d.action] || 0) + 1;
  sec.append(card("Every candidate the bot considered", `Last ${D.decisions.length}: ` + Object.entries(counts).map(([k, v]) => `${v} ${k}`).join(", ") + ". Skips say exactly why.",
    table([["When", (d) => when(d.ts)], ["Strategy", (d) => d.strategy], ["Market", (d) => d.ticker], ["Side", (d) => d.side.toUpperCase()],
      ["Ask", (d) => money(d.price), "n"], ["Model", (d) => pct(d.model_p), "n"], ["Edge", (d) => (d.edge * 100).toFixed(1) + "¢", "n"],
      ["Action", (d) => el("span", {class: d.action === "traded" ? "good" : d.action === "error" ? "bad" : "muted", text: d.action})],
      ["Why", (d) => el("span", {class: "muted", text: d.reason.length > 140 ? d.reason.slice(0, 140) + "…" : d.reason})]], D.decisions)));
})();

// ---------- learning
(function () {
  const sec = $("#tab-learning");
  const cal = D.calibration;
  sec.append(card("Calibration: when the model says X%, does it happen X% of the time?",
    cal.n ? `${cal.n} settled buckets (last snapshot ≥3h before the day ended). Brier score, lower is better: model ${cal.brier_model.toFixed(4)}, market ${cal.brier_market.toFixed(4)}.` : "Waiting for tracked markets to settle.",
    cal.n ? reliability(cal.bins) : null,
    cal.series.length ? table([["Series", (r) => r.series], ["Buckets", (r) => r.n, "n"], ["Brier model", (r) => r.brier_model.toFixed(4), "n"],
      ["Brier market", (r) => r.brier_market.toFixed(4), "n"],
      ["Who's sharper", (r) => (r.brier_model < r.brier_market ? el("span", {class: "good", text: "✓ model"}) : el("span", {class: "muted", text: "market"}))]], cal.series) : null));
  sec.append(card("Learned station biases", "Observed minus forecast, from the last 6 days at each settlement station (official Kalshi values where available). Added to each source before blending.",
    D.biases.length ? table([["Station", (b) => b.station], ["Kind", (b) => b.kind], ["Source", (b) => ({ens: "ensembles", det: "deterministic models"}[b.source] || b.source)],
      ["Bias", (b) => (b.value > 0 ? "+" : "") + b.value.toFixed(1) + "°F", "n"], ["Days", (b) => b.n, "n"], ["Truth", (b) => b.truth]], D.biases) : el("p", {class: "muted", text: "No biases yet."})));
  if (D.backtests.length) sec.append(card("Backtest leaderboard: rule variants replayed on stored snapshots",
    "One contract per city-day, first snapshot where the rules fire. The top row is the current rules.",
    table([["Variant", (b) => (b.is_current ? "★ current" : b.variant)], ["Trades", (b) => b.n_trades, "n"],
      ["Win rate", (b) => (b.n_trades ? pct(b.wins / b.n_trades) : "–"), "n"], ["P&L / contract set", (b) => smoney(b.pnl), "n"],
      ["Avg return", (b) => el("span", {class: b.avg_return > 0 ? "good" : b.avg_return < 0 ? "bad" : "", text: spct(b.avg_return)}), "n"]], D.backtests)));
})();

// ---------- improvements
(function () {
  const sec = $("#tab-improvements");
  const tl = el("div", {class: "timeline"});
  for (const c of [...D.changelog].reverse()) tl.append(el("div", {class: "item"}, el("b", {text: `${c.version} · ${c.title}`}), el("div", {class: "sub", text: c.date}), el("div", {class: "reason", text: c.why})));
  sec.append(card("What changed in the rules, and why", "Each change was driven by something seen in live data.", tl));
  if (D.reviews.length) sec.append(card("Daily reviews (advice only)", "The bot proposes; you decide.",
    ...D.reviews.map((r) => el("details", {}, el("summary", {text: when(r.ts) + (r.gate_passed ? " · gate passed" : "")}),
      el("ul", {}, ...r.summary.map((x) => el("li", {text: x}))), el("b", {text: "Advice"}), el("ul", {}, ...r.advice.map((x) => el("li", {text: x})))))));
  sec.append(card("Current settings", null, table([["Setting", (r) => r[0]], ["Value", (r) => String(r[1]), "n"]], Object.entries(D.config))));
})();

// ---------- health
(function () {
  const sec = $("#tab-health");
  const runs = [...D.runs].reverse();
  sec.append(card("Bot runs", `${D.runs.length} recent runs. A healthy bot runs every 2 hours.`,
    lineChart([{name: "Candidates", color: "var(--series-1)", points: runs.map((r) => ({x: new Date(r.ts), y: r.n_candidates || 0}))}],
      {height: 160, yfmt: (v) => v.toFixed(0)}),
    table([["When", (r) => when(r.ts)], ["Mode", (r) => r.mode], ["Rules", (r) => r.rule_version], ["Events", (r) => r.n_events ?? "–", "n"],
      ["Candidates", (r) => r.n_candidates ?? "–", "n"], ["Trades", (r) => r.n_trades ?? "–", "n"], ["Took", (r) => (r.duration_s != null ? r.duration_s + "s" : "–"), "n"],
      ["Warnings", (r) => el("span", {class: r.warnings ? "bad" : "muted", text: r.warnings ? "⚠ " + r.warnings.split("\n").length + ": " + r.warnings.split("\n")[0] : "✓ none"})]], D.runs.slice(0, 30))));
  const a = D.arb_total, arbs = [...D.arb].reverse();
  sec.append(card("Exchange-wide bracket-gap scanner",
    `${a.scans} scans · ${Number(a.brackets).toLocaleString()} bracket snapshots · ${a.opps} beat fees. Margin = guaranteed payout − all-in cost; above zero would be free money.`,
    lineChart([{name: "Best all-NO margin", color: "var(--series-1)", points: arbs.filter((r) => r.best_no_margin != null).map((r) => ({x: new Date(r.ts), y: r.best_no_margin, label: r.best_no_event}))},
               {name: "Best all-YES margin (temperature)", color: "var(--series-2)", points: arbs.filter((r) => r.best_yes_margin != null).map((r) => ({x: new Date(r.ts), y: r.best_yes_margin, label: r.best_yes_event}))}],
      {height: 180, yfmt: (v) => (v * 100).toFixed(1) + "¢"})));
})();
</script>
</body>
</html>
"""
