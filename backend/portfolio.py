"""个人实盘持仓账本：买卖登记、FIFO 成本、盯市与权益曲线。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Callable

FxRate = Callable[[str, str | None], float | None]


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _s(value: Any, limit: int = 40) -> str:
    return str(value or "").strip()[:limit]


def normalize_fill(raw: dict, *, fill_id: str | None = None) -> dict:
    side = _s(raw.get("side"), 8).lower()
    if side not in ("buy", "sell"):
        raise ValueError("方向只能是买入或卖出")
    code = _s(raw.get("code"), 12).upper()
    if not code:
        raise ValueError("缺少代码")
    trade_date = _s(raw.get("date"), 10)
    try:
        parsed = date.fromisoformat(trade_date)
    except ValueError as exc:
        raise ValueError("日期格式应为 YYYY-MM-DD") from exc
    today = date.today()
    if parsed > today:
        raise ValueError("成交日期不能晚于今天")
    price = _f(raw.get("price"))
    qty = _f(raw.get("qty"))
    fee = _f(raw.get("fee"))
    if price <= 0:
        raise ValueError("价格必须大于 0")
    if qty <= 0:
        raise ValueError("数量必须大于 0")
    if fee < 0:
        raise ValueError("手续费不能为负")
    market = _s(raw.get("market"), 4).upper() or "A"
    name = _s(raw.get("name"), 40) or code
    note = _s(raw.get("note"), 80)
    return {
        "id": fill_id or _s(raw.get("id"), 24) or f"f{trade_date.replace('-', '')}{code}",
        "side": side,
        "code": code,
        "name": name,
        "market": market,
        "date": trade_date,
        "price": round(price, 6),
        "qty": round(qty, 6),
        "fee": round(fee, 4),
        "note": note,
    }


@dataclass
class _Lot:
    qty: float
    cost: float  # 含手续费摊入的原币总成本
    cost_cny: float  # 按买入日汇率折成的人民币成本
    date: str


def _fx_rate(fx_of: FxRate | None, market: str, day: str | None) -> float:
    if fx_of is None:
        return 1.0
    value = fx_of(market, day)
    if value is None or value <= 0:
        raise ValueError("汇率暂不可用")
    return float(value)


def _fifo_apply(
    fills: list[dict],
    fx_of: FxRate | None = None,
) -> tuple[dict[str, list[_Lot]], float, float, dict[str, dict]]:
    """返回 open_lots、cash、realized_pnl、meta(code→name/market)。

    价格和手续费保持成交市场的原币。传入 fx_of 时，现金和已实现盈亏折成人民币。
    """
    lots: dict[str, list[_Lot]] = {}
    meta: dict[str, dict] = {}
    cash = 0.0
    realized = 0.0
    ordered = sorted(fills, key=lambda row: (row["date"], 0 if row["side"] == "buy" else 1, row["id"]))
    for fill in ordered:
        code = fill["code"]
        market = fill["market"]
        meta[code] = {"name": fill["name"], "market": market}
        qty = float(fill["qty"])
        price = float(fill["price"])
        fee = float(fill["fee"])
        rate = _fx_rate(fx_of, market, fill["date"])
        if fill["side"] == "buy":
            native = price * qty + fee
            cash -= native * rate
            lots.setdefault(code, []).append(
                _Lot(qty=qty, cost=native, cost_cny=native * rate, date=fill["date"])
            )
            continue
        held = sum(lot.qty for lot in lots.get(code, []))
        if qty > held + 1e-9:
            raise ValueError(f"{code} 可卖数量不足（持有 {held:g}，卖出 {qty:g}）")
        proceeds = price * qty - fee
        cash += proceeds * rate
        remain = qty
        cost_basis = 0.0
        open_lots = lots.get(code, [])
        while remain > 1e-12 and open_lots:
            lot = open_lots[0]
            take = min(lot.qty, remain)
            ratio = take / lot.qty if lot.qty else 0.0
            cost_basis += lot.cost_cny * ratio
            lot.qty -= take
            lot.cost -= lot.cost * ratio
            lot.cost_cny -= lot.cost_cny * ratio
            remain -= take
            if lot.qty <= 1e-12:
                open_lots.pop(0)
        realized += proceeds * rate - cost_basis
        if not open_lots and code in lots:
            lots.pop(code, None)
    return lots, cash, realized, meta


def positions_from_fills(
    fills: list[dict],
    *,
    marks: dict[str, float] | None = None,
    series_price: dict[str, float] | None = None,
    fx_of: FxRate | None = None,
) -> tuple[list[dict], dict]:
    lots, cash, realized, meta = _fifo_apply(fills, fx_of)
    marks = marks or {}
    series_price = series_price or {}
    positions = []
    market_value = 0.0
    cost_total = 0.0
    for code, open_lots in sorted(lots.items()):
        qty = sum(lot.qty for lot in open_lots)
        native_cost = sum(lot.cost for lot in open_lots)
        cost = sum(lot.cost_cny for lot in open_lots)
        if qty <= 1e-12:
            continue
        mark = marks.get(code)
        if mark is None:
            mark = series_price.get(code)
        if mark is None:
            # 回退到最近一笔成交价
            for fill in reversed(sorted(fills, key=lambda row: (row["date"], row["id"]))):
                if fill["code"] == code:
                    mark = float(fill["price"])
                    break
        mark = float(mark or 0.0)
        avg = native_cost / qty if qty else 0.0
        info = meta.get(code) or {"name": code, "market": "A"}
        rate = _fx_rate(fx_of, info["market"], None)
        mv_native = mark * qty
        mv = mv_native * rate
        upnl = mv - cost
        market_value += mv
        cost_total += cost
        positions.append(
            {
                "c": code,
                "n": info["name"],
                "m": info["market"],
                "cur": _currency_code(info["market"]),
                "qty": round(qty, 6),
                "avg": round(avg, 6),
                "cost": round(cost, 2),
                "cost_native": round(native_cost, 2),
                "mark": round(mark, 6),
                "mv": round(mv, 2),
                "mv_native": round(mv_native, 2),
                "fx": round(rate, 6),
                "upnl": round(upnl, 2),
                "upnl_pct": round(upnl / cost, 6) if cost else 0.0,
                "mark_src": "manual" if code in marks else ("series" if code in series_price else "last_fill"),
            }
        )
    equity = cash + market_value
    summary = {
        "cash": round(cash, 2),
        "market_value": round(market_value, 2),
        "cost": round(cost_total, 2),
        "unrealized": round(market_value - cost_total, 2),
        "realized": round(realized, 2),
        "equity": round(equity, 2),
        "pnl": round(equity, 2),  # 现金从 0 起算时，权益即累计盈亏
        "position_n": len(positions),
        "fill_n": len(fills),
    }
    return positions, summary


def _price_on(series_map: dict[str, Any], code: str, day: str) -> float | None:
    series = series_map.get(code)
    if series is None:
        return None
    dates = series.dates
    closes = series.raw_close
    if not dates:
        return None
    # 取不超过 day 的最近收盘
    lo, hi = 0, len(dates) - 1
    best = None
    while lo <= hi:
        mid = (lo + hi) // 2
        if dates[mid] <= day:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    if best is None:
        return None
    return float(closes[best])


def _currency_code(market: str) -> str:
    from backend.markets import MARKETS

    rule = MARKETS.get((market or "A").strip().upper())
    return rule.currency if rule else "CNY"


def _calendar(series_map: dict[str, Any], start: str, end: str) -> list[str]:
    calendar: list[str] = []
    for series in series_map.values():
        calendar = [d for d in series.dates if start <= d <= end]
        if calendar:
            break
    if not calendar:
        cursor = date.fromisoformat(start)
        last = date.fromisoformat(end)
        while cursor <= last:
            if cursor.weekday() < 5:
                calendar.append(cursor.isoformat())
            cursor += timedelta(days=1)
    return calendar


def day_change(
    fills: list[dict],
    *,
    series_map: dict[str, Any],
    equity_now: float,
    as_of: str | None,
    fx_of: FxRate | None = None,
) -> dict:
    """今日盈亏：当前权益减去上一交易日收盘权益。

    上一交易日按当日收盘和当日汇率盯市，不用今天的手工现价。
    现金从 0 起算，所以首个交易日的今日盈亏等于当日权益。
    """
    blank = {"day_pnl": 0.0, "day_pnl_pct": None, "day_pnl_prev": None, "day_pnl_date": as_of}
    if not fills:
        return blank
    start = min(str(row["date"]) for row in fills)
    end = as_of or max(str(row["date"]) for row in fills)
    if end < start:
        end = max(str(row["date"]) for row in fills)
    calendar = _calendar(series_map, start, end)
    if not calendar:
        return blank
    prev = calendar[-2] if len(calendar) >= 2 else None
    prev_equity = 0.0
    prev_mv = 0.0
    if prev:
        prior = equity_curve(fills, series_map=series_map, marks=None, end=prev, fx_of=fx_of)
        if prior["equity"]:
            prev_equity = float(prior["equity"][-1])
        if prior["market_value"]:
            prev_mv = float(prior["market_value"][-1])
    pnl = round(float(equity_now) - prev_equity, 2)
    # 权益是从 0 起算的累计盈亏，百分比改用昨日持仓市值，避免把一天的涨跌放大成权益涨跌幅
    base = prev_mv if prev_mv > 1e-9 else prev_equity
    pct = round(pnl / base, 6) if base > 1e-9 else None
    return {
        "day_pnl": pnl,
        "day_pnl_pct": pct,
        "day_pnl_prev": prev,
        "day_pnl_date": calendar[-1],
    }


def equity_curve(
    fills: list[dict],
    *,
    series_map: dict[str, Any],
    marks: dict[str, float] | None = None,
    end: str | None = None,
    fx_of: FxRate | None = None,
) -> dict:
    """按日重建权益：当日现金 + 持仓盯市。传入 fx_of 时折成人民币。"""
    if not fills:
        return {"dates": [], "equity": [], "market_value": [], "cash": []}
    marks = marks or {}
    ordered = sorted(fills, key=lambda row: (row["date"], 0 if row["side"] == "buy" else 1, row["id"]))
    start = ordered[0]["date"]
    end = end or ordered[-1]["date"]
    # 用样本里任意一只股票的日历更准；没有则按自然日跳周末
    calendar = _calendar(series_map, start, end)

    lots: dict[str, list[_Lot]] = {}
    markets: dict[str, str] = {}
    cash = 0.0
    fi = 0
    dates, equity, mvs, cashes = [], [], [], []
    for day in calendar:
        while fi < len(ordered) and ordered[fi]["date"] <= day:
            fill = ordered[fi]
            fi += 1
            code = fill["code"]
            market = fill["market"]
            markets[code] = market
            qty = float(fill["qty"])
            price = float(fill["price"])
            fee = float(fill["fee"])
            rate = _fx_rate(fx_of, market, fill["date"])
            if fill["side"] == "buy":
                native = price * qty + fee
                cash -= native * rate
                lots.setdefault(code, []).append(
                    _Lot(qty=qty, cost=native, cost_cny=native * rate, date=fill["date"])
                )
            else:
                cash += (price * qty - fee) * rate
                remain = qty
                open_lots = lots.get(code, [])
                while remain > 1e-12 and open_lots:
                    lot = open_lots[0]
                    take = min(lot.qty, remain)
                    ratio = take / lot.qty if lot.qty else 0.0
                    lot.qty -= take
                    lot.cost -= lot.cost * ratio
                    lot.cost_cny -= lot.cost_cny * ratio
                    remain -= take
                    if lot.qty <= 1e-12:
                        open_lots.pop(0)
                if code in lots and not lots[code]:
                    lots.pop(code, None)
        mv = 0.0
        for code, open_lots in lots.items():
            qty = sum(lot.qty for lot in open_lots)
            if qty <= 1e-12:
                continue
            px = marks.get(code)
            if px is None:
                px = _price_on(series_map, code, day)
            if px is None:
                px = open_lots[-1].cost / open_lots[-1].qty if open_lots[-1].qty else 0.0
            rate = _fx_rate(fx_of, markets.get(code, "A"), day)
            mv += float(px) * qty * rate
        dates.append(day)
        cashes.append(round(cash, 2))
        mvs.append(round(mv, 2))
        equity.append(round(cash + mv, 2))
    return {"dates": dates, "equity": equity, "market_value": mvs, "cash": cashes}


def new_fill_id(existing: list[dict], now: datetime | None = None) -> str:
    stamp = (now or datetime.now()).strftime("%Y%m%d%H%M%S")
    base = f"p{stamp}"
    if not any(row.get("id") == base for row in existing):
        return base
    n = 1
    while any(row.get("id") == f"{base}_{n}" for row in existing):
        n += 1
    return f"{base}_{n}"
