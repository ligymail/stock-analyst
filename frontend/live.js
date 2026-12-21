/* 把服务端快照写进原型已有的数据，并让 K 线 / 净值使用服务端序列。 */
var QUOTES = {};
window.QUOTES = QUOTES;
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
  if (snap.source != null) {
    var src = snap.source || "";
    var real = src && src.indexOf("本地") < 0 && src.indexOf("样本") < 0;
    window.DATA_TAG = real ? src : "行情未就绪";
    window.DATA_NOTE = real
      ? (src + " · 前复权日线 · 含最新交易日")
      : "真实行情暂不可用";
  }
  if (snap.feed_errors) window.FEED_ERRORS = snap.feed_errors;
  if ("has_token" in snap) window.HAS_TOKEN = !!snap.has_token;
  if (snap.health) HEALTH = snap.health;
  if (snap.home) {
    HOME = snap.home;
    HOME_ROWS = snap.home.rows || [];
  }
  if (snap.watch) {
    WATCH = snap.watch;
    if (Array.isArray(WATCH) && typeof rememberWatchGroup === "function") {
      WATCH.forEach(function (w) { if (w && w.g) rememberWatchGroup(w.g); });
    }
  }
  if (snap.symbols) SYMBOLS = snap.symbols;
  if (snap.filters) FILTERS = snap.filters;
  if (snap.screens) {
    SCREENS = snap.screens;
    if (SCREENS.f1) SCREEN_ROWS = SCREENS.f1;
  }
  if (snap.notifs) NOTIFS = snap.notifs;
  if (snap.logs) LOGS = snap.logs;
  if (snap.inbox) INBOX = snap.inbox;
  if (snap.unread != null) UNREAD = snap.unread;
  if (snap.versions) VERSIONS = snap.versions;
  if (snap.rules) BT_RULES = snap.rules;
  if (snap.trades) TRADES = snap.trades;
  if (snap.rejects) BT_REJECTS = snap.rejects;
  if (snap.reports || snap.report) {
    REPORTS = snap.reports || {};
    applyReport(REPORTS[mkt] || snap.report);
  }
  if (snap.sims) {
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
  }
  if (snap.portfolio) PORTFOLIO = snap.portfolio;
  if (snap.watch) window.DESK_READY = true;
  var badge = document.querySelector(".badge");
  if (badge && snap.unread != null) badge.textContent = String(snap.unread || 0);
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
  if (period === "日线") return bars.slice(-240);
  var out = [];
  var cur = null;
  function key(d) {
    if (period === "月线") return d.slice(0, 7);
    var dt = new Date(d + "T12:00:00");
    var day = dt.getDay() || 7;
    var monday = new Date(dt);
    monday.setDate(dt.getDate() - day + 1);
    var y = monday.getFullYear();
    var m = String(monday.getMonth() + 1).padStart(2, "0");
    var dd = String(monday.getDate()).padStart(2, "0");
    return y + "-" + m + "-" + dd;
  }
  bars.forEach(function (b) {
    var k = key(b.d);
    if (!cur || cur._k !== k) {
      cur = { _k: k, d: b.d, o: b.o, h: b.h, l: b.l, c: b.c, v: b.v || 0, ma5: null, ma10: null, ma20: null };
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

function installCharts() {
  var prevBuild = buildChart;
  buildChart = function (host) {
    var list = typeof quoteUniverse === "function" ? quoteUniverse() : (WATCH || []).slice();
    if (window.QUOTE_PIN) {
      var pin = null;
      for (var pi = 0; pi < list.length; pi++) if (list[pi].c === QUOTE_PIN) pin = list[pi];
      if (!pin) pin = { c: QUOTE_PIN };
      if (!pin.m) {
        (SYMBOLS || []).forEach(function (s0) { if (s0.c === pin.c) pin.m = s0.m; });
        (WATCH || []).forEach(function (w0) { if (w0.c === pin.c) pin.m = w0.m; });
      }
      list = [pin].concat(list.filter(function (w) { return w.c !== pin.c; }));
    }
    var s = list[quoteStock] || list[0];
    var bars = s ? barsFor(s.c) : [];
    if (!bars.length) {
      var waiting = s && QUOTE_PENDING[s.c + ":" + (window.ADJ || "qfq")];
      host.innerHTML = waiting
        ? '<div class="loadpage" style="min-height:240px" role="status"><div class="box"><div class="loadspin" aria-hidden="true"></div><div class="t">加载中</div><div class="d">正在读取这只标的的日线。</div></div></div>'
        : '<div class="empty" style="padding:28px 16px"><div class="t">暂无日线</div><div class="d">该标的还没有真实行情。</div></div>';
      return;
    }
    if (window.KLine && window.KLine.available()) {
      window.KLine.render(host, bars, { period: period, hideMa: period !== "日线", digits: s && s.m === "F" ? 4 : 2 });
      return;
    }
    prevBuild(host);
  };
  var prevEq = eqChart;
  eqChart = function (host) {
    var R = window.REPORT;
    if (window.KLine && window.KLine.available && window.KLine.available() && R && R.equity && R.equity.length >= 2) {
      window.KLine.renderEquity(host, R.equity, R.bench_equity, R.dates, { height: 196, mode: "pct" });
      return;
    }
    prevEq(host);
  };
  var prevDd = ddChart;
  ddChart = function (host) {
    var R = window.REPORT;
    if (window.KLine && window.KLine.available && window.KLine.available() && R && R.equity && R.equity.length >= 2) {
      var peak = R.equity[0];
      var D = R.equity.map(function (v) { if (v > peak) peak = v; return (v / peak - 1) * 100; });
      window.KLine.renderDrawdown(host, D, R.dates, { height: 120 });
      return;
    }
    prevDd(host);
  };
  var prevSim = simChart;
  simChart = function (host) {
    var s = SIMS[simSel];
    if (window.KLine && window.KLine.available && window.KLine.available() && s && s.equity && s.equity.length >= 2) {
      var sim = s.equity.map(function (v) { return v / 100; });
      var bench = (s.bench || []).map(function (v) { return v / 100; });
      var dates = s.dates || null;
      window.KLine.renderEquity(host, sim, bench.length === sim.length ? bench : null, dates, { height: 176, mode: "nav" });
      return;
    }
    host.innerHTML = '<div class="empty" style="padding:24px 12px"><div class="t">暂无模拟盘净值</div></div>';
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

var QUOTE_PENDING = {};
var DESK_PENDING = null;

function ensureDesk() {
  if (window.DESK_READY) return Promise.resolve();
  if (DESK_PENDING) return DESK_PENDING;
  window.DESK_ERROR = "";
  DESK_PENDING = fetch("/api/bootstrap?market=" + encodeURIComponent(mkt))
    .then(asJSON)
    .then(function (snap) {
      applyLive(snap);
      DESK_PENDING = null;
    })
    .catch(function (err) {
      DESK_PENDING = null;
      if (!(err && err.message === "auth")) window.DESK_ERROR = "行情和持仓暂时没有取到。";
      throw err;
    });
  return DESK_PENDING;
}

function quoteCodeNow() {
  if (window.QUOTE_PIN) return QUOTE_PIN;
  var list = typeof quoteUniverse === "function" ? quoteUniverse() : (WATCH || []).slice();
  if (window.QUOTE_PIN) {
    var pinned = null;
    for (var i = 0; i < list.length; i++) if (list[i].c === QUOTE_PIN) pinned = list[i];
    if (!pinned) list = [{ c: QUOTE_PIN }].concat(list);
    else list = [pinned].concat(list.filter(function (w) { return w.c !== QUOTE_PIN; }));
  }
  var row = list[quoteStock] || list[0];
  return row ? row.c : "";
}

function ensureQuoteBars(code) {
  if (!code) return Promise.resolve();
  var adj = window.ADJ || "qfq";
  var cached = QUOTES[code];
  if (cached && cached.adjust === adj && Array.isArray(cached.bars)) return Promise.resolve();
  var key = code + ":" + adj;
  if (QUOTE_PENDING[key]) return QUOTE_PENDING[key];
  QUOTE_PENDING[key] = fetch("/api/quote/" + encodeURIComponent(code) + "?adjust=" + encodeURIComponent(adj))
    .then(asJSON)
    .then(function (pack) {
      QUOTES[code] = QUOTES[code] || { news: [], sentiment: null };
      QUOTES[code].bars = pack.bars || [];
      QUOTES[code].adjust = pack.adjust || adj;
      delete QUOTE_PENDING[key];
    })
    .catch(function () {
      QUOTES[code] = QUOTES[code] || { news: [], sentiment: null };
      QUOTES[code].bars = [];
      QUOTES[code].adjust = adj;
      delete QUOTE_PENDING[key];
    });
  return QUOTE_PENDING[key];
}

function bootAnalyst() {
  var prevSrc = srcBar;
  srcBar = function (date, src, extra) {
    if (window.LIVE_ON) {
      var h = HEALTH && HEALTH[mkt];
      var shown = date && String(date).indexOf("~") >= 0 ? date : (h && h.date ? h.date : date);
      return prevSrc(shown, window.DATA_TAG || "真实行情", extra);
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
    var searchTimer = null;
    var searchHits = [];
    box.addEventListener("input", function () {
      var q = box.value.trim();
      if (!q) { drop.style.display = "none"; return; }
      drop.innerHTML = '<div style="padding:8px 12px;color:var(--muted);font-size:12px">正在搜索…</div>';
      drop.style.display = "block";
      if (searchTimer) clearTimeout(searchTimer);
      searchTimer = setTimeout(function () {
        fetch("/api/symbols/search?q=" + encodeURIComponent(q))
          .then(function (r) { return r.json(); })
          .then(function (j) {
            searchHits = j.hits || [];
            drop.innerHTML = searchHits.map(function (s, i) {
              return '<div data-jump="' + i + '" style="padding:8px 12px;cursor:pointer;font-size:12.5px"><b>' + s.c + "</b> " + s.n + ' <span class="chip t">' + (s.ml || s.m) + "</span></div>";
            }).join("") || '<div style="padding:8px 12px;color:var(--muted);font-size:12px">无匹配</div>';
            drop.style.display = "block";
          })
          .catch(function () {
            drop.innerHTML = '<div style="padding:8px 12px;color:var(--muted);font-size:12px">搜索失败</div>';
          });
      }, 220);
    });
    drop.addEventListener("click", function (e) {
      var row = e.target.closest("[data-jump]");
      if (!row) return;
      var hit = searchHits[Number(row.getAttribute("data-jump"))];
      if (!hit) return;
      drop.style.display = "none";
      box.value = "";
      postJSON("/api/symbols/open", { code: hit.c, name: hit.n, market: hit.m, saa: hit.saa || "" })
        .then(function () { return reloadSnap(); })
        .then(function () {
          if (hit.m) mkt = hit.m;
          window.QUOTE_PIN = hit.c;
          quoteStock = 0;
          cur = "quote";
          syncNav();
          render();
          return ensureQuoteBars(hit.c);
        })
        .then(function () {
          render();
        })
        .catch(function () {
          drop.innerHTML = '<div style="padding:8px 12px;color:var(--muted);font-size:12px">没有这只标的的真实行情</div>';
          drop.style.display = "block";
          render();
        });
    });
  }
    function currentQuoteCode() {
    if (window.QUOTE_PIN) return QUOTE_PIN;
    var list = typeof quoteUniverse === "function" ? quoteUniverse() : (WATCH || []).slice();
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
    var refresh = e.target.closest("#refreshBtn");
    if (refresh) {
      refresh.classList.add("spin");
      window.PAGE_LOADING = "正在刷新行情和持仓。";
      render();
      reloadSnap().catch(function () {}).finally(function () {
        window.PAGE_LOADING = "";
        refresh.classList.remove("spin");
        render();
      });
      return;
    }
    if (e.target.closest("[data-reload-home]")) {
      loadHome();
      return;
    }
    if (e.target.closest("[data-reload-desk]")) {
      window.DESK_READY = false;
      window.DESK_ERROR = "";
      render();
      ensureDesk().then(function () { render(); }).catch(function () { render(); });
      return;
    }
    var inbox = e.target.closest("#inboxBtn");
    if (inbox) {
      cur = "notify";
      notifyTab = "detail";
      syncNav();
      render();
      return;
    }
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
        window.ADJ = "raw";
        ensureQuoteBars(picked).then(function () { render(); }).catch(function () {});
      }, 0);
    }
    var rerun = e.target.closest("[data-rerun]");
    if (rerun) {
      window.PAGE_LOADING = "正在重新运行筛选。";
      render();
      postJSON("/api/screen/refresh").then(function (snap) {
        applyLive(snap);
        window.PAGE_LOADING = "";
        syncMkt();
        render();
      }).catch(function () {
        window.PAGE_LOADING = "";
        render();
      });
      return;
    }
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
      render();
      if (!code) return;
      ensureQuoteBars(code).then(function () { render(); }).catch(function () { render(); });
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
    // 新建分组 / 添加自选 / 分组选择弹层改由页内 UI 处理（不使用 window.prompt）
    if (e.target.closest("[data-watch-newgroup]") || e.target.closest("[data-watch-add]") ||
        e.target.closest("[data-watch-group-save]") || e.target.closest("[data-watch-add-save]") ||
        e.target.closest("[data-watch-composer-cancel]") || e.target.closest("[data-watch]") ||
        e.target.closest("[data-watch-pick-mask]") || e.target.closest("[data-watch-pick-g]") ||
        e.target.closest("[data-watch-pick-save]") || e.target.closest("[data-watch-pick-cancel]")) {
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
  var prevAfter = afterRender;
  afterRender = function (page) {
    if (page === "quote" && window.DESK_READY) {
      var code = quoteCodeNow();
      var adj = window.ADJ || "qfq";
      var cached = code && QUOTES[code];
      if (code && !(cached && cached.adjust === adj && Array.isArray(cached.bars))) {
        ensureQuoteBars(code).then(function () {
          if (cur === "quote" && quoteCodeNow() === code) render();
        });
      }
    }
    prevAfter(page);
    if (page === "home" || !window.LIVE_ON || window.DESK_READY) return;
    ensureDesk().then(function () {
      if (cur === page) render();
    }).catch(function () {
      if (cur === page) render();
    });
  };
  window.HOME_READY = false;
  window.HOME_ERROR = "";
  render();
  loadHome();
}

function loadHome() {
  window.HOME_READY = false;
  window.HOME_ERROR = "";
  render();
  return fetch("/api/home?market=" + encodeURIComponent(mkt))
    .then(asJSON)
    .then(function (snap) {
      applyLive(snap);
      window.HOME_READY = true;
      window.HOME_ERROR = "";
      syncMkt();
      render();
      document.body.setAttribute("data-ready", "1");
    })
    .catch(function (err) {
      if (err && err.message === "auth") return;
      window.HOME_READY = false;
      window.HOME_ERROR = "今日筛选暂时没有取到。";
      syncMkt();
      render();
      document.body.setAttribute("data-ready", "1");
    });
}
