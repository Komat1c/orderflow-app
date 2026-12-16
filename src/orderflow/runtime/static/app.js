"use strict";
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
const signed = (v, suffix = "") => {
  const n = Number(v || 0);
  return `<span class="${n >= 0 ? "pos" : "neg"} num">${n >= 0 ? "+" : ""}${num(n)}${suffix}</span>`;
};
const time = (iso) => (iso ? new Date(iso.replace(" ", "T")).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "–");

const STRAT_LABELS = {
  standard: "Standard",
  deep_sweep: "Deep Sweep",
  mle2_maker: "MLE 2.0 Maker",
  conservative: "Conservative",
  active_reversal: "Active Reversal",
  fast_test: "Fast Test",
  absorption: "Absorption (demo)",
  exhaustion: "Exhaustion (demo)",
  delta_divergence: "Delta Divergence (demo)",
  value_reclaim: "Value Reclaim (demo)",
  gamma_support: "Gamma Support (demo)",
  seven_day_low: "7-day lows only (demo)",
  confluence: "Confluence (demo)",
  deep_sweep_absorption: "Deep sweep + absorption (demo)",
  buying_tail: "Buying tail (demo)",
  quick_exit: "Quick exit (demo)",
  confirmed_turn: "Wait for the turn (demo)",
  trend_days: "Trend days only (demo)",
  deep_sweep_limit: "Deep sweep, limit entry (demo)",
};
const sLabel = (name) => STRAT_LABELS[name] || String(name || "standard").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

async function api(path, method = "GET", body) {
  const res = await fetch(`/api/${path}`, {
    method,
    headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || data.message || `HTTP ${res.status}`);
  return data;
}

function toast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), 3200);
}

// ---------------------------------------------------------------- tabs
document.querySelectorAll("nav.bottom-nav button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("nav.bottom-nav button, .tab").forEach((x) => x.classList.remove("active"));
  b.classList.add("active");
  $(`tab-${b.dataset.tab}`).classList.add("active");
  if (b.dataset.tab === "backtest") { loadCacheStatus(); refreshGh(); }
  if (b.dataset.tab === "control") refreshDiag();
loadLastBacktest();
  refreshSlow();
}));

// ---------------------------------------------------------------- state
let lastStatus = null;
let lastArena = null;
let allHistoryRows = [];
let historyFilter = "all";

function setToggleBtn(el, on) {
  el.textContent = on ? "ON" : "OFF";
  el.className = `toggle-btn ${on ? "on" : "off"}`;
}

// ---------------------------------------------------------------- status + approvals
function renderStatus(s) {
  lastStatus = s;
  const mode = s.mode === "live"
    ? (s.bybit_demo ? "LIVE · DEMO" : (s.testnet ? "LIVE · TESTNET" : "LIVE"))
    : s.mode.toUpperCase();
  $("mode").textContent = mode;
  $("mode").className = `badge ${s.mode === "live" ? "live" : "paper"}`;

  const activeList = s.active_strategies || [s.strategy || "standard"];
  $("stratpill").textContent = `${activeList.length} ${activeList.length === 1 ? "strategy" : "strategies"}`;
  $("phase").textContent = `${s.phase}${s.feed === "synthetic" ? " · demo data" : ""}`;

  const e = s.engine || {};
  $("ks").hidden = !e.kill_switch;
  const day = e.day || {};
  const hasEq = s.equity !== null && s.equity !== undefined && s.equity !== "";
  $("equity").textContent = hasEq ? num(s.equity) : "–";
  $("today").innerHTML = hasEq && day.start_equity !== undefined && day.start_equity !== null
    ? signed(Number(s.equity) - Number(day.start_equity))
    : "–";
  $("count").textContent = day.trades_opened ?? "–";

  setToggleBtn($("faststartbtn"), Boolean(s.fast_start_from_cache));
  $("settingsinfo").innerHTML = `Mode <b>${esc(mode)}</b> · lead <b>${esc(sLabel(s.strategy))}</b> · active <b>${activeList.length}</b> · multi-live <b>${s.multi_strategy_live ? "ON" : "OFF"}</b> · approvals ${s.require_approval ? "on" : "off"} · Telegram ${s.telegram ? "on" : "off"}`;

  const blocked = e.blocked_symbols || [];
  $("blockedcard").hidden = blocked.length === 0;
  $("blocked").innerHTML = blocked.map((b) => `<button class="small-btn" data-unblock="${esc(b)}">Unblock ${esc(b)}</button>`).join(" ");

  const ap = s.approvals || [];
  $("approvals").hidden = ap.length === 0;
  $("approvals").innerHTML = ap.map((a) => `
    <div class="card">
      <div class="row between">
        <b>${esc(a.symbol)} long</b>
        <span class="tag live-pill">${esc(sLabel(a.strategy))}</span>
      </div>
      <p class="small muted" style="margin-top:4px">score ${num(a.score)} · R:R ${num(a.rr)} · entry ~${px(a.entry)} · stop ${px(a.stop)} · expires ${time(a.expires)}</p>
      <div class="row gap"><button class="primary small-btn" data-approve="${esc(a.id)}">Approve</button><button class="small-btn" data-reject="${esc(a.id)}">Reject</button></div>
    </div>`).join("");

  $("open").textContent = renderPositions(e.open_trades || [], s.positions || []);
}

// ---------------------------------------------------------------- strategies arena
function renderArena(d) {
  lastArena = d;
  setToggleBtn($("multilivebtn"), Boolean(d.multi_strategy_live));
  if (d.recommended_best) {
    $("bestbadge").textContent = `Best: ${sLabel(d.recommended_best)}`;
    $("bestbadge").hidden = false;
  } else {
    $("bestbadge").hidden = true;
  }
  const rows = d.strategies || [];
  if (!rows.length) {
    $("arenalist").innerHTML = `<p class="muted">No strategies registered.</p>`;
    return;
  }
  const off = rows.filter((s) => !s.enabled);
  syncActiveStrategies(rows);
  const head = `<p class="small muted" style="margin:0 0 8px">${rows.length} strategies · ${rows.length - off.length} on · ${off.length} off`
    + (off.length ? " (switched-off ones are at the bottom; Enable All turns them on)" : "") + `</p>`;
  $("arenalist").innerHTML = head + rows.map((s) => {
    const pills = [
      s.is_primary ? `<span class="tag live-pill">LEAD</span>` : "",
      s.live_eligible ? `<span class="tag accept">LIVE</span>` : (s.enabled ? `<span class="tag">SHADOW</span>` : `<span class="tag reject">PAUSED</span>`),
    ].join(" ");
    return `
      <div class="strat-card ${s.enabled ? "" : "disabled"}">
        <div class="row between">
          <div>
            <div class="row" style="gap:6px"><b>${esc(s.label)}</b>${pills}</div>
            <div class="sub">signals ${s.signals_accepted} accepted / ${s.signals_rejected} rejected · fees $${num(s.fees_paid)}</div>
            ${notTraded(s)}
          </div>
          <div class="row" style="gap:6px">
            <button class="toggle-btn ${s.enabled ? "on" : "off"}" data-toggle-strat="${esc(s.strategy)}" data-next="${s.enabled ? "0" : "1"}">${s.enabled ? "ON" : "OFF"}</button>
          </div>
        </div>
        <div class="strat-grid">
          <div><small>Total P&amp;L</small><b>${signed(s.total_pnl)}</b></div>
          <div><small>Trades</small><b>${s.trades}${s.open_trades ? ` (+${s.open_trades})` : ""}</b></div>
          <div><small>Win %</small><b>${num(s.win_rate_pct, 0)}%</b></div>
          <div><small>Exp (R)</small><b>${signed(s.expectancy_r, "R")}</b></div>
          <div><small>PF</small><b>${s.profit_factor === null ? "–" : num(s.profit_factor)}</b></div>
          <div><small>Max DD</small><b>${num(s.max_drawdown_pct, 1)}%</b></div>
          <div><small>Return</small><b>${signed(s.return_pct, "%")}</b></div>
          <div><small>Actions</small><button class="small-btn" style="padding:2px 8px;min-height:24px;font-size:11px" data-reset-strat="${esc(s.strategy)}">Reset</button></div>
        </div>
      </div>`;
  }).join("");
}

// Why accepted signals did not become trades, and data the strategy lost.
function notTraded(s) {
  const skips = Object.entries(s.not_traded || {}).slice(0, 3);
  const parts = [];
  if (skips.length) parts.push(`not traded: ${skips.map(([why, n]) => `${esc(why)} ${n}`).join(" · ")}`);
  if (s.lost_to_restarts) parts.push(`${s.lost_to_restarts} older trade${s.lost_to_restarts === 1 ? "" : "s"} lost to app restarts (left out of the stats)`);
  if (s.errors) parts.push(`${s.errors} error${s.errors === 1 ? "" : "s"} (see Control → Diagnostics)`);
  return parts.length ? `<div class="sub small muted">${parts.join("<br>")}</div>` : "";
}

// ---------------------------------------------------------------- positions & history
function renderPositions(trades, positions) {
  const bySym = Object.fromEntries((positions || []).map((p) => [p.symbol, p]));
  const upnl = (p) => (p && p.upnl !== null && p.upnl !== undefined ? ` · uPnL ${signed(p.upnl)}` : "");
  $("positions").innerHTML = trades.length ? trades.map((t) => `
    <div class="item">
      <div class="top">
        <div class="row" style="gap:6px"><span class="sym">${esc(t.symbol)}</span><span class="tag live-pill">${esc(sLabel(t.strategy))}</span></div>
        <span class="tag">${esc(t.state)}</span>
      </div>
      <div class="sub num">qty ${esc(t.qty)} @ ${px(t.avg_entry)} · stop ${px(t.stop)}</div>
      <div class="sub">targets ${t.targets.map((x) => `${px(x.price)}${x.filled ? " ✓" : ""}`).join(", ")}</div>
      <div class="sub">realised ${signed(t.realized_pnl)} · fees ${num(t.fees)}${upnl(bySym[t.symbol])}</div>
      <div class="row gap" style="margin-top:8px"><button class="small-btn" data-flatten="${esc(t.trade_id)}">Close at market</button></div>
    </div>`).join("")
    : `<p class="muted">No open bot positions.</p>`;

  const other = (positions || []).filter((p) => !p.managed);
  $("otherpositions").innerHTML = other.length ? other.map((p) => `
    <div class="item">
      <div class="top"><span class="sym">${esc(p.symbol)}</span><span class="tag">${esc(p.side)}</span></div>
      <div class="sub num">qty ${esc(p.qty)} @ ${px(p.entry)}${p.mark ? ` · mark ${px(p.mark)}` : ""}${upnl(p)}</div>
      <div class="sub muted">Outside bot. Symbol blocked until unblocked in Control.</div>
    </div>`).join("")
    : `<p class="muted">None.</p>`;
  return trades.length + other.length;
}

const STATE_TAGS = { open: "open", pending_entry: "pending", failed: "failed" };

function renderHistoryFilters() {
  const strats = Array.from(new Set(allHistoryRows.map((r) => r.strategy || "standard")));
  if (strats.length <= 1) {
    $("historyfilters").innerHTML = "";
    return;
  }
  const items = ["all", ...strats];
  $("historyfilters").innerHTML = items.map((st) =>
    `<button class="chip ${historyFilter === st ? "active" : ""}" data-hist-filter="${esc(st)}">${st === "all" ? "All" : esc(sLabel(st))}</button>`
  ).join("");
}

function renderHistory(rows) {
  allHistoryRows = rows || [];
  renderHistoryFilters();
  const filtered = historyFilter === "all" ? allHistoryRows : allHistoryRows.filter((t) => (t.strategy || "standard") === historyFilter);
  $("history").innerHTML = filtered.length ? filtered.map((t) => {
    const right = t.state === "closed" ? signed(t.net_pnl) : `<span class="tag">${esc(STATE_TAGS[t.state] || t.state)}</span>`;
    const how = t.state === "closed" ? esc(t.exit_reason) : t.state === "open" ? `stop ${px(t.stop)}` : esc(t.exit_reason || "");
    return `<div class="item">
      <div class="top">
        <div class="row" style="gap:6px"><span class="sym">${esc(t.symbol)}</span><span class="tag live-pill">${esc(sLabel(t.strategy))}</span></div>
        ${right}
      </div>
      <div class="sub num">${time(t.created)} · qty ${esc(t.qty)} @ ${px(t.entry)}${how ? " · " + how : ""}</div>
    </div>`;
  }).join("") : `<p class="muted">No bot trades in the last 7 days.</p>`;
}

function renderOtherHistory(d) {
  if (!d.supported) { $("otherhistory").innerHTML = `<p class="muted">Bybit only.</p>`; return; }
  $("otherhistory").innerHTML = d.rows.length ? d.rows.map((r) => `
    <div class="item">
      <div class="top"><span class="sym">${esc(r.symbol)}</span>${signed(r.pnl)}</div>
      <div class="sub num">${time(r.closed)} · ${esc(r.side)} ${esc(r.qty)} · ${px(r.entry)} → ${px(r.exit)}</div>
    </div>`).join("") : `<p class="muted">None in the last 7 days.</p>`;
}

function renderPnl(rows) {
  const closed = (rows || []).filter((t) => t.state === "closed").reverse();
  const pnl = closed.map((t) => Number(t.net_pnl));
  const total = pnl.reduce((a, b) => a + b, 0);
  const wins = pnl.filter((x) => x > 0), losses = pnl.filter((x) => x < 0);
  const grossWin = wins.reduce((a, b) => a + b, 0), grossLoss = Math.abs(losses.reduce((a, b) => a + b, 0));
  const pf = grossLoss > 0 ? grossWin / grossLoss : null;
  $("pnlstats").innerHTML = `<div><small>Net</small><b>${signed(total)}</b></div><div><small>Trades</small><b>${closed.length}</b></div>
    <div><small>Win rate</small><b>${closed.length ? num((100 * wins.length) / closed.length, 0) + "%" : "–"}</b></div>
    <div><small>PF</small><b>${pf === null ? "–" : num(pf)}</b></div>`;
  drawCurve(pnl);
  const open = (rows || []).filter((t) => t.state === "open" || t.state === "pending_entry").length;
  $("curvenote").textContent = (closed.length ? "Cumulative net P&L per closed bot trade." : "Equity curve appears after the first closed trade.")
    + (open ? ` (${open} open)` : "");
}

function renderOtherPnl(d) {
  if (!d.supported) { $("otherpnl").innerHTML = ""; $("othernote").textContent = "Bybit only."; return; }
  const pnl = (d.rows || []).map((r) => Number(r.pnl));
  const total = pnl.reduce((a, b) => a + b, 0), wins = pnl.filter((x) => x > 0).length;
  $("otherpnl").innerHTML = `<div><small>Net</small><b>${signed(total)}</b></div><div><small>Trades</small><b>${pnl.length}</b></div>
    <div><small>Win rate</small><b>${pnl.length ? num((100 * wins) / pnl.length, 0) + "%" : "–"}</b></div><div><small>Updated</small><b>${d.as_of ? time(d.as_of) : "–"}</b></div>`;
  $("othernote").textContent = "Positions closed outside the bot on this exchange account.";
}

function drawCurve(pnl) {
  lastCurvePnl = pnl || [];
  const c = $("curve");
  if (!c) return;
  const dpr = window.devicePixelRatio || 1, w = Math.max(c.clientWidth || 300, 200), h = 160;
  c.width = w * dpr; c.height = h * dpr;
  const g = c.getContext("2d"); g.scale(dpr, dpr); g.clearRect(0, 0, w, h);
  if (!pnl.length) return;
  const pts = [0]; pnl.forEach((x) => pts.push(pts[pts.length - 1] + x));
  const lo = Math.min(...pts), hi = Math.max(...pts), pad = 12, span = hi - lo || 1;
  const X = (i) => pad + (i * (w - 2 * pad)) / Math.max(pts.length - 1, 1);
  const Y = (v) => h - pad - ((v - lo) * (h - 2 * pad)) / span;
  const css = getComputedStyle(document.documentElement);
  g.strokeStyle = css.getPropertyValue("--line"); g.beginPath(); g.moveTo(pad, Y(0)); g.lineTo(w - pad, Y(0)); g.stroke();
  g.strokeStyle = css.getPropertyValue(pts[pts.length - 1] >= 0 ? "--good" : "--bad"); g.lineWidth = 2; g.beginPath();
  pts.forEach((v, i) => (i ? g.lineTo(X(i), Y(v)) : g.moveTo(X(i), Y(v)))); g.stroke();
}

// ---------------------------------------------------------------- scanner
function provBadge(code, label) {
  const cls = code === "VERIFIED_EXCHANGE" ? "prov-verified"
    : code === "LIVE_TAPE" ? "prov-tape"
    : code === "SYNTHETIC_DEMO" ? "prov-demo"
    : "prov-cached";
  return `<span class="tag ${cls}" title="${esc(code || "")}">${esc(label || "CACHED")}</span>`;
}

function gexBadge(g) {
  if (!g) return "";
  const cls = g.regime_tag === "PINNING" ? "gex-pin" : g.regime_tag === "VOLATILE" ? "gex-vol" : "";
  const prov = g.provider === "bybit" ? "Bybit" : g.provider === "deribit" ? "Deribit" : "";
  return `<span class="tag ${cls}">GEX ${esc(g.regime_tag)}${prov ? " · " + prov : ""}</span>`;
}

function renderScanner(rows) {
  $("scanner").innerHTML = (rows || []).map((r) => {
    const tag = r.decision ? `<span class="tag ${r.decision}">${r.decision.toUpperCase()}</span>` : (r.low_type ? `<span class="tag">${esc(r.low_type)} low</span>` : "");
    const detail = r.low_type
      ? `${esc(r.low_type)} low · ${num(r.distance_atr)} ATR · sweep ${esc(r.sweep)} · RVOL ${num(r.rvol)}${r.score !== null ? ` · score ${num(r.score)} · R:R ${num(r.rr)}` : ""}`
      : esc(r.note);
    const sigs = r.strategy_signals || {};
    const stratTags = Object.entries(sigs).map(([name, info]) =>
      `<span class="tag ${info.accepted ? "accept" : "reject"}">${esc(sLabel(name))}: ${info.accepted ? "GO" : num(info.score, 2)}</span>`
    ).join(" ");
    const g = r.gex;
    const gexLine = g
      ? `<div class="sub num">Options GEX (${esc(g.provider)}): Put ${px(g.put_wall)} · Flip ${px(g.gamma_flip)} · Call ${px(g.call_wall)}</div>`
      : "";
    const why = r.rejections && r.rejections.length ? `<div class="sub">✕ ${esc(r.rejections[0])}</div>` : "";
    // Why an accepted signal did or did not become an order on your account.
    const ts = r.trade_status;
    const acct = ts ? `<div class="sub ${ts.traded ? "pos" : "neg"}">${ts.traded ? "✓ " : "Not traded: "}${esc(ts.text)} <span class="muted">· ${time(ts.at)}</span></div>` : "";
    return `<div class="item" data-symbol="${esc(r.symbol)}">
      <div class="top">
        <div class="row" style="gap:6px;flex-wrap:wrap"><span class="sym">${esc(r.symbol)}</span>${provBadge(r.provenance, r.provenance_label)}${gexBadge(g)}</div>
        <span class="num">${px(r.price)}</span>
      </div>
      <div class="top" style="margin-top:2px"><div class="sub">${detail}</div>${tag}</div>
      ${gexLine}
      ${stratTags ? `<div class="row gap" style="margin-top:6px">${stratTags}</div>` : ""}
      ${why}
      ${acct}
      <div class="sub">scanned ${time(r.last_scan)} · live ${esc(r.live_minutes)}m</div>
    </div>`;
  }).join("") || `<p class="muted">Waiting for market data…</p>`;
}

async function showDetail(sym) {
  const d = await api(`symbol/${sym}`);
  const li = (xs) => (xs && xs.length ? `<ul>${xs.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="muted small">–</p>`);
  let html = `<h3>${esc(d.symbol)} <span class="muted num">${px(d.price)}</span> ${provBadge(d.provenance, d.provenance_label)} ${gexBadge(d.gex_summary)}</h3><p class="small muted">${esc(d.note)}</p>`;
  if (d.signal) {
    const s = d.signal;
    html += `<h4>Lead Decision: ${esc(s.decision.toUpperCase())} · score ${num(s.score)} · R:R ${num(s.rr)}</h4>
      <p class="small num">entry ${esc(s.entry)} · stop ${esc(s.stop)} (${esc(s.stop_basis)})<br>targets ${s.targets.map((t) => `${esc(t.price)} ${esc(t.label)}`).join(" · ")}</p>
      ${s.rejections.length ? li(s.rejections.map((x) => "✕ " + x)) : ""}${li(s.reasons)}`;
  }
  if (d.auction) {
    const a = d.auction;
    html += `<h4>Auction</h4><p class="small">${esc(a.day_type)} day · ${esc(a.opening)} · VAL ${esc(a.today.val)} / POC ${esc(a.today.poc)} / VAH ${esc(a.today.vah)}</p>
      <table>${a.windows.map((w) => `<tr><td>${w.sessions}D</td><td>${esc(w.state)}</td><td class="num">${esc(w.val)}</td><td class="num">${esc(w.poc)}</td><td class="num">${esc(w.vah)}</td></tr>`).join("")}</table>`;
  }
  if (d.order_flow) html += `<h4>Order flow</h4>${li(d.order_flow)}`;
  if (d.absorption) html += `<h4>Absorption</h4>${li(d.absorption)}`;
  if (d.exhaustion) html += `<h4>Exhaustion ${num(d.exhaustion.score)}</h4>${li(d.exhaustion.reasons)}`;
  if (d.gex) html += `<h4>Gamma</h4>${li(Array.isArray(d.gex) ? d.gex : [d.gex])}`;
  $("detailbody").innerHTML = html;
  $("detail").showModal();
}

// ---------------------------------------------------------------- backtest & multi-market cache
let activeJobId = null;
let jobTimer = null;

function syncUniverseUI() {
  const u = $("btUniverse");
  if (u) $("customSymsRow").hidden = u.value !== "custom";
}
if ($("btUniverse")) {
  $("btUniverse").addEventListener("change", syncUniverseUI);
  syncUniverseUI();
}

async function loadCacheStatus() {
  try {
    const d = await api("cache/status");
    const count = d.market_count || 0;
    const total = (d.total_candles || 0).toLocaleString();
    const preview = (d.series || []).slice(0, 6).map((x) => `${x.symbol} (${x.days}d)`).join(", ");
    $("cacheStatus").textContent = count
      ? `Cached: ${count} markets (${total} 1m bars)${preview ? " · " + preview + (count > 6 ? "…" : "") : ""}`
      : "Cache empty — tap Download Universe or enable Auto-sync candles.";
  } catch (e) {
    $("cacheStatus").textContent = `Cache error: ${e.message}`;
  }
}

function drawBacktestCurve(curves) {
  const c = $("btCurve");
  if (!c || !curves || !curves.length) return;
  c.hidden = false;
  const dpr = window.devicePixelRatio || 1, w = Math.max(c.clientWidth || 300, 220), h = 140;
  c.width = w * dpr; c.height = h * dpr;
  const g = c.getContext("2d"); g.scale(dpr, dpr); g.clearRect(0, 0, w, h);
  const allVals = curves.flatMap((x) => x.pts);
  if (!allVals.length) return;
  const lo = Math.min(...allVals), hi = Math.max(...allVals), pad = 10, span = hi - lo || 1;
  const colors = ["#38bdf8", "#22c55e", "#f59e0b", "#a78bfa", "#f472b6", "#34d399"];
  curves.forEach((series, idx) => {
    const pts = series.pts;
    if (pts.length < 2) return;
    g.strokeStyle = colors[idx % colors.length];
    g.lineWidth = idx === 0 ? 2.2 : 1.3;
    g.beginPath();
    pts.forEach((v, i) => {
      const x = pad + (i * (w - 2 * pad)) / Math.max(pts.length - 1, 1);
      const y = h - pad - ((v - lo) * (h - 2 * pad)) / span;
      i ? g.lineTo(x, y) : g.moveTo(x, y);
    });
    g.stroke();
  });
}

function renderBacktestReport(d) {
  if (!d) return;
  const ok = d.causality_audit && d.causality_audit.passed;
  const mCount = `${d.markets_with_data ?? d.symbols.length}/${d.markets_requested ?? d.symbols.length}`;
  const skippedNote = d.markets_skipped_incomplete ? ` (${d.markets_skipped_incomplete} partial skipped)` : "";
  $("btAudit").innerHTML = `Markets: <b>${esc(mCount)}</b>${skippedNote} · ${d.days}d · Causality: <span class="${ok ? "pos" : "neg"}">${ok ? "PASS" : "FAIL"}</span> (${d.causality_audit.checked_signals} sigs) · Corrupt dropped: ${d.dropped_corrupt_candles}`;
  const strats = d.strategies || [];
  $("btBody").innerHTML = strats.map((r) => `
    <tr>
      <td><b>${esc(r.label)}</b></td>
      <td>${r.oos_trades}</td>
      <td>${num(r.oos_win_rate_pct, 0)}%</td>
      <td>${signed(r.oos_expectancy_r, "R")}</td>
      <td>${r.oos_profit_factor === null ? "–" : num(r.oos_profit_factor)}</td>
      <td>${r.stress_2x_pf === null ? "–" : num(r.stress_2x_pf)}</td>
      <td>${signed(r.oos_net_pnl)}</td>
      <td>${num(r.mc_dd_95_pct, 1)}%</td>
      <td class="${r.survived_2x_stress ? "pos" : "neg"}">${r.survived_2x_stress ? "PASS" : "FAIL"}</td>
    </tr>`).join("") || `<tr><td colspan="9" class="muted">No OOS trades generated.</td></tr>`;

  drawBacktestCurve(strats.slice(0, 4).filter((s) => (s.equity_curve || []).length > 1).map((s) => ({ label: s.label, pts: s.equity_curve })));

  const mkts = d.markets || [];
  $("btMarketsBody").innerHTML = mkts.map((m) => `
    <tr>
      <td><b>${esc(m.symbol)}</b></td>
      <td>${m.trades}</td>
      <td>${m.strategies_active}</td>
      <td>${signed(m.avg_expectancy_r, "R")}</td>
      <td>${signed(m.net_pnl)}</td>
    </tr>`).join("") || `<tr><td colspan="5" class="muted">No market trades recorded.</td></tr>`;
}

function startPollingJob(jobId, onComplete) {
  activeJobId = jobId;
  $("jobBox").hidden = false;
  $("btCancelBtn").hidden = false;
  $("btRunBtn").disabled = true;
  $("dlBtn").disabled = true;
  clearInterval(jobTimer);
  jobTimer = setInterval(async () => {
    try {
      const j = await api(`jobs/${jobId}`);
      const pct = j.total > 0 ? Math.min(100, Math.round((j.done / j.total) * 100)) : 0;
      $("jobMsg").textContent = j.message || j.status;
      $("jobPct").textContent = `${pct}%`;
      $("jobBar").style.width = `${pct}%`;
      if (j.status !== "running") {
        clearInterval(jobTimer);
        activeJobId = null;
        $("btCancelBtn").hidden = true;
        $("btRunBtn").disabled = false;
        $("dlBtn").disabled = false;
        if (j.status === "completed") {
          toast(j.message || "Completed");
          if (onComplete) await onComplete(j.result);
        } else if (j.status === "failed") {
          toast(`Failed: ${j.error || "error"}`);
        }
      }
    } catch (e) {
      clearInterval(jobTimer);
      $("btCancelBtn").hidden = true;
      $("btRunBtn").disabled = false;
      $("dlBtn").disabled = false;
    }
  }, 900);
}

$("btCancelBtn").addEventListener("click", async () => {
  if (!activeJobId) return;
  try { await api(`jobs/${activeJobId}/cancel`, "POST"); toast("Cancelling…"); } catch (_) {}
});

$("dlBtn").addEventListener("click", async () => {
  try {
    const universe = $("btUniverse").value;
    const syms = $("btSymbols").value.split(",").map((s) => s.trim()).filter(Boolean);
    const days = parseInt($("btDays").value || "21", 10);
    const res = await api("cache/start", "POST", { universe, symbols: syms, days });
    startPollingJob(res.job_id, async () => { await loadCacheStatus(); });
  } catch (e) {
    toast(`Download failed: ${e.message}`);
  }
});

$("btRunBtn").addEventListener("click", async () => {
  try {
    const universe = $("btUniverse").value;
    const syms = $("btSymbols").value.split(",").map((s) => s.trim()).filter(Boolean);
    const days = parseInt($("btDays").value || "21", 10);
    const demo = $("btDemo").checked;
    const auto_download = $("btAutoDl").checked;
    const res = await api("backtest/start", "POST", { universe, symbols: syms, days, demo, auto_download });
    startPollingJob(res.job_id, async (report) => {
      renderBacktestReport(report);
      await loadCacheStatus();
    });
  } catch (e) {
    toast(`Backtest failed: ${e.message}`);
  }
});

async function loadLastBacktest() {
  try {
    const d = await api("backtest/last");
    if (d && d.ok && d.report) renderBacktestReport(d.report);
  } catch (_) {}
}

// ---------------------------------------------------------------- universe & events
function renderUniverse(u) {
  if (!u || !u.enabled) { $("universe").innerHTML = `<p class="muted">Universe screening is off (Bybit only).</p>`; return; }
  const screened = u.ts ? `${esc(u.screened)} screened` : "first screen runs once the warm-up finishes";
  const head = `<p class="muted">${screened} · deep: ${u.deep.map(esc).join(", ") || "–"}</p>`;
  $("universe").innerHTML = head + (u.rows || []).slice(0, 20).map((r) => `<div class="item">
    <div class="top"><span class="sym">${esc(r.symbol)}</span><span class="num">${num(r.distance_atr)} ATR</span></div>
    <div class="sub">${esc(r.window)}D low ${px(r.low)} · last ${px(r.price)} · 24h $${num(r.turnover_m, 0)}M${r.deep ? " · <b>deep</b>" : ""}</div>
  </div>`).join("");
}

function renderEvents(rows) {
  $("events").innerHTML = (rows || []).slice(0, 50).map((e) => `<div class="item">
    <div class="top"><b>${esc(e.kind)}</b><span class="muted">${time(e.ts)}</span></div>
    <div class="sub">${esc(Object.entries(e.data || {}).map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join("; ") : v}`).join(" · "))}</div>
  </div>`).join("") || `<p class="muted">No events.</p>`;
}

// ---------------------------------------------------------------- interactions
document.body.addEventListener("click", async (ev) => {
  const el = ev.target.closest("[data-symbol],[data-approve],[data-reject],[data-flatten],[data-unblock],[data-toggle-strat],[data-reset-strat],[data-hist-filter]");
  if (!el) return;
  try {
    if (el.dataset.histFilter) { historyFilter = el.dataset.histFilter; renderHistory(allHistoryRows); return; }
    if (el.dataset.symbol) return showDetail(el.dataset.symbol);
    if (el.dataset.toggleStrat) {
      const next = el.dataset.next === "1";
      await api("arena/toggle", "POST", { strategy: el.dataset.toggleStrat, enabled: next });
      toast(`${sLabel(el.dataset.toggleStrat)} ${next ? "enabled" : "paused"}`);
      refreshFast(); return;
    }
    if (el.dataset.resetStrat) {
      if (!confirm(`Reset shadow stats for ${sLabel(el.dataset.resetStrat)}?`)) return;
      await api("arena/reset", "POST", { strategy: el.dataset.resetStrat });
      toast("Strategy reset"); refreshFast(); return;
    }
    if (el.dataset.approve) toast((await api(`approve/${el.dataset.approve}`, "POST")).message);
    if (el.dataset.reject) { await api(`reject/${el.dataset.reject}`, "POST"); toast("Rejected"); }
    if (el.dataset.flatten && confirm("Close this position at market?")) { await api(`flatten/${el.dataset.flatten}`, "POST"); toast("Closing…"); }
    if (el.dataset.unblock) { await api(`unblock/${el.dataset.unblock}`, "POST"); toast("Unblocked"); }
    refreshFast();
  } catch (e) { toast(e.message); }
});

$("multilivebtn").addEventListener("click", async () => {
  const next = !(lastArena && lastArena.multi_strategy_live);
  try { await api("arena/mode", "POST", { multi_strategy_live: next }); toast(`Multi-Strategy Live ${next ? "ON" : "OFF"}`); refreshFast(); } catch (e) { toast(e.message); }
});
$("faststartbtn").addEventListener("click", async () => {
  const next = !(lastStatus && lastStatus.fast_start_from_cache);
  try { await api("arena/mode", "POST", { fast_start_from_cache: next }); toast(`Fast Start ${next ? "ON" : "OFF"}`); refreshFast(); } catch (e) { toast(e.message); }
});
$("enableall").addEventListener("click", async () => {
  try { await api("arena/all", "POST", { enabled: true }); toast("All strategies enabled"); refreshFast(); } catch (e) { toast(e.message); }
});
$("leadonly").addEventListener("click", async () => {
  try { await api("arena/all", "POST", { enabled: false, keep_primary: true }); toast("Lead strategy only"); refreshFast(); } catch (e) { toast(e.message); }
});
$("refresharena").addEventListener("click", () => refreshFast());

$("kill").addEventListener("click", async () => {
  if (!confirm("Engage the kill switch? Stops new trades across ALL strategies.")) return;
  try { await api("kill", "POST", { reason: "manual (app)" }); toast("Kill switch engaged"); refreshFast(); } catch (e) { toast(e.message); }
});
$("release").addEventListener("click", async () => {
  if (!confirm("Release the kill switch?")) return;
  try { await api("kill/release", "POST"); toast("Kill switch released"); refreshFast(); } catch (e) { toast(e.message); }
});

// ---------------------------------------------------------------- Android bridge
const APP = window.OrderflowApp;
if (APP) {
  $("appactions").hidden = false;
  document.querySelectorAll("[data-app]").forEach((b) => b.addEventListener("click", () => {
    const act = b.dataset.app;
    if (act === "stopBot" && !confirm("Stop the bot?")) return;
    if (act === "restartBot" && !confirm("Restart the bot?")) return;
    APP[act]();
  }));
}

// ---------------------------------------------------------------- polling
async function refreshFast() {
  try {
    const [s, sc, ar] = await Promise.all([api("status"), api("scanner"), api("arena")]);
    renderStatus(s);
    renderScanner(sc);
    renderArena(ar);
  } catch (e) {
    $("phase").textContent = TOKEN ? `offline: ${e.message}` : "missing token";
  }
}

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
    catch (e) { const el = $(box); if (el) el.innerHTML = `<p class="muted">Could not load: ${esc(e.message)}</p>`; }
  }));
}

refreshFast();
refreshSlow();
loadCacheStatus();
setInterval(refreshFast, 3500);
setInterval(refreshSlow, 15000);


// ---------------------------------------------------------------- theme (dark / system / light)
let lastCurvePnl = [];
function applyTheme(mode, persist = true) {
  const clean = mode === "light" || mode === "system" ? mode : "dark";
  document.documentElement.dataset.theme = clean;
  document.querySelectorAll("[data-theme-opt]").forEach((b) => {
    b.classList.toggle("active", b.dataset.themeOpt === clean);
  });
  if (persist) {
    try { if (window.OrderflowApp && window.OrderflowApp.setTheme) window.OrderflowApp.setTheme(clean); } catch (_) {}
  }
  if (lastCurvePnl.length) drawCurve(lastCurvePnl);
}
document.querySelectorAll("[data-theme-opt]").forEach((b) =>
  b.addEventListener("click", () => {
    applyTheme(b.dataset.themeOpt, true);
    toast(`Theme: ${b.dataset.themeOpt}`);
  })
);
{
  const qTheme = new URLSearchParams(location.search).get("theme");
  const initialTheme = (window.OrderflowApp && window.OrderflowApp.getTheme)
    ? window.OrderflowApp.getTheme()
    : (qTheme || document.documentElement.dataset.theme || "dark");
  applyTheme(initialTheme, false);
}


// ---------------------------------------------------------------- real-data backtest (GitHub)
// Starts .github/workflows/backtest.yml on GitHub, follows its runs and shows the reports.
const GH_STATUS = { queued: "queued", in_progress: "running", completed: "done", waiting: "waiting", requested: "queued" };
let ghStrategiesShown = "";

function ghRunLine(r) {
  const state = r.status === "completed" ? (r.conclusion === "success" ? "done" : (r.conclusion || "done")) : (GH_STATUS[r.status] || r.status);
  const mins = r.started ? Math.max(0, Math.round((Date.parse(r.status === "completed" ? r.updated : new Date().toISOString()) - Date.parse(r.started)) / 60000)) : 0;
  const cls = state === "done" ? "pos" : state === "running" || state === "queued" ? "" : "neg";
  return `<div class="item"><div class="top"><span class="sym">#${esc(r.number)}</span><span class="tag ${cls}">${esc(state)}</span></div>
    <div class="sub">${esc(r.title || "")}</div><div class="sub">${time(r.started)} · ${mins} min</div></div>`;
}

async function refreshRecording() {
  let r;
  try { r = await api("recording"); } catch (e) { return; }
  if (!r.enabled) { $("recLine").textContent = "Recording for backtests: off (only on real market data)."; return; }
  const since = r.since_start || {};
  $("recLine").innerHTML = `Recording order-book icebergs and options GEX for future backtests: ${r.days_on_phone} day${r.days_on_phone === 1 ? "" : "s"} on the phone`
    + ` (${since.icebergs || 0} icebergs, ${since.gex || 0} GEX snapshots since start) · ${r.uploaded_total} file${r.uploaded_total === 1 ? "" : "s"} uploaded, ${r.pending_upload} waiting`
    + (r.last_error ? ` · <span class="neg">upload failed: ${esc(r.last_error)}</span>` : "")
    + (r.pending_upload ? ` <button class="small-btn" id="recUpload">Upload now</button>` : "");
}

document.body.addEventListener("click", async (ev) => {
  if (ev.target.id !== "recUpload") return;
  ev.target.disabled = true;
  try { const r = await api("recording/upload", "POST", {}); toast(`Uploaded ${r.uploaded} file${r.uploaded === 1 ? "" : "s"}`); }
  catch (e) { toast(e.message); }
  refreshRecording();
});

async function refreshGh() {
  refreshRecording();
  let d;
  try { d = await api("gh"); } catch (e) { $("ghRuns").innerHTML = `<p class="muted">Could not load: ${esc(e.message)}</p>`; return; }
  $("ghSetup").hidden = d.configured;
  $("ghForm").hidden = !d.configured;
  if (!d.configured) {
    $("ghSetup").textContent = "To use this, add a GitHub token in Settings (fine-grained, this repository only, Actions: read and write, Contents: read).";
    $("ghRuns").innerHTML = ""; $("ghReports").innerHTML = ""; return;
  }
  const strat = (d.strategies || ["standard"]).join(",");
  if (strat !== ghStrategiesShown) {
    $("ghStrategy").innerHTML = `<option value="all">All strategies (one replay, ranked)</option>`
      + d.strategies.map((n) => `<option value="${esc(n)}">${esc(sLabel(n))}</option>`).join("");
    ghStrategiesShown = strat;
  }
  if (d.error) { $("ghRuns").innerHTML = `<p class="muted">${esc(d.error)}</p>`; return; }
  $("ghRuns").innerHTML = d.runs.length ? d.runs.map(ghRunLine).join("") : `<p class="muted">No runs yet.</p>`;
  $("ghReports").innerHTML = d.reports.length ? d.reports.map((n) =>
    `<div class="item clickable" data-ghreport="${esc(n)}"><div class="top"><span class="sym">${esc(reportTitle(n))}</span><span class="tag">open</span></div></div>`).join("")
    : `<p class="muted">No reports yet.</p>`;
}

// Minimal Markdown for the backtest reports: everything is escaped first, then headings,
// tables, lists, bold, code and the equity-curve image are turned into HTML.
function mdToHtml(md, images) {
  const imgs = typeof images === "string" ? { "equity.svg": images } : (images || {});
  const inline = (s) => esc(s)
    .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    // links to one strategy's report inside an all-strategies run
    .replace(/\[([^\]]+)\]\(([a-z0-9_]+)\/README\.md\)/g, `<a href="#" class="ghsub" data-ghsub="$2">$1</a>`);
  const out = []; let table = null; let list = false;
  const flushTable = () => {
    if (!table) return;
    const [head, ...rows] = table.filter((r) => !/^\s*\|?\s*-{2,}/.test(r.join("|")));
    out.push(`<table><tr>${head.map((c) => `<th>${inline(c)}</th>`).join("")}</tr>${rows.map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`).join("")}</table>`);
    table = null;
  };
  const flushList = () => { if (list) { out.push("</ul>"); list = false; } };
  for (const raw of md.split("\n")) {
    const line = raw.trimEnd();
    if (/^\|.*\|$/.test(line)) { flushList(); (table = table || []).push(line.slice(1, -1).split("|").map((c) => c.trim())); continue; }
    flushTable();
    const img = line.match(/^!\[[^\]]*\]\(([^)]+)\)$/);
    if (img) {
      flushList();
      const file = img[1].split("/").pop();
      if (imgs[file]) out.push(`<img alt="${esc(file)}" src="data:image/svg+xml;base64,${imgs[file]}">`);
      continue;
    }
    const h = line.match(/^(#{1,3})\s+(.*)$/);
    if (h) { flushList(); out.push(`<h${h[1].length}>${inline(h[2])}</h${h[1].length}>`); continue; }
    const li = line.match(/^[-*]\s+(.*)$/);
    if (li) { if (!list) { out.push("<ul>"); list = true; } out.push(`<li>${inline(li[1])}</li>`); continue; }
    flushList();
    if (line) out.push(`<p>${inline(line)}</p>`);
  }
  flushTable(); flushList();
  return out.join("");
}

async function openGhReport(name, parent) {
  const box = $("ghReport");
  box.hidden = false; box.innerHTML = `<p class="muted">Loading ${esc(name)}…</p>`;
  try {
    const r = await api(`gh/report?name=${encodeURIComponent(name)}`);
    box.dataset.report = name;
    const back = parent ? `<button class="small-btn" id="ghBack" data-parent="${esc(parent)}">Back</button> ` : "";
    // Reports start with a plain-language summary; the technical part (after the marker)
    // stays folded until asked for.
    const [plain, details] = r.markdown.split("<!-- details -->");
    const imgs = r.images || r.equity_svg_b64;
    box.innerHTML = `<div class="row between"><b>${esc(reportTitle(r.name))}</b><span>${back}<button class="small-btn" id="ghClose">Close</button></span></div>`
      + mdToHtml(plain, imgs)
      + (details ? `<button class="small-btn" id="ghMore">Show full details</button><div id="ghDetails" hidden>${mdToHtml(details, imgs)}</div>` : "");
    box.scrollIntoView({ behavior: "smooth" });
  } catch (e) { box.innerHTML = `<p class="muted">Could not load: ${esc(e.message)}</p>`; }
}

document.body.addEventListener("click", (ev) => {
  const el = ev.target.closest("[data-ghreport]");
  if (el) { openGhReport(el.dataset.ghreport, null); return; }
  const sub = ev.target.closest("[data-ghsub]");
  if (sub) {
    ev.preventDefault();
    const parent = $("ghReport").dataset.report;
    openGhReport(`${parent}/${sub.dataset.ghsub}`, parent);
    return;
  }
  const back = ev.target.closest("#ghBack");
  if (back) openGhReport(back.dataset.parent, null);
});
document.body.addEventListener("click", (ev) => {
  if (ev.target.id === "ghClose") $("ghReport").hidden = true;
  if (ev.target.id === "ghMore") {
    const d = $("ghDetails"); d.hidden = !d.hidden;
    ev.target.textContent = d.hidden ? "Show full details" : "Hide details";
  }
});

// "20261216-1153-search-mean_reversion" -> "16 Dec 13:53 · Strategy search: mean reversion"
function reportTitle(name) {
  const [base, sub] = name.split("/");
  const m = base.match(/^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})-(.*)$/);
  if (!m) return name;
  const when = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]));
  const date = when.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  let what = m[6];
  const search = what.match(/^search-(.*)$/);
  if (search) what = `Strategy search: ${search[1].replace(/_/g, " ")}`;
  else {
    const check = /-demo-check$/.test(what);
    if (check) what = what.replace(/-demo-check$/, "");
    const parts = what.split("-");
    const coins = parts.filter((x) => /^[A-Z0-9]+$/.test(x)).map((x) => x.replace(/USDT$/, ""));
    const rest = parts.filter((x) => !/^[A-Z0-9]+$/.test(x));
    const words = { multi: "several strategies", all: "all strategies", bybit: "Bybit data" };
    const tail = rest.map((x) => words[x] || sLabel(x)).join(", ");
    what = `${check ? "Demo vs backtest" : "Backtest"} ${coins.join(" + ")}${tail ? ` · ${tail}` : ""}`;
  }
  return `${date} · ${what}${sub ? ` · ${sLabel(sub)}` : ""}`;
}

$("ghRunBtn").addEventListener("click", async () => {
  const symbols = $("ghSymbols").value.split(",").map((s) => s.trim().toUpperCase()).filter(Boolean);
  const body = { symbols, profile: $("ghStrategy").value, days: $("ghDays").value, start: $("ghStart").value, end: $("ghEnd").value, source: $("ghSource").value };
  $("ghRunBtn").disabled = true;
  try {
    await api("gh/run", "POST", body);
    toast("Started on GitHub. It shows up under Runs in a few seconds.");
    setTimeout(refreshGh, 5000);
  } catch (e) { toast(e.message); }
  finally { $("ghRunBtn").disabled = false; }
});
$("ghRefresh").addEventListener("click", refreshGh);
$("srBtn").addEventListener("click", async () => {
  $("srBtn").disabled = true;
  try {
    const b = $("srBudget").value;
    await api("gh/search", "POST", { config: "orderflow", budget: b ? Number(b) : null });
    toast("Strategy search started. It shows up under Runs, then Reports.");
    setTimeout(refreshGh, 5000);
  } catch (e) { toast(e.message); }
  finally { $("srBtn").disabled = false; }
});
$("dcBtn").addEventListener("click", async () => {
  $("dcBtn").disabled = true;
  try {
    const r = await api("gh/democheck", "POST", { days: Number($("dcDays").value) || 7 });
    toast(`Sent ${r.trades} trade${r.trades === 1 ? "" : "s"} (${r.inputs.symbols}). The check shows up under Runs, then Reports.`);
    setTimeout(refreshGh, 5000);
  } catch (e) { toast(e.message); }
  finally { $("dcBtn").disabled = false; }
});
setInterval(() => { if ($("tab-backtest").classList.contains("active")) refreshGh(); }, 30000);


// The Strategies tab's switches are saved to Settings too (the phone app), so a restart
// keeps them instead of going back to the Settings checklist.
let syncedActive = null;
function syncActiveStrategies(rows) {
  const on = rows.filter((s) => s.enabled).map((s) => s.strategy).sort().join(",");
  if (!on || on === syncedActive) return;
  if (syncedActive !== null && window.OrderflowApp && OrderflowApp.setActiveStrategies) {
    try { OrderflowApp.setActiveStrategies(on); } catch (e) { /* desktop browser: nothing to sync */ }
  }
  syncedActive = on;
}

// ---------------------------------------------------------------- diagnostics (errors + export)
const kb = (n) => (n >= 1048576 ? `${num(n / 1048576, 1)} MB` : `${num(n / 1024, 0)} KB`);
let diagGithub = false;

async function refreshDiag() {
  let d;
  try { d = await api("diagnostics"); } catch (e) { $("diagErrors").innerHTML = `<p class="muted">Could not load: ${esc(e.message)}</p>`; return; }
  diagGithub = d.github_configured;
  $("diagSummary").textContent = `${d.error_count} error${d.error_count === 1 ? "" : "s"} and ${d.warning_count} warning${d.warning_count === 1 ? "" : "s"} since the bot started.`;
  const canShare = Boolean(window.OrderflowApp && OrderflowApp.shareExport);
  $("diagExports").innerHTML = d.exports.map((x) => `
    <div class="item"><div class="top"><span class="sym">${esc(x.name)}</span><span class="muted small">${kb(x.size)}</span></div>
    <div class="row gap" style="margin-top:6px">
      <button class="small-btn" data-diag-share="${esc(x.name)}">${canShare ? "Share" : "Download"}</button>
      <button class="small-btn" data-diag-upload="${esc(x.name)}" ${diagGithub ? "" : "disabled title=\"Add a GitHub token in Settings\""}>Upload to GitHub</button>
    </div></div>`).join("");
  $("diagErrors").innerHTML = d.errors.length ? d.errors.map((e) => `
    <div class="item"><div class="top"><span class="tag ${e.level === "WARNING" ? "" : "neg"}">${esc(e.level)}</span><span class="muted">${time(e.ts)}</span></div>
    <div class="sub">${esc(e.message)}</div><div class="sub muted">${esc(e.logger)}</div>
    ${e.trace ? `<details><summary class="small muted">details</summary><pre class="small" style="white-space:pre-wrap">${esc(e.trace)}</pre></details>` : ""}</div>`).join("")
    : `<p class="muted">No warnings or errors. 👍</p>`;
}

$("diagExport").addEventListener("click", async () => {
  $("diagExport").disabled = true;
  try {
    const version = window.OrderflowApp && OrderflowApp.version ? OrderflowApp.version() : "browser";
    const r = await api("diagnostics/export", "POST", { app_version: version });
    toast(`Export ready (${kb(r.size)})`);
    await refreshDiag();
  } catch (e) { toast(e.message); }
  finally { $("diagExport").disabled = false; }
});
$("diagRefresh").addEventListener("click", refreshDiag);

document.body.addEventListener("click", async (ev) => {
  const share = ev.target.closest("[data-diag-share]");
  if (share) {
    const name = share.dataset.diagShare;
    if (window.OrderflowApp && OrderflowApp.shareExport) { OrderflowApp.shareExport(name); return; }
    try {  // desktop browser: download with the API token
      const res = await fetch(`/api/diagnostics/file?name=${encodeURIComponent(name)}`, { headers: { Authorization: `Bearer ${TOKEN}` } });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement("a"); a.href = url; a.download = name; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch (e) { toast(e.message); }
    return;
  }
  const up = ev.target.closest("[data-diag-upload]");
  if (up) {
    up.disabled = true;
    try {
      const r = await api("diagnostics/upload", "POST", { name: up.dataset.diagUpload });
      toast(`Uploaded to the '${r.branch}' branch: ${r.path}`);
    } catch (e) { toast(e.message); }
    finally { up.disabled = false; }
  }
});
