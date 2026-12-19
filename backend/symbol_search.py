"""全市场代码/名称搜索，以及买入弹窗用的最新价。"""

from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from backend.tushare_client import is_exchange_fund
from backend.universe import SYMBOLS
from backend.wealth_feed import is_fund_code, is_wealth_code, last_wealth_nav, search_wealth

FUND_SEARCH = "https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx"
FUND_JS = "https://fund.eastmoney.com/pingzhongdata/{code}.js"
_FUND_RATE: dict[str, tuple[float, str]] = {}

SMARTBOX = "https://smartbox.gtimg.cn/s3/"
TENCENT_QUOTE = "https://qt.gtimg.cn/q="
TENCENT_KLINE = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
TIMEOUT = 8.0
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; stock-analyst/1.0)"}
US_EXCHANGES = {"oq", "n", "am", "ps", "ob", "pk"}
QUOTE_KEY = re.compile(r"^(sh|sz|bj|hk|us|jj)[A-Za-z0-9.]{1,16}$")
MARKET_LABEL = {"A": "A 股", "HK": "港股", "US": "美股", "F": "基金"}
_SEARCH_TTL = 30.0
_SEARCH_CACHE_MAX = 128
_SEARCH_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}
_SEARCH_LOCK = threading.Lock()


def _decode_hint(raw: str) -> str:
    if "\\u" in raw:
        return raw.encode("utf-8").decode("unicode_escape")
    return raw


def _us_code(raw: str) -> tuple[str, str]:
    parts = [p for p in raw.split(".") if p]
    if len(parts) >= 2 and parts[-1].lower() in US_EXCHANGES:
        parts = parts[:-1]
    code = ".".join(parts).upper()
    quote = "us" + raw.upper()
    return code, quote


def _classify(prefix: str, raw_code: str, kind: str) -> tuple[str, str, str] | None:
    kind = (kind or "").upper()
    prefix = prefix.lower()
    if prefix == "jj":
        code = raw_code.strip()
        return code, "F", "jj" + code
    if prefix == "hk":
        code = raw_code.strip().zfill(5)
        return code, "HK", "hk" + code
    if prefix == "us":
        code, quote = _us_code(raw_code.strip())
        if not code:
            return None
        return code, "US", quote
    if prefix not in ("sh", "sz", "bj"):
        return None
    code = raw_code.strip()
    fundish = kind.startswith(("ETF", "LOF", "FJ")) or is_exchange_fund(code)
    if fundish and not kind.startswith("GP"):
        return code, "F", prefix + code
    if kind.startswith("GP") or kind in ("", "GP-A"):
        return code, "A", prefix + code
    return None


def parse_hint(text: str) -> list[dict[str, str]]:
    match = re.search(r'v_hint="(.*)"\s*;?\s*$', text.strip(), re.S)
    if not match:
        return []
    hint = _decode_hint(match.group(1))
    if not hint or hint == "N":
        return []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in hint.split("^"):
        bits = item.split("~")
        if len(bits) < 3:
            continue
        classified = _classify(bits[0], bits[1], bits[4] if len(bits) > 4 else "")
        if classified is None:
            continue
        code, market, quote = classified
        name = bits[2].strip() or code
        key = (market, code)
        if key in seen or not code:
            continue
        seen.add(key)
        out.append(
            {
                "c": code,
                "n": name,
                "m": market,
                "ml": MARKET_LABEL[market],
                "quote": quote,
            }
        )
    return out


def _local_hits(query: str) -> list[dict[str, str]]:
    q = query.strip().upper()
    name_q = query.strip()
    out = []
    for symbol in SYMBOLS:
        if q in symbol.code.upper() or name_q in symbol.name:
            out.append(
                {
                    "c": symbol.code,
                    "n": symbol.name,
                    "m": symbol.market,
                    "ml": MARKET_LABEL.get(symbol.market, symbol.market),
                    "quote": "",
                }
            )
    return out[:12]


def parse_fund_hits(payload: dict) -> list[dict[str, str]]:
    rows = payload.get("Datas") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        category = str(row.get("CATEGORYDESC") or "")
        if row.get("CATEGORY") not in (700, "700") and category != "基金":
            continue
        code = str(row.get("CODE") or "").strip()
        name = str(row.get("NAME") or "").strip() or code
        if not is_fund_code(code) or code in seen:
            continue
        seen.add(code)
        quote = ""
        if is_exchange_fund(code):
            quote = ("sh" if code.startswith(("5", "6")) else "sz") + code
        else:
            quote = "jj" + code
        out.append(
            {
                "c": code,
                "n": name,
                "m": "F",
                "ml": MARKET_LABEL["F"],
                "quote": quote,
            }
        )
    return out


def _fund_hits(query: str) -> list[dict[str, str]]:
    try:
        with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
            response = client.get(FUND_SEARCH, params={"m": "1", "key": query})
            response.raise_for_status()
            return parse_fund_hits(response.json())
    except (httpx.HTTPError, ValueError):
        return []


def _rank(query: str, row: dict[str, str]) -> tuple[int, int]:
    q = query.strip()
    qu = q.upper()
    code = row.get("c") or ""
    name = row.get("n") or ""
    if qu == code or q == name:
        return (0, 0)
    if name.startswith(q) or code.startswith(qu):
        return (1, 0)
    if q in name or qu in code:
        return (2, 0)
    return (3, 0)


def _tencent_hits(query: str) -> list[dict[str, str]]:
    try:
        with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
            response = client.get(SMARTBOX, params={"v": "2", "q": query, "t": "all"})
            response.raise_for_status()
            return parse_hint(response.text)
    except httpx.HTTPError:
        return []


def _cache_get(query: str) -> list[dict[str, str]] | None:
    now = time.monotonic()
    with _SEARCH_LOCK:
        hit = _SEARCH_CACHE.get(query)
        if hit is None:
            return None
        saved_at, rows = hit
        if now - saved_at > _SEARCH_TTL:
            _SEARCH_CACHE.pop(query, None)
            return None
        return [dict(row) for row in rows]


def _cache_put(query: str, rows: list[dict[str, str]]) -> None:
    if not rows:
        return
    with _SEARCH_LOCK:
        if len(_SEARCH_CACHE) >= _SEARCH_CACHE_MAX:
            oldest = min(_SEARCH_CACHE, key=lambda key: _SEARCH_CACHE[key][0])
            _SEARCH_CACHE.pop(oldest, None)
        _SEARCH_CACHE[query] = (time.monotonic(), [dict(row) for row in rows])


def search_symbols(query: str) -> list[dict[str, str]]:
    q = (query or "").strip()
    if not q:
        return []
    q = q[:40]
    cached = _cache_get(q)
    if cached is not None:
        return cached
    with ThreadPoolExecutor(max_workers=3) as pool:
        tencent = pool.submit(_tencent_hits, q)
        funds = pool.submit(_fund_hits, q)
        wealth = pool.submit(search_wealth, q)
        hits = tencent.result() + funds.result() + wealth.result()
    if not hits:
        hits = _local_hits(q)
    merged: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for row in hits:
        key = (row.get("m") or "", row.get("c") or "")
        if not key[1] or key in seen:
            continue
        seen.add(key)
        merged.append(row)
    merged.sort(key=lambda row: _rank(q, row))
    merged = merged[:12]
    _cache_put(q, merged)
    return merged


def fund_profile(code: str) -> tuple[str, float | None]:
    code = code.strip()
    rate = fund_buy_rate(code)
    name = ""
    try:
        with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
            response = client.get(
                FUND_JS.format(code=code),
                headers={**HEADERS, "Referer": f"https://fund.eastmoney.com/{code}.html"},
            )
            response.raise_for_status()
            match = re.search(r'fS_name\s*=\s*"([^"]+)"', response.text)
            if match:
                name = match.group(1).strip()
    except httpx.HTTPError:
        name = ""
    return name, rate


def fund_buy_rate(code: str) -> float | None:
    """场外基金申购费率，单位是百分数。取东财公布的优惠费率，没有则用原费率。"""
    code = code.strip()
    if code in _FUND_RATE:
        return _FUND_RATE[code][0]
    try:
        with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
            response = client.get(
                FUND_JS.format(code=code),
                headers={**HEADERS, "Referer": f"https://fund.eastmoney.com/{code}.html"},
            )
            response.raise_for_status()
            text = response.text
    except httpx.HTTPError:
        return None
    rate = None
    for key in ("fund_Rate", "fund_sourceRate"):
        match = re.search(rf'{key}\s*=\s*"([^"]*)"', text)
        if not match:
            continue
        raw = match.group(1).replace("%", "").strip()
        try:
            rate = float(raw)
        except ValueError:
            continue
        break
    if rate is None or rate < 0:
        return None
    _FUND_RATE[code] = (rate, "")
    return rate


def quote_key_for(code: str, market: str, quote: str = "") -> str | None:
    if quote and QUOTE_KEY.match(quote):
        return quote
    code = code.strip().upper()
    if market == "A":
        if code.startswith(("6", "9")):
            return "sh" + code
        if code.startswith(("4", "8")) or code.startswith("92"):
            return "bj" + code
        return "sz" + code
    if market == "HK":
        return "hk" + code.zfill(5)
    if market == "US":
        return None
    if market == "F":
        if is_wealth_code(code):
            return None
        if is_exchange_fund(code):
            prefix = "sh" if code.startswith(("5", "6")) else "sz"
            return prefix + code
        if is_fund_code(code):
            return "jj" + code
        return None
    return None


def _last_from_kline(client: httpx.Client, key: str) -> tuple[float, str] | None:
    response = client.get(TENCENT_KLINE, params={"param": f"{key},day,,,3,"})
    response.raise_for_status()
    node = ((response.json().get("data") or {}).get(key)) or {}
    rows = node.get("qfqday") or node.get("day") or []
    if not rows:
        return None
    row = rows[-1]
    if not isinstance(row, list) or len(row) < 3:
        return None
    try:
        price = float(row[2])
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    return price, str(row[0])[:10]


def _last_from_fund(client: httpx.Client, key: str) -> tuple[float, str, str] | None:
    response = client.get(TENCENT_QUOTE + key)
    response.raise_for_status()
    text = response.content.decode("gbk", "replace")
    match = re.search(r'="([^"]*)"', text)
    if not match:
        return None
    bits = match.group(1).split("~")
    if len(bits) < 6:
        return None
    name = bits[1].strip()
    price = None
    for idx in (5, 6, 3):
        if idx >= len(bits):
            continue
        try:
            value = float(bits[idx])
        except (TypeError, ValueError):
            continue
        if value > 0:
            price = value
            break
    if price is None:
        return None
    day = ""
    for bit in reversed(bits):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", bit.strip()):
            day = bit.strip()
            break
    return price, day, name


def last_quote(code: str, market: str, quote: str = "", saa: str = "") -> dict[str, Any]:
    if saa or (market == "F" and is_wealth_code(code)):
        got = last_wealth_nav(code, saa)
        if got is None:
            raise ValueError("没有取到理财净值")
        price, day, name = got
        return {"code": code, "market": market, "price": price, "date": day, "name": name}
    key = quote_key_for(code, market, quote)
    if not key:
        raise ValueError("这只标的暂时查不到最新价，请手工填写价格")
    with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
        if key.startswith("jj"):
            fund = _last_from_fund(client, key)
            if fund is None:
                raise ValueError("没有取到基金净值")
            price, day, name = fund
            return {"code": code, "market": market, "price": price, "date": day, "name": name}
        got = _last_from_kline(client, key)
        if got is None:
            raise ValueError("没有取到最新价")
        price, day = got
        return {"code": code, "market": market, "price": price, "date": day, "name": ""}
