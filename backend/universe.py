"""研究样本。没有 TUSHARE_TOKEN 时用可复现的本地日线，不把缺失数据写成 0。"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date

from backend.indicators import cross_up, rsi, sma, volume_ratio
from backend.markets import trading_days


@dataclass(frozen=True)
class Symbol:
    code: str
    name: str
    market: str
    industry: str
    last: float
    pattern: str  # oversold | breakout | drift
    drop: float = 0.0
    up: float = 0.0
    group: str = "观察池"
    note: str = ""
    lot: int = 100
    st: bool = False
    listed_bars: int | None = None  # 不足全历史时截断，用于「上市不足 N 日」
    sentiment: float | None = None
    watch: bool = False


# 价格是展示用前复权收盘目标。涨跌幅由信号路径决定，不事后改写。
SYMBOLS: tuple[Symbol, ...] = (
    Symbol("600519", "贵州茅台", "A", "白酒", 1432.50, "oversold", 0.034, 0.0020, "策略 A", "主线", 100, sentiment=72, watch=True),
    Symbol("000858", "五粮液", "A", "白酒", 138.26, "oversold", 0.036, 0.0018, "策略 A", "", 100, sentiment=68, watch=True),
    Symbol("600036", "招商银行", "A", "银行", 35.77, "oversold", 0.040, 0.0020, "策略 A", "", 100, sentiment=55, watch=True),
    Symbol("600900", "长江电力", "A", "公用", 28.40, "oversold", 0.038, 0.0022, "策略 B", "", 100, sentiment=61, watch=False),
    Symbol("000001", "平安银行", "A", "银行", 11.42, "oversold", 0.034, 0.0020, "观察池", "", 100, sentiment=48, watch=False),
    # 低价样本：供 quant Top10≤10 元规则在本地样本上产生成交
    Symbol("601398", "工商银行", "A", "银行", 5.62, "oversold", 0.036, 0.0020, "策略 B", "", 100, sentiment=52, watch=False),
    Symbol("601288", "农业银行", "A", "银行", 4.48, "oversold", 0.038, 0.0022, "策略 B", "", 100, sentiment=50, watch=False),
    Symbol("600016", "民生银行", "A", "银行", 3.96, "drift", group="观察池", sentiment=41, watch=False),
    Symbol("601988", "中国银行", "A", "银行", 4.72, "drift", group="观察池", sentiment=39, watch=False),
    Symbol("000166", "申万宏源", "A", "券商", 4.35, "oversold", 0.040, 0.0020, "观察池", "", 100, sentiment=45, watch=False),
    Symbol("300750", "宁德时代", "A", "电池", 196.80, "breakout", group="策略 A", note="突破", sentiment=74, watch=True),
    Symbol("688111", "金山办公", "A", "软件", 262.40, "breakout", group="策略 B", note="强势", lot=100, sentiment=74, watch=True),
    Symbol("601318", "中国平安", "A", "保险", 48.62, "drift", group="观察池", note="观察", sentiment=44, watch=True),
    Symbol("002415", "海康威视", "A", "安防", 31.04, "drift", group="策略 B", note="", sentiment=34, watch=True),
    Symbol("300059", "东方财富", "A", "券商", 22.86, "drift", group="观察池", sentiment=57, watch=True),
    Symbol("601899", "紫金矿业", "A", "有色", 18.42, "drift", group="观察池", note="减仓", sentiment=None, watch=True),
    Symbol("000333", "美的集团", "A", "家电", 78.50, "drift", sentiment=40),
    Symbol("600276", "恒瑞医药", "A", "医药", 48.20, "drift", sentiment=22),
    Symbol("002594", "比亚迪", "A", "汽车", 286.00, "breakout", sentiment=66),
    Symbol("601012", "隆基绿能", "A", "光伏", 16.80, "drift", sentiment=18),
    Symbol("600030", "中信证券", "A", "券商", 27.35, "drift", sentiment=36),
    Symbol("600104", "ST上汽", "A", "汽车", 15.20, "oversold", 0.036, 0.0018, st=True, sentiment=10),
    Symbol("301999", "次新样本", "A", "软件", 42.00, "drift", listed_bars=30, sentiment=20),
    Symbol("00700", "腾讯控股", "HK", "互联网", 402.60, "oversold", 0.034, 0.0020, "港股主线", "主线", 100, watch=True),
    Symbol("09988", "阿里巴巴-W", "HK", "互联网", 118.40, "drift", group="港股主线", lot=100, watch=True),
    Symbol("01810", "小米集团-W", "HK", "消费电子", 25.90, "breakout", group="港股主线", note="突破", lot=200, watch=True),
    Symbol("00941", "中国移动", "HK", "电信", 78.50, "oversold", 0.040, 0.0020, "港股主线", lot=500),
    Symbol("03690", "美团-W", "HK", "互联网", 168.20, "drift", group="港股主线", lot=100),
    Symbol("02318", "中国平安", "HK", "保险", 48.10, "drift", group="港股主线", lot=500),
    Symbol("AAPL", "Apple Inc.", "US", "消费电子", 232.80, "oversold", 0.038, 0.0022, "美股核心", lot=1, watch=True),
    Symbol("NVDA", "NVIDIA Corp.", "US", "半导体", 178.45, "breakout", group="美股核心", note="强势", lot=1, watch=True),
    Symbol("MSFT", "Microsoft Corp.", "US", "软件", 428.30, "oversold", 0.034, 0.0020, "美股核心", lot=1),
    Symbol("TSLA", "Tesla Inc.", "US", "汽车", 412.60, "drift", group="美股观察", note="观察", lot=1, watch=True),
    Symbol("SPCX", "SpaceX", "US", "航天", 128.40, "breakout", group="长期看好", note="主线", lot=1, watch=True),
    Symbol("AMZN", "Amazon.com Inc.", "US", "零售", 210.40, "drift", group="美股核心", lot=1),
    Symbol("BRK.B", "Berkshire Hathaway", "US", "金融", 498.10, "drift", group="美股观察", lot=1, watch=True),
    # 基金：场内 ETF/LOF 走 fund_daily；场外开放式走 fund_nav（净值合成 OHLC）
    Symbol("510300", "沪深300ETF", "F", "宽基ETF", 4.52, "oversold", 0.030, 0.0018, "基金观察", "主线", 100, sentiment=None, watch=True),
    Symbol("159915", "创业板ETF", "F", "宽基ETF", 2.18, "breakout", group="基金观察", note="突破", lot=100, watch=True),
    Symbol("510500", "中证500ETF", "F", "宽基ETF", 6.35, "drift", group="基金观察", lot=100, watch=True),
    Symbol("110022", "易方达消费", "F", "股票型", 3.85, "oversold", 0.028, 0.0016, "基金观察", "", 1, sentiment=None, watch=True),
    Symbol("161725", "招商白酒", "F", "股票型", 1.12, "drift", group="基金观察", lot=1, watch=True),
)


@dataclass
class BarSeries:
    symbol: Symbol
    dates: list[str]
    raw_open: list[float]
    raw_high: list[float]
    raw_low: list[float]
    raw_close: list[float]
    adj: list[float]
    volume: list[float]
    amount: list[float]
    # 行情源给出的前复权 OHLC。A 股现金分红是减价差，不能用收盘价比值去乘开高低。
    qfq_open: list[float] | None = None
    qfq_high: list[float] | None = None
    qfq_low: list[float] | None = None
    qfq_close: list[float] | None = None

    def adjusted(self, mode: str) -> tuple[list[float], list[float], list[float], list[float]]:
        if mode not in ("qfq", "hfq", "raw"):
            raise ValueError(mode)
        if mode == "raw":
            return list(self.raw_open), list(self.raw_high), list(self.raw_low), list(self.raw_close)
        if mode == "qfq" and self._has_qfq():
            return list(self.qfq_open), list(self.qfq_high), list(self.qfq_low), list(self.qfq_close)
        last_adj = self.adj[-1] if self.adj else 1.0
        opens, highs, lows, closes = [], [], [], []
        for o, h, l, c, a in zip(self.raw_open, self.raw_high, self.raw_low, self.raw_close, self.adj):
            scale = a if mode == "hfq" else a / last_adj
            opens.append(o * scale)
            highs.append(h * scale)
            lows.append(l * scale)
            closes.append(c * scale)
        return opens, highs, lows, closes

    def _has_qfq(self) -> bool:
        n = len(self.dates)
        parts = (self.qfq_open, self.qfq_high, self.qfq_low, self.qfq_close)
        return n > 0 and all(isinstance(part, list) and len(part) == n for part in parts)


def qfq_closes(raw: list[float], adj: list[float]) -> list[float]:
    last = adj[-1]
    return [r * a / last for r, a in zip(raw, adj)]


def hfq_closes(raw: list[float], adj: list[float]) -> list[float]:
    return [r * a for r, a in zip(raw, adj)]


def _episode(drop: float, up: float) -> list[float]:
    return [-drop] * 8 + [up] * 8


def _apply_pattern(rets: list[float], symbol: Symbol, rng: random.Random) -> list[int]:
    """改写收益路径。返回需要放量的价格下标（金叉/突破当日）。"""
    n = len(rets)
    if symbol.pattern == "oversold":
        ep = _episode(symbol.drop, symbol.up)
        span = len(ep)
        # 今天停在金叉当天。历史回合错开，避免所有标的同一天挤在五只上限里。
        ends = [n]
        shift = rng.randint(0, 6)
        cursor = n - 58 - shift
        while cursor - span >= 40:
            ends.append(cursor)
            cursor -= 62
        protected: set[int] = set()
        for end in ends:
            rets[end - span : end] = ep
            protected.update(range(end - span, end))
        signal_prices = []
        for end in ends:
            signal_prices.append(end)
            if end == n:
                continue
            for j in range(end, min(end + 10, n)):
                if j not in protected:
                    rets[j] = rng.gauss(0.0016, 0.009)
                    protected.add(j)
        return signal_prices
    if symbol.pattern == "breakout":
        for j in range(max(0, n - 24), n - 1):
            rets[j] = abs(rng.gauss(0.002, 0.004))
        rets[-1] = 0.018
        return [n]
    return []


def build_symbol(symbol: Symbol, dates: list[date]) -> BarSeries:
    if symbol.listed_bars is not None:
        dates = dates[-symbol.listed_bars :]
    n = len(dates)
    rng = random.Random(symbol.code)
    rets = [rng.gauss(0.00015, 0.011) for _ in range(n - 1)]
    signal_prices = _apply_pattern(rets, symbol, rng)
    economic = [100.0]
    for ret in rets:
        economic.append(max(0.5, economic[-1] * (1 + ret)))
    adj = [1.0] * n
    # 五粮液中途 2 送 1：后复权连续，前复权以最新因子缩放。
    if symbol.code == "000858" and n > 80:
        # 放在最近 40 根，60 日图能同时看到除权前后，前复权仍连续。
        split = n - 40
        for i in range(split, n):
            adj[i] = 2.0
    target_economic = symbol.last * adj[-1]
    scale = target_economic / economic[-1]
    economic = [p * scale for p in economic]
    raw_close = [p / a for p, a in zip(economic, adj)]
    raw_open, raw_high, raw_low = [], [], []
    for i, close in enumerate(raw_close):
        prev = raw_close[i - 1] if i else close
        opened = prev * (1 + rng.uniform(-0.0025, 0.0025))
        high = max(opened, close) * (1 + rng.uniform(0.001, 0.005))
        low = min(opened, close) * (1 - rng.uniform(0.001, 0.005))
        raw_open.append(opened)
        raw_high.append(high)
        raw_low.append(low)
    volume = [rng.uniform(8e5, 1.6e6) for _ in range(n)]
    if symbol.market == "US":
        volume = [v / 20 for v in volume]
    if symbol.market == "F" and not symbol.code.startswith(("15", "51", "56", "58")):
        # 场外开放式：本地样本用净值近似 OHLC；量仅供指标自检，实盘 Tushare 净值为 0
        raw_open = list(raw_close)
        raw_high = [c * (1 + rng.uniform(0.0, 0.0008)) for c in raw_close]
        raw_low = [c * (1 - rng.uniform(0.0, 0.0008)) for c in raw_close]
        volume = [rng.uniform(1e4, 4e4) for _ in range(n)]
    spike = 3.1 if symbol.pattern == "breakout" else 1.85
    for price_i in signal_prices:
        if price_i <= 0 or price_i >= n:
            continue
        window = volume[max(0, price_i - 5) : price_i]
        base = sum(window) / len(window) if window else volume[price_i]
        volume[price_i] = base * spike
    amount = [c * v for c, v in zip(raw_close, volume)]
    return BarSeries(
        symbol=symbol,
        dates=[d.isoformat() for d in dates],
        raw_open=raw_open,
        raw_high=raw_high,
        raw_low=raw_low,
        raw_close=raw_close,
        adj=adj,
        volume=volume,
        amount=amount,
    )


def build_universe(end: date) -> dict[str, BarSeries]:
    start = date(2024, 1, 2)
    calendars = {m: trading_days(m, start, end) for m in ("A", "HK", "US", "F")}
    out: dict[str, BarSeries] = {}
    for symbol in SYMBOLS:
        days = calendars[symbol.market]
        if not days:
            continue
        out[symbol.code] = build_symbol(symbol, days)
    return out


def last_signal_ok(series: BarSeries) -> tuple[bool, float | None]:
    """生成器自检：oversold 末日必须金叉且 RSI(6)<30 且量比>1.5。"""
    if series.symbol.pattern != "oversold":
        return True, None
    _, _, _, closes = series.adjusted("qfq")
    i = len(closes) - 1
    ma5, ma10 = sma(closes, 5), sma(closes, 10)
    value = rsi(closes, 6)[i]
    vr = volume_ratio(series.volume, 5)[i]
    ok = bool(cross_up(ma5, ma10, i) and value is not None and value < 30 and vr is not None and vr > 1.5)
    return ok, value
