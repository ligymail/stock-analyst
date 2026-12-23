"""把指标、筛选、回测和模拟盘收成页面要用的一份快照。"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
import time

import httpx
from dataclasses import replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

from backend.engines import (
    evaluate,
    make_frame,
    monte_carlo,
    monthly_returns,
    rank_candidates,
    run_backtest,
    screen_market,
    sensitivity,
    walk_forward,
)
from backend.markets import MARKETS, cost_params, resolve_trading_day, trade_cost
from backend import fx as fx_lib
from backend import live_feed
from backend import portfolio as portfolio_lib
from backend import tushare_client
from backend.store import load_market_cache, save_market_cache
from backend.symbol_search import fund_profile
from backend.tushare_client import is_exchange_fund
from backend.universe import SYMBOLS, BarSeries, Symbol, build_universe, last_signal_ok
from backend.wealth_feed import is_fund_code, is_wealth_code, load_wealth_nav, wealth_name

def instrument_fee(code: str, market: str, side: str, notional: float) -> tuple[float, str]:
    """股票和场内基金按市场佣金；场外基金按申购费率；银行理财按 0 记账。"""
    code = (code or "").strip().upper()
    side = (side or "buy").strip().lower()
    if notional <= 0:
        return 0.0, ""
    if market == "F" and is_wealth_code(code):
        return 0.0, "银行理财申赎费以产品说明书为准，此处按 0 计"
    if market == "F" and is_fund_code(code) and not is_exchange_fund(code):
        if side == "sell":
            return 0.0, "场外基金赎回费按持有期，此处未计入"
        from backend.symbol_search import fund_buy_rate

        rate = fund_buy_rate(code)
        if rate is None:
            return 0.0, "申购费暂时取不到，按 0 计"
        fee = round(notional * rate / 100.0, 2)
        return fee, f"申购费 {rate:g}%"
    fee = trade_cost(market, notional, side)
    return fee, ""


PROMPT_VERSION = "v1.3"
SOURCE = "本地研究样本"
QUOTE_BARS = 240
DEMO_SIMS = {
    ("sim-01", "金叉超卖 · 全A"),
    ("sim-02", "放量突破 · 样本"),
    ("sim-03", "双均线对照"),
    ("sim-04", "试跑 · 空仓验证"),
}
DEMO_NOTES = {
    ("n1", "600519", "RSI(6) < 30", "策略 v3"),
    ("n2", "300750", "量比 > 2 且 收盘 > MA20", "自定义"),
    ("n3", "000858", "情绪分 > 80", "筛选器"),
    ("n4", "688111", "收盘 > MA20", "策略 v2"),
    ("n5", "601318", "RSI(12) < 35", "策略 v2"),
}


def _demo_sim(spec: dict) -> bool:
    return (str(spec.get("id") or ""), str(spec.get("name") or "")) in DEMO_SIMS


def _demo_note(note: dict) -> bool:
    return (
        str(note.get("id") or ""),
        str(note.get("code") or ""),
        str(note.get("cond") or ""),
        str(note.get("src") or ""),
    ) in DEMO_NOTES


def _merge_series(dst: dict, src: dict) -> int:
    """按标的末日日期合并；只在更新或更长时覆盖，避免旧缓存盖住新种子。"""
    changed = 0
    for code, series in src.items():
        old = dst.get(code)
        if old is None:
            dst[code] = series
            changed += 1
            continue
        new_last = series.dates[-1] if series.dates else ""
        old_last = old.dates[-1] if old.dates else ""
        # 更新的末日优先；同日则优先更长、且带真实复权因子的序列。
        newer = new_last > old_last
        richer = new_last == old_last and (
            len(series.dates) > len(old.dates)
            or (len(series.dates) == len(old.dates) and any(abs(a - 1.0) > 1e-9 for a in series.adj))
            or (len(series.dates) == len(old.dates) and old.qfq_close is None and series.qfq_close is not None)
        )
        if newer or richer:
            dst[code] = series
            changed += 1
    return changed


def _series_blob(series: BarSeries) -> dict:
    return tushare_client._series_to_cache(series)


def _series_from_blob(symbol, payload: dict) -> BarSeries | None:
    return tushare_client._series_from_cache(symbol, payload)


def content_hash(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:6]


def _entry_v1():
    return [{"id": "cross", "fast": 5, "slow": 10, "op": "up"}]


def _entry_v2():
    return [
        {"id": "rsi", "n": 6, "op": "<", "value": 35},
        {"id": "cross", "fast": 5, "slow": 10, "op": "up"},
        {"id": "vr", "n": 5, "op": ">", "value": 1.2},
    ]


def _entry_v3():
    return [
        {"id": "rsi", "n": 6, "op": "<", "value": 30},
        {"id": "cross", "fast": 5, "slow": 10, "op": "up"},
        {"id": "vr", "n": 5, "op": ">", "value": 1.5},
    ]


def _strategy(version: str, entry: list[dict], stop: float, take: float, note: str, market: str = "A") -> dict:
    body = {
        "version": version,
        "entry": entry,
        "stop": stop,
        "take": take,
        "hold": 20,
        "max_names": 5,
        "max_weight": 0.20,
        "loss_freeze": [3, 10],
        "volume_cap": 0.10,
        "note": note,
    }
    body["hash"] = content_hash(body)
    body["market"] = market
    body["initial"] = 1_000_000
    return body


def default_versions() -> list[dict]:
    return [
        _strategy("v3", _entry_v3(), 0.08, 0.20, "MA5/MA10 金叉 + RSI(6)<30 + 量比>1.5"),
        _strategy("v2", _entry_v2(), 0.10, 0.20, "放宽 RSI 阈值至 35，量比>1.2"),
        _strategy("v1", _entry_v1(), 0.10, 0.20, "初始版本：双均线交叉"),
    ]


def _px(value: float, digits: int = 2) -> str:
    return f"{value:,.{digits}f}"


def _wan(value: float) -> str:
    return f"{value / 10000:,.2f} 万"


def _pct(value: float, signed: bool = True) -> str:
    sign = "+" if signed and value > 0 else ""
    return f"{sign}{value * 100:.2f}%"


def _vol_text(shares: float, market: str) -> str:
    if market in ("A", "F"):
        if shares <= 0:
            return "—"
        hands = shares / 100
        unit = "万手" if market == "A" else "万份"
        unit_s = "手" if market == "A" else "份"
        if hands >= 10000:
            return f"{hands / 10000:.1f} {unit}"
        return f"{hands:,.0f} {unit_s}"
    if shares >= 1e8:
        return f"{shares / 1e8:.2f} 亿股"
    if shares >= 1e4:
        return f"{shares / 1e4:.1f} 万股"
    return f"{shares:,.0f} 股"


def _amt_text(amount: float) -> str:
    if amount >= 1e8:
        return f"{amount / 1e8:.1f} 亿"
    if amount >= 1e4:
        return f"{amount / 1e4:.0f} 万"
    return f"{amount:,.0f}"


def _cls(value: float) -> str:
    return "up" if value > 0 else ("down" if value < 0 else "muted")


class World:
    def __init__(self, now: datetime | None = None):
        tz = ZoneInfo("Asia/Shanghai")
        self.now = now.astimezone(tz) if now else datetime.now(tz)
        self.health = {m: resolve_trading_day(m, self.now) for m in MARKETS}
        end = self._sample_end()
        self.series = {}
        self.source = SOURCE
        self.feed_errors: list[str] = []
        self.has_token = bool(tushare_client.token())
        feed_mode = (os.environ.get("ANALYST_FEED") or "auto").strip().lower()
        use_real = feed_mode not in ("sample", "local", "0", "off")
        if use_real:
            seed, seed_label = tushare_client.load_seed()
            if seed and _merge_series(self.series, seed):
                self.source = seed_label or "真实行情种子"
            cached = self._load_cached_series()
            if cached:
                _merge_series(self.series, cached)
            self.refresh_live(persist=True)
            # 真实源缺票直接拿掉，不再用本地生成样本补洞。
            if not self.series:
                self.feed_errors.append("没有可用的真实行情")
        else:
            self.series = dict(build_universe(end))
            self.source = SOURCE
        for series in self.series.values():
            if series.symbol.sentiment is not None:
                series.symbol = replace(series.symbol, sentiment=None)
        self.symbols = {
            s.code: replace(s, sentiment=None) if s.sentiment is not None else s
            for s in SYMBOLS
        }
        self._rebuild_frames()
        if self.source == SOURCE:
            for series in self.series.values():
                ok, value = last_signal_ok(series)
                if series.symbol.pattern == "oversold" and not ok:
                    raise RuntimeError(f"{series.symbol.code} 末日信号未成立 RSI={value}")
        self.versions = default_versions()
        self.models: list[dict] = []
        self.watch = {
            s.code: {"group": s.group, "note": s.note, "star": bool(s.note)}
            for s in SYMBOLS
            if s.watch
        }
        self.portfolio_fills: list[dict] = []
        self.portfolio_marks: dict[str, float] = {}
        self.inbox: list[dict] = []
        self.notifications = []
        self._replay_notifications()
        self.reports: dict[str, dict] = {}
        self.report_pack: dict[str, dict] = {}
        self.alt_reports: dict[str, dict] = {}
        started = time.perf_counter()
        for market in MARKETS:
            self._ensure_report(market, diagnostics=(market == "A"))
        self.boot_ms = int((time.perf_counter() - started) * 1000)
        self.sims = []
        self.filters = self._seed_filters()
        self.screen_runs: dict[str, dict] = {}
        self.refresh_screens()
        self.template = copy.deepcopy(self.export_state())

    def _sample_end(self) -> date:
        days = []
        for info in self.health.values():
            if info.get("as_of"):
                days.append(date.fromisoformat(info["as_of"]))
        return max(days) if days else self.now.date()

    def _rebuild_frames(self) -> None:
        self.qfq = {code: make_frame(series, "qfq") for code, series in self.series.items()}
        self.hfq = {code: make_frame(series, "hfq") for code, series in self.series.items()}

    def _load_cached_series(self) -> dict[str, BarSeries]:
        out: dict[str, BarSeries] = {}
        by_code = {s.code: s for s in SYMBOLS}
        blob = load_market_cache() or {}
        raw = blob.get("symbols") if isinstance(blob, dict) else None
        if isinstance(raw, dict):
            for code, payload in raw.items():
                symbol = by_code.get(code)
                if symbol is None or not isinstance(payload, dict):
                    continue
                series = _series_from_blob(symbol, payload)
                if series is not None:
                    out[code] = series
        file_cached = tushare_client.load_cached()
        _merge_series(out, file_cached)
        return out

    def _persist_series(self) -> None:
        payload = {
            "source": self.source,
            "symbols": {code: _series_blob(series) for code, series in self.series.items()},
        }
        try:
            save_market_cache(payload)
        except Exception:
            pass
        try:
            tushare_client._cache_save({"end": self.now.date().isoformat(), "symbols": payload["symbols"]})
        except Exception:
            pass

    def refresh_live(self, persist: bool = True) -> None:
        try:
            remote, errors = live_feed.load_live_universe()
        except Exception as exc:  # noqa: BLE001
            self.feed_errors = [str(exc)]
            return
        self.feed_errors = errors
        if remote and _merge_series(self.series, remote):
            self.source = "腾讯财经 / 东财基金"
        if persist and remote:
            self._persist_series()
        if hasattr(self, "qfq"):
            self._rebuild_frames()
            self.alt_reports.clear()
            self.report_pack.clear()
            if getattr(self, "versions", None):
                for market in MARKETS:
                    self._ensure_report(market, diagnostics=(market == "A"))
                self.refresh_screens()

    def _refresh_tushare(self, start: str, end: str) -> None:
        self.refresh_live(persist=True)

    def version(self, name: str) -> dict:
        for item in list(self.versions) + list(self.models):
            if item["version"] == name:
                return item
        raise KeyError(name)

    def import_model(self, raw: dict) -> dict:
        from backend.modelfile import compile_model

        strategy = compile_model(raw)
        for item in list(self.versions) + list(self.models):
            if item["version"] == strategy["version"]:
                return item
        strategy["imported_at"] = self.now.strftime("%Y-%m-%d %H:%M")
        self.models.append(strategy)
        return strategy

    def load_quant_model(self) -> tuple[dict, dict]:
        """加载 ligymail/quant 首个生产模型规则层，并返回 (strategy, status)。"""
        from backend.quant_model import quant_production_model, quant_status

        status = quant_status()
        strategy = self.import_model(quant_production_model())
        return strategy, status

    def _dates(self, market: str) -> list[str]:
        as_of = self.health[market].get("screen_date")
        frames = [f for c, f in self.qfq.items() if self.symbols[c].market == market and not self.symbols[c].st]
        if not frames:
            return []
        dates = frames[0].dates
        if as_of and as_of in dates:
            return [d for d in dates if d <= as_of]
        return dates

    def report_view(self, market: str, version: str) -> dict:
        if version == "v3":
            return self._ensure_report(market, diagnostics=(market == "A"))["view"]
        key = f"{market}:{version}"
        if key not in self.alt_reports:
            self.alt_reports[key] = self._ensure_report(market, diagnostics=False, version=version, store=False)
        return self.alt_reports[key]["view"]

    def _ensure_report(self, market: str, diagnostics: bool = False, version: str = "v3", store: bool = True) -> dict:
        if store and version == "v3" and market in self.report_pack and (not diagnostics or self.report_pack[market].get("diagnostics")):
            return self.report_pack[market]
        strategy = dict(self.version(version))
        strategy["market"] = market
        frames = {c: f for c, f in self.hfq.items() if self.symbols[c].market == market}
        symbols = {c: s for c, s in self.symbols.items() if s.market == market}
        dates = self._dates(market)
        stat = run_backtest(frames, symbols, strategy, dates)
        pack = {
            "stat": stat,
            "diagnostics": False,
            "wf": [],
            "sens": None,
            "mc": monte_carlo(stat["rets"]),
        }
        if diagnostics:
            pack["wf"] = walk_forward(frames, symbols, strategy, dates)
            pack["sens"] = sensitivity(frames, symbols, strategy, dates)
            pack["diagnostics"] = True
        pack["view"] = self._view_report(market, strategy, stat, pack)
        if store and version == "v3":
            self.report_pack[market] = pack
        return pack

    def refresh_screens(self) -> None:
        for flt in self._filter_defs():
            self.screen_runs[flt["id"]] = self._run_filter(flt)

    def _filter_defs(self) -> list[dict]:
        v3 = self.version("v3")
        return [
            {
                "id": "f1",
                "name": "金叉超卖反转",
                "entry": v3["entry"],
                "scope": "全市场",
                "markets": ["A", "HK", "US", "F"],
                "sched": "每日收盘后",
                "src": f"引用 策略 {v3['version']}",
                "version": v3["version"],
            },
            {
                "id": "f2",
                "name": "放量突破平台",
                "entry": [
                    {"id": "vr", "n": 5, "op": ">", "value": 2},
                    {"id": "above_ma", "n": 20},
                ],
                "scope": "全市场",
                "markets": ["A"],
                "sched": "每日收盘后",
                "src": "自定义",
                "version": None,
            },
        ]

    def _seed_filters(self) -> list[dict]:
        return self._filter_defs()

    def _run_filter(self, flt: dict) -> dict:
        started = time.perf_counter()
        rows = []
        markets = [m for m in (flt.get("markets") or list(MARKETS)) if m in MARKETS]
        if not markets:
            markets = list(MARKETS)
        for market in markets:
            as_of = self.health[market].get("screen_date")
            if not as_of:
                continue
            frames = {c: f for c, f in self.qfq.items() if self.symbols[c].market == market}
            symbols = {c: s for c, s in self.symbols.items() if c in frames}
            if flt["scope"] == "自选股":
                frames = {c: f for c, f in frames.items() if c in self.watch}
                symbols = {c: s for c, s in symbols.items() if c in frames}
            found = screen_market(frames, symbols, flt["entry"], as_of)
            rows.extend(found)
        ranked_input = [
            {
                "code": row["code"],
                "market": row["market"],
                "hits": [{"text": h.text, "kind": h.kind} for h in row["hits"]],
                "sentiment": row["sentiment"],
            }
            for row in rows
        ]
        ranked = rank_candidates(ranked_input, limit=12)
        by_code = {item["code"]: item for item in ranked}
        ordered = sorted(rows, key=lambda row: (-(by_code.get(row["code"], {}).get("score") or 0), row["code"]))
        elapsed = int((time.perf_counter() - started) * 1000)
        return {"rows": ordered, "ranked": by_code, "elapsed_ms": max(elapsed, 1), "at": self.now.strftime("%Y-%m-%d %H:%M")}

    def _notice(self, nid, code, name, entry, status, source, why=""):
        return {
            "id": nid,
            "code": code,
            "obj": f"{code} {name}",
            "entry": entry,
            "cond": self._cond_text(entry),
            "ch": "站内",
            "st": status,
            "src": source,
            "last": "—",
            "next": "—",
            "hits": 0,
            "logs": [],
            "snapshot": None,
            "why": why,
        }

    def _cond_text(self, entry: list[dict]) -> str:
        parts = []
        for cond in entry:
            if cond["id"] == "rsi":
                parts.append(f"RSI({cond['n']}) {cond['op']} {cond['value']:g}")
            elif cond["id"] == "cross":
                parts.append(f"MA{cond['fast']} 上穿 MA{cond['slow']}")
            elif cond["id"] == "vr":
                parts.append(f"量比 {cond['op']} {cond['value']:g}")
            elif cond["id"] == "above_ma":
                parts.append(f"收盘 > MA{cond['n']}")
            elif cond["id"] == "ma_up":
                parts.append(f"MA{cond['n']} 上行")
            elif cond["id"] == "sentiment":
                parts.append(f"情绪分 {cond['op']} {cond['value']:g}")
        return " 且 ".join(parts)

    def _replay_notifications(self) -> None:
        for note in self.notifications:
            if note["st"] in ("暂停", "失效"):
                note["last"] = "—"
                note["next"] = "—"
                continue
            frame = self.qfq.get(note["code"])
            symbol = self.symbols.get(note["code"])
            if frame is None or symbol is None:
                note["st"] = "失效"
                note["why"] = "标的不在样本中"
                continue
            as_of = self.health[symbol.market].get("screen_date")
            dates = [d for d in frame.dates if as_of and d <= as_of][-6:]
            for dt in dates:
                if note["st"] not in ("启用", "已重新武装"):
                    break
                self._check_one(note, dt)
            if note["st"] in ("启用", "已重新武装"):
                note["next"] = "下一交易日收盘后"

    def _check_one(self, note: dict, dt: str) -> None:
        if note["code"] not in self.qfq:
            return
        frame = self.qfq[note["code"]]
        symbol = self.symbols[note["code"]]
        i = frame.by_date.get(dt)
        if i is None:
            return
        hits = evaluate(frame, i, note["entry"], symbol.sentiment)
        close = frame.close[i]
        if hits:
            detail = " · ".join(h.text for h in hits)
            result, flag = "满足", "ok"
        else:
            detail = self._miss_text(frame, i, note["entry"], symbol.sentiment)
            result, flag = "未满足", "no"
        note["logs"].append({"t": f"{dt} 17:06:00", "c": note["obj"], "cond": note["cond"], "r": result, "v": detail, "st": flag})
        note["last"] = dt[5:] + " 17:06"
        note["hits"] = note["hits"] + (1 if hits else 0)
        if hits and note["st"] in ("启用", "已重新武装"):
            note["st"] = "已触发"
            note["next"] = "—"
            note["snapshot"] = {"date": dt, "close": close, "hits": [{"text": h.text, "kind": h.kind} for h in hits]}
            self.inbox.insert(0, {
                "id": f"in-{note['id']}-{dt}",
                "title": f"{note['obj']} 满足 {note['cond']}",
                "detail": detail,
                "time": dt[5:] + " 17:06",
                "tag": "已触发",
                "read": False,
            })

    def _miss_text(self, frame, i, entry, sentiment) -> str:
        bits = []
        for cond in entry:
            if cond["id"] == "rsi":
                value = frame.rsi[cond["n"]][i]
                bits.append("RSI 样本不足" if value is None else f"RSI({cond['n']})={value:.1f}")
            elif cond["id"] == "vr":
                value = frame.vr[i]
                bits.append("量比 —" if value is None else f"量比 {value:.1f}")
            elif cond["id"] == "above_ma":
                average = frame.ma[cond["n"]][i]
                if average is None:
                    bits.append(f"MA{cond['n']} —")
                else:
                    bits.append(f"收盘 {frame.close[i]:.2f} / MA{cond['n']} {average:.2f}")
            elif cond["id"] == "sentiment":
                bits.append("情绪分 —" if sentiment is None else f"情绪分 {sentiment:.0f}")
            elif cond["id"] == "cross":
                bits.append("未上穿")
        return " · ".join(bits) if bits else "未满足"

    def _make_sim(self, sid, name, version, initial, market, start, end, status, scope, costs: dict | None = None) -> dict:
        strategy = dict(self.version(version))
        strategy["market"] = market
        strategy["initial"] = initial
        costs = cost_params(market, costs)
        strategy.update(costs)
        dates = [d for d in self._dates(market) if start <= d <= end]
        if scope == "自选股":
            codes = {code for code, meta in self.watch.items() if self.symbols.get(code) and self.symbols[code].market == market}
            frames = {c: f for c, f in self.hfq.items() if c in codes}
            symbols = {c: s for c, s in self.symbols.items() if c in codes}
        else:
            frames = {c: f for c, f in self.hfq.items() if self.symbols[c].market == market}
            symbols = {c: s for c, s in self.symbols.items() if s.market == market}
        stat = run_backtest(frames, symbols, strategy, dates) if len(dates) > 5 and frames else None
        alerts = []
        if stat:
            for rej in stat["broker_rejects"][-3:]:
                alerts.append({"t": rej["d"], "lv": "warn", "m": f"{rej['c']} {rej['n']} {rej['r']}", "sim": sid, "name": name})
        return {
            "id": sid,
            "name": name,
            "version": version,
            "market": market,
            "initial": initial,
            "status": status,
            "scope": scope,
            "start": start,
            "end": end,
            "costs": costs,
            "last_run": self.now.strftime("%Y-%m-%d %H:%M"),
            "stat": stat,
            "alerts": alerts,
        }

    def _view_report(self, market: str, strategy: dict, stat: dict, pack: dict) -> dict:
        rule = MARKETS[market]
        alerts = []
        passes = []
        if stat["sharpe"] > 3 or stat["ann"] > 0.5 or (stat["mdd"] > -0.02 and stat["n_trades"] > 5):
            alerts.append("收益、夏普或回撤同时极端，按过拟合清单提示复核")
        if stat["n_trades"] < 30:
            alerts.append(f"完整回合只有 {stat['n_trades']} 笔，胜率统计意义不足")
        if pack.get("wf"):
            bad = [row for row in pack["wf"] if row["tag"] == "失效"]
            if len(bad) >= 2:
                alerts.append(f"{len(pack['wf'])} 段里有 {len(bad)} 段失效，策略只在部分区间有效")
        sens = pack.get("sens")
        if sens and sens.get("plateau"):
            passes.append("参数敏感性呈高原，不是单点尖峰")
        elif sens:
            alerts.append("参数敏感性出现尖峰，邻近参数表现下滑")
        mc = pack.get("mc")
        if mc and mc["paths"]:
            if mc["positive"] >= 0.6:
                passes.append(f"蒙特卡洛 {mc['paths']} 条路径中 {mc['positive']*100:.0f}% 期末仍盈利")
            else:
                alerts.append(f"蒙特卡洛只有 {mc['positive']*100:.0f}% 的路径盈利")
        if stat["n_trades"] >= 8:
            passes.append("单笔收益没有占满全部利润，能拆开看回合")
        months = []
        for year, row in monthly_returns(stat["dates"], stat["equity_raw"]):
            months.append({"y": year, "v": [None if v is None else round(v, 1) for v in row]})
        split = self._split_view(market, strategy, stat["dates"])
        return {
            "market": market,
            "benchmark": rule.benchmark + "（样本等权代理）",
            "ann": _pct(stat["ann"]),
            "ann_cls": _cls(stat["ann"]),
            "cum": f"累计 {_pct(stat['cum'])}",
            "excess": _pct(stat["excess"]),
            "excess_cls": _cls(stat["excess"]),
            "bench": f"基准 {_pct(stat['bench_ann'])}",
            "mdd": _pct(stat["mdd"], signed=False).replace("+", "−") if stat["mdd"] < 0 else "0.00%",
            "mdd_note": f"持续 {stat['mdd_len']} 日 · 修复 {stat['recover']} 日 · {stat['mdd_count']} 次",
            "vol": f"{stat['vol']*100:.1f}%",
            "down_vol": f"下行 {stat['down_vol']*100:.1f}%",
            "sharpe": f"{stat['sharpe']:.2f}",
            "sharpe_note": "无风险利率 2.5%",
            "sortino": f"{stat['sortino']:.2f}",
            "calmar": f"Calmar {stat['calmar']:.2f}",
            "alpha": f"{stat['alpha']*100:.2f}%",
            "beta": f"{stat['beta']:.2f}",
            "ir": f"IR {stat['ir']:.2f}",
            "win": f"{stat['win_rate']*100:.1f}%",
            "pl": f"{stat['pl']:.2f}",
            "n": f"{stat['n_trades']} 笔",
            "equity": [round(v, 3) for v in stat["equity"]],
            "bench_equity": [round(v, 3) for v in stat["bench"]],
            "dates": stat["dates"],
            "months": months,
            "alerts": alerts,
            "passes": passes,
            "split": split,
            "wf": [
                {"label": row["label"], "text": f"年化 {_pct(row['ann'])} · Sharpe {row['sharpe']:.2f}", "tag": row["tag"]}
                for row in pack.get("wf") or []
            ],
            "sens": sens,
            "mc": mc,
            "hash": strategy["hash"],
            "version": strategy["version"],
            "rules": self._rules(strategy),
        }

    def _split_view(self, market: str, strategy: dict, dates: list[str]) -> dict:
        if len(dates) < 80:
            return {"rows": [], "veto": False, "note": "样本不足，不能做样本内外对照"}
        cut = int(len(dates) * 0.7)
        frames = {c: f for c, f in self.hfq.items() if self.symbols[c].market == market}
        symbols = {c: s for c, s in self.symbols.items() if s.market == market}
        left = run_backtest(frames, symbols, strategy, dates[:cut])
        right = run_backtest(frames, symbols, strategy, dates[cut:])
        def cell(stat, key, pct=False):
            value = stat[key]
            return _pct(value) if pct else f"{value:.2f}"
        veto = right["sharpe"] < left["sharpe"] * 0.5 or abs(right["mdd"]) > abs(left["mdd"]) * 1.8
        return {
            "rows": [
                ["年化收益", cell(left, "ann", True), cell(right, "ann", True), "衰减" if right["ann"] < left["ann"] * 0.6 else "接近"],
                ["Sharpe", cell(left, "sharpe"), cell(right, "sharpe"), "腰斩" if left["sharpe"] > 0 and right["sharpe"] < left["sharpe"] * 0.5 else "可接受"],
                ["最大回撤", _pct(left["mdd"]), _pct(right["mdd"]), "扩大" if abs(right["mdd"]) > abs(left["mdd"]) * 1.5 else "接近"],
                ["回合数", str(left["n_trades"]), str(right["n_trades"]), "样本外偏少" if right["n_trades"] < 15 else "足够"],
            ],
            "veto": veto,
            "note": "样本外 Sharpe 腰斩或回撤明显放大时，按一票否决提示，不把该版本当成可沿用结论。" if veto else "样本外没有触发一票否决。",
            "inside": f"{dates[0]} ~ {dates[cut - 1]}",
            "outside": f"{dates[cut]} ~ {dates[-1]}",
        }

    # ----- 页面快照 -----

    def snapshot(self, market: str = "A") -> dict:
        if market not in MARKETS:
            market = "A"
        home = self.screen_runs["f1"]
        return {
            "health": self._health_view(),
            "home": self._home_view(home),
            "watch": self._watch_rows(),
            "quotes": self._quotes(),
            "filters": self._filter_cards(),
            "screens": {fid: self._screen_rows(fid) for fid in self.screen_runs},
            "versions": self._version_rows(),
            "report": self.report_pack[market]["view"],
            "reports": {m: self.report_pack[m]["view"] for m in self.report_pack},
            "trades": self._trades(market),
            "rejects": self._rejects(market),
            "sims": self._sim_cards(),
            "notifs": self._notif_rows(),
            "logs": self._all_logs(),
            "inbox": self.inbox,
            "unread": sum(1 for item in self.inbox if not item["read"]),
            "symbols": self._symbol_rows(),
            "rules": self._rules(self.version("v3")),
            "source": self.source,
            "prompt": PROMPT_VERSION,
            "feed_errors": self.feed_errors[:12],
            "has_token": self.has_token,
            "portfolio": self.portfolio_view(),
        }

    def _health_view(self) -> dict:
        out = {}
        for market, info in self.health.items():
            latest = info.get("as_of") or "—"
            for code, series in self.series.items():
                if self.symbols[code].market == market and series.dates:
                    if latest == "—" or series.dates[-1] > latest:
                        latest = series.dates[-1]
            detail = info["detail"]
            if info.get("state") == "intraday" and latest != "—":
                detail = f"盘中最新 {latest}，筛选仍沿用上一交易日收盘"
            out[market] = {
                "date": latest,
                "state": info["state"],
                "label": info["label"],
                "detail": detail,
                "dot": info["dot"],
                "source": self.source,
            }
        return out

    def _home_view(self, run: dict) -> dict:
        v3 = self.version("v3")
        rows = []
        sentiments = []
        for row in run["rows"]:
            rank = run["ranked"].get(row["code"])
            if rank is None:
                continue
            series = self.series[row["code"]]
            frame = self.qfq[row["code"]]
            i = frame.by_date[row["date"]]
            if row["sentiment"] is not None:
                sentiments.append(1 if row["sentiment"] > 0 else 0)
            rows.append({
                "c": row["code"],
                "n": row["name"],
                "m": row["market"],
                "ind": row["industry"],
                "p": _px(row["close"], 3 if row["market"] == "F" else 2),
                "ch": round(row["chg"], 2),
                "hits": [[h.text, h.kind] for h in row["hits"]],
                "r": rank["reason"],
                "ev": " · ".join(rank["evidence"]),
                "es": row["sentiment"],
                "g": row["group"],
                "note": row["note"],
                "cur": MARKETS[row["market"]].currency,
                "o": _px(frame.open[i], 3 if row["market"] == "F" else 2),
                "h": _px(frame.high[i], 3 if row["market"] == "F" else 2),
                "l": _px(frame.low[i], 3 if row["market"] == "F" else 2),
                "vol": _vol_text(series.volume[i], row["market"]),
                "amt": _amt_text(series.amount[i]),
            })
        pool = len(self.symbols)
        hit = len(run["rows"])
        pos = (sum(sentiments) / len(sentiments) * 100) if sentiments else None
        return {
            "filter": "金叉超卖反转",
            "version": v3["version"],
            "hash": v3["hash"],
            "snapshot": run["at"],
            "prompt": PROMPT_VERSION,
            "mode": "本地契约排序",
            "picked": len(rows),
            "hit": hit,
            "pool": pool,
            "pool_label": f"{pool} 只",
            "sentiment_pos": None if pos is None else round(pos, 1),
            "elapsed_ms": run["elapsed_ms"],
            "rows": rows,
        }

    def _watch_rows(self) -> list[dict]:
        rows = []
        for code, meta in self.watch.items():
            if code not in self.qfq:
                continue
            symbol = self.symbols[code]
            frame = self.qfq[code]
            i = len(frame.close) - 1
            if i <= 0:
                continue
            prev = frame.close[i - 1]
            chg = (frame.close[i] / prev - 1) * 100 if prev else 0
            rows.append({
                "c": code,
                "n": symbol.name,
                "m": symbol.market,
                "ind": symbol.industry,
                "p": _px(frame.close[i], 3 if symbol.market == "F" else 2),
                "ch": round(chg, 2),
                "es": symbol.sentiment,
                "g": meta["group"],
                "note": meta["note"],
                "cur": MARKETS[symbol.market].currency,
                "star": meta["star"],
                "o": _px(frame.open[i], 3 if symbol.market == "F" else 2),
                "h": _px(frame.high[i], 3 if symbol.market == "F" else 2),
                "l": _px(frame.low[i], 3 if symbol.market == "F" else 2),
                "vol": _vol_text(self.series[code].volume[i], symbol.market),
                "amt": _amt_text(self.series[code].amount[i]),
                "date": frame.dates[i],
            })
        return rows

    def _quotes(self) -> dict:
        out = {}
        for code, frame in self.qfq.items():
            symbol = self.symbols[code]
            start = max(0, len(frame.close) - QUOTE_BARS)
            bars = []
            for i in range(start, len(frame.close)):
                bars.append({
                    "d": frame.dates[i],
                    "o": round(frame.open[i], 4),
                    "h": round(frame.high[i], 4),
                    "l": round(frame.low[i], 4),
                    "c": round(frame.close[i], 4),
                    "v": frame.volume[i],
                    "ma5": _num(frame.ma[5][i]),
                    "ma10": _num(frame.ma[10][i]),
                    "ma20": _num(frame.ma[20][i]),
                    "dif": _num(frame.dif[i]),
                    "dea": _num(frame.dea[i]),
                    "hist": _num(frame.hist[i]),
                    "rsi6": _num(frame.rsi[6][i]),
                    "rsi14": _num(frame.rsi[14][i]),
                })
            out[code] = {
                "bars": bars,
                "news": [],
                "sentiment": None,
                "ind": {
                    "rsi6": _num(frame.rsi[6][-1]),
                    "rsi14": _num(frame.rsi[14][-1]),
                    "dif": _num(frame.dif[-1]),
                    "dea": _num(frame.dea[-1]),
                    "ma5": _num(frame.ma[5][-1]),
                    "ma20": _num(frame.ma[20][-1]),
                    "vr": _num(frame.vr[-1]),
                },
            }
        return out

    def _news(self, symbol, as_of: str) -> list[dict]:
        return []

    def _market_labels(self, markets: list[str] | None) -> str:
        order = [m for m in MARKETS if m in (markets or MARKETS)]
        if not order:
            order = list(MARKETS)
        if order == list(MARKETS):
            return "A / 港 / 美 / 基金"
        return " / ".join(MARKETS[m].label for m in order)

    def _filter_cards(self) -> list[dict]:
        cards = []
        for flt in self.filters:
            run = self.screen_runs[flt["id"]]
            markets = [m for m in (flt.get("markets") or list(MARKETS)) if m in MARKETS]
            cards.append({
                "id": flt["id"],
                "name": flt["name"],
                "cond": self._cond_text(flt["entry"]),
                "scope": flt["scope"],
                "markets": markets or list(MARKETS),
                "market_label": self._market_labels(markets),
                "last": run["at"],
                "n": len(run["rows"]),
                "sched": flt["sched"],
                "src": flt["src"],
                "run": f"命中 {len(run['rows'])} · 排序 {len(run['ranked'])}",
            })
        return cards

    def _screen_rows(self, fid: str) -> list[dict]:
        run = self.screen_runs[fid]
        rows = []
        for row in run["rows"]:
            rows.append({
                "c": row["code"],
                "n": row["name"],
                "m": row["market"],
                "ind": row["industry"],
                "p": _px(row["close"], 3 if row["market"] == "F" else 2),
                "ch": round(row["chg"], 2),
                "hits": [[h.text, h.kind] for h in row["hits"]],
                "date": row["date"],
                "g": row["group"],
                "cur": MARKETS[row["market"]].currency,
                "es": row["sentiment"],
            })
        return rows

    def _version_rows(self) -> list[dict]:
        rows = []
        for i, item in enumerate(self.versions):
            rows.append({
                "v": item["version"],
                "t": "内置",
                "d": item["note"],
                "h": item["hash"],
                "cur": i == 0,
                "res": 0,
            })
        for item in self.models:
            rows.append({
                "v": item["version"],
                "t": item.get("imported_at") or "导入",
                "d": f"{item.get('name') or '导入模型'} · {item['note']}",
                "h": item["hash"],
                "cur": False,
                "res": 1,
            })
        return rows

    def _rules(self, strategy: dict) -> list[dict]:
        entry = " ".join(self._cond_text(strategy["entry"]).split(" 且 "))
        stop = float(strategy.get("stop") or 0)
        take = float(strategy.get("take") or 0)
        exits = []
        exits.append(["无止损" if stop <= 0 else f"止损 −{stop*100:.0f}%", "t"])
        exits.append(["无止盈" if take <= 0 else f"止盈 +{take*100:.0f}%", "t"])
        exits.append([f"持有 {strategy['hold']} 交易日", "t"])
        if strategy.get("exit_cross") is False:
            exits.append(["关闭均线死叉出场", "t"])
        if strategy.get("price_max") is not None:
            lo = strategy.get("price_min")
            hi = strategy.get("price_max")
            exits.append([f"价格 {lo:g}~{hi:g} 元" if lo is not None else f"价格 ≤{hi:g} 元", "t"])
        return [
            {"k": "入场", "n": "与筛选器同源", "items": [[self._cond_text([c]), "p"] for c in strategy["entry"]]},
            {"k": "出场", "n": "止盈 / 止损 / 时间", "items": exits},
            {"k": "持仓", "n": "按市场规则", "items": [[f"单票 ≤ {strategy['max_weight']*100:.0f}%", "t"], [f"最多 {strategy['max_names']} 只", "t"]]},
            {"k": "风控", "n": "连亏冻结", "items": [[f"连亏 {strategy['loss_freeze'][0]} 次冻结 {strategy['loss_freeze'][1]} 日", "t"]]},
            {"k": "成本", "n": "策略层", "items": [["佣金 + 印花税（按市场）", "t"], ["滑点 5 bps", "t"]]},
            {"k": "目标", "n": entry[:18], "items": [["最大回撤容忍 15%", "t"]]},
        ]

    def _trades(self, market: str) -> list[dict]:
        stat = self.report_pack[market]["stat"]
        rows = []
        for trade in stat["broker_trades"][-8:]:
            rows.append({
                "d": trade["d"],
                "c": trade["c"],
                "n": trade["n"],
                "dir": trade["dir"],
                "p": _px(trade["p"]),
                "q": f"{trade['q']:,} 股",
                "amt": _px(trade["amt"]),
                "ver": trade["ver"],
            })
        return rows

    def _rejects(self, market: str) -> list[dict]:
        stat = self.report_pack[market]["stat"]
        rows = []
        for rej in stat["broker_rejects"][-6:]:
            rows.append({"d": rej["d"], "c": rej["c"], "n": rej["n"], "p": _px(rej["p"]) if rej["p"] else "—", "r": rej["r"]})
        return rows

    def _sim_cards(self) -> list[dict]:
        cards = []
        for sim in self.sims:
            cards.append(self._sim_card(sim))
        return cards

    def _sim_card(self, sim: dict) -> dict:
        stat = sim.get("stat")
        initial = sim["initial"]
        if not stat:
            final = sim.get("cash", initial)
            trades = []
            rejects = []
            equity = [100]
            bench = [100]
            cash, positions = initial, []
            as_of = self.health.get(sim["market"], {}).get("as_of") or "—"
        else:
            trades = list(stat["broker_trades"])
            rejects = list(stat.get("broker_rejects") or [])
            equity = stat["equity"]
            bench = stat["bench"]
            cash, positions = _positions_from_trades(stat["broker_trades"], initial)
            as_of = (stat.get("dates") or [None])[-1] or (trades[-1]["d"] if trades else "—")
        final = cash
        if stat:
            for pos in positions:
                frame = self.hfq[pos["c"]]
                pos["now"] = frame.close[-1]
                pos["mv"] = pos["shares"] * pos["now"]
                final += pos["mv"]
                pos["pl"] = pos["mv"] - pos["cost"]
                pos["as_of"] = frame.dates[-1]
        ret = final / initial - 1 if initial else 0
        hold_mv = sum(p["mv"] for p in positions) if positions else 0
        float_pl = sum(p["pl"] for p in positions) if positions else 0
        today = 0
        if stat and len(stat["equity_raw"]) >= 2:
            today = stat["equity_raw"][-1] - stat["equity_raw"][-2]
        version = self.version(sim["version"])
        order_rows = []
        for t in reversed(trades):
            order_rows.append({
                "t": t["d"],
                "c": t["c"],
                "n": t["n"],
                "side": t["dir"],
                "p": _px(t["p"]),
                "q": f"{t['q']:,}",
                "amt": _px(t.get("amt") or (t["p"] * t["q"])),
                "fee": _px(float(t.get("fee") or 0)),
                "st": "已成交",
                "k": "g",
            })
        for rej in reversed(rejects[-40:]):
            order_rows.append({
                "t": rej.get("d") or "—",
                "c": rej.get("c") or "—",
                "n": rej.get("n") or "—",
                "side": "委托",
                "p": _px(float(rej["p"])) if rej.get("p") is not None else "—",
                "q": "—",
                "amt": "—",
                "fee": "—",
                "st": rej.get("r") or "未成交",
                "k": "a",
            })
        return {
            "id": sim["id"],
            "name": sim["name"],
            "v": sim["version"],
            "ver": f"{sim['version']} · {version['hash']}",
            "cap": _wan(initial).replace(" 万", " 万") if initial >= 10000 else _px(initial),
            "cap_raw": initial,
            "eq": _px(final),
            "eqw": _wan(final),
            "pnl": _pct(ret),
            "eqv": round(final / initial, 4),
            "fl": _signed_money(float_pl),
            "rl": _signed_money((final - initial) - float_pl),
            "flp": _pct(float_pl / initial) if initial else "0.00%",
            "cash": _px(cash),
            "cashw": _wan(cash),
            "cashpct": f"{(cash / final * 100) if final else 0:.1f}%",
            "holdmv": _wan(hold_mv),
            "holdpct": f"{(hold_mv / final * 100) if final else 0:.1f}%",
            "pos": f"{len(positions)} 只",
            "today": _signed_money(today),
            "todayp": _pct(today / final) if final else "0.00%",
            "exp": f"{(stat['bench'][-1] / 100) if stat else 1:.4f}",
            "drift": _pct((final / initial) - ((stat['bench'][-1] / 100) if stat else 1)),
            "scope": sim["scope"],
            "st": sim["status"],
            "next": "下一交易日收盘后自动执行" if sim["status"] == "运行中" else "—",
            "hb": sim.get("last_run") or "刚刚",
            "wn": len(sim.get("alerts") or []),
            "as_of": as_of,
            "costs": sim.get("costs") or cost_params(sim["market"]),
            "cost_note": _cost_note(sim.get("costs") or cost_params(sim["market"])),
            "last_run": sim.get("last_run") or "—",
            "trade_n": len(trades),
            "reject_n": len(rejects),
            "equity": [round(v, 3) for v in equity],
            "bench": [round(v, 3) for v in bench],
            "positions": [
                {
                    "c": p["c"],
                    "n": p["n"],
                    "q": f"{p['shares']:,}",
                    "av": _px(p["cost"] / p["shares"]),
                    "now": _px(p["now"]),
                    "mv": _px(p["mv"]),
                    "pl": _signed_money(p["pl"]),
                    "pct": f"{p['mv'] / final * 100:.1f}%" if final else "—",
                    "td": "持有",
                    "as_of": p.get("as_of") or as_of,
                }
                for p in positions
            ],
            "orders": order_rows,
            "logs": (stat or {}).get("logs") or ["没有连亏冻结记录"],
            "alerts": sim.get("alerts") or [],
        }

    def _notif_rows(self) -> list[dict]:
        rows = []
        for note in self.notifications:
            rows.append({
                "id": note["id"],
                "obj": note["obj"],
                "cond": note["cond"],
                "ch": note["ch"],
                "st": note["st"],
                "last": note["last"],
                "next": note["next"],
                "hits": note["hits"],
                "src": note["src"],
                "why": note.get("why") or "",
                "snapshot": note.get("snapshot"),
                "logs": list(reversed(note["logs"][-8:])),
            })
        return rows

    def _all_logs(self) -> list[dict]:
        logs = []
        for note in self.notifications:
            logs.extend(note["logs"][-3:])
        logs.sort(key=lambda item: item["t"], reverse=True)
        return logs[:12]

    def export_state(self) -> dict:
        sims = []
        for sim in self.sims:
            row = {key: sim[key] for key in ("id", "name", "version", "market", "initial", "status", "scope", "start", "end")}
            if sim.get("costs"):
                row["costs"] = sim["costs"]
            if sim.get("last_run"):
                row["last_run"] = sim["last_run"]
            sims.append(row)
        return {
            "watch": self.watch,
            "notifications": self.notifications,
            "inbox": self.inbox,
            "sims": sims,
            "models": self.models,
            "portfolio_fills": self.portfolio_fills,
            "portfolio_marks": self.portfolio_marks,
        }

    def restore_state(self, state: dict) -> None:
        self.notifications = []
        self.inbox = []
        self.sims = []
        watch = state.get("watch")
        if isinstance(watch, dict):
            self.watch = {
                str(code).strip().upper(): meta
                for code, meta in watch.items()
                if str(code).strip() and isinstance(meta, dict)
            }
        notes = state.get("notifications")
        if isinstance(notes, list):
            kept = [note for note in notes if isinstance(note, dict) and not _demo_note(note)]
            self.notifications = kept
            removed = {str(note.get("id")) for note in notes if isinstance(note, dict) and _demo_note(note)}
        else:
            removed = set()
        inbox = state.get("inbox")
        if isinstance(inbox, list):
            self.inbox = [
                item for item in inbox
                if not (
                    isinstance(item, dict)
                    and any(str(item.get("id") or "").startswith(f"in-{nid}-") for nid in removed)
                )
            ]
        from backend.modelfile import compile_model

        loaded = []
        for item in state.get("models") or []:
            if not isinstance(item, dict):
                continue
            try:
                compiled = compile_model(item)
            except ValueError:
                continue
            if item.get("imported_at"):
                compiled["imported_at"] = str(item["imported_at"])[:32]
            loaded.append(compiled)
        self.models = loaded
        specs = state.get("sims")
        if isinstance(specs, list):
            rebuilt = []
            for spec in specs:
                if not isinstance(spec, dict) or _demo_sim(spec):
                    continue
                if spec.get("market") not in MARKETS:
                    continue
                try:
                    self.version(spec.get("version"))
                except KeyError:
                    continue
                sim = self._make_sim(
                    spec["id"],
                    spec.get("name") or "未命名",
                    spec["version"],
                    float(spec.get("initial") or 100000),
                    spec["market"],
                    spec.get("start") or self._dates(spec["market"])[-40],
                    spec.get("end") or self._dates(spec["market"])[-1],
                    spec.get("status") or "运行中",
                    spec.get("scope") or "全市场样本",
                    costs=spec.get("costs"),
                )
                if spec.get("last_run"):
                    sim["last_run"] = str(spec["last_run"])[:32]
                rebuilt.append(sim)
            self.sims = rebuilt
        fills = []
        for item in state.get("portfolio_fills") or []:
            if not isinstance(item, dict):
                continue
            try:
                fills.append(portfolio_lib.normalize_fill(item, fill_id=str(item.get("id") or "") or None))
            except ValueError:
                continue
        try:
            portfolio_lib.positions_from_fills(fills)
            self.portfolio_fills = fills
        except ValueError:
            self.portfolio_fills = []
        marks = state.get("portfolio_marks")
        self.portfolio_marks = {}
        if isinstance(marks, dict):
            for code, px in marks.items():
                try:
                    value = float(px)
                except (TypeError, ValueError):
                    continue
                if value > 0:
                    self.portfolio_marks[str(code).upper()[:12]] = value
        self.ensure_saved_instruments()
        self.watch = {code: meta for code, meta in self.watch.items() if code in self.series}
        self.refresh_screens()

    def quote_bars(self, code: str, mode: str) -> dict:
        if mode not in ("qfq", "raw"):
            mode = "qfq"
        frame = self.qfq[code] if mode == "qfq" else make_frame(self.series[code], "raw")
        start = max(0, len(frame.close) - QUOTE_BARS)
        bars = []
        for i in range(start, len(frame.close)):
            bars.append({
                "d": frame.dates[i],
                "o": round(frame.open[i], 4),
                "h": round(frame.high[i], 4),
                "l": round(frame.low[i], 4),
                "c": round(frame.close[i], 4),
                "v": frame.volume[i],
                "ma5": _num(frame.ma[5][i]),
                "ma10": _num(frame.ma[10][i]),
                "ma20": _num(frame.ma[20][i]),
                "dif": _num(frame.dif[i]),
                "dea": _num(frame.dea[i]),
                "hist": _num(frame.hist[i]),
                "rsi6": _num(frame.rsi[6][i]),
                "rsi14": _num(frame.rsi[14][i]),
            })
        return {"code": code, "adjust": mode, "bars": bars}

    def add_notification(self, code: str) -> dict:
        symbol = self.symbols[code]
        entry = self.version("v3")["entry"]
        nid = f"n{len(self.notifications) + 1}"
        note = self._notice(nid, code, symbol.name, entry, "启用", f"策略 {self.version('v3')['version']}")
        self.notifications.append(note)
        as_of = self.health[symbol.market].get("screen_date")
        if as_of:
            self._check_one(note, as_of)
        if note["st"] in ("启用", "已重新武装"):
            note["next"] = "下一交易日收盘后"
        return note

    def mark_inbox_read(self) -> int:
        changed = 0
        for item in self.inbox:
            if not item.get("read"):
                item["read"] = True
                changed += 1
        return changed

    def watch_csv(self) -> str:
        lines = ["code,name,market,group,note,close,change_pct"]
        for row in self._watch_rows():
            lines.append(",".join([
                row["c"], row["n"], row["m"], row["g"], (row["note"] or "").replace(",", " "),
                row["p"].replace(",", ""), str(row["ch"]),
            ]))
        return "\n".join(lines) + "\n"

    def trades_csv(self, market: str) -> str:
        stat = self.report_pack[market]["stat"]
        lines = ["date,code,name,side,price,shares,amount,version"]
        for trade in stat["broker_trades"]:
            lines.append(",".join([
                trade["d"], trade["c"], trade["n"], trade["dir"],
                f"{trade['p']:.4f}", str(trade["q"]), f"{trade['amt']:.2f}", trade["ver"],
            ]))
        return "\n".join(lines) + "\n"

    def analyze(self, code: str) -> dict:
        symbol = self.symbols[code]
        frame = self.qfq[code]
        quote = self._quotes()[code]
        ind = quote["ind"]
        bits = [f"收盘 {_px(frame.close[-1])}"]
        if ind["rsi6"] is not None:
            bits.append(f"RSI(6)={ind['rsi6']:.1f}")
        if ind["ma5"] is not None and ind["ma20"] is not None:
            bits.append(f"MA5={ind['ma5']:.2f}，MA20={ind['ma20']:.2f}")
        if ind["dif"] is not None and ind["dea"] is not None:
            bits.append(f"DIF={ind['dif']:.2f}，DEA={ind['dea']:.2f}")
        sent = "舆情未接入或暂无舆情，情绪分显示 —，不用 0 代替，也不借用其他市场的新闻。"
        text = f"截至 {frame.dates[-1]}，{symbol.name}（{code}）" + "，".join(bits) + "。" + sent
        return {
            "text": text,
            "skill": "技术面复盘 v1.4",
            "date": frame.dates[-1],
            "source": self.source,
            "disclaimer": "AI 生成，仅供研究辅助，不构成投资建议。",
        }

    def _symbol_rows(self) -> list[dict]:
        rows = []
        seen: set[str] = set()
        for symbol in list(SYMBOLS) + [self.symbols[code] for code in self.symbols if code not in {s.code for s in SYMBOLS}]:
            if symbol.code in seen or symbol.code not in self.series:
                continue
            seen.add(symbol.code)
            rows.append({"c": symbol.code, "n": symbol.name, "m": symbol.market, "ind": symbol.industry})
        return rows

    def _live_feed(self) -> bool:
        mode = (os.environ.get("ANALYST_FEED") or "auto").strip().lower()
        return mode not in ("sample", "local", "0", "off")

    def ensure_instrument(self, code: str, name: str = "", market: str = "", saa: str = "") -> Symbol:
        code = code.strip().upper()
        if code in self.series and code in self.symbols:
            return self.symbols[code]
        if not self._live_feed():
            raise KeyError(code)
        market = (market or "").strip().upper()
        name = (name or "").strip()
        series = None
        if saa or is_wealth_code(code) or (market == "F" and not is_fund_code(code)):
            label = name or wealth_name(code) or code
            symbol = Symbol(code, label, "F", "银行理财", 1.0, "drift")
            if saa:
                from backend.wealth_feed import _SAA

                _SAA[code] = saa.strip().upper()
            series = load_wealth_nav(symbol)
            if series is not None:
                symbol = series.symbol
        elif market in ("A", "HK", "US") or (market == "F" and is_exchange_fund(code)):
            if market not in MARKETS:
                raise KeyError(code)
            symbol = Symbol(code, name or code, market, "搜索", 1.0, "drift")
            series = live_feed._load_one(symbol)[1]
        elif is_fund_code(code) and not is_exchange_fund(code):
            profile_name, _rate = fund_profile(code)
            symbol = Symbol(code, name or profile_name or code, "F", "场外基金", 1.0, "drift")
            with httpx.Client(timeout=live_feed.TIMEOUT, headers=live_feed.HEADERS, follow_redirects=True) as client:
                series = live_feed.load_fund_nav(symbol, client)
        else:
            raise KeyError(code)
        if series is None:
            raise KeyError(code)
        self.symbols[code] = series.symbol
        self.series[code] = series
        self.qfq[code] = make_frame(series, "qfq")
        self.hfq[code] = make_frame(series, "hfq")
        return series.symbol

    def ensure_saved_instruments(self) -> None:
        if not self._live_feed():
            return
        codes = set(self.watch) | {str(fill.get("code") or "") for fill in self.portfolio_fills}
        codes |= {str(note.get("code") or "") for note in self.notifications if isinstance(note, dict)}
        for code in codes:
            if not code or code in self.series:
                continue
            fill = next((row for row in self.portfolio_fills if row.get("code") == code), None)
            try:
                self.ensure_instrument(
                    code,
                    name=str((fill or {}).get("name") or ""),
                    market=str((fill or {}).get("market") or ""),
                )
            except KeyError:
                continue

    def add_watch(self, code: str, group: str = "观察池") -> None:
        if code not in self.symbols or code not in self.series:
            self.ensure_instrument(code)
        if code not in self.symbols:
            raise KeyError(code)
        self.watch[code] = {"group": group, "note": "", "star": False}
        self.refresh_screens()

    def remove_watch(self, code: str) -> None:
        self.watch.pop(code, None)
        self.refresh_screens()

    def _series_marks(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for code, series in self.series.items():
            if series.raw_close:
                out[code] = float(series.raw_close[-1])
        return out

    def portfolio_view(self) -> dict:
        series_px = self._series_marks()
        fills = self.portfolio_fills
        needed = fx_lib.needs_fx(fills)
        book = fx_lib.book_for(fills) if needed else None
        fx_info = book.payload(needed=True) if book is not None else fx_lib.cny_payload()
        fx_of = book.rate if book is not None and fx_info.get("ok") else None
        converted = (not needed) or bool(fx_of)
        try:
            positions, summary = portfolio_lib.positions_from_fills(
                fills,
                marks=self.portfolio_marks,
                series_price=series_px,
                fx_of=fx_of,
            )
        except ValueError:
            converted = False
            fx_of = None
            positions, summary = portfolio_lib.positions_from_fills(
                fills,
                marks=self.portfolio_marks,
                series_price=series_px,
            )
        end = None
        for info in self.health.values():
            if info.get("as_of"):
                end = info["as_of"]
                break
        try:
            curve = portfolio_lib.equity_curve(
                fills,
                series_map=self.series,
                marks=self.portfolio_marks,
                end=end,
                fx_of=fx_of if converted else None,
            )
        except ValueError:
            converted = False
            curve = portfolio_lib.equity_curve(
                fills,
                series_map=self.series,
                marks=self.portfolio_marks,
                end=end,
            )
            positions, summary = portfolio_lib.positions_from_fills(
                fills,
                marks=self.portfolio_marks,
                series_price=series_px,
            )
        summary["converted"] = converted
        summary["base"] = "CNY" if converted else ""
        try:
            summary.update(
                portfolio_lib.day_change(
                    fills,
                    series_map=self.series,
                    equity_now=float(summary.get("equity") or 0.0),
                    as_of=end,
                    fx_of=fx_of if converted else None,
                )
            )
        except ValueError:
            summary["day_pnl"] = None
            summary["day_pnl_pct"] = None
            summary["day_pnl_prev"] = None
            summary["day_pnl_date"] = end
        shown = []
        for row in sorted(fills, key=lambda item: (item["date"], item["id"]), reverse=True):
            item = dict(row)
            item["cur"] = fx_lib.currency_of(str(item.get("market") or "A"))
            shown.append(item)
        return {
            "summary": summary,
            "positions": positions,
            "fills": shown,
            "curve": curve,
            "as_of": end,
            "fx": fx_info,
        }

    def add_portfolio_fill(self, raw: dict) -> dict:
        code = str(raw.get("code") or "").strip().upper()
        symbol = self.symbols.get(code)
        payload = dict(raw)
        if symbol is not None:
            if not str(payload.get("name") or "").strip():
                payload["name"] = symbol.name
            if not str(payload.get("market") or "").strip():
                payload["market"] = symbol.market
            if payload.get("price") in (None, "", 0, "0"):
                series = self.series.get(code)
                if series and series.raw_close:
                    payload["price"] = series.raw_close[-1]
        market = str(payload.get("market") or "A").strip().upper() or "A"
        if market not in MARKETS:
            raise ValueError("市场只能是 A / HK / US / 基金")
        payload["market"] = market
        if code not in self.series and self._live_feed():
            try:
                self.ensure_instrument(code, name=str(payload.get("name") or ""), market=market)
            except KeyError:
                pass
        auto_fee = bool(payload.pop("auto_fee", False)) or payload.get("fee") is None
        if auto_fee:
            price = float(payload.get("price") or 0)
            qty = float(payload.get("qty") or 0)
            payload["fee"] = instrument_fee(code, market, str(payload.get("side") or "buy"), price * qty)[0]
        fill_id = portfolio_lib.new_fill_id(self.portfolio_fills, self.now)
        fill = portfolio_lib.normalize_fill(payload, fill_id=fill_id)
        trial = self.portfolio_fills + [fill]
        portfolio_lib.positions_from_fills(trial)  # 校验可卖数量等
        self.portfolio_fills = trial
        if fill["code"] not in self.series:
            self.portfolio_marks[fill["code"]] = float(fill["price"])
        return fill

    def remove_portfolio_fill(self, fill_id: str) -> None:
        remain = [row for row in self.portfolio_fills if row.get("id") != fill_id]
        if len(remain) == len(self.portfolio_fills):
            raise KeyError(fill_id)
        portfolio_lib.positions_from_fills(remain)
        self.portfolio_fills = remain

    def set_portfolio_mark(self, code: str, price: float) -> None:
        code = code.strip().upper()
        if price <= 0:
            raise ValueError("标记价格必须大于 0")
        self.portfolio_marks[code] = float(price)

    def clear_portfolio_mark(self, code: str) -> None:
        self.portfolio_marks.pop(code.strip().upper(), None)

    def set_notify_status(self, nid: str, action: str) -> dict:
        note = next(item for item in self.notifications if item["id"] == nid)
        if action == "pause":
            if note["st"] == "失效":
                raise ValueError("失效条件不能改为暂停")
            note["st"] = "暂停"
            note["next"] = "—"
        elif action == "rearm":
            if note["st"] == "失效":
                raise ValueError("失效条件不能重新武装")
            note["st"] = "已重新武装"
            note["next"] = "下一交易日收盘后"
            note["snapshot"] = None
        elif action == "check":
            if note["st"] in ("启用", "已重新武装"):
                symbol = self.symbols[note["code"]]
                as_of = self.health[symbol.market].get("screen_date")
                if as_of:
                    self._check_one(note, as_of)
        return note

    def create_sim(
        self,
        name: str,
        version: str,
        initial: float,
        market: str,
        scope: str = "全市场样本",
        costs: dict | None = None,
    ) -> dict:
        running = sum(1 for sim in self.sims if sim["status"] == "运行中")
        if running >= 5:
            raise ValueError("运行中的模拟盘已达 5 个上限")
        if initial < 10000:
            raise ValueError("初始资金下限 1 万")
        self.version(version)
        if scope not in ("全市场样本", "自选股"):
            scope = "全市场样本"
        dates = self._dates(market)
        if len(dates) < 10:
            raise ValueError("样本交易日不足，无法启动")
        sid = f"sim-{len(self.sims)+1:02d}"
        sim = self._make_sim(
            sid,
            name.strip()[:40] or "未命名",
            version,
            initial,
            market,
            dates[-40],
            dates[-1],
            "运行中",
            scope,
            costs=costs,
        )
        self.sims.insert(0, sim)
        return sim

    def tick_sims(self) -> int:
        """把运行中的模拟盘推进到最新交易日，供后台定时任务调用。"""
        changed = 0
        for index, sim in enumerate(list(self.sims)):
            if sim.get("status") != "运行中":
                continue
            market = sim.get("market") or "A"
            dates = self._dates(market)
            if len(dates) < 10:
                continue
            latest = dates[-1]
            if sim.get("end") == latest and sim.get("stat"):
                sim["last_run"] = self.now.strftime("%Y-%m-%d %H:%M")
                continue
            start = sim.get("start") or dates[-40]
            rebuilt = self._make_sim(
                sim["id"],
                sim.get("name") or "未命名",
                sim["version"],
                float(sim.get("initial") or 100000),
                market,
                start,
                latest,
                "运行中",
                sim.get("scope") or "全市场样本",
                costs=sim.get("costs"),
            )
            self.sims[index] = rebuilt
            changed += 1
        return changed


def _cost_note(costs: dict) -> str:
    commission = float(costs.get("commission") or 0) * 10000
    slip = float(costs.get("slippage") or 0) * 10000
    stamp = float(costs.get("stamp_sell") or 0) * 1000
    return f"佣金万{commission:g} · 印花千{stamp:g} · 滑点{slip:g}bps"


def _num(value):
    if value is None:
        return None
    return round(float(value), 4)


def _signed_money(value: float) -> str:
    sign = "+" if value > 0 else ("-" if value < 0 else "")
    return f"{sign}{_px(abs(value))}" if value != 0 else "0"


def _positions_from_trades(trades: list[dict] | None, initial: float) -> tuple[float, list[dict]]:
    if not trades:
        return initial, []
    cash = initial
    book: dict[str, dict] = {}
    for trade in trades:
        code = trade["c"]
        fee = float(trade.get("fee") or 0)
        if trade["dir"] == "买入":
            cash -= trade["amt"] + fee
            held = book.setdefault(code, {"c": code, "n": trade["n"], "shares": 0, "cost": 0.0})
            held["shares"] += trade["q"]
            held["cost"] += trade["amt"] + fee
        else:
            cash += trade["amt"] - fee
            held = book.get(code)
            if not held or held["shares"] <= 0:
                continue
            portion = min(1.0, trade["q"] / held["shares"])
            held["cost"] -= held["cost"] * portion
            held["shares"] -= trade["q"]
            if held["shares"] <= 0:
                book.pop(code, None)
    return round(cash, 2), list(book.values())
