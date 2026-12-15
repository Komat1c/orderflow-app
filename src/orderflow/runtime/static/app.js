"use strict";
// Token comes from the URL fragment (#token=...). It is kept in memory only.
const TOKEN = new URLSearchParams(location.hash.slice(1)).get("token") || "";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (v, d = 2) => (v === null || v === undefined || v === "" || v === "None" ? "–" : Number(v).toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d }));
const px = (v) => {
  if (v === null || v === undefined || v === "" || v === "None") return "–";
  const n = Number(v);
  if (!Number.isFinite(n)) return esc(v);
  const a = Math.abs(n);
  const maxD = a === 0 ? 2 : a >= 100 ? 2 : a >= 1 ? 4 : a >= 0.01 ? 5 : 8;
  const minD = a >= 100 ? 2 : 0;
  return n.toLocaleString(undefined, { maximumFractionDigits: maxD, minimumFractionDigits: minD });
};
const signed = (v) => { const n = Number(v); return `<span class="${n >= 0 ? "pos" : "neg"} num">${n >= 0 ? "+" : ""}${num(n)}</span>`; };
const time = (iso) => (iso ? new Date(iso.replace(" ", "T")).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "–");

async function api(path, method = "GET", body) {
  const res = await fetch(`/api/${path}`, {
    method, headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || data.message || `HTTP ${res.status}`);
  return data;
}

function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 3500);
}

// ---------------------------------------------------------------- tabs
document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("nav button, .tab").forEach((x) => x.classList.remove("active"));
  b.classList.add("active"); $(`tab-${b.dataset.tab}`).classList.add("active");
  refreshSlow();
}));

// ---------------------------------------------------------------- status + approvals
let lastStatus = null;
const STRATEGY_LABELS = { standard: "standard strategy", deep_sweep: "deep sweep only" };

function renderStatus(s) {
  lastStatus = s;
  const mode = s.mode === "live" ? (s.testnet ? "LIVE · TESTNET" : "LIVE") : s.mode.toUpperCase();
  $("mode").textContent = mode; $("mode").className = `badge ${s.mode === "live" ? "live" : "paper"}`;
  const strat = STRATEGY_LABELS[s.strategy] || s.strategy || "standard";
  $("phase").textContent = `${s.phase}${s.feed === "synthetic" ? " · demo data" : ""} · ${strat}`;
  const e = s.engine || {};
  $("ks").hidden = !e.kill_switch;
  const day = e.day || {};
  const hasEq = s.equity !== null && s.equity !== undefined && s.equity !== "";
  $("equity").textContent = hasEq ? num(s.equity) : "–";
  // Today = equity now vs equity at the start of the Cairo session (includes open P&L).
  $("today").innerHTML = hasEq && day.start_equity !== undefined && day.start_equity !== null ? signed(Number(s.equity) - Number(day.start_equity)) : "–";
  $("count").textContent = day.trades_opened ?? "–";

  $("ksflat").textContent = "";
  $("settingsinfo").innerHTML = `Mode <b>${esc(mode)}</b> · strategy <b>${esc(strat)}</b> · approvals ${s.require_approval ? "required" : "off"} · Telegram ${s.telegram ? "on" : "off"}`;
  const blocked = e.blocked_symbols || [];
  $("blockedcard").hidden = blocked.length === 0;
  $("blocked").innerHTML = blocked.map((b) => `<button data-unblock="${esc(b)}">Unblock ${esc(b)}</button>`).join(" ");
  const ap = s.approvals || [];
  $("approvals").hidden = ap.length === 0;
  $("approvals").innerHTML = ap.map((a) => `
    <div class="card"><p><b>${esc(a.symbol)} long</b> needs approval: score ${num(a.score)}, R:R ${num(a.rr)}<br>
    <span class="small muted">entry ~${esc(a.entry)} · stop ${esc(a.stop)} · targets ${a.targets.map(esc).join(", ")} · expires ${time(a.expires)}</span></p>
    <div class="row gap"><button class="primary" data-approve="${esc(a.id)}">Approve</button><button data-reject="${esc(a.id)}">Reject</button></div></div>`).join("");
  $("open").textContent = renderPositions(e.open_trades || [], s.positions || []);
}

// The bot's trades (with stop and targets) and any other position on the account (opened by
// hand or another app) are listed separately. The bot never closes the other ones; it blocks
// their symbol (Control tab -> Unblock) so it never trades on top of them.
function renderPositions(trades, positions) {
  const bySym = Object.fromEntries((positions || []).map((p) => [p.symbol, p]));
  const upnl = (p) => (p && p.upnl !== null && p.upnl !== undefined ? ` · unrealised ${signed(p.upnl)}` : "");
  $("positions").innerHTML = trades.length ? trades.map((t) => `
    <div class="item"><div class="top"><span class="sym">${esc(t.symbol)}</span><span class="tag">${esc(t.state)}</span></div>
    <div class="sub num">qty ${esc(t.qty)} @ ${px(t.avg_entry)} · stop ${px(t.stop)}</div>
    <div class="sub">targets ${t.targets.map((x) => `${px(x.price)}${x.filled ? " ✓" : ""}`).join(", ")}</div>
    <div class="sub">realised ${signed(t.realized_pnl)} · fees ${num(t.fees)}${upnl(bySym[t.symbol])}</div>
    <div class="row gap" style="margin-top:8px"><button data-flatten="${esc(t.trade_id)}">Close at market</button></div></div>`).join("")
    : `<p class="muted">The bot has no open positions.</p>`;
  const other = (positions || []).filter((p) => !p.managed);
  $("otherpositions").innerHTML = other.length ? other.map((p) => `
    <div class="item"><div class="top"><span class="sym">${esc(p.symbol)}</span><span class="tag">${esc(p.side)}</span></div>
    <div class="sub num">qty ${esc(p.qty)} @ ${px(p.entry)}${p.mark ? ` · mark ${px(p.mark)}` : ""}${upnl(p)}</div>
    <div class="sub muted">Not managed by the bot. Its symbol is blocked for the bot until you unblock it.</div></div>`).join("")
    : `<p class="muted">None.</p>`;
  return trades.length + other.length;
}

// ---------------------------------------------------------------- scanner
function renderScanner(rows) {
  $("scanner").innerHTML = rows.map((r) => {
    const tag = r.decision ? `<span class="tag ${r.decision}">${r.decision.toUpperCase()}</span>` : (r.low_type ? `<span class="tag">${esc(r.low_type)} low</span>` : "");
    const detail = r.low_type
      ? `${esc(r.low_type)} low · ${num(r.distance_atr)} ATR · sweep ${esc(r.sweep)} · RVOL ${num(r.rvol)}${r.score !== null ? ` · score ${num(r.score)} · R:R ${num(r.rr)}` : ""}`
      : esc(r.note);
    const why = r.rejections.length ? `<div class="sub">✕ ${esc(r.rejections[0])}${r.rejections.length > 1 ? ` (+${r.rejections.length - 1})` : ""}</div>` : "";
    return `<div class="item" data-symbol="${esc(r.symbol)}"><div class="top"><span class="sym">${esc(r.symbol)}</span><span class="num">${px(r.price)}</span></div>
      <div class="top"><div class="sub">${detail}</div>${tag}</div>${why}
      <div class="sub">scanned ${time(r.last_scan)} · live data ${esc(r.live_minutes)} min</div></div>`;
  }).join("") || `<p class="muted">Waiting for data…</p>`;
}

async function showDetail(sym) {
  const d = await api(`symbol/${sym}`);
  const li = (xs) => (xs && xs.length ? `<ul>${xs.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="muted small">–</p>`);
  let html = `<h3>${esc(d.symbol)} <span class="muted num">${px(d.price)}</span></h3><p class="small muted">${esc(d.note)}</p>`;
  if (d.signal) {
    const s = d.signal;
    html += `<h4>Decision: ${esc(s.decision.toUpperCase())} · score ${num(s.score)} · R:R ${num(s.rr)}</h4>
      <p class="small num">entry ${esc(s.entry)} · stop ${esc(s.stop)} (${esc(s.stop_basis)})<br>targets ${s.targets.map((t) => `${esc(t.price)} ${esc(t.label)}`).join(" · ")}</p>
      ${s.rejections.length ? li(s.rejections.map((x) => "✕ " + x)) : ""}${li(s.reasons)}`;
  }
  if (d.auction) {
    const a = d.auction;
    html += `<h4>Auction</h4><p class="small">${esc(a.day_type)} day · ${esc(a.opening)} · today VAL ${esc(a.today.val)} / POC ${esc(a.today.poc)} / VAH ${esc(a.today.vah)}</p>
      <table>${a.windows.map((w) => `<tr><td>${w.sessions}D</td><td>${esc(w.state)}</td><td class="num">VAL ${esc(w.val)}</td><td class="num">POC ${esc(w.poc)}</td><td class="num">VAH ${esc(w.vah)}</td><td>${esc(w.behavior)}</td></tr>`).join("")}</table>${li(a.reasons)}`;
  }
  if (d.levels) {
    html += `<h4>Volume levels</h4>` + d.levels.map((l) => `<p class="small"><b>${l.sessions}D</b> above: ${l.above.map((x) => `${esc(x.label)} ${esc(x.price)} (${num(x.atr)})`).join(", ") || "–"}<br>below: ${l.below.map((x) => `${esc(x.label)} ${esc(x.price)} (${num(x.atr)})`).join(", ") || "–"}</p>`).join("");
  }
  if (d.order_flow) html += `<h4>Order flow</h4>${li(d.order_flow)}`;
  if (d.absorption) html += `<h4>Absorption</h4>${li(d.absorption)}`;
  if (d.exhaustion) html += `<h4>Exhaustion ${num(d.exhaustion.score)}</h4>${li(d.exhaustion.reasons)}`;
  if (d.gex) html += `<h4>Gamma</h4>${li(Array.isArray(d.gex) ? d.gex : [d.gex])}`;
  $("detailbody").innerHTML = html;
  $("detail").showModal();
}

// ---------------------------------------------------------------- trades + pnl
const STATE_TAGS = { open: "open", pending_entry: "waiting for fill", failed: "failed" };

// Every trade the bot made in the period, newest first. Open and pending ones are listed
// too (tagged), so a trade shows up here as soon as it is placed, not only once it closes.
function renderHistory(rows) {
  $("history").innerHTML = rows.length ? rows.map((t) => {
    const right = t.state === "closed" ? signed(t.net_pnl) : `<span class="tag">${esc(STATE_TAGS[t.state] || t.state)}</span>`;
    const how = t.state === "closed" ? esc(t.exit_reason) : t.state === "open" ? `stop ${px(t.stop)}` : esc(t.exit_reason || "");
    return `<div class="item"><div class="top"><span class="sym">${esc(t.symbol)}</span>${right}</div>
    <div class="sub num">${time(t.created)} · qty ${esc(t.qty)} @ ${px(t.entry)}${how ? " · " + how : ""}</div></div>`;
  }).join("") : `<p class="muted">The bot made no trades in the last 7 days.</p>`;
}

// Positions closed outside the bot, from the exchange's own records.
function renderOtherHistory(d) {
  if (!d.supported) { $("otherhistory").innerHTML = `<p class="muted">Not available on this exchange (Bybit only).</p>`; return; }
  $("otherhistory").innerHTML = d.rows.length ? d.rows.map((r) => `
    <div class="item"><div class="top"><span class="sym">${esc(r.symbol)}</span>${signed(r.pnl)}</div>
    <div class="sub num">${time(r.closed)} · ${esc(r.side)} ${esc(r.qty)} · ${px(r.entry)} → ${px(r.exit)}</div></div>`).join("")
    : `<p class="muted">None in the last 7 days.</p>`;
}

function renderOtherPnl(d) {
  if (!d.supported) { $("otherpnl").innerHTML = ""; $("othernote").textContent = "Not available on this exchange (Bybit only)."; return; }
  const pnl = d.rows.map((r) => Number(r.pnl));
  const total = pnl.reduce((a, b) => a + b, 0), wins = pnl.filter((x) => x > 0).length;
  $("otherpnl").innerHTML = `<div><small>Net</small><b>${signed(total)}</b></div><div><small>Trades</small><b>${pnl.length}</b></div>
    <div><small>Win rate</small><b>${pnl.length ? num((100 * wins) / pnl.length, 0) + "%" : "–"}</b></div>`;
  $("othernote").textContent = "Positions you (or another app) closed on this account, after fees, as reported by the exchange. Not included in the bot's performance above."
    + (d.as_of ? ` Updated ${time(d.as_of)}.` : "");
}

function renderPnl(rows) {
  const closed = rows.filter((t) => t.state === "closed").reverse();
  const pnl = closed.map((t) => Number(t.net_pnl));
  const total = pnl.reduce((a, b) => a + b, 0);
  const wins = pnl.filter((x) => x > 0), losses = pnl.filter((x) => x < 0);
  const grossWin = wins.reduce((a, b) => a + b, 0);
  const grossLoss = Math.abs(losses.reduce((a, b) => a + b, 0));
  const pf = grossLoss > 0 ? grossWin / grossLoss : null;
  $("pnlstats").innerHTML = `<div><small>Net</small><b>${signed(total)}</b></div><div><small>Trades</small><b>${closed.length}</b></div>
    <div><small>Win rate</small><b>${closed.length ? num((100 * wins.length) / closed.length, 0) + "%" : "–"}</b></div><div><small>Profit factor</small><b>${pf === null ? "–" : num(pf)}</b></div>`;
  drawCurve(pnl);
  const open = rows.filter((t) => t.state === "open" || t.state === "pending_entry").length;
  const openNote = open ? ` ${open} trade${open > 1 ? "s are" : " is"} still open: P&L counts only after a trade closes.` : "";
  $("curvenote").textContent = (closed.length ? "Cumulative net P&L per closed trade (after fees)." : "The equity curve appears after the first closed trade.") + openNote;
}

function drawCurve(pnl) {
  const c = $("curve"), dpr = window.devicePixelRatio || 1, w = c.clientWidth, h = 180;
  c.width = w * dpr; c.height = h * dpr;
  const g = c.getContext("2d"); g.scale(dpr, dpr); g.clearRect(0, 0, w, h);
  if (!pnl.length) return;
  const pts = [0]; pnl.forEach((x) => pts.push(pts[pts.length - 1] + x));
  const lo = Math.min(...pts), hi = Math.max(...pts), pad = 14, span = hi - lo || 1;
  const X = (i) => pad + (i * (w - 2 * pad)) / Math.max(pts.length - 1, 1), Y = (v) => h - pad - ((v - lo) * (h - 2 * pad)) / span;
  const css = getComputedStyle(document.documentElement);
  g.strokeStyle = css.getPropertyValue("--line"); g.beginPath(); g.moveTo(pad, Y(0)); g.lineTo(w - pad, Y(0)); g.stroke();
  g.strokeStyle = css.getPropertyValue(pts[pts.length - 1] >= 0 ? "--good" : "--bad"); g.lineWidth = 2; g.beginPath();
  pts.forEach((v, i) => (i ? g.lineTo(X(i), Y(v)) : g.moveTo(X(i), Y(v)))); g.stroke();
}

function renderEvents(rows) {
  $("events").innerHTML = rows.slice(0, 60).map((e) => `<div class="item"><div class="top"><b>${esc(e.kind)}</b><span class="muted">${time(e.ts)}</span></div>
    <div class="sub">${esc(Object.entries(e.data).map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join("; ") : v}`).join(" · "))}</div></div>`).join("") || `<p class="muted">No events.</p>`;
}

// ---------------------------------------------------------------- actions
document.body.addEventListener("click", async (ev) => {
  const el = ev.target.closest("[data-symbol],[data-approve],[data-reject],[data-flatten],[data-unblock]");
  if (!el) return;
  try {
    if (el.dataset.symbol) return showDetail(el.dataset.symbol);
    if (el.dataset.approve) toast((await api(`approve/${el.dataset.approve}`, "POST")).message);
    if (el.dataset.reject) { await api(`reject/${el.dataset.reject}`, "POST"); toast("Rejected"); }
    if (el.dataset.flatten && confirm("Close this position at market?")) { await api(`flatten/${el.dataset.flatten}`, "POST"); toast("Closing…"); }
    if (el.dataset.unblock) { await api(`unblock/${el.dataset.unblock}`, "POST"); toast("Unblocked"); }
    refreshFast();
  } catch (e) { toast(e.message); }
});
$("kill").addEventListener("click", async () => {
  if (!confirm("Engage the kill switch? No new trades; open positions are closed if configured.")) return;
  try { await api("kill", "POST", { reason: "manual (app)" }); toast("Kill switch engaged"); refreshFast(); } catch (e) { toast(e.message); }
});
$("release").addEventListener("click", async () => {
  if (!confirm("Release the kill switch and allow new trades?")) return;
  try { await api("kill/release", "POST"); toast("Kill switch released"); refreshFast(); } catch (e) { toast(e.message); }
});

// ---------------------------------------------------------------- app bridge (Android)
const APP = window.OrderflowApp;
if (APP) {
  $("appactions").hidden = false;
  document.querySelectorAll("[data-app]").forEach((b) => b.addEventListener("click", () => {
    const act = b.dataset.app;
    if (act === "stopBot" && !confirm("Stop the bot? Open positions keep their exchange-side stop and targets, but nothing manages them until you start it again.")) return;
    if (act === "restartBot" && !confirm("Restart the bot?")) return;
    APP[act]();
  }));
}

function renderUniverse(u) {
  if (!u || !u.enabled) { $("universe").innerHTML = `<p class="muted">Universe screening is off (Bybit only).</p>`; return; }
  const head = `<p class="muted">${esc(u.screened)} contracts screened ${u.ts ? "at " + time(u.ts) : ""} · deep analysis: ${u.deep.map(esc).join(", ") || "–"}</p>`;
  $("universe").innerHTML = head + (u.rows || []).slice(0, 25).map((r) => `<div class="item"><div class="top"><span class="sym">${esc(r.symbol)}</span>
    <span class="num">${num(r.distance_atr)} ATR</span></div><div class="sub">${esc(r.window)}D low ${px(r.low)} · last ${px(r.price)}${r.swept ? " · swept today" : ""} · 24h $${num(r.turnover_m, 0)}M${r.deep ? " · <b>deep</b>" : ""}</div></div>`).join("");
}

// ---------------------------------------------------------------- polling
async function refreshFast() {
  try {
    const [s, sc] = await Promise.all([api("status"), api("scanner")]);
    renderStatus(s); renderScanner(sc);
  } catch (e) {
    $("phase").textContent = TOKEN ? `offline: ${e.message}` : "missing access token in URL";
  }
}
// Each section loads on its own: one failing request must not blank the others, and its
// error is shown in place instead of being swallowed.
async function refreshSlow() {
  const jobs = [
    ["trades?days=7", renderHistory, "history"],
    ["trades?days=30", renderPnl, "pnlstats"],
    ["events", renderEvents, "events"],
    ["universe", renderUniverse, "universe"],
    ["external?days=7", renderOtherHistory, "otherhistory"],
    ["external?days=30", renderOtherPnl, "othernote"],
  ];
  await Promise.all(jobs.map(async ([path, render, box]) => {
    try { render(await api(path)); }
    catch (e) { $(box).innerHTML = `<p class="muted">Could not load: ${esc(e.message)}</p>`; }
  }));
}
refreshFast(); refreshSlow();
setInterval(refreshFast, 3000);
setInterval(refreshSlow, 15000);
