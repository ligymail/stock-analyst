"""筛选、契约排序、回测、模拟盘。信号在收盘产生，成交在下一交易日开盘。"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from backend.indicators import cross_down, cross_up, macd, rsi, sma, volume_ratio
from backend.markets import MARKETS, cost_params, limit_pct, trade_cost
from backend.universe import BarSeries, Symbol


@dataclass
class Frame:
    """某一复权口径上的指标。样本不足的位置是 None，不是 0。"""

    dates: list[str]
    open: list[float]
    high: list[float]
    low: list[float]
    close: list[float]
    volume: list[float]
    ma: dict[int, list[float | None]]
    rsi: dict[int, list[float | None]]
    dif: list[float | None]
    dea: list[float | None]
    hist: list[float | None]
    vr: list[float | None]
    by_date: dict[str, int]
    raw_close: list[float] = field(default_factory=list)


def make_frame(series: BarSeries, mode: str, ma_windows: tuple[int, ...] = (3, 4, 5, 6, 7, 8, 10, 12, 14, 16, 20, 60), rsi_windows: tuple[int, ...] = (6, 12, 14, 24)) -> Frame:
    opens, highs, lows, closes = series.adjusted(mode)
    dif, dea, hist = macd(closes)
    return Frame(
        dates=series.dates,
        open=opens,
        high=highs,
        low=lows,
        close=closes,
        volume=series.volume,
        ma={w: sma(closes, w) for w in ma_windows},
        rsi={w: rsi(closes, w) for w in rsi_windows},
        dif=dif,
        dea=dea,
        hist=hist,
        vr=volume_ratio(series.volume, 5),
        by_date={d: i for i, d in enumerate(series.dates)},
        raw_close=list(series.raw_close),
    )


@dataclass
class Hit:
    key: str
    text: str
    kind: str  # p 看多 / g 看空 / b 中性 / t 其他


def evaluate(frame: Frame, i: int, conditions: list[dict], sentiment: float | None) -> list[Hit] | None:
    """全部条件成立才返回命中明细；任一不可计算（样本不足、舆情为空）则不成立。"""
    hits: list[Hit] = []
    for cond in conditions:
        hit = _one(frame, i, cond, sentiment)
        if hit is None:
            return None
        hits.append(hit)
    return hits


def _one(frame: Frame, i: int, cond: dict, sentiment: float | None) -> Hit | None:
    kind = cond["id"]
    if kind == "rsi":
        value = frame.rsi[cond["n"]][i]
        if value is None:
            return None
        threshold = float(cond["value"])
        if cond["op"] == "<" and value < threshold:
            return Hit("rsi", f"RSI({cond['n']}) {value:.1f} < {threshold:g}", "p")
        return None
    if kind == "cross":
        fast, slow = frame.ma[cond["fast"]], frame.ma[cond["slow"]]
        if cond.get("op", "up") == "up" and cross_up(fast, slow, i):
            return Hit("cross", f"MA{cond['fast']} 上穿 MA{cond['slow']}", "p")
        if cond.get("op") == "down" and cross_down(fast, slow, i):
            return Hit("cross", f"MA{cond['fast']} 下穿 MA{cond['slow']}", "g")
        return None
    if kind == "vr":
        value = frame.vr[i]
        if value is None:
            return None
        threshold = float(cond["value"])
        if cond["op"] == ">" and value > threshold:
            return Hit("vr", f"量比 {value:.1f}× > {threshold:g}", "b")
        return None
    if kind == "above_ma":
        average = frame.ma[cond["n"]][i]
        if average is None:
            return None
        if frame.close[i] > average:
            return Hit("above", f"收盘 {frame.close[i]:.2f} > MA{cond['n']}", "p")
        return None
    if kind == "macd_cross":
        if cross_up(frame.dif, frame.dea, i):
            return Hit("macd", "MACD 金叉", "p")
        return None
    if kind == "ma_up":
        series = frame.ma[cond["n"]]
        if i < 1 or series[i] is None or series[i - 1] is None:
            return None
        if series[i] > series[i - 1]:
            return Hit("maup", f"MA{cond['n']} 上行", "p")
        return None
    if kind == "sentiment":
        if sentiment is None:
            return None
        threshold = float(cond["value"])
        if cond["op"] == ">" and sentiment > threshold:
            return Hit("sent", f"情绪分 {sentiment:.0f} > {threshold:g}", "b")
        return None
    raise ValueError(f"unknown condition {kind}")


def rank_candidates(candidates: list[dict], limit: int = 12) -> list[dict]:
    """AI 契约的本地实现：只在候选集里排序，理由必须引用候选证据，不新增数字事实。"""
    allowed = {item["code"] for item in candidates}
    scored = []
    for item in candidates:
        if item["code"] not in allowed:
            continue
        hits = item.get("hits") or []
        if not hits:
            continue
        score = 0.0
        for hit in hits:
            score += 1.0 if hit["kind"] == "p" else 0.4
        sentiment = item.get("sentiment")
        if isinstance(sentiment, (int, float)):
            score += max(-0.3, min(0.3, sentiment / 200))
        scored.append((score, item))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["code"]))
    picked = []
    for score, item in scored[:limit]:
        if item["code"] not in allowed:
            continue
        evidence = [hit["text"] for hit in item["hits"]]
        if item.get("market") == "A" and item.get("sentiment") is not None:
            tail = f"情绪分 {item['sentiment']:.0f}，仅作排序权重，不另造事实。"
        elif item.get("market") != "A":
            tail = "该市场舆情未接入，结论只使用行情与指标。"
        else:
            tail = "暂无舆情，情绪分不作 0。"
        picked.append(
            {
                "code": item["code"],
                "reason": "本地契约排序：命中 " + "；".join(evidence) + "。" + tail,
                "evidence": evidence,
                "confidence": round(min(0.92, 0.45 + score / 8), 2),
                "score": round(score, 3),
            }
        )
    return picked


@dataclass
class Position:
    code: str
    shares: int
    cost: float
    entry_i: int
    entry_px: float


@dataclass
class Broker:
    cash: float
    positions: dict[str, Position] = field(default_factory=dict)
    trades: list[dict] = field(default_factory=list)
    rejects: list[dict] = field(default_factory=list)
    equity: list[float] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    loss_streak: int = 0
    freeze_until: int = -1


def _sellable(market: str, entry_i: int, i: int) -> bool:
    wait = 2 if market == "HK" else 1
    return i - entry_i >= wait


def _lot_shares(target_cash: float, price: float, lot: int) -> int:
    if price <= 0 or lot <= 0:
        return 0
    return int(target_cash / price / lot) * lot


def _rank_signal_candidates(candidates: list[tuple], mode: str) -> list[tuple]:
    """候选排序。rsi_asc 用于 quant 规则层在无 LGB 权重时的近似 Top-N。"""
    if mode in ("none", "", None):
        return sorted(candidates, key=lambda item: item[0][0].text)

    def rsi_key(item: tuple) -> tuple:
        _hits, code, frame, loc, _symbol = item
        value = frame.rsi.get(6, [None] * (loc + 1))[loc]
        if value is None:
            value = frame.rsi.get(14, [None] * (loc + 1))[loc]
        score = 999.0 if value is None else float(value)
        return (score, code)

    ordered = sorted(candidates, key=rsi_key)
    if mode == "rsi_desc":
        ordered.reverse()
    return ordered


def run_backtest(
    frames: dict[str, Frame],
    symbols: dict[str, Symbol],
    strategy: dict,
    dates: list[str],
) -> dict:
    market = strategy["market"]
    rule = MARKETS[market]
    broker = Broker(cash=float(strategy["initial"]))
    pending: list[dict] = []
    index = {code: {d: i for i, d in enumerate(frame.dates)} for code, frame in frames.items()}

    def at(code: str, dt: str) -> int | None:
        return index[code].get(dt)

    for i, dt in enumerate(dates):
        _fill_pending(broker, pending, frames, symbols, strategy, dates, i)
        pending = []
        _resting_exits(broker, frames, symbols, strategy, dates, i)
        broker.equity.append(_mark(broker, frames, dates, i))
        if i < len(dates) - 1:
            pending = _signals(broker, frames, symbols, strategy, dates, i)
    stats = _stats(broker, frames, symbols, strategy, dates)
    stats["broker_trades"] = broker.trades
    stats["broker_rejects"] = broker.rejects
    stats["logs"] = broker.logs[-12:]
    stats["equity_raw"] = broker.equity
    return stats


def _mark(broker: Broker, frames: dict[str, Frame], dates: list[str], i: int) -> float:
    total = broker.cash
    dt = dates[i]
    for code, pos in broker.positions.items():
        loc = _loc(frames[code], dt)
        if loc is None:
            continue
        total += pos.shares * frames[code].close[loc]
    return total


def _loc(frame: Frame, dt: str) -> int | None:
    return frame.by_date.get(dt)


def _fill_pending(broker, pending, frames, symbols, strategy, dates, i):
    market = strategy["market"]
    rule = MARKETS[market]
    dt = dates[i]
    for order in pending:
        code = order["code"]
        frame = frames[code]
        loc = _loc(frame, dt)
        symbol = symbols[code]
        if loc is None:
            broker.rejects.append(_reject(dt, symbol, order.get("est_px"), "停牌或无行情，跳过"))
            continue
        if frame.volume[loc] <= 0:
            broker.rejects.append(_reject(dt, symbol, frame.open[loc], "停牌，跳过"))
            continue
        opened = frame.open[loc]
        prev_loc = loc - 1
        prev_close = frame.close[prev_loc] if prev_loc >= 0 else opened
        limit = limit_pct(market, code)
        if order["side"] == "buy" and limit > 0 and prev_close > 0:
            one_word = opened >= prev_close * (1 + limit) * 0.998 and (frame.high[loc] - frame.low[loc]) <= prev_close * 0.002
            if one_word:
                broker.rejects.append(_reject(dt, symbol, opened, "一字涨停，无法买入"))
                continue
        if order["side"] == "sell" and limit > 0 and prev_close > 0:
            one_word_dn = opened <= prev_close * (1 - limit) * 1.002 and (frame.high[loc] - frame.low[loc]) <= prev_close * 0.002
            if one_word_dn:
                broker.rejects.append(_reject(dt, symbol, opened, "一字跌停，无法卖出"))
                continue
        costs = cost_params(market, strategy)
        slip = costs["slippage"]
        if order["side"] == "buy":
            px = opened * (1 + slip)
            cap = int(frame.volume[loc] * strategy.get("volume_cap", 0.10))
            shares = min(order["shares"], cap)
            shares = (shares // symbol.lot) * symbol.lot
            if shares < symbol.lot:
                broker.rejects.append(_reject(dt, symbol, px, "成交量不足（上限 10%）"))
                continue
            notional = round(px * shares, 2)
            fee = trade_cost(market, notional, "buy", costs)
            if broker.cash < notional + fee:
                broker.rejects.append(_reject(dt, symbol, px, "资金不足"))
                continue
            broker.cash = round(broker.cash - notional - fee, 2)
            held = broker.positions.get(code)
            if held:
                held.shares += shares
                held.cost += notional + fee
            else:
                broker.positions[code] = Position(code, shares, notional + fee, i, px)
            trade = _trade(dt, symbol, "买入", px, shares, notional, strategy["version"])
            trade["fee"] = fee
            broker.trades.append(trade)
        else:
            held = broker.positions.get(code)
            if not held or held.shares <= 0:
                continue
            px = opened * (1 - slip)
            shares = min(order["shares"], held.shares)
            shares = (shares // symbol.lot) * symbol.lot
            if shares < symbol.lot:
                continue
            notional = round(px * shares, 2)
            fee = trade_cost(market, notional, "sell", costs)
            basis = held.cost * (shares / held.shares)
            profit = notional - fee - basis
            broker.cash = round(broker.cash + notional - fee, 2)
            held.shares -= shares
            held.cost -= basis
            if held.shares <= 0:
                del broker.positions[code]
            if profit < 0:
                broker.loss_streak += 1
            else:
                broker.loss_streak = 0
            need, freeze = strategy.get("loss_freeze", (3, 10))
            if broker.loss_streak >= need:
                broker.freeze_until = i + freeze
                broker.loss_streak = 0
                broker.logs.append(f"{dt} 连亏 {need} 次，冻结开仓 {freeze} 个交易日")
            trade = _trade(dt, symbol, "卖出", px, shares, notional, strategy["version"])
            trade["fee"] = fee
            broker.trades.append(trade)


def _resting_exits(broker, frames, symbols, strategy, dates, i):
    market = strategy["market"]
    rule = MARKETS[market]
    dt = dates[i]
    for code, pos in list(broker.positions.items()):
        if not _sellable(market, pos.entry_i, i):
            continue
        frame = frames[code]
        loc = _loc(frame, dt)
        if loc is None or frame.volume[loc] <= 0:
            continue
        stop = float(strategy.get("stop") or 0)
        take = float(strategy.get("take") or 0)
        opened, high, low = frame.open[loc], frame.high[loc], frame.low[loc]
        exit_px = None
        reason = ""
        if stop > 0:
            stop_px = pos.entry_px * (1 - stop)
            if opened <= stop_px:
                exit_px, reason = opened, "止损"
            elif low <= stop_px:
                exit_px, reason = stop_px, "止损"
        if exit_px is None and take > 0:
            take_px = pos.entry_px * (1 + take)
            if opened >= take_px:
                exit_px, reason = opened, "止盈"
            elif high >= take_px:
                exit_px, reason = take_px, "止盈"
        if exit_px is None:
            continue
        symbol = symbols[code]
        costs = cost_params(market, strategy)
        px = exit_px * (1 - costs["slippage"])
        shares = pos.shares
        notional = round(px * shares, 2)
        fee = trade_cost(market, notional, "sell", costs)
        profit = notional - fee - pos.cost
        broker.cash = round(broker.cash + notional - fee, 2)
        if profit < 0:
            broker.loss_streak += 1
        else:
            broker.loss_streak = 0
        need, freeze = strategy.get("loss_freeze", (3, 10))
        if broker.loss_streak >= need:
            broker.freeze_until = i + freeze
            broker.loss_streak = 0
        del broker.positions[code]
        trade = _trade(dt, symbol, "卖出", px, shares, notional, strategy["version"])
        trade["fee"] = fee
        trade["reason"] = reason
        broker.trades.append(trade)


def _signals(broker, frames, symbols, strategy, dates, i) -> list[dict]:
    dt = dates[i]
    nxt = dates[i + 1]
    orders: list[dict] = []
    market = strategy["market"]
    # 出场：到期；可选均线死叉（quant 持有到期模型关闭死叉）
    allow_cross_exit = bool(strategy.get("exit_cross", True))
    for code, pos in broker.positions.items():
        if not _sellable(market, pos.entry_i, i + 1):
            continue
        frame = frames[code]
        loc = _loc(frame, dt)
        if loc is None:
            continue
        reason = None
        if i - pos.entry_i >= strategy["hold"]:
            reason = "到期"
        elif allow_cross_exit and cross_down(frame.ma[5], frame.ma[10], loc):
            reason = "死叉"
        if reason:
            orders.append({"code": code, "side": "sell", "shares": pos.shares, "reason": reason, "est_px": frame.close[loc]})
    frozen = i <= broker.freeze_until
    candidates = []
    price_min = strategy.get("price_min")
    price_max = strategy.get("price_max")
    for code, frame in frames.items():
        symbol = symbols[code]
        if symbol.st or symbol.market != market:
            continue
        if code in broker.positions:
            continue
        loc = _loc(frame, dt)
        if loc is None or loc < 60:
            continue
        px_check = frame.raw_close[loc] if frame.raw_close else frame.close[loc]
        if price_min is not None and px_check < float(price_min):
            continue
        if price_max is not None and px_check > float(price_max):
            continue
        hits = evaluate(frame, loc, strategy["entry"], symbol.sentiment)
        if not hits:
            continue
        candidates.append((hits, code, frame, loc, symbol))
    candidates = _rank_signal_candidates(candidates, strategy.get("rank") or "none")
    slots = 0 if frozen else strategy["max_names"] - len(broker.positions)
    block = "连亏冻结，跳过开仓" if frozen else "超出持仓上限"
    equity = broker.equity[-1] if broker.equity else strategy["initial"]
    for hits, code, frame, loc, symbol in candidates:
        if slots <= 0:
            broker.rejects.append(_reject(nxt, symbol, frame.close[loc], block))
            continue
        px = frame.close[loc] * (1 + cost_params(market, strategy)["slippage"])
        shares = _lot_shares(equity * strategy["max_weight"], px, symbol.lot)
        if shares < symbol.lot:
            broker.rejects.append(_reject(nxt, symbol, px, "资金不足"))
            continue
        orders.append({"code": code, "side": "buy", "shares": shares, "reason": "入场", "est_px": px})
        slots -= 1
    return orders


def _trade(dt, symbol: Symbol, side, price, shares, notional, version) -> dict:
    return {
        "d": dt,
        "c": symbol.code,
        "n": symbol.name,
        "m": symbol.market,
        "dir": side,
        "p": price,
        "q": shares,
        "amt": notional,
        "ver": version,
    }


def _reject(dt, symbol: Symbol, price, reason: str) -> dict:
    return {"d": dt, "c": symbol.code, "n": symbol.name, "p": price or 0, "r": reason}


def _stats(broker: Broker, frames, symbols, strategy, dates) -> dict:
    equity = broker.equity or [strategy["initial"]]
    initial = float(strategy["initial"])
    rets = []
    for prev, cur in zip(equity, equity[1:]):
        rets.append(cur / prev - 1 if prev else 0.0)
    bench = _benchmark(frames, symbols, strategy["market"], dates, initial)
    bench_rets = [bench[i] / bench[i - 1] - 1 for i in range(1, len(bench))]
    mdd, mdd_len, recover, mdd_count = _drawdown(equity)
    cum = equity[-1] / initial - 1
    days = max(1, _calendar_days(dates))
    ann = (1 + cum) ** (365 / days) - 1 if cum > -1 else -1
    vol = _stdev(rets) * math.sqrt(252) if len(rets) > 2 else 0.0
    down = [r for r in rets if r < 0]
    down_vol = _stdev(down) * math.sqrt(252) if len(down) > 2 else 0.0
    rf = 0.025
    excess = [r - rf / 252 for r in rets]
    sharpe = (sum(excess) / len(excess)) / _stdev(excess) * math.sqrt(252) if excess and _stdev(excess) > 1e-12 else 0.0
    down_std = _stdev(down)
    sortino = (sum(excess) / len(excess)) / down_std * math.sqrt(252) if excess and down_std > 1e-12 else 0.0
    calmar = ann / abs(mdd) if mdd < -1e-9 else 0.0
    alpha, beta = _alpha_beta(rets, bench_rets, rf)
    bcum = bench[-1] / initial - 1 if bench else 0
    bann = (1 + bcum) ** (365 / days) - 1 if bcum > -1 else -1
    trades = broker.trades
    round_trips = _round_trips(trades)
    wins = [t for t in round_trips if t > 0]
    losses = [t for t in round_trips if t < 0]
    win_rate = len(wins) / len(round_trips) if round_trips else 0
    avg_win = sum(wins) / len(wins) if wins else 0
    avg_loss = abs(sum(losses) / len(losses)) if losses else 0
    pl = avg_win / avg_loss if avg_loss else 0
    return {
        "initial": initial,
        "final": equity[-1],
        "cum": cum,
        "ann": ann,
        "bench_cum": bcum,
        "bench_ann": bann,
        "excess": ann - bann,
        "mdd": mdd,
        "mdd_len": mdd_len,
        "recover": recover,
        "mdd_count": mdd_count,
        "vol": vol,
        "down_vol": down_vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "calmar": calmar,
        "alpha": alpha,
        "beta": beta,
        "ir": ((ann - bann) / vol) if vol > 1e-9 else 0,
        "win_rate": win_rate,
        "pl": pl,
        "n_trades": len(round_trips),
        "n_orders": len(trades),
        "equity": [v / initial * 100 for v in equity],
        "bench": [v / initial * 100 for v in bench],
        "dates": dates[: len(equity)],
        "rets": rets,
    }


def _benchmark(frames, symbols, market, dates, initial) -> list[float]:
    codes = [c for c, s in symbols.items() if s.market == market and not s.st and c in frames]
    value = float(initial)
    out = []
    prev: dict[str, float] = {}
    for dt in dates:
        rets = []
        nxt = {}
        for code in codes:
            loc = _loc(frames[code], dt)
            if loc is None or loc == 0:
                continue
            before = frames[code].close[loc - 1]
            now = frames[code].close[loc]
            if before > 0:
                rets.append(now / before - 1)
            nxt[code] = now
        if prev and rets:
            value *= 1 + sum(rets) / len(rets)
        prev = nxt
        out.append(value)
    return out


def _drawdown(equity: list[float]) -> tuple[float, int, int, int]:
    peak = equity[0]
    peak_i = 0
    max_dd = 0.0
    max_len = 0
    cur_len = 0
    recover = 0
    count = 0
    in_dd = False
    trough_i = 0
    best_recover = 0
    for i, value in enumerate(equity):
        if value >= peak:
            if in_dd:
                count += 1
                best_recover = max(best_recover, i - trough_i)
                in_dd = False
            peak = value
            peak_i = i
            cur_len = 0
        else:
            dd = value / peak - 1
            cur_len = i - peak_i
            if dd < max_dd:
                max_dd = dd
                max_len = cur_len
                trough_i = i
            in_dd = True
    if in_dd:
        count += 1
        recover = len(equity) - 1 - trough_i
    else:
        recover = best_recover
    return max_dd, max_len, recover, count


def _stdev(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
    return math.sqrt(var)


def _alpha_beta(rets, bench, rf) -> tuple[float, float]:
    n = min(len(rets), len(bench))
    if n < 5:
        return 0.0, 0.0
    r = rets[:n]
    b = bench[:n]
    mb = sum(b) / n
    mr = sum(r) / n
    var_b = sum((x - mb) ** 2 for x in b)
    if var_b <= 1e-18:
        return 0.0, 0.0
    cov = sum((r[i] - mr) * (b[i] - mb) for i in range(n))
    beta = cov / var_b
    alpha_daily = mr - (rf / 252 + beta * (mb - rf / 252))
    return alpha_daily * 252, beta


def _calendar_days(dates: list[str]) -> int:
    if len(dates) < 2:
        return 1
    from datetime import date

    a = date.fromisoformat(dates[0])
    b = date.fromisoformat(dates[-1])
    return max(1, (b - a).days)


def _round_trips(trades: list[dict]) -> list[float]:
    """按代码把买入成本（含费用）与随后卖出配对。"""
    book: dict[str, list[float]] = {}
    pnl = []
    for trade in trades:
        code = trade["c"]
        book.setdefault(code, [])
        fee = float(trade.get("fee") or 0)
        if trade["dir"] == "买入":
            book[code].append(trade["amt"] + fee)
        else:
            basis = book[code].pop(0) if book[code] else trade["amt"]
            pnl.append(trade["amt"] - fee - basis)
    return pnl


def screen_market(frames: dict[str, Frame], symbols: dict[str, Symbol], conditions: list[dict], as_of: str) -> list[dict]:
    rows = []
    for code, frame in frames.items():
        symbol = symbols[code]
        if symbol.st:
            continue
        if as_of not in frame.dates:
            continue
        i = frame.dates.index(as_of)
        if i < 60:
            continue
        hits = evaluate(frame, i, conditions, symbol.sentiment)
        if not hits:
            continue
        prev = frame.close[i - 1]
        chg = (frame.close[i] / prev - 1) * 100 if prev else 0
        rows.append(
            {
                "code": code,
                "name": symbol.name,
                "market": symbol.market,
                "industry": symbol.industry,
                "close": frame.close[i],
                "chg": chg,
                "hits": hits,
                "sentiment": symbol.sentiment,
                "group": symbol.group,
                "note": symbol.note,
                "date": as_of,
            }
        )
    return rows


def monthly_returns(dates: list[str], equity: list[float]) -> list[tuple[str, list[float | None]]]:
    """equity 与 dates 等长，值为资金曲线。返回每年 12 个月的收益率（百分数）。"""
    buckets: dict[tuple[int, int], list[float]] = {}
    for dt, value in zip(dates, equity):
        year, month = int(dt[:4]), int(dt[5:7])
        buckets.setdefault((year, month), []).append(value)
    if not buckets:
        return []
    years = range(min(y for y, _ in buckets), max(y for y, _ in buckets) + 1)
    out = []
    for year in years:
        row: list[float | None] = []
        for month in range(1, 13):
            values = buckets.get((year, month))
            if not values or len(values) < 2:
                row.append(None)
            else:
                row.append((values[-1] / values[0] - 1) * 100)
        out.append((str(year), row))
    return out


def walk_forward(frames, symbols, strategy, dates, parts: int = 4) -> list[dict]:
    if len(dates) < parts * 40:
        return []
    size = len(dates) // parts
    rows = []
    for k in range(parts):
        chunk = dates[k * size : (k + 1) * size if k < parts - 1 else len(dates)]
        if len(chunk) < 30:
            continue
        stat = run_backtest(frames, symbols, strategy, chunk)
        tag = "通过" if stat["sharpe"] >= 0.8 and stat["ann"] > 0 else ("衰减" if stat["ann"] > 0 else "失效")
        rows.append(
            {
                "label": f"第 {k + 1} 段 {chunk[0][:7]}",
                "ann": stat["ann"],
                "sharpe": stat["sharpe"],
                "tag": tag,
            }
        )
    return rows


def sensitivity(frames, symbols, strategy, dates) -> dict:
    """快均线 × RSI 阈值的 Sharpe。只在调用时跑，结果缓存。"""
    fasts = [3, 4, 5, 6, 7, 8]
    thresholds = [25, 30, 35, 40, 45, 50]
    # 为了可完成，敏感性用截断后的近 360 个交易日。
    use_dates = dates[-360:] if len(dates) > 360 else dates
    grid = []
    for fast in fasts:
        row = []
        slow = fast * 2
        for threshold in thresholds:
            entry = []
            for cond in strategy["entry"]:
                cond = dict(cond)
                if cond["id"] == "cross":
                    cond["fast"] = fast
                    cond["slow"] = slow if slow in frames[next(iter(frames))].ma else 10
                if cond["id"] == "rsi":
                    cond["value"] = threshold
                entry.append(cond)
            alt = dict(strategy)
            alt["entry"] = entry
            stat = run_backtest(frames, symbols, alt, use_dates)
            row.append(round(stat["sharpe"], 2))
        grid.append(row)
    flat = [v for row in grid for v in row]
    peak = max(flat) if flat else 0
    median = sorted(flat)[len(flat) // 2] if flat else 0
    return {"fasts": fasts, "thresholds": thresholds, "grid": grid, "plateau": peak - median < 0.8}


def monte_carlo(rets: list[float], paths: int = 400) -> dict:
    if len(rets) < 10:
        return {"paths": 0, "positive": 0, "worst": 0, "best": 0}
    rng = random.Random(7)
    endings = []
    for _ in range(paths):
        equity = 1.0
        for _day in range(len(rets)):
            equity *= 1 + rng.choice(rets)
        endings.append(equity - 1)
    endings.sort()
    positive = sum(1 for v in endings if v > 0) / len(endings)
    return {"paths": paths, "positive": positive, "worst": endings[0], "best": endings[-1]}
