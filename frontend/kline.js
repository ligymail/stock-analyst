/* TradingView Lightweight Charts 封装：K 线 + 成交量 + MA，支持缩放/平移/十字光标。 */
(function (global) {
  "use strict";

  var _chart = null;
  var _candle = null;
  var _volume = null;
  var _ma = { ma5: null, ma10: null, ma20: null };
  var _host = null;
  var _ro = null;
  var _bars = [];
  var _priceDigits = 2;

  function available() {
    return !!(global.LightweightCharts && global.LightweightCharts.createChart);
  }

  function destroy() {
    if (_ro) {
      try { _ro.disconnect(); } catch (e) {}
      _ro = null;
    }
    if (_chart) {
      try { _chart.remove(); } catch (e) {}
    }
    _chart = null;
    _candle = null;
    _volume = null;
    _ma = { ma5: null, ma10: null, ma20: null };
    _host = null;
    _bars = [];
  }

  function toTime(d) {
    // 用年月日对象，避免日期字符串被按本地时区解析后错一天。
    if (!d) return null;
    var s = String(d).slice(0, 10);
    var p = s.split("-");
    if (p.length !== 3) return s;
    var year = Number(p[0]), month = Number(p[1]), day = Number(p[2]);
    if (!year || !month || !day) return s;
    return { year: year, month: month, day: day };
  }

  function formatTime(t) {
    if (!t) return "";
    if (typeof t === "string") return t.slice(0, 10);
    if (typeof t === "object" && t.year) {
      var m = String(t.month).padStart(2, "0");
      var d = String(t.day).padStart(2, "0");
      return t.year + "-" + m + "-" + d;
    }
    return "";
  }

  function tickLabel(time, tickMarkType) {
    var day = formatTime(time);
    if (!day) return "";
    if (tickMarkType === 0) return day.slice(0, 4);
    if (tickMarkType === 1) return day.slice(0, 7);
    return day.slice(5);
  }

  function sma(values, window) {
    var out = new Array(values.length);
    var sum = 0;
    for (var i = 0; i < values.length; i++) {
      sum += values[i];
      if (i >= window) sum -= values[i - window];
      out[i] = i >= window - 1 ? sum / window : null;
    }
    return out;
  }

  function prepare(bars) {
    var closes = bars.map(function (b) { return Number(b.c); });
    var ma5 = bars[0] && bars[0].ma5 != null ? bars.map(function (b) { return b.ma5; }) : sma(closes, 5);
    var ma10 = bars[0] && bars[0].ma10 != null ? bars.map(function (b) { return b.ma10; }) : sma(closes, 10);
    var ma20 = bars[0] && bars[0].ma20 != null ? bars.map(function (b) { return b.ma20; }) : sma(closes, 20);
    var candles = [];
    var volumes = [];
    var line5 = [];
    var line10 = [];
    var line20 = [];
    for (var i = 0; i < bars.length; i++) {
      var b = bars[i];
      var t = toTime(b.d);
      if (!t) continue;
      var o = Number(b.o), h = Number(b.h), l = Number(b.l), c = Number(b.c);
      if (![o, h, l, c].every(function (x) { return isFinite(x); })) continue;
      candles.push({ time: t, open: o, high: h, low: l, close: c });
      volumes.push({
        time: t,
        value: Number(b.v) || 0,
        color: c >= o ? "rgba(208,52,44,0.45)" : "rgba(31,157,85,0.45)"
      });
      if (ma5[i] != null && isFinite(ma5[i])) line5.push({ time: t, value: Number(ma5[i]) });
      if (ma10[i] != null && isFinite(ma10[i])) line10.push({ time: t, value: Number(ma10[i]) });
      if (ma20[i] != null && isFinite(ma20[i])) line20.push({ time: t, value: Number(ma20[i]) });
    }
    return { candles: candles, volumes: volumes, ma5: line5, ma10: line10, ma20: line20 };
  }

  function setLegend(bar, extras) {
    var el = document.getElementById("klegend");
    if (!el) return;
    if (!bar) {
      el.innerHTML = '<span class="kl-muted">移动到 K 线上查看明细 · 滚轮缩放 · 拖拽平移</span>';
      return;
    }
    var up = bar.close >= bar.open;
    var digits = _priceDigits || 2;
    function n(v) { return v == null || !isFinite(v) ? "—" : Number(v).toFixed(digits); }
    el.innerHTML =
      '<span class="kl-date">' + formatTime(bar.time) + "</span>" +
      '<span>开 <b>' + n(bar.open) + "</b></span>" +
      '<span>高 <b>' + n(bar.high) + "</b></span>" +
      '<span>低 <b>' + n(bar.low) + "</b></span>" +
      '<span>收 <b class="' + (up ? "up" : "down") + '">' + n(bar.close) + "</b></span>" +
      '<span class="kl-ma">MA5 <b style="color:#c97b3f">' + n(extras && extras.ma5) + "</b></span>" +
      '<span class="kl-ma">MA10 <b style="color:#3f6d8c">' + n(extras && extras.ma10) + "</b></span>" +
      '<span class="kl-ma">MA20 <b style="color:#8a5cf6">' + n(extras && extras.ma20) + "</b></span>";
  }

  function ensureShell(host) {
    if (!host) return null;
    var main = host.querySelector(".kmain");
    if (!main) {
      host.innerHTML =
        '<div class="klegend" id="klegend"></div>' +
        '<div class="kmain"></div>';
      main = host.querySelector(".kmain");
    }
    if (!document.getElementById("klegend") && host.querySelector(".klegend")) {
      host.querySelector(".klegend").id = "klegend";
    }
    return main;
  }

  function render(host, bars, options) {
    options = options || {};
    if (!host) return;
    if (!available()) {
      host.innerHTML = '<div class="empty" style="padding:28px 16px"><div class="t">图表组件未加载</div><div class="d">请检查 vendor/lightweight-charts 是否可访问。</div></div>';
      return;
    }
    _priceDigits = options.digits === 4 ? 4 : 2;
    bars = (bars || []).filter(function (b) { return b && b.d != null; });
    if (!bars.length) {
      destroy();
      host.innerHTML = '<div class="empty" style="padding:28px 16px"><div class="t">暂无行情</div><div class="d">当前标的没有可用日线，无法绘制 K 线。</div></div>';
      return;
    }

    var main = ensureShell(host);
    if (!main) return;

    // 重建图表，避免切换标的时残留旧序列
    destroy();
    _host = host;
    _bars = bars;
    var packed = prepare(bars);
    if (!packed.candles.length) {
      host.innerHTML = '<div class="empty" style="padding:28px 16px"><div class="t">行情数据无效</div></div>';
      return;
    }

    var height = Math.max(280, Math.min(440, (host.clientWidth || 700) < 620 ? 300 : 380));
    main.style.height = height + "px";

    _chart = global.LightweightCharts.createChart(main, {
      width: main.clientWidth || host.clientWidth || 700,
      height: height,
      layout: {
        background: { color: "#ffffff" },
        textColor: "#6b655c",
        fontFamily: "system-ui, -apple-system, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans CJK SC', sans-serif",
        fontSize: 11
      },
      localization: {
        locale: "zh-CN",
        dateFormat: "yyyy-MM-dd"
      },
      grid: {
        vertLines: { color: "#f0ece2" },
        horzLines: { color: "#f0ece2" }
      },
      crosshair: {
        mode: global.LightweightCharts.CrosshairMode.Normal,
        vertLine: { color: "#9aa0a6", width: 1, style: 2, labelBackgroundColor: "#5c564c" },
        horzLine: { color: "#9aa0a6", width: 1, style: 2, labelBackgroundColor: "#5c564c" }
      },
      rightPriceScale: {
        borderColor: "#e6e0d4",
        scaleMargins: { top: 0.08, bottom: 0.22 }
      },
      timeScale: {
        borderColor: "#e6e0d4",
        rightOffset: 8,
        barSpacing: Math.max(2, Math.min(12, Math.floor((main.clientWidth || 700) / Math.max(40, packed.candles.length)))),
        minBarSpacing: 1,
        tickMarkFormatter: tickLabel
      },
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true }
    });

    _candle = _chart.addCandlestickSeries({
      upColor: "#d0342c",
      downColor: "#1f9d55",
      borderVisible: false,
      wickUpColor: "#d0342c",
      wickDownColor: "#1f9d55",
      priceFormat: { type: "price", precision: _priceDigits, minMove: _priceDigits === 4 ? 0.0001 : 0.01 }
    });
    _candle.setData(packed.candles);

    _volume = _chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "",
      lastValueVisible: false,
      priceLineVisible: false
    });
    _volume.priceScale().applyOptions({
      scaleMargins: { top: 0.82, bottom: 0 }
    });
    _volume.setData(packed.volumes);

    if (!options.hideMa) {
      _ma.ma5 = _chart.addLineSeries({ color: "#c97b3f", lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      _ma.ma10 = _chart.addLineSeries({ color: "#3f6d8c", lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      _ma.ma20 = _chart.addLineSeries({ color: "#8a5cf6", lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      _ma.ma5.setData(packed.ma5);
      _ma.ma10.setData(packed.ma10);
      _ma.ma20.setData(packed.ma20);
    }

    var last = packed.candles[packed.candles.length - 1];
    setLegend(last, {
      ma5: packed.ma5.length ? packed.ma5[packed.ma5.length - 1].value : null,
      ma10: packed.ma10.length ? packed.ma10[packed.ma10.length - 1].value : null,
      ma20: packed.ma20.length ? packed.ma20[packed.ma20.length - 1].value : null
    });

    _chart.subscribeCrosshairMove(function (param) {
      if (!param || !param.time || !param.seriesData) {
        if (last) {
          setLegend(last, {
            ma5: packed.ma5.length ? packed.ma5[packed.ma5.length - 1].value : null,
            ma10: packed.ma10.length ? packed.ma10[packed.ma10.length - 1].value : null,
            ma20: packed.ma20.length ? packed.ma20[packed.ma20.length - 1].value : null
          });
        }
        return;
      }
      var candle = param.seriesData.get(_candle);
      if (!candle) return;
      var extras = {
        ma5: _ma.ma5 && param.seriesData.get(_ma.ma5) ? param.seriesData.get(_ma.ma5).value : null,
        ma10: _ma.ma10 && param.seriesData.get(_ma.ma10) ? param.seriesData.get(_ma.ma10).value : null,
        ma20: _ma.ma20 && param.seriesData.get(_ma.ma20) ? param.seriesData.get(_ma.ma20).value : null
      };
      setLegend({
        time: formatTime(param.time) || formatTime(candle.time),
        open: candle.open,
        high: candle.high,
        low: candle.low,
        close: candle.close
      }, extras);
    });

    _chart.timeScale().fitContent();

    if (typeof ResizeObserver !== "undefined") {
      _ro = new ResizeObserver(function () {
        if (!_chart || !main) return;
        _chart.applyOptions({ width: main.clientWidth || host.clientWidth || 700 });
      });
      _ro.observe(host);
    }
  }

  /* ---------- line / area charts (净值、回撤、模拟盘) ---------- */
  var _lineStore = typeof WeakMap !== "undefined" ? new WeakMap() : null;
  var _lineFallback = [];

  function lineEntry(host) {
    if (_lineStore) return _lineStore.get(host) || null;
    for (var i = 0; i < _lineFallback.length; i++) {
      if (_lineFallback[i].host === host) return _lineFallback[i];
    }
    return null;
  }

  function setLineEntry(host, entry) {
    if (_lineStore) _lineStore.set(host, entry);
    else {
      for (var i = 0; i < _lineFallback.length; i++) {
        if (_lineFallback[i].host === host) { _lineFallback[i] = entry; return; }
      }
      _lineFallback.push(entry);
    }
  }

  function destroyLines(host) {
    var entry = lineEntry(host);
    if (!entry) return;
    if (entry.ro) {
      try { entry.ro.disconnect(); } catch (e) {}
    }
    if (entry.chart) {
      try { entry.chart.remove(); } catch (e) {}
    }
    if (_lineStore) _lineStore.delete(host);
    else _lineFallback = _lineFallback.filter(function (x) { return x.host !== host; });
  }

  function toLinePoints(values, dates) {
    var out = [];
    var n = values.length;
    for (var i = 0; i < n; i++) {
      var v = Number(values[i]);
      if (!isFinite(v)) continue;
      var t;
      if (dates && dates[i]) t = String(dates[i]).slice(0, 10);
      else {
        var d = new Date(Date.UTC(2024, 0, 2) + i * 86400000);
        while (d.getUTCDay() === 0 || d.getUTCDay() === 6) d = new Date(d.getTime() + 86400000);
        t = d.toISOString().slice(0, 10);
      }
      out.push({ time: t, value: v });
    }
    return out;
  }

  function baseChartOptions(width, height) {
    return {
      width: width,
      height: height,
      layout: {
        background: { color: "#ffffff" },
        textColor: "#6b655c",
        fontFamily: "system-ui, -apple-system, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans CJK SC', sans-serif",
        fontSize: 11
      },
      grid: {
        vertLines: { color: "#f0ece2" },
        horzLines: { color: "#f0ece2" }
      },
      crosshair: {
        mode: global.LightweightCharts.CrosshairMode.Normal,
        vertLine: { color: "#9aa0a6", width: 1, style: 2, labelBackgroundColor: "#5c564c" },
        horzLine: { color: "#9aa0a6", width: 1, style: 2, labelBackgroundColor: "#5c564c" }
      },
      rightPriceScale: { borderColor: "#e6e0d4", scaleMargins: { top: 0.08, bottom: 0.08 } },
      timeScale: { borderColor: "#e6e0d4", rightOffset: 2 },
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true }
    };
  }

  function renderLines(host, seriesList, options) {
    options = options || {};
    if (!host) return;
    if (!available()) {
      host.innerHTML = '<div class="empty" style="padding:20px 12px"><div class="t">图表组件未加载</div></div>';
      return;
    }
    seriesList = seriesList || [];
    destroyLines(host);
    host.innerHTML = "";
    var height = options.height || 196;
    host.style.height = height + "px";
    var width = host.clientWidth || 700;
    var chart = global.LightweightCharts.createChart(host, baseChartOptions(width, height));
    var created = [];
    seriesList.forEach(function (s) {
      if (!s || !s.data || !s.data.length) return;
      var opts = {
        color: s.color || "#8E2B2F",
        lineWidth: s.lineWidth || 2,
        lineStyle: s.dashed ? 2 : 0,
        priceLineVisible: false,
        lastValueVisible: true,
        crosshairMarkerVisible: true,
        title: s.title || ""
      };
      if (s.priceFormat) opts.priceFormat = s.priceFormat;
      var series;
      if (s.area) {
        series = chart.addAreaSeries({
          lineColor: s.color || "#1f9d55",
          topColor: s.topColor || "rgba(31,157,85,0.28)",
          bottomColor: s.bottomColor || "rgba(31,157,85,0.02)",
          lineWidth: s.lineWidth || 2,
          priceLineVisible: false,
          lastValueVisible: true,
          priceFormat: s.priceFormat
        });
      } else {
        series = chart.addLineSeries(opts);
      }
      series.setData(s.data);
      created.push(series);
    });
    chart.timeScale().fitContent();
    var ro = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(function () {
        chart.applyOptions({ width: host.clientWidth || width });
      });
      ro.observe(host);
    }
    setLineEntry(host, { host: host, chart: chart, series: created, ro: ro });
  }

  function renderEquity(host, equity, bench, dates, options) {
    options = options || {};
    var mode = options.mode || "pct"; // pct: 相对 100 的涨跌幅；nav: 净值
    var fmt = mode === "nav"
      ? { type: "custom", minMove: 0.001, formatter: function (p) { return Number(p).toFixed(3); } }
      : { type: "custom", minMove: 0.01, formatter: function (p) { return (Number(p) - 100).toFixed(1) + "%"; } };
    var series = [{
      title: "策略",
      color: "#8E2B2F",
      lineWidth: 2,
      data: toLinePoints(equity || [], dates),
      priceFormat: fmt
    }];
    if (bench && bench.length) {
      series.push({
        title: "基准",
        color: "#9aa0a6",
        dashed: true,
        lineWidth: 1,
        data: toLinePoints(bench, dates),
        priceFormat: fmt
      });
    }
    renderLines(host, series, { height: options.height || 196 });
  }

  function renderDrawdown(host, drawdowns, dates, options) {
    options = options || {};
    var fmt = { type: "custom", minMove: 0.01, formatter: function (p) { return Number(p).toFixed(1) + "%"; } };
    renderLines(host, [{
      title: "回撤",
      color: "#1f9d55",
      area: true,
      topColor: "rgba(31,157,85,0.28)",
      bottomColor: "rgba(31,157,85,0.02)",
      data: toLinePoints(drawdowns || [], dates),
      priceFormat: fmt
    }], { height: options.height || 120 });
  }

  global.KLine = {
    available: available,
    render: render,
    destroy: destroy,
    renderLines: renderLines,
    renderEquity: renderEquity,
    renderDrawdown: renderDrawdown,
    destroyLines: destroyLines,
    toLinePoints: toLinePoints
  };
})(window);
