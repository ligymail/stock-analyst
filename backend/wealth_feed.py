"""招行代销银行理财：公开搜索与历史净值。周周宝是货架名，不是单一代码。"""

from __future__ import annotations

import re
from typing import Any

import httpx

from backend.universe import BarSeries, Symbol

SEARCH = "https://searchagency.paas.cmbchina.com/mix/search"
HISTORY = "https://mobile.cmbchina.com/IEntrustFinance/product-statistics/get-history-value"
TIMEOUT = 10.0
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; stock-analyst/1.0)",
    "Referer": "https://mobile.cmbchina.com/IEntrustFinance/financeproduct/historynetvalue.html",
    "Content-Type": "application/json",
}
SHELVES = ("周周宝", "朝朝宝", "日日宝", "月月宝", "季季宝", "半年宝", "多月宝", "定期宝")
CODE_RE = re.compile(r"^[A-Z0-9]{4,12}$")
_SAA: dict[str, str] = {}
_NAMES: dict[str, str] = {}


def is_fund_code(code: str) -> bool:
    return bool(re.fullmatch(r"\d{6}", code or ""))


def is_wealth_code(code: str) -> bool:
    """非 6 位基金代码的理财代码。6 位理财代码靠搜索结果里的销售代码识别。"""
    code = (code or "").strip().upper()
    return bool(CODE_RE.match(code)) and not is_fund_code(code)


def _want_wealth(query: str) -> bool:
    q = (query or "").strip()
    if not q:
        return False
    if any(shelf in q for shelf in SHELVES) or "招行" in q or "理财" in q:
        return True
    return is_wealth_code(q.upper())


def _relevant(query: str, code: str, title: str, short: str, shelf: str) -> bool:
    q = query.strip()
    qu = q.upper()
    blob = f"{code} {title} {short} {shelf}"
    if qu == code or qu in code:
        return True
    if q and q in blob:
        return True
    if any(shelf_name in q for shelf_name in SHELVES) and shelf and shelf in q:
        return True
    return False


def parse_cmb_hits(payload: dict[str, Any], query: str) -> list[dict[str, str]]:
    body = payload.get("body") if isinstance(payload, dict) else None
    search = body.get("search") if isinstance(body, dict) else None
    result = search.get("result") if isinstance(search, dict) else None
    rows = result.get("finance") if isinstance(result, dict) else None
    if not isinstance(rows, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        src = row.get("source") if isinstance(row.get("source"), dict) else {}
        code = str(row.get("code") or src.get("RIP_COD") or "").strip().upper()
        if not CODE_RE.match(code) or code in seen:
            continue
        title = str(row.get("title") or "").strip()
        short = str(src.get("SHT_SNM") or "").strip()
        shelf = str(src.get("JJB_TDS") or row.get("description") or "").strip()
        if not _relevant(query, code, title, short, shelf):
            continue
        saa = str(src.get("SAA_COD") or "").strip().upper()
        name = title or short or code
        if shelf and short:
            name = f"{shelf} {short}"
        elif shelf and shelf not in name:
            name = f"{shelf} {name}".strip()
        seen.add(code)
        if saa:
            _SAA[code] = saa
        _NAMES[code] = name
        out.append(
            {
                "c": code,
                "n": name,
                "m": "F",
                "ml": "理财",
                "quote": "",
                "saa": saa,
            }
        )
    return out


def search_wealth(query: str) -> list[dict[str, str]]:
    q = (query or "").strip()
    if not _want_wealth(q):
        return []
    try:
        with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
            response = client.post(SEARCH, json={"keyword": q[:40], "scope": "finance"})
            response.raise_for_status()
            return parse_cmb_hits(response.json(), q)[:8]
    except (httpx.HTTPError, ValueError):
        return []


def saa_for(code: str) -> str:
    code = code.strip().upper()
    if code in _SAA:
        return _SAA[code]
    hits = search_wealth(code)
    for hit in hits:
        if hit["c"] == code and hit.get("saa"):
            return hit["saa"]
    return _SAA.get(code, "")


def wealth_name(code: str) -> str:
    return _NAMES.get(code.strip().upper(), "")


def load_wealth_nav(symbol: Symbol, client: httpx.Client | None = None) -> BarSeries | None:
    code = symbol.code.strip().upper()
    saa = saa_for(code)
    if not saa:
        return None
    own = client is None
    if own:
        client = httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True)
    assert client is not None
    rows: list[tuple[str, float]] = []
    cursor = {"yDalCod": "N", "ySaaCod": "", "yFndInn": "", "yNavDat": "0"}
    try:
        for _ in range(12):
            response = client.post(
                HISTORY,
                json={"saaCode": saa, "ripInn": code, **cursor},
                headers=HEADERS,
            )
            response.raise_for_status()
            payload = response.json()
            biz = payload.get("bizResult") if isinstance(payload, dict) else None
            data = biz.get("data") if isinstance(biz, dict) else None
            if not isinstance(data, dict):
                break
            batch = data.get("historyValueLists") or []
            if not isinstance(batch, list) or not batch:
                break
            for item in batch:
                if not isinstance(item, dict):
                    continue
                day = str(item.get("date") or "")[:10]
                try:
                    nav = float(item.get("unitNetValue"))
                except (TypeError, ValueError):
                    continue
                if len(day) == 10 and nav > 0:
                    rows.append((day, nav))
            nxt = data.get("historyValueReqY1")
            if not isinstance(nxt, dict) or str(nxt.get("yDalCod") or "") != "Y":
                break
            cursor = {
                "yDalCod": str(nxt.get("yDalCod") or "N"),
                "ySaaCod": str(nxt.get("ySaaCod") or ""),
                "yFndInn": str(nxt.get("yFndInn") or ""),
                "yNavDat": str(nxt.get("yNavDat") or "0"),
            }
            if len({day for day, _ in rows}) >= 240:
                break
    finally:
        if own:
            client.close()
    uniq = {day: nav for day, nav in rows}
    order = sorted(uniq)
    if len(order) < 2:
        return None
    navs = [uniq[day] for day in order]
    name = symbol.name or wealth_name(code) or code
    labeled = Symbol(code, name, "F", symbol.industry or "银行理财", navs[-1], "drift")
    return BarSeries(
        symbol=labeled,
        dates=order,
        raw_open=navs,
        raw_high=navs,
        raw_low=navs,
        raw_close=navs,
        adj=[1.0] * len(order),
        volume=[0.0] * len(order),
        amount=[0.0] * len(order),
    )


def last_wealth_nav(code: str, saa: str = "") -> tuple[float, str, str] | None:
    code = code.strip().upper()
    if saa:
        _SAA[code] = saa.strip().upper()
    symbol = Symbol(code, wealth_name(code) or code, "F", "银行理财", 1.0, "drift")
    series = load_wealth_nav(symbol)
    if series is None or not series.raw_close:
        return None
    return float(series.raw_close[-1]), series.dates[-1], series.symbol.name
