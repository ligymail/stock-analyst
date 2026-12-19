"""市场规则与交易日。全站只允许 resolve_trading_day() 决定「当天」。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class MarketRule:
    id: str
    label: str
    full: str
    currency: str
    symbol: str
    timezone: str
    calendar_name: str
    ready_time: time  # 收盘数据视为可用的本地时刻
    session: tuple[tuple[time, time], ...]
    settlement: str
    limit_text: str
    lot_text: str
    hours_text: str
    fx_text: str
    fee_text: str
    benchmark: str
    scope_all: str
    pool_label: str
    # 成本
    commission: float
    min_commission: float
    stamp_buy: float
    stamp_sell: float
    slippage: float  # 比例，5bps = 0.0005
    default_limit: float  # 涨跌幅，0 表示无限制
    chi_next_limit: float  # 科创/创业


MARKETS: dict[str, MarketRule] = {
    "A": MarketRule(
        id="A",
        label="A 股",
        full="沪深京 A 股",
        currency="CNY",
        symbol="¥",
        timezone="Asia/Shanghai",
        calendar_name="SSE / SZSE 日历",
        ready_time=time(17, 0),
        session=((time(9, 30), time(11, 30)), (time(13, 0), time(15, 0))),
        settlement="T+1 交收",
        limit_text="涨跌幅 ±10%（科创/创业 ±20%）",
        lot_text="整手 100 股",
        hours_text="09:30–11:30 / 13:00–15:00",
        fx_text="人民币计价，无汇率折算",
        fee_text="佣金 + 印花税（卖出 0.05%）",
        benchmark="沪深300",
        scope_all="全 A 股",
        pool_label="研究样本",
        commission=0.00025,
        min_commission=5.0,
        stamp_buy=0.0,
        stamp_sell=0.0005,
        slippage=0.0005,
        default_limit=0.10,
        chi_next_limit=0.20,
    ),
    "HK": MarketRule(
        id="HK",
        label="港股",
        full="香港交易所主板",
        currency="HKD",
        symbol="HK$",
        timezone="Asia/Hong_Kong",
        calendar_name="港股日历",
        ready_time=time(18, 0),
        session=((time(9, 30), time(12, 0)), (time(13, 0), time(16, 0))),
        settlement="T+2 交收",
        limit_text="无涨跌幅限制 · VCM 冷静期",
        lot_text="每手股数按交易所规定",
        hours_text="09:30–12:00 / 13:00–16:00",
        fx_text="港元成交，持仓市值折人民币",
        fee_text="佣金 + 交易征费 + 印花税（双边 0.1%）",
        benchmark="恒生指数",
        scope_all="港股主板",
        pool_label="研究样本",
        commission=0.00025,
        min_commission=50.0,
        stamp_buy=0.001,
        stamp_sell=0.001,
        slippage=0.0005,
        default_limit=0.0,
        chi_next_limit=0.0,
    ),
    "US": MarketRule(
        id="US",
        label="美股",
        full="NASDAQ / NYSE",
        currency="USD",
        symbol="$",
        timezone="America/New_York",
        calendar_name="美股日历",
        ready_time=time(16, 0),
        session=((time(9, 30), time(16, 0)),),
        settlement="T+1 交收",
        limit_text="无涨跌幅限制",
        lot_text="1 股起",
        hours_text="09:30–16:00（盘前 04:00 / 盘后 20:00）",
        fx_text="美元成交，持仓市值折人民币",
        fee_text="佣金 + 监管费，无印花税",
        benchmark="标普500",
        scope_all="美股主板",
        pool_label="研究样本",
        commission=0.00005,
        min_commission=1.0,
        stamp_buy=0.0,
        stamp_sell=0.0,
        slippage=0.0005,
        default_limit=0.0,
        chi_next_limit=0.0,
    ),
    "F": MarketRule(
        id="F",
        label="基金",
        full="公募基金 / 场内 ETF",
        currency="CNY",
        symbol="¥",
        timezone="Asia/Shanghai",
        calendar_name="SSE / SZSE 日历（同 A 股）",
        ready_time=time(17, 0),
        session=((time(9, 30), time(11, 30)), (time(13, 0), time(15, 0))),
        settlement="场内 T+1 · 场外按确认日",
        limit_text="场内 ETF 无涨跌停 · 场外按净值",
        lot_text="场内整手 100 份 · 场外按份申购",
        hours_text="场内 09:30–11:30 / 13:00–15:00 · 场外净值日终更新",
        fx_text="人民币计价，无汇率折算",
        fee_text="场内佣金（无印花税）· 场外申赎费另计",
        benchmark="沪深300",
        scope_all="公募基金样本",
        pool_label="研究样本",
        commission=0.00025,
        min_commission=5.0,
        stamp_buy=0.0,
        stamp_sell=0.0,
        slippage=0.0003,
        default_limit=0.0,
        chi_next_limit=0.0,
    ),
}


def _closed_ranges(*pairs: tuple[str, str]) -> set[date]:
    out: set[date] = set()
    for start, end in pairs:
        cursor = date.fromisoformat(start)
        last = date.fromisoformat(end)
        while cursor <= last:
            out.add(cursor)
            cursor += timedelta(days=1)
    return out


# 本地维护的休市日（周末另计）。不是交易所官方全文，缺日时由 resolve 降级并标注。
_A_HOLIDAYS = _closed_ranges(
    ("2024-01-01", "2024-01-01"),
    ("2024-02-09", "2024-02-16"),
    ("2024-04-04", "2024-04-05"),
    ("2024-05-01", "2024-05-03"),
    ("2024-06-10", "2024-06-10"),
    ("2024-09-16", "2024-09-17"),
    ("2024-10-01", "2024-10-07"),
    ("2025-01-01", "2025-01-01"),
    ("2025-01-28", "2025-02-04"),
    ("2025-04-04", "2025-04-04"),
    ("2025-05-01", "2025-05-05"),
    ("2025-05-31", "2025-06-02"),
    ("2025-10-01", "2025-10-08"),
    ("2026-01-01", "2026-01-02"),
    ("2026-02-16", "2026-02-23"),
    ("2026-04-06", "2026-04-06"),
    ("2026-05-01", "2026-05-05"),
    ("2026-06-19", "2026-06-19"),
    ("2026-10-01", "2026-10-07"),
)
_HK_HOLIDAYS = _A_HOLIDAYS | _closed_ranges(
    ("2024-03-29", "2024-04-01"),
    ("2024-12-25", "2024-12-26"),
    ("2025-04-18", "2025-04-21"),
    ("2025-12-25", "2025-12-26"),
    ("2026-04-03", "2026-04-06"),
    ("2026-12-25", "2026-12-25"),
)
_US_HOLIDAYS = _closed_ranges(
    ("2024-01-01", "2024-01-01"),
    ("2024-01-15", "2024-01-15"),
    ("2024-02-19", "2024-02-19"),
    ("2024-03-29", "2024-03-29"),
    ("2024-05-27", "2024-05-27"),
    ("2024-06-19", "2024-06-19"),
    ("2024-07-04", "2024-07-04"),
    ("2024-09-02", "2024-09-02"),
    ("2024-11-28", "2024-11-28"),
    ("2024-12-25", "2024-12-25"),
    ("2025-01-01", "2025-01-01"),
    ("2025-01-20", "2025-01-20"),
    ("2025-02-17", "2025-02-17"),
    ("2025-04-18", "2025-04-18"),
    ("2025-05-26", "2025-05-26"),
    ("2025-06-19", "2025-06-19"),
    ("2025-07-04", "2025-07-04"),
    ("2025-09-01", "2025-09-01"),
    ("2025-11-27", "2025-11-27"),
    ("2025-12-25", "2025-12-25"),
    ("2026-01-01", "2026-01-01"),
    ("2026-01-19", "2026-01-19"),
    ("2026-02-16", "2026-02-16"),
    ("2026-04-03", "2026-04-03"),
    ("2026-05-25", "2026-05-25"),
    ("2026-06-19", "2026-06-19"),
    ("2026-07-03", "2026-07-03"),
    ("2026-09-07", "2026-09-07"),
    ("2026-11-26", "2026-11-26"),
    ("2026-12-25", "2026-12-25"),
)
HOLIDAYS = {"A": _A_HOLIDAYS, "HK": _HK_HOLIDAYS, "US": _US_HOLIDAYS, "F": _A_HOLIDAYS}


def is_trading_day(market: str, day: date) -> bool:
    if day.weekday() >= 5:
        return False
    return day not in HOLIDAYS[market]


def trading_days(market: str, start: date, end: date) -> list[date]:
    out: list[date] = []
    cursor = start
    while cursor <= end:
        if is_trading_day(market, cursor):
            out.append(cursor)
        cursor += timedelta(days=1)
    return out


def previous_trading_day(market: str, day: date) -> date:
    cursor = day - timedelta(days=1)
    for _ in range(14):
        if is_trading_day(market, cursor):
            return cursor
        cursor -= timedelta(days=1)
    return cursor


def next_trading_day(market: str, day: date) -> date:
    cursor = day + timedelta(days=1)
    for _ in range(14):
        if is_trading_day(market, cursor):
            return cursor
        cursor += timedelta(days=1)
    return cursor


def _in_session(rule: MarketRule, clock: time) -> bool:
    for start, end in rule.session:
        if start <= clock < end:
            return True
    # 午休仍属当日尚未收盘
    if len(rule.session) == 2:
        if rule.session[0][1] <= clock < rule.session[1][0]:
            return True
    return False


def resolve_trading_day(market: str, now: datetime | None = None) -> dict:
    """返回展示用数据日期。其余模块不得自行用日期推导「当天」。"""
    rule = MARKETS[market]
    tz = ZoneInfo(rule.timezone)
    if now is None:
        current = datetime.now(tz)
    elif now.tzinfo is None:
        current = now.replace(tzinfo=tz)
    else:
        current = now.astimezone(tz)
    day = current.date()
    clock = current.time()
    trading = is_trading_day(market, day)
    if not trading:
        shown = previous_trading_day(market, day)
        return {
            "market": market,
            "phase": "closed_day",
            "state": "non_trading",
            "as_of": shown.isoformat(),
            "screen_date": shown.isoformat(),
            "label": "非交易日",
            "detail": f"非交易日，展示 {shown.isoformat()} 收盘",
            "dot": "ok",
        }
    if _in_session(rule, clock) or clock < rule.session[0][0]:
        shown = previous_trading_day(market, day) if clock < rule.ready_time else day
        if clock < rule.session[0][0]:
            shown = previous_trading_day(market, day)
            return {
                "market": market,
                "phase": "preopen",
                "state": "updated",
                "as_of": shown.isoformat(),
                "screen_date": shown.isoformat(),
                "label": "盘前",
                "detail": f"盘前，展示 {shown.isoformat()} 收盘",
                "dot": "ok",
            }
        shown = previous_trading_day(market, day)
        return {
            "market": market,
            "phase": "intraday",
            "state": "intraday",
            "as_of": shown.isoformat(),
            "screen_date": shown.isoformat(),
            "session_date": day.isoformat(),
            "label": "盘中",
            "detail": f"盘中数据，筛选沿用 {shown.isoformat()} 收盘，不作为当日收盘依据",
            "dot": "warn",
        }
    if clock < rule.ready_time:
        return {
            "market": market,
            "phase": "waiting",
            "state": "waiting",
            "as_of": None,
            "screen_date": None,
            "session_date": day.isoformat(),
            "label": "未更新",
            "detail": f"等待收盘数据更新（{rule.ready_time.strftime('%H:%M')} 后）",
            "dot": "warn",
        }
    return {
        "market": market,
        "phase": "ready",
        "state": "updated",
        "as_of": day.isoformat(),
        "screen_date": day.isoformat(),
        "label": "已更新",
        "detail": f"已更新 · {rule.ready_time.strftime('%H:%M')} 后同步",
        "dot": "ok",
    }


def limit_pct(market: str, code: str) -> float:
    rule = MARKETS[market]
    if market == "A" and (code.startswith("300") or code.startswith("688")):
        return rule.chi_next_limit
    return rule.default_limit


def cost_params(market: str, overrides: dict | None = None) -> dict:
    """市场默认成本，可被模拟盘/策略覆盖。"""
    rule = MARKETS[market]
    out = {
        "commission": rule.commission,
        "min_commission": rule.min_commission,
        "stamp_buy": rule.stamp_buy,
        "stamp_sell": rule.stamp_sell,
        "slippage": rule.slippage,
    }
    if overrides:
        for key in out:
            if key in overrides and overrides[key] is not None:
                out[key] = float(overrides[key])
    return out


def trade_cost(market: str, notional: float, side: str, overrides: dict | None = None) -> float:
    """佣金（含最低额）+ 印花税。滑点体现在成交价，不在这里重复扣。"""
    params = cost_params(market, overrides)
    if notional < 0:
        raise ValueError("notional must be >= 0")
    commission = max(params["min_commission"], notional * params["commission"])
    stamp_rate = params["stamp_buy"] if side == "buy" else params["stamp_sell"]
    return round(commission + notional * stamp_rate, 2)
