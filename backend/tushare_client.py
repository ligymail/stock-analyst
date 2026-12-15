"""Tushare Pro HTTP 客户端。有 TUSHARE_TOKEN 时优先拉日线，失败再退回本地样本。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

from backend.universe import SYMBOLS, BarSeries, Symbol

API = "http://api.tushare.pro"
TIMEOUT = 20.0
CACHE = Path(os.environ.get("ANALYST_CACHE") or Path(__file__).resolve().parent.parent / "data" / "tushare_cache.json")


def token() -> str | None:
    value = (os.environ.get("TUSHARE_TOKEN") or "").strip()
    return value or None


def is_exchange_fund(code: str) -> bool:
    """场内 ETF/LOF（fund_daily）；其余场外开放式走 fund_nav。"""
    return code.startswith(("15", "51", "56", "58"))


def ts_code(symbol: Symbol) -> str:
    code = symbol.code
    if symbol.market == "A":
        if code.startswith(("6", "9")):
            return f"{code}.SH"
        return f"{code}.SZ"
    if symbol.market == "HK":
        return f"{code.zfill(5)}.HK"
    if symbol.market == "F":
        if is_exchange_fund(code):
            if code.startswith(("51", "56", "58")):
                return f"{code}.SH"
            return f"{code}.SZ"
        return f"{code}.OF"
    return code


def fetch_rows(api_name: str, params: dict[str, Any], fields: str) -> list[dict[str, Any]]:
    key = token()
    if not key:
        raise RuntimeError("没有 TUSHARE_TOKEN")
    payload = {"api_name": api_name, "token": key, "params": params, "fields": fields}
    last_msg = ""
    for attempt in range(4):
        with httpx.Client(timeout=TIMEOUT) as client:
            response = client.post(API, json=payload)
            response.raise_for_status()
            body = response.json()
        if body.get("code") == 0:
            data = body.get("data") or {}
            names = data.get("fields") or []
            items = data.get("items") or []
            return [dict(zip(names, row)) for row in items]
        last_msg = str(body.get("msg") or f"Tushare {api_name} 失败")
        if "频率" in last_msg or "频次" in last_msg:
            time.sleep(65)
            continue
        raise RuntimeError(last_msg)
    raise RuntimeError(last_msg or f"Tushare {api_name} 失败")


def _ymd(value: str) -> str:
    return f"{value[0:4]}-{value[4:6]}-{value[6:8]}"


def _num(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _cache_load() -> dict:
    if not CACHE.exists():
        return {}
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _cache_save(blob: dict) -> None:
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(blob, ensure_ascii=False), encoding="utf-8")


def _series_from_cache(symbol: Symbol, payload: dict) -> BarSeries | None:
    dates = payload.get("dates") or []
    if len(dates) < 30:
        return None
    return BarSeries(
        symbol=symbol,
        dates=list(dates),
        raw_open=list(payload["raw_open"]),
        raw_high=list(payload["raw_high"]),
        raw_low=list(payload["raw_low"]),
        raw_close=list(payload["raw_close"]),
        adj=list(payload["adj"]),
        volume=list(payload["volume"]),
        amount=list(payload["amount"]),
    )


def _series_to_cache(series: BarSeries) -> dict:
    return {
        "dates": series.dates,
        "raw_open": series.raw_open,
        "raw_high": series.raw_high,
        "raw_low": series.raw_low,
        "raw_close": series.raw_close,
        "adj": series.adj,
        "volume": series.volume,
        "amount": series.amount,
    }


def load_symbol(symbol: Symbol, start: str, end: str) -> BarSeries | None:
    """拉一只股票的未复权日线 + 复权因子。港美缺复权权限时因子按 1。"""
    code = ts_code(symbol)
    start_s = start.replace("-", "")
    end_s = end.replace("-", "")
    if symbol.market == "A":
        daily = fetch_rows(
            "daily",
            {"ts_code": code, "start_date": start_s, "end_date": end_s},
            "trade_date,open,high,low,close,vol,amount",
        )
        factors = fetch_rows(
            "adj_factor",
            {"ts_code": code, "start_date": start_s, "end_date": end_s},
            "trade_date,adj_factor",
        )
        factor_map = {row["trade_date"]: _num(row.get("adj_factor")) for row in factors}
        vol_scale = 100.0  # 手 → 股
    elif symbol.market == "HK":
        daily = fetch_rows(
            "hk_daily",
            {"ts_code": code, "start_date": start_s, "end_date": end_s},
            "trade_date,open,high,low,close,vol,amount",
        )
        try:
            factors = fetch_rows(
                "hk_adjfactor",
                {"ts_code": code, "start_date": start_s, "end_date": end_s},
                "trade_date,cum_adjfactor",
            )
            factor_map = {row["trade_date"]: _num(row.get("cum_adjfactor")) for row in factors}
        except RuntimeError:
            factor_map = {}
        vol_scale = 1.0
    elif symbol.market == "F":
        if is_exchange_fund(symbol.code):
            daily = fetch_rows(
                "fund_daily",
                {"ts_code": code, "start_date": start_s, "end_date": end_s},
                "trade_date,open,high,low,close,vol,amount",
            )
            factor_map = {}
            vol_scale = 100.0  # 手 → 份
        else:
            nav_rows = fetch_rows(
                "fund_nav",
                {"ts_code": code, "start_date": start_s, "end_date": end_s},
                "nav_date,unit_nav,accum_nav",
            )
            daily = []
            for row in nav_rows:
                nav = _num(row.get("unit_nav")) or _num(row.get("accum_nav"))
                if nav is None or nav <= 0:
                    continue
                trade = row.get("nav_date")
                if not trade:
                    continue
                daily.append(
                    {
                        "trade_date": trade,
                        "open": nav,
                        "high": nav,
                        "low": nav,
                        "close": nav,
                        "vol": 0,
                        "amount": 0,
                    }
                )
            factor_map = {}
            vol_scale = 1.0
    else:
        daily = fetch_rows(
            "us_daily",
            {"ts_code": code, "start_date": start_s, "end_date": end_s},
            "trade_date,open,high,low,close,vol,amount",
        )
        try:
            factors = fetch_rows(
                "us_adjfactor",
                {"ts_code": code, "start_date": start_s, "end_date": end_s},
                "trade_date,cum_adjfactor",
            )
            factor_map = {row["trade_date"]: _num(row.get("cum_adjfactor")) for row in factors}
        except RuntimeError:
            factor_map = {}
        vol_scale = 1.0

    daily = sorted(daily, key=lambda row: row["trade_date"])
    dates, opens, highs, lows, closes, vols, amounts, adjs = [], [], [], [], [], [], [], []
    for row in daily:
        o, h, l, c = _num(row.get("open")), _num(row.get("high")), _num(row.get("low")), _num(row.get("close"))
        if None in (o, h, l, c):
            continue
        trade = row["trade_date"]
        factor = factor_map.get(trade)
        if symbol.market == "A" and (factor is None or factor <= 0):
            continue
        if factor is None or factor <= 0:
            factor = 1.0
        vol = _num(row.get("vol"))
        amt = _num(row.get("amount"))
        dates.append(_ymd(trade))
        opens.append(o)
        highs.append(h)
        lows.append(l)
        closes.append(c)
        vols.append((vol or 0.0) * vol_scale)
        amounts.append(amt or 0.0)
        adjs.append(factor)
    if len(dates) < 30:
        return None
    return BarSeries(
        symbol=symbol,
        dates=dates,
        raw_open=opens,
        raw_high=highs,
        raw_low=lows,
        raw_close=closes,
        adj=adjs,
        volume=vols,
        amount=amounts,
    )


def load_universe(start: str, end: str, *, cache_only: bool = False) -> tuple[dict[str, BarSeries], list[str]]:
    """优先用 Tushare 填满样本池。同日缓存命中则不再打接口。"""
    if not token():
        return {}, ["没有 TUSHARE_TOKEN"]
    cache = _cache_load()
    day_key = end
    bucket = cache.get(day_key) if isinstance(cache.get(day_key), dict) else {}
    out: dict[str, BarSeries] = {}
    errors: list[str] = []
    dirty = False
    for symbol in SYMBOLS:
        cached = bucket.get(symbol.code)
        if isinstance(cached, dict):
            series = _series_from_cache(symbol, cached)
            if series is not None:
                out[symbol.code] = series
                continue
        if cache_only:
            continue
        try:
            series = load_symbol(symbol, start, end)
            if series is None:
                errors.append(f"{symbol.code} 样本不足")
                continue
            out[symbol.code] = series
            bucket[symbol.code] = _series_to_cache(series)
            dirty = True
            time.sleep(0.35 if symbol.market in ("A", "F") else 1.0)
        except Exception as exc:  # noqa: BLE001 — 单票失败不拖垮整池
            errors.append(f"{symbol.code}: {exc}")
            time.sleep(0.5)
    if dirty:
        cache[day_key] = bucket
        _cache_save(cache)
    return out, errors
