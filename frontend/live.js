/* 把服务端快照写进原型已有的数据，并让 K 线 / 净值使用服务端序列。 */
var QUOTES = {};
var HEALTH = null;
var HOME = null;
var SYMBOLS = [];
var SCREENS = {};
var REPORTS = {};
var ANALYSIS = {};

function applyReport(R) {
  window.REPORT = R || null;
  if (!R) return;
  if (R.months && R.months.length) {
    BT_YEARS = R.months.map(function (m) { return m.y; });
    BT_MONTHS = R.months.map(function (m) { return m.v; });
  }
  if (R.sens && R.sens.grid) BT_SENS = R.sens.grid;
  if (R.rules) BT_RULES = R.rules;
}

function applyLive(snap) {
  window.LIVE_ON = true;
  window.DATA_TAG = (snap.source && snap.source.indexOf("Tushare") >= 0) ? "Tushare Pro" : "本地样本";
  window.DATA_NOTE = (snap.source && snap.source.indexOf("Tushare") >= 0) ? "Tushare Pro 日线 · 非盘中实时" : "本地样本实算 · 非交易所实时";
  HEALTH = snap.health;
  HOME = snap.home;
  HOME_ROWS = snap.home.rows;
  WATCH = snap.watch;
  SYMBOLS = snap.symbols;
  QUOTES = snap.quotes;
  FILTERS = snap.filters;
  SCREENS = snap.screens;
  if (SCREENS.f1) SCREEN_ROWS = SCREENS.f1;
  NOTIFS = snap.notifs;
  LOGS = snap.logs;
  INBOX = snap.inbox || [];
  UNREAD = snap.unread || 0;
  VERSIONS = snap.versions;
  if (snap.rules) BT_RULES = snap.rules;
  TRADES = snap.trades;
  BT_REJECTS = snap.rejects;
  REPORTS = snap.reports || {};
  applyReport(REPORTS[mkt] || snap.report);
  SIMS = snap.sims;
  SIM_POS_ALL = {};
  SIM_ORD_ALL = {};
  SIM_LOGS_ALL = {};
  SIM_ALERT = [];
  SIMS.forEach(function (s) {
    SIM_POS_ALL[s.id] = s.positions || [];
    SIM_ORD_ALL[s.id] = s.orders || [];
    SIM_LOGS_ALL[s.id] = (s.logs || []).map(function (line) {
      if (line && typeof line === "object") return line;
      var text = String(line);
      return { t: "", lvl: /拒|冻结|不足|止损/.test(text) ? "warn" : "info", m: text };
    });
    (s.alerts || []).forEach(function (a) { SIM_ALERT.push(a); });
  });
  var badge = document.querySelector(".badge");
  if (badge) badge.textContent = String(snap.unread || 0);
  if (snap.user && snap.user.name) {
    var btn = document.getElementById("userBtn");
    var who = document.getElementById("userName");
    if (btn) btn.textContent = snap.user.name.slice(0, 1);
    if (who) who.textContent = snap.user.name;
  }
}

function barsFor(code) {
  var q = QUOTES[code];
  var bars = (q && q.bars) ? q.bars.slice() : [];
  if (!bars.length) return bars;
  if (period === "日线") return bars.slice(-60);
  var out = [];
  var cur = null;
  function key(d) {
    if (period === "月线") return d.slice(0, 7);
    var dt = new Date(d + "T00:00:00Z");
    var day = dt.getUTCDay() || 7;
    var thursday = new Date(dt);
    thursday.setUTCDate(dt.getUTCDate() + 4 - day);
    return thursday.toISOString().slice(0, 10);
  }
  bars.forEach(function (b) {
    var k = key(b.d);
    if (!cur || cur._k !== k) {
      cur = { _k: k, d: b.d, o: b.o, h: b.h, l: b.l, c: b.c, v: b.v || 0, ma5: null, ma10: null, ma20: null, dif: null, dea: null, hist: null, rsi14: null };
      out.push(cur);
    } else {
      cur.h = Math.max(cur.h, b.h);
      cur.l = Math.min(cur.l, b.l);
      cur.c = b.c;
      cur.v += b.v || 0;
      cur.d = b.d;
    }
  });
  return out;
}

function paintSeries(host, close, open, high, low, extra) {
  extra = extra || {};
  var n = close.length;
  if (!n) { host.innerHTML = ""; return; }
  var w = host.clientWidth || 700;
  var narrow = w < 620;
  var h = narrow ? 300 : 396;
  var m5 = extra.ma5 || [], m10 = extra.ma10 || [], m20 = extra.ma20 || [];
  var dif = extra.dif || [], dea = extra.dea || [], hist = extra.hist || [];
  var rsi = extra.rsi14 || [];
  var vol = extra.vol || close.map(function () { return 0; });
  var dates = extra.dates || [];
  var L = 44, Rp = 62, T = 14, PH = narrow ? 150 : 228, VH = narrow ? 44 : 62, VY = narrow ? 172 : 256, MY = narrow ? 232 : 328;
  var pw = w - L - Rp, iw = pw / n;
  var mx = Math.max.apply(null, high), mn = Math.min.apply(null, low);
  if (mx === mn) { mx += 1; mn -= 1; }
  var pad = (mx - mn) * 0.08;
  mx += pad; mn -= pad;
  function X(i) { return L + i * iw + iw / 2; }
  function Y(v) { return T + (mx - v) / (mx - mn) * PH; }
  var s = '<svg class="ksvg" width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + ' ' + h + '">';
  s += '<rect x="0" y="0" width="' + w + '" height="' + h + '" fill="#fff"/>';
  for (var g = 0; g <= 4; g++) {
    var y = T + g * PH / 4, val = mx - (mx - mn) * g / 4;
    s += '<line x1="' + L + '" y1="' + y + '" x2="' + (w - Rp) + '" y2="' + y + '" stroke="#f0ece2"/>';
    s += '<text x="' + (w - Rp + 7) + '" y="' + (y + 3.5) + '" class="ax">' + val.toFixed(1) + "</text>";
  }
  var bw = Math.max(1.4, Math.min(7, iw * 0.56));
  for (var i = 0; i < n; i++) {
    var x = X(i), up = close[i] >= open[i], col = up ? "#d0342c" : "#1f9d55";
    s += '<line x1="' + x + '" y1="' + Y(high[i]) + '" x2="' + x + '" y2="' + Y(low[i]) + '" stroke="' + col + '"/>';
    var top = Math.min(Y(open[i]), Y(close[i])), hh = Math.max(1.2, Math.abs(Y(close[i]) - Y(open[i])));
    s += '<rect x="' + (x - bw / 2) + '" y="' + top + '" width="' + bw + '" height="' + hh + '" fill="' + col + '"/>';
  }
  function line(arr, color) {
    var d = "", started = false;
    for (var k = 0; k < arr.length; k++) {
      if (arr[k] == null) continue;
      d += (started ? "L" : "M") + X(k).toFixed(1) + " " + Y(arr[k]).toFixed(1) + " ";
      started = true;
    }
    return d ? '<path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="1.4"/>' : "";
  }
  if (period === "日线") {
    s += line(m5, "#c97b3f") + line(m10, "#3f6d8c") + line(m20, "#8a5cf6");
  }
  var vmax = Math.max.apply(null, vol.concat([1]));
  for (var i2 = 0; i2 < n; i2++) {
    var hh2 = vol[i2] / vmax * VH;
    s += '<rect x="' + (X(i2) - bw / 2) + '" y="' + (VY + VH - hh2) + '" width="' + bw + '" height="' + hh2 + '" fill="' + (close[i2] >= open[i2] ? "#d0342c" : "#1f9d55") + '" opacity="0.62"/>';
  }
  var absHist = hist.map(function (v) { return v == null ? 0 : Math.abs(v); });
  var mm = Math.max.apply(null, absHist.concat([0.0001]));
  for (var i3 = 0; i3 < n; i3++) {
    if (hist[i3] == null) continue;
    var val = hist[i3] / mm * 18;
    s += '<rect x="' + (X(i3) - bw / 2) + '" y="' + (MY + 26 - Math.abs(val)) + '" width="' + bw + '" height="' + Math.abs(val) + '" fill="' + (val >= 0 ? "#d0342c" : "#1f9d55") + '" opacity="0.55"/>';
  }
  function mline(arr, color) {
    var d = "", st = false;
    for (var k = 0; k < arr.length; k++) {
      if (arr[k] == null) continue;
      d += (st ? "L" : "M") + X(k).toFixed(1) + " " + (MY + 26 - (arr[k] / mm) * 18).toFixed(1) + " ";
      st = true;
    }
    return d ? '<path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="1.3"/>' : "";
  }
  if (period === "日线") s += mline(dif, "#8E2B2F") + mline(dea, "#b06367");
  var step = Math.max(1, Math.floor(n / 6));
  var marks = [];
  for (var d2 = 0; d2 < n; d2 += step) marks.push(d2);
  if (marks[marks.length - 1] !== n - 1) marks.push(n - 1);
  marks.forEach(function (di) {
    var label = (dates[di] || "").slice(5);
    s += '<text x="' + X(di) + '" y="' + (h - 6) + '" class="ax" text-anchor="middle">' + label + "</text>";
  });
  s += '<g class="cross" style="display:none"><line class="cx" y1="' + T + '" y2="' + (VY + VH) + '" stroke="#9aa0a6" stroke-dasharray="3 3"/><line class="cy" x1="' + L + '" x2="' + (w - Rp) + '" stroke="#9aa0a6" stroke-dasharray="3 3"/></g></svg>';
  host.innerHTML = s;
  var svg = host.querySelector("svg"), cross = host.querySelector(".cross"), tip = host.querySelector(".ktip");
  if (!svg || !tip) return;
  svg.addEventListener("mousemove", function (ev) {
    var r = svg.getBoundingClientRect();
    var sx = (ev.clientX - r.left) * (w / r.width);
    var idx = Math.round((sx - L - iw / 2) / iw);
    if (idx < 0) idx = 0;
    if (idx > n - 1) idx = n - 1;
    cross.style.display = "";
    cross.querySelector(".cx").setAttribute("x1", X(idx));
    cross.querySelector(".cx").setAttribute("x2", X(idx));
    var yv = Y(close[idx]);
    cross.querySelector(".cy").setAttribute("y1", yv);
    cross.querySelector(".cy").setAttribute("y2", yv);
    tip.style.display = "block";
    tip.style.left = Math.min(r.width - 190, Math.max(4, (X(idx) / w) * r.width - 88)) + "px";
    tip.style.top = Math.max(2, (yv / h) * r.height - 96) + "px";
    function f(v) { return v == null ? "—" : Number(v).toFixed(2); }
    tip.innerHTML = '<div class="kt">' + (dates[idx] || "") + "</div>" +
      '<div class="kr"><span>开</span><b>' + open[idx].toFixed(2) + "</b><span>高</span><b>" + high[idx].toFixed(2) + "</b></div>" +
      '<div class="kr"><span>收</span><b>' + close[idx].toFixed(2) + "</b><span>低</span><b>" + low[idx].toFixed(2) + "</b></div>" +
      '<div class="kr"><span>MA5</span><b>' + f(m5[idx]) + "</b><span>MA20</span><b>" + f(m20[idx]) + "</b></div>" +
      '<div class="kr"><span>RSI14</span><b>' + f(rsi[idx]) + "</b><span>DIF</span><b>" + f(dif[idx]) + "</b></div>";
  });
  svg.addEventListener("mouseleave", function () { cross.style.display = "none"; tip.style.display = "none"; });
}

function installCharts() {
  var prevBuild = buildChart;
  buildChart = function (host) {
    var list = quoteTab === "筛选结果"
      ? SCREEN_ROWS.filter(function (w) { return !w.m || w.m === mkt; })
      : WATCH.filter(function (w) { return w.m === mkt; });
    if (!list.length) list = WATCH;
    if (window.QUOTE_PIN) {
      var pin = null;
      for (var pi = 0; pi < list.length; pi++) if (list[pi].c === QUOTE_PIN) pin = list[pi];
      if (!pin) pin = { c: QUOTE_PIN };
      list = [pin].concat(list.filter(function (w) { return w.c !== pin.c; }));
    }
    var s = list[quoteStock] || list[0];
    var bars = s ? barsFor(s.c) : [];
    if (!bars.length) { prevBuild(host); return; }
    paintSeries(host,
      bars.map(function (b) { return b.c; }),
      bars.map(function (b) { return b.o; }),
      bars.map(function (b) { return b.h; }),
      bars.map(function (b) { return b.l; }),
      {
        ma5: bars.map(function (b) { return b.ma5; }),
        ma10: bars.map(function (b) { return b.ma10; }),
        ma20: bars.map(function (b) { return b.ma20; }),
        dif: bars.map(function (b) { return b.dif; }),
        dea: bars.map(function (b) { return b.dea; }),
        hist: bars.map(function (b) { return b.hist; }),
        rsi14: bars.map(function (b) { return b.rsi14; }),
        vol: bars.map(function (b) { return b.v || 0; }),
        dates: bars.map(function (b) { return b.d; })
      });
  };
  var prevEq = eqChart;
  eqChart = function (host) {
    var R = window.REPORT;
    if (!R || !R.equity || R.equity.length < 2) { prevEq(host); return; }
    drawLines(host, R.equity, R.bench_equity, R.dates, 196, false);
  };
  var prevDd = ddChart;
  ddChart = function (host) {
    var R = window.REPORT;
    if (!R || !R.equity || R.equity.length < 2) { prevDd(host); return; }
    var peak = R.equity[0], D = R.equity.map(function (v) { if (v > peak) peak = v; return (v / peak - 1) * 100; });
    drawDrawdown(host, D);
  };
  var prevSim = simChart;
  simChart = function (host) {
    var s = SIMS[simSel];
    if (!s || !s.equity || s.equity.length < 2) { prevSim(host, s && s.da, s && s.de); return; }
    var sim = s.equity.map(function (v) { return v / 100; });
    var bench = (s.bench || []).map(function (v) { return v / 100; });
    drawLines(host, sim, bench.length === sim.length ? bench : sim, null, 176, true);
  };
}

function drawLines(host, S, B, dates, h, nav) {
  var w = host.clientWidth || 620, L = 46, Rp = 52, T = 12, PH = h - 46, n = S.length;
  var both = S.concat(B && B.length === n ? B : []);
  var mx = Math.max.apply(null, both), mn = Math.min.apply(null, both);
  if (mx === mn) { mx += 1; mn -= 1; }
  mx *= nav ? 1.02 : 1.02; mn *= 0.98;
  function X(i) { return L + i * (w - L - Rp) / (n - 1); }
  function Y(v) { return T + (mx - v) / (mx - mn) * PH; }
  function path(arr, color, dash) {
    var d = "";
    for (var i = 0; i < arr.length; i++) d += (i ? "L" : "M") + X(i).toFixed(1) + " " + Y(arr[i]).toFixed(1) + " ";
    return '<path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="1.7"' + (dash ? ' stroke-dasharray="4 3"' : "") + "/>";
  }
  var o = '<svg width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + " " + h + '">';
  for (var g = 0; g <= 4; g++) {
    var y = T + g * PH / 4, val = mx - (mx - mn) * g / 4;
    o += '<line x1="' + L + '" y1="' + y + '" x2="' + (w - Rp) + '" y2="' + y + '" stroke="#f0ece2"/>';
    o += '<text x="' + (w - Rp + 6) + '" y="' + (y + 3.5) + '" class="ax">' + (nav ? val.toFixed(3) : (val - 100).toFixed(0) + "%") + "</text>";
  }
  if (B && B.length === n) o += path(B, "#9aa0a6", true);
  o += path(S, "#8E2B2F", false);
  if (dates && dates.length === n) {
    for (var d2 = 0; d2 < 4; d2++) {
      var idx = Math.round(d2 * (n - 1) / 3);
      o += '<text x="' + X(idx) + '" y="' + (h - 4) + '" class="ax" text-anchor="middle">' + dates[idx].slice(0, 7) + "</text>";
    }
  }
  o += "</svg>";
  host.innerHTML = o;
}

function drawDrawdown(host, D) {
  var w = host.clientWidth || 620, h = 104, L = 46, Rp = 52, T = 10, PH = 74, n = D.length;
  var mn = Math.min.apply(null, D.concat([0]));
  if (mn > -0.2) mn = -0.2;
  mn *= 1.15;
  function X(i) { return L + i * (w - L - Rp) / Math.max(1, n - 1); }
  function Y(v) { return T + (v - mn) / (0 - mn) * PH; }
  var d = "M" + X(0) + " " + Y(D[0]);
  for (var i = 1; i < n; i++) d += "L" + X(i).toFixed(1) + " " + Y(D[i]).toFixed(1);
  var o = '<svg width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + " " + h + '">';
  o += '<path d="' + d + "L" + X(n - 1) + " " + Y(0) + "L" + X(0) + " " + Y(0) + 'Z" fill="#1f9d55" opacity="0.12"/>';
  o += '<path d="' + d + '" fill="none" stroke="#1f9d55" stroke-width="1.4"/>';
  o += '<text x="' + (w - Rp + 6) + '" y="' + (T + 9) + '" class="ax">0%</text>';
  o += '<text x="' + (w - Rp + 6) + '" y="' + (T + PH) + '" class="ax">' + mn.toFixed(1) + "%</text>";
  o += "</svg>";
  host.innerHTML = o;
}

function asJSON(r) {
  if (r.status === 401) { location.reload(); throw new Error("auth"); }
  if (!r.ok) throw new Error("request failed");
  return r.json();
}

function postJSON(url, body) {
  return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) })
    .then(asJSON);
}

function reloadSnap() {
  var page = cur, stock = quoteStock, tab = simTab, bt = btTab;
  return fetch("/api/bootstrap?market=" + encodeURIComponent(mkt))
    .then(asJSON)
    .then(function (snap) {
      applyLive(snap);
      cur = page; quoteStock = stock; simTab = tab; btTab = bt;
      syncMkt();
      render();
    });
}

function bootAnalyst() {
  var prevSrc = srcBar;
  srcBar = function (date, src, extra) {
    if (window.LIVE_ON) {
      var h = HEALTH && HEALTH[mkt];
      return prevSrc(h && h.date ? h.date : date, "本地研究样本", extra);
    }
    return prevSrc(date, src, extra);
  };
  var prevSync = syncMkt;
  syncMkt = function () {
    if (REPORTS && REPORTS[mkt]) applyReport(REPORTS[mkt]);
    prevSync();
  };
  installCharts();
  var box = document.getElementById("qsearch");
  var drop = document.getElementById("qdrop");
  if (box && drop) {
    box.addEventListener("input", function () {
      var q = box.value.trim().toLowerCase();
      if (!q || !SYMBOLS.length) { drop.style.display = "none"; return; }
      var hits = SYMBOLS.filter(function (s) { return s.c.toLowerCase().indexOf(q) >= 0 || s.n.toLowerCase().indexOf(q) >= 0; }).slice(0, 8);
      drop.innerHTML = hits.map(function (s) {
        return '<div data-jump="' + s.c + '" style="padding:8px 12px;cursor:pointer;font-size:12.5px"><b>' + s.c + "</b> " + s.n + ' <span class="chip t">' + s.m + "</span></div>";
      }).join("") || '<div style="padding:8px 12px;color:var(--muted);font-size:12px">无匹配</div>';
      drop.style.display = "block";
    });
    drop.addEventListener("click", function (e) {
      var row = e.target.closest("[data-jump]");
      if (!row) return;
      var code = row.getAttribute("data-jump");
      var sym = null;
      SYMBOLS.forEach(function (s) { if (s.c === code) sym = s; });
      if (sym) mkt = sym.m;
      QUOTE_PIN = code;
      quoteStock = 0;
      cur = "quote";
      drop.style.display = "none";
      box.value = "";
      syncNav();
      render();
    });
  }
    function currentQuoteCode() {
    if (window.QUOTE_PIN) return QUOTE_PIN;
    var list = quoteTab === "筛选结果"
      ? SCREEN_ROWS.filter(function (w) { return !w.m || w.m === mkt; })
      : WATCH.filter(function (w) { return w.m === mkt; });
    if (!list.length) list = WATCH;
    var s = list[quoteStock] || list[0];
    return s ? s.c : "";
  }
  function download(url) {
    var a = document.createElement("a");
    a.href = url;
    a.download = url.indexOf("trades") >= 0 ? "trades.csv" : "watch.csv";
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
  }
  var modelFile = document.getElementById("modelFile");
  var importMode = "backtest";
  function showModelError(message) {
    window.MODEL_ERR = message;
    render();
  }
  if (modelFile) {
    modelFile.addEventListener("change", function () {
      var file = modelFile.files && modelFile.files[0];
      modelFile.value = "";
      if (!file) return;
      var reader = new FileReader();
      reader.onload = function () {
        var payload;
        try {
          payload = JSON.parse(String(reader.result || ""));
        } catch (err) {
          showModelError("模型文件不是 JSON");
          return;
        }
        if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
          showModelError("模型文件应该是一个 JSON 对象");
          return;
        }
        fetch("/api/models", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        }).then(function (r) {
          return r.json().then(function (data) { return { ok: r.ok, status: r.status, data: data }; });
        }).then(function (res) {
          if (res.status === 401) { location.reload(); return; }
          if (!res.ok) {
            var detail = res.data && res.data.detail;
            showModelError(typeof detail === "string" ? detail : "模型没有导入");
            return;
          }
          window.MODEL_ERR = "";
          applyLive(res.data);
          var id = res.data.imported;
          VERSIONS.forEach(function (v, i) { if (v.v === id) btVer = i; });
          if (importMode === "sim") {
            postJSON("/api/sim", { name: res.data.imported_name || "导入模型", version: id, initial: 1000000, market: mkt })
              .then(function () { cur = "sim"; simTab = "list"; syncNav(); return reloadSnap(); })
              .catch(function () { showModelError("模拟盘没有启动"); });
            return;
          }
          fetch("/api/report?market=" + encodeURIComponent(mkt) + "&version=" + encodeURIComponent(id))
            .then(asJSON)
            .then(function (view) {
              applyReport(view);
              cur = "backtest";
              btTab = "report";
              syncNav();
              render();
            })
            .catch(function () { showModelError("回测没有跑完"); });
        }).catch(function () { showModelError("模型没有导入"); });
      };
      reader.readAsText(file);
    });
  }
  document.addEventListener("click", function (e) {
    var imp = e.target.closest("[data-import]");
    if (imp) {
      importMode = imp.getAttribute("data-import") || "backtest";
      if (modelFile) modelFile.click();
      return;
    }
    var example = e.target.closest("[data-example]");
    if (example) {
      fetch("/api/models/example").then(asJSON).then(function (doc) {
        var blob = new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" });
        var link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = "model.example.json";
        document.body.appendChild(link);
        link.click();
        link.remove();
      }).catch(function () {});
      return;
    }
    var quant = e.target.closest("[data-quant]");
    if (quant) {
      importMode = quant.getAttribute("data-quant") || "backtest";
      fetch("/api/models/quant", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })
        .then(function (r) {
          return r.json().then(function (data) { return { ok: r.ok, status: r.status, data: data }; });
        })
        .then(function (res) {
          if (res.status === 401) { location.reload(); return; }
          if (!res.ok) {
            var detail = res.data && res.data.detail;
            showModelError(typeof detail === "string" ? detail : "quant 模型没有加载");
            return;
          }
          window.MODEL_ERR = "";
          applyLive(res.data);
          var id = res.data.imported;
          VERSIONS.forEach(function (v, i) { if (v.v === id) btVer = i; });
          if (importMode === "sim") {
            postJSON("/api/sim", {
              name: res.data.imported_name || "quant LGB Top10",
              version: id,
              initial: 10000,
              market: "A",
              commission: 0.00025,
              stamp_sell: 0.0005,
              slippage: 0.0005
            })
              .then(function () { cur = "sim"; simTab = "list"; syncNav(); return reloadSnap(); })
              .catch(function () { showModelError("模拟盘没有启动"); });
            return;
          }
          fetch("/api/report?market=A&version=" + encodeURIComponent(id))
            .then(asJSON)
            .then(function (view) {
              applyReport(view);
              cur = "backtest";
              btTab = "report";
              syncNav();
              render();
            })
            .catch(function () { showModelError("回测没有跑完"); });
        })
        .catch(function () { showModelError("quant 模型没有加载"); });
      return;
    }
    if ((e.target.closest("[data-wi]") || e.target.closest("[data-jump]")) && window.ADJ === "raw") {
      setTimeout(function () {
        var picked = currentQuoteCode();
        if (!picked) return;
        fetch("/api/quote/" + encodeURIComponent(picked) + "?adjust=raw")
          .then(asJSON)
          .then(function (pack) { if (QUOTES[picked]) { QUOTES[picked].bars = pack.bars; render(); } })
          .catch(function () {});
      }, 0);
    }
    var rerun = e.target.closest("[data-rerun]");
    if (rerun) { postJSON("/api/screen/refresh").then(function (snap) { applyLive(snap); syncMkt(); render(); }).catch(function () {}); return; }
    var exp = e.target.closest("[data-export]");
    if (exp) {
      var kind = exp.getAttribute("data-export");
      download(kind === "trades" ? "/api/export/trades.csv?market=" + encodeURIComponent(mkt) : "/api/export/watch.csv");
      return;
    }
    var off = e.target.closest("[data-unwatch]");
    if (off) {
      fetch("/api/watch/" + encodeURIComponent(off.getAttribute("data-unwatch")), { method: "DELETE" })
        .then(asJSON)
        .then(function (snap) { applyLive(snap); syncMkt(); render(); })
        .catch(function () {});
      return;
    }
    var note = e.target.closest("[data-notify]");
    if (note) { postJSON("/api/notify", { code: note.getAttribute("data-notify") }).then(function (snap) { applyLive(snap); cur = "notify"; notifyTab = "list"; syncNav(); render(); }).catch(function () {}); return; }
    var read = e.target.closest("[data-read]");
    if (read) { postJSON("/api/inbox/read").then(function (snap) { applyLive(snap); render(); }).catch(function () {}); return; }
    var adj = e.target.closest("[data-adj]");
    if (adj) {
      var mode = adj.getAttribute("data-adj");
      var code = currentQuoteCode();
      window.ADJ = mode;
      if (!code) { render(); return; }
      fetch("/api/quote/" + encodeURIComponent(code) + "?adjust=" + mode)
        .then(asJSON)
        .then(function (pack) { if (QUOTES[code]) QUOTES[code].bars = pack.bars; render(); })
        .catch(function () {});
      return;
    }
    var verBtn = e.target.closest("[data-v]");
    if (verBtn) {
      var ver = VERSIONS[parseInt(verBtn.getAttribute("data-v"), 10)];
      if (!ver) return;
      fetch("/api/report?market=" + encodeURIComponent(mkt) + "&version=" + ver.v)
        .then(asJSON)
        .then(function (view) { applyReport(view); render(); })
        .catch(function () {});
      return;
    }
    var run = e.target.closest("#runBt");
    if (run) {
      var chosen = VERSIONS[btVer] || VERSIONS[0];
      run.disabled = true;
      fetch("/api/report?market=" + encodeURIComponent(mkt) + "&version=" + (chosen ? chosen.v : "v3"))
        .then(asJSON)
        .then(function (view) { applyReport(view); btTab = "report"; run.disabled = false; render(); })
        .catch(function () { run.disabled = false; });
      return;
    }
    var stop = e.target.closest("[data-simstop]");
    if (stop) { postJSON("/api/sim/" + stop.getAttribute("data-simstop") + "/stop").then(reloadSnap).catch(function () {}); return; }
    var newGroup = e.target.closest("[data-watch-newgroup]");
    if (newGroup) {
      var created = window.prompt("新分组名称", "长期看好");
      if (created) {
        created = created.replace(/[<>&]/g, "").trim().slice(0, 20);
        if (created) { watchGroup = created; render(); }
      }
      return;
    }
    var watchAdd = e.target.closest("[data-watch-add]");
    if (watchAdd) {
      var query = window.prompt("输入代码或名称加入自选", "");
      if (!query) return;
      query = String(query).trim();
      var hit = null;
      SYMBOLS.forEach(function (s) {
        if (hit) return;
        if (s.c === query.toUpperCase() || s.n.indexOf(query) >= 0) hit = s;
      });
      if (!hit) {
        window.alert("样本中没有这只股票");
        return;
      }
      var group = watchGroup === "全部" ? "观察池" : watchGroup;
      postJSON("/api/watch", { code: hit.c, group: group }).then(function () {
        watchGroup = group;
        return reloadSnap();
      }).catch(function () {});
      return;
    }
    var watch = e.target.closest("[data-watch]");
    if (watch) {
      var g = watchGroup && watchGroup !== "全部" ? watchGroup : "观察池";
      postJSON("/api/watch", { code: watch.getAttribute("data-watch"), group: g }).then(reloadSnap).catch(function () {});
      return;
    }
    var an = e.target.closest("[data-analyze]");
    if (an) {
      var code = an.getAttribute("data-analyze");
      postJSON("/api/analyze", { code: code }).then(function (res) {
        ANALYSIS[code] = res;
        var box2 = document.getElementById("conclBox");
        if (box2) box2.textContent = res.text + " " + res.disclaimer;
      }).catch(function () {});
      return;
    }
    var rearm = e.target.closest("[data-rearm]");
    if (rearm) { postJSON("/api/notify/" + rearm.getAttribute("data-rearm") + "/rearm").then(reloadSnap).catch(function () {}); return; }
    var pause = e.target.closest("[data-pause]");
    if (pause) { postJSON("/api/notify/" + pause.getAttribute("data-pause") + "/pause").then(reloadSnap).catch(function () {}); return; }
    var sim = e.target.closest("[data-simact]");
    if (sim) {
      var id = sim.getAttribute("data-simact");
      var row = null;
      for (var i = 0; i < SIMS.length; i++) if (SIMS[i].id === id) row = SIMS[i];
      var action = row && row.st === "运行中" ? "pause" : "resume";
      postJSON("/api/sim/" + id + "/" + action).then(reloadSnap).catch(function () {});
      return;
    }
    var create = e.target.closest("#createSim");
    if (create) {
      var err = document.getElementById("simCreateErr");
      var nameEl = document.getElementById("simName");
      var verEl = document.getElementById("simVersion");
      var initEl = document.getElementById("simInitial");
      var scopeEl = document.getElementById("simScope");
      var marketEl = document.getElementById("simMarket");
      var body = {
        name: nameEl ? nameEl.value : "新建模拟盘",
        version: verEl ? verEl.value : "v3",
        initial: initEl ? Number(initEl.value) : 1000000,
        market: marketEl ? marketEl.value : mkt,
        scope: scopeEl ? scopeEl.value : "全市场样本",
        commission: Number((document.getElementById("simCommission") || {}).value || 0.00025),
        min_commission: Number((document.getElementById("simMinCommission") || {}).value || 5),
        stamp_sell: Number((document.getElementById("simStampSell") || {}).value || 0.0005),
        stamp_buy: 0,
        slippage: Number((document.getElementById("simSlippage") || {}).value || 0.0005)
      };
      create.disabled = true;
      fetch("/api/sim", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body)
      }).then(function (r) {
        return r.json().then(function (data) { return { ok: r.ok, status: r.status, data: data }; });
      }).then(function (res) {
        create.disabled = false;
        if (res.status === 401) { location.reload(); return; }
        if (!res.ok) {
          if (err) err.textContent = (res.data && res.data.detail) || "创建失败";
          return;
        }
        if (err) err.textContent = "";
        applyLive(res.data);
        simTab = "detail";
        simSel = 0;
        syncNav();
        render();
      }).catch(function () {
        create.disabled = false;
        if (err) err.textContent = "创建失败";
      });
      return;
    }
  });
  fetch("/api/bootstrap?market=" + encodeURIComponent(mkt))
    .then(asJSON)
    .then(function (snap) {
      applyLive(snap);
      syncMkt();
      render();
      document.body.setAttribute("data-ready", "1");
    })
    .catch(function (err) {
      if (err && err.message === "auth") return;
      syncMkt();
      render();
      document.body.setAttribute("data-ready", "1");
    });
}
