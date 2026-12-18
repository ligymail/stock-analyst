"""全市场代码/名称搜索，以及买入弹窗用的最新价。"""

from __future__ import annotations

import re
from typing import Any

import httpx

from backend.tushare_client import is_exchange_fund
from backend.universe import SYMBOLS

SMARTBOX = "https://smartbox.gtimg.cn/s3/"
TENCENT_QUOTE = "https://qt.gtimg.cn/q="
TENCENT_KLINE = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
TIMEOUT = 8.0
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; stock-analyst/1.0)"}
US_EXCHANGES = {"oq", "n", "am", "ps", "ob", "pk"}
QUOTE_KEY = re.compile(r"^(sh|sz|bj|hk|us|jj)[A-Za-z0-9.]{1,16}$")
MARKET_LABEL = {"A": "A 股", "HK": "港股", "US": "美股", "F": "基金"}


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


def search_symbols(query: str) -> list[dict[str, str]]:
    q = (query or "").strip()
    if not q:
        return []
    q = q[:40]
    try:
        with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
            response = client.get(SMARTBOX, params={"v": "2", "q": q, "t": "all"})
            response.raise_for_status()
            hits = parse_hint(response.text)
            if hits:
                return hits[:12]
    except httpx.HTTPError:
        pass
    return _local_hits(q)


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
        if is_exchange_fund(code):
            prefix = "sh" if code.startswith(("5", "6")) else "sz"
            return prefix + code
        return "jj" + code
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


def last_quote(code: str, market: str, quote: str = "") -> dict[str, Any]:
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
