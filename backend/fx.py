"""人民币折算：最新汇率和按日历史汇率。A 股和基金本身就是人民币。"""

from __future__ import annotations

import threading
import time
from datetime import date

import httpx

from backend.markets import MARKETS

TENCENT = "https://qt.gtimg.cn/q=fxUSDCNY,fxHKDCNY"
FRANKFURTER = "https://api.frankfurter.dev/v1"
TIMEOUT = 8.0
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; stock-analyst/1.0)"}
_LATEST_TTL = 600.0

_lock = threading.Lock()
_latest: dict | None = None
_latest_at = 0.0
_history: dict[tuple[str, str], dict[str, dict[str, float]]] = {}
_override: "FxBook | None" = None


def currency_of(market: str) -> str:
    rule = MARKETS.get((market or "A").strip().upper())
    return rule.currency if rule else "CNY"


def needs_fx(fills: list[dict]) -> bool:
    return any(currency_of(str(row.get("market") or "A")) != "CNY" for row in fills)


def set_override(book: "FxBook | None") -> None:
    """测试注入固定汇率，避免单测依赖外网。"""
    global _override
    _override = book


def parse_tencent(raw: bytes | str) -> tuple[dict[str, float], str]:
    if isinstance(raw, bytes):
        text = raw.decode("gbk", errors="replace")
    else:
        text = raw
    rates: dict[str, float] = {}
    as_of = ""
    for chunk in text.split(";"):
        if "fxUSDCNY" in chunk:
            key = "USD"
        elif "fxHKDCNY" in chunk:
            key = "HKD"
        else:
            continue
        start = chunk.find('"')
        end = chunk.rfind('"')
        if start < 0 or end <= start:
            continue
        parts = chunk[start + 1 : end].split("~")
        if len(parts) < 4:
            continue
        try:
            value = float(parts[3])
        except ValueError:
            continue
        if value > 0:
            rates[key] = value
        stamp = parts[-1].strip()
        if len(stamp) == 10 and stamp[4] == "-" and stamp[7] == "-":
            as_of = stamp
    return rates, as_of


def _frankfurter_latest() -> tuple[dict[str, float], str]:
    rates: dict[str, float] = {}
    as_of = ""
    with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
        for base in ("USD", "HKD"):
            response = client.get(f"{FRANKFURTER}/latest", params={"from": base, "to": "CNY"})
            response.raise_for_status()
            payload = response.json()
            value = float((payload.get("rates") or {}).get("CNY") or 0)
            if value > 0:
                rates[base] = value
            as_of = str(payload.get("date") or as_of)
    return rates, as_of


def latest_rates() -> dict:
    """返回 1 美元、1 港币兑多少人民币。取不到时 ok 为假。"""
    global _latest, _latest_at
    now = time.monotonic()
    with _lock:
        if _latest is not None and now - _latest_at < _LATEST_TTL:
            return dict(_latest)
    rates: dict[str, float] = {}
    as_of = date.today().isoformat()
    source = ""
    try:
        with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
            response = client.get(TENCENT)
            response.raise_for_status()
            rates, quoted = parse_tencent(response.content)
            if quoted:
                as_of = quoted
            if rates:
                source = "腾讯财经"
    except (httpx.HTTPError, ValueError):
        rates = {}
    if "USD" not in rates or "HKD" not in rates:
        try:
            fallback, quoted = _frankfurter_latest()
            missing = {key: value for key, value in fallback.items() if key not in rates}
            rates.update(missing)
            if quoted:
                as_of = quoted
            if missing and source:
                source = "腾讯财经 / Frankfurter"
            elif fallback:
                source = source or "Frankfurter"
        except (httpx.HTTPError, ValueError, TypeError):
            pass
    ok = rates.get("USD", 0) > 0 and rates.get("HKD", 0) > 0
    book = {
        "base": "CNY",
        "USD": rates.get("USD"),
        "HKD": rates.get("HKD"),
        "as_of": as_of,
        "source": source if ok else "",
        "ok": ok,
    }
    if ok:
        with _lock:
            _latest = dict(book)
            _latest_at = time.monotonic()
    return book


def history_rates(start: str, end: str) -> dict[str, dict[str, float]]:
    key = (start, end)
    with _lock:
        cached = _history.get(key)
        if cached is not None:
            return {base: dict(series) for base, series in cached.items()}
    out: dict[str, dict[str, float]] = {"USD": {}, "HKD": {}}
    try:
        with httpx.Client(timeout=TIMEOUT, headers=HEADERS, follow_redirects=True) as client:
            for base in ("USD", "HKD"):
                response = client.get(
                    f"{FRANKFURTER}/{start}..{end}",
                    params={"from": base, "to": "CNY"},
                )
                response.raise_for_status()
                rows = response.json().get("rates") or {}
                for day, item in rows.items():
                    value = float((item or {}).get("CNY") or 0)
                    if value > 0:
                        out[base][str(day)] = value
    except (httpx.HTTPError, ValueError, TypeError):
        return out
    if out["USD"] and out["HKD"]:
        with _lock:
            _history[key] = {base: dict(series) for base, series in out.items()}
    return out


def rate_on(history: dict[str, float], day: str, latest: float | None) -> float | None:
    if not history:
        return latest
    chosen = None
    for stamp in sorted(history):
        if stamp <= day:
            chosen = history[stamp]
        else:
            break
    if chosen is None:
        chosen = history[sorted(history)[0]]
    return chosen


class FxBook:
    def __init__(self, latest: dict, history: dict[str, dict[str, float]] | None = None):
        self.latest = latest
        self.history = history or {}

    def rate(self, market: str, day: str | None = None) -> float | None:
        currency = currency_of(market)
        if currency == "CNY":
            return 1.0
        if not self.latest.get("ok"):
            return None
        spot = self.latest.get(currency)
        spot_value = float(spot) if spot else None
        if day is None:
            return spot_value
        found = rate_on(self.history.get(currency) or {}, day, spot_value)
        return float(found) if found else None

    def payload(self, *, needed: bool) -> dict:
        history_ok = bool(self.history.get("USD")) and bool(self.history.get("HKD"))
        return {
            "base": "CNY",
            "needed": needed,
            "ok": bool(self.latest.get("ok")),
            "USD": self.latest.get("USD"),
            "HKD": self.latest.get("HKD"),
            "as_of": self.latest.get("as_of") or "",
            "source": self.latest.get("source") or "",
            "history_ok": history_ok if needed else True,
        }


def book_for(fills: list[dict]) -> FxBook | None:
    if _override is not None:
        return _override
    if not needs_fx(fills):
        return None
    latest = latest_rates()
    history: dict[str, dict[str, float]] = {}
    if latest.get("ok") and fills:
        start = min(str(row.get("date") or "") for row in fills)
        end = date.today().isoformat()
        if start and start <= end:
            history = history_rates(start, end)
    return FxBook(latest, history)


def cny_payload() -> dict:
    return {
        "base": "CNY",
        "needed": False,
        "ok": True,
        "USD": None,
        "HKD": None,
        "as_of": "",
        "source": "",
        "history_ok": True,
    }
