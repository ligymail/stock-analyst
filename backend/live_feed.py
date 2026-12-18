"""公开行情源：腾讯前复权/不复权日线，场外基金用东财净值。含当日盘中最新一根。"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from backend.tushare_client import is_exchange_fund
from backend.universe import SYMBOLS, BarSeries, Symbol

TENCENT = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
FUND_JS = "https://fund.eastmoney.com/pingzhongdata/{code}.js"
TIMEOUT = 12.0
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; stock-analyst/1.0)"}
LOOKBACK = 320

US_TICKER = {
    "AAPL": "usAAPL.OQ",
    "NVDA": "usNVDA.OQ",
    "MSFT": "usMSFT.OQ",
    "TSLA": "usTSLA.OQ",
    "AMZN": "usAMZN.OQ",
    "SPCX": "usSPCX.OQ",
    "BRK.B": "usBRK.B.N",
}


def tencent_code(symbol: Symbol) -> str | None:
    code = symbol.code
    if symbol.market == "A":
        return f"sh{code}" if code.startswith(("6", "9")) else f"sz{code}"
    if symbol.market == "HK":
        return f"hk{code.zfill(5)}"
    if symbol.market == "US":
        return US_TICKER.get(code)
    if symbol.market == "F" and is_exchange_fund(code):
        return f"sh{code}" if code.startswith(("51", "56", "58")) else f"sz{code}"
    return None


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_tencent_bars(rows: list) -> dict[str, tuple[float, float, float, float, float]]:
    out: dict[str, tuple[float, float, float, float, float]] = {}
    for row in rows or []:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        day = str(row[0])[:10]
        opened, close, high, low, vol = (_num(row[1]), _num(row[2]), _num(row[3]), _num(row[4]), _num(row[5]))
        if None in (opened, close, high, low):
            continue
        out[day] = (opened, high, low, close, vol or 0.0)
    return out


def _tencent_rows(payload: dict, key: str) -> list:
    node = ((payload.get("data") or {}).get(key)) or {}
    return node.get("qfqday") or node.get("hfqday") or node.get("day") or []


def _volume_shares(symbol: Symbol, volume: float) -> float:
    # 腾讯 A 股 / 场内基金成交量单位是手。
    if symbol.market == "A" or (symbol.market == "F" and is_exchange_fund(symbol.code)):
        return volume * 100.0
    return volume


def load_tencent(symbol: Symbol, client: httpx.Client) -> BarSeries | None:
    key = tencent_code(symbol)
    if not key:
        return None
    qfq_resp = client.get(TENCENT, params={"param": f"{key},day,,,{LOOKBACK},qfq"})
    qfq_resp.raise_for_status()
    qfq_map = _parse_tencent_bars(_tencent_rows(qfq_resp.json(), key))
    raw_resp = client.get(TENCENT, params={"param": f"{key},day,,,{LOOKBACK},"})
    raw_resp.raise_for_status()
    raw_map = _parse_tencent_bars(_tencent_rows(raw_resp.json(), key))
    dates = sorted(set(qfq_map) | set(raw_map))
    if len(dates) < 30:
        return None
    opens, highs, lows, closes, vols, amounts, adjs = [], [], [], [], [], [], []
    q_opens, q_highs, q_lows, q_closes = [], [], [], []
    kept: list[str] = []
    for day in dates:
        raw = raw_map.get(day) or qfq_map.get(day)
        qfq = qfq_map.get(day) or raw
        if raw is None or qfq is None:
            continue
        raw_o, raw_h, raw_l, raw_c, raw_v = raw
        qfq_o, qfq_h, qfq_l, qfq_c, _qfq_v = qfq
        if raw_c <= 0:
            continue
        kept.append(day)
        opens.append(raw_o)
        highs.append(raw_h)
        lows.append(raw_l)
        closes.append(raw_c)
        q_opens.append(qfq_o)
        q_highs.append(qfq_h)
        q_lows.append(qfq_l)
        q_closes.append(qfq_c)
        shares = _volume_shares(symbol, raw_v)
        vols.append(shares)
        amounts.append(raw_c * shares)
        adjs.append(qfq_c / raw_c)
    if len(kept) < 30:
        return None
    return BarSeries(
        symbol=symbol,
        dates=kept,
        raw_open=opens,
        raw_high=highs,
        raw_low=lows,
        raw_close=closes,
        adj=adjs,
        volume=vols,
        amount=amounts,
        qfq_open=q_opens,
        qfq_high=q_highs,
        qfq_low=q_lows,
        qfq_close=q_closes,
    )


def _parse_fund_trend(text: str) -> list[dict]:
    marker = "Data_netWorthTrend"
    at = text.find(marker)
    if at < 0:
        return []
    eq = text.find("=", at)
    if eq < 0:
        return []
    blob = text[eq + 1 :].lstrip()
    try:
        data, _ = json.JSONDecoder().raw_decode(blob)
    except json.JSONDecodeError:
        match = re.search(r"Data_netWorthTrend\s*=\s*(\[.*?\]);", text, re.S)
        if not match:
            return []
        data = json.loads(match.group(1))
    return data if isinstance(data, list) else []


def load_fund_nav(symbol: Symbol, client: httpx.Client) -> BarSeries | None:
    response = client.get(
        FUND_JS.format(code=symbol.code),
        headers={**HEADERS, "Referer": f"https://fund.eastmoney.com/{symbol.code}.html"},
    )
    response.raise_for_status()
    rows = _parse_fund_trend(response.text)
    dates, opens, highs, lows, closes, vols, amounts, adjs = [], [], [], [], [], [], [], []
    for row in rows:
        if not isinstance(row, dict):
            continue
        nav = _num(row.get("y"))
        stamp = row.get("x")
        if nav is None or nav <= 0 or stamp is None:
            continue
        try:
            day = datetime.fromtimestamp(int(stamp) / 1000, tz=ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OSError):
            continue
        dates.append(day)
        opens.append(nav)
        highs.append(nav)
        lows.append(nav)
        closes.append(nav)
        vols.append(0.0)
        amounts.append(0.0)
        adjs.append(1.0)
    if len(dates) < 30:
        return None
    # 东财序列可能含重复日，按日期去重留最后一条。
    uniq: dict[str, int] = {d: i for i, d in enumerate(dates)}
    order = sorted(uniq)
    idx = [uniq[d] for d in order]
    return BarSeries(
        symbol=symbol,
        dates=order,
        raw_open=[opens[i] for i in idx],
        raw_high=[highs[i] for i in idx],
        raw_low=[lows[i] for i in idx],
        raw_close=[closes[i] for i in idx],
        adj=[adjs[i] for i in idx],
        volume=[vols[i] for i in idx],
        amount=[amounts[i] for i in idx],
    )


def _load_one(symbol: Symbol) -> tuple[str, BarSeries | None, str | None]:
    try:
        with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
            if symbol.market == "F" and not is_exchange_fund(symbol.code):
                series = load_fund_nav(symbol, client)
            else:
                series = load_tencent(symbol, client)
        if series is None:
            return symbol.code, None, f"{symbol.code} 真实行情不足"
        return symbol.code, series, None
    except Exception as exc:  # noqa: BLE001
        return symbol.code, None, f"{symbol.code}: {exc}"


def load_live_universe(symbols: tuple[Symbol, ...] | None = None) -> tuple[dict[str, BarSeries], list[str]]:
    pool = symbols or SYMBOLS
    out: dict[str, BarSeries] = {}
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=8) as pool_exec:
        futs = [pool_exec.submit(_load_one, symbol) for symbol in pool]
        for fut in as_completed(futs):
            code, series, err = fut.result()
            if series is not None:
                out[code] = series
            elif err:
                errors.append(err)
    return out, errors
