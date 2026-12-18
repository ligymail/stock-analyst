#!/usr/bin/env python3
"""从 Yahoo Finance 生成入库真实行情种子 backend/seed/tushare_bars.json。"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.universe import SYMBOLS  # noqa: E402

OUT = ROOT / "backend" / "seed" / "tushare_bars.json"


def yahoo_symbol(symbol) -> list[str]:
    code = symbol.code
    if symbol.market == "A":
        return [f"{code}.SS" if code.startswith(("6", "9")) else f"{code}.SZ"]
    if symbol.market == "HK":
        return [f"{int(code):04d}.HK"]
    if symbol.market == "US":
        return [code.replace(".", "-")]
    if symbol.market == "F":
        if code.startswith(("51", "56", "58")):
            return [f"{code}.SS"]
        if code.startswith("15"):
            return [f"{code}.SZ"]
        return [f"{code}.SS", f"{code}.SZ"]
    return [code]


def main() -> int:
    headers = {"User-Agent": "Mozilla/5.0 (compatible; stock-analyst-seed/1.0)"}
    client = httpx.Client(timeout=30.0, headers=headers)
    bucket: dict = {}
    missing: list[str] = []
    for sym in SYMBOLS:
        got = False
        for ytry in yahoo_symbol(sym):
            try:
                response = client.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{ytry}",
                    params={"interval": "1d", "range": "2y"},
                )
                if response.status_code != 200:
                    continue
                result = ((response.json().get("chart") or {}).get("result")) or []
                if not result:
                    continue
                res = result[0]
                ts = res.get("timestamp") or []
                quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
                opens, highs, lows, closes, vols = (
                    quote.get("open"),
                    quote.get("high"),
                    quote.get("low"),
                    quote.get("close"),
                    quote.get("volume"),
                )
                dates, o, h, l, c, v, a, adj = [], [], [], [], [], [], [], []
                for i, t in enumerate(ts):
                    if None in (opens[i], highs[i], lows[i], closes[i]):
                        continue
                    dates.append(datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d"))
                    o.append(float(opens[i]))
                    h.append(float(highs[i]))
                    l.append(float(lows[i]))
                    c.append(float(closes[i]))
                    v.append(float(vols[i] or 0))
                    a.append(0.0)
                    adj.append(1.0)
                if len(dates) < 30:
                    continue
                bucket[sym.code] = {
                    "dates": dates,
                    "raw_open": o,
                    "raw_high": h,
                    "raw_low": l,
                    "raw_close": c,
                    "adj": adj,
                    "volume": v,
                    "amount": a,
                }
                print("ok", sym.code, ytry, len(dates), dates[-1], round(c[-1], 2))
                got = True
                break
            except Exception as exc:  # noqa: BLE001
                print("fail", sym.code, ytry, exc)
        if not got:
            missing.append(sym.code)
            print("missing", sym.code)
        time.sleep(0.15)
    payload = {
        "end": max((item["dates"][-1] for item in bucket.values()), default=""),
        "symbols": bucket,
        "source": "Yahoo Finance",
        "built_for": "seed",
        "missing": missing,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print("wrote", OUT, "n", len(bucket), "missing", missing)
    return 0 if bucket else 1


if __name__ == "__main__":
    raise SystemExit(main())
