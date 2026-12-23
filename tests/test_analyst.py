"""指标、交易日、复权、筛选契约和撮合的回归。"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from datetime import datetime
from zoneinfo import ZoneInfo

_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_DB.close()
os.environ["ANALYST_DB"] = _DB.name
os.environ["ANALYST_FEED"] = "sample"  # 单测固定本地样本，不读真实行情种子
os.environ.pop("TUSHARE_TOKEN", None)

from backend.engines import Broker, Frame, _fill_pending, _sellable, rank_candidates
from backend.indicators import cross_up, rsi, sma, volume_ratio
from backend.markets import MARKETS, resolve_trading_day, trade_cost
from backend.service import World, content_hash
from backend.store import load_user_state, save_user_state
from backend.universe import Symbol, hfq_closes, qfq_closes


def _frame(dates, opens, highs, lows, closes, volume) -> Frame:
    return Frame(
        dates=dates,
        open=opens,
        high=highs,
        low=lows,
        close=closes,
        volume=volume,
        ma={},
        rsi={},
        dif=[None] * len(dates),
        dea=[None] * len(dates),
        hist=[None] * len(dates),
        vr=[None] * len(dates),
        by_date={d: i for i, d in enumerate(dates)},
    )


class AnalystTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        now = datetime(2026, 12, 15, 12, 39, tzinfo=ZoneInfo("Asia/Shanghai"))
        cls.world = World(now)
        cls.boot = cls.world.snapshot()

    def test_indicator_prefix_stable(self):
        data = [float(i) for i in range(1, 40)]
        longer = data + [100.0]
        base, extra = sma(data, 5), sma(longer, 5)
        self.assertEqual(base[20], extra[20])
        self.assertIsNone(base[2])
        base_rsi, extra_rsi = rsi(data, 6), rsi(longer, 6)
        self.assertAlmostEqual(base_rsi[20], extra_rsi[20])
        self.assertIsNone(rsi([1, 2, 3], 6)[2])

    def test_trading_day_at_sample_clock(self):
        now = datetime(2026, 12, 15, 12, 39, tzinfo=ZoneInfo("Asia/Shanghai"))
        a = resolve_trading_day("A", now)
        us = resolve_trading_day("US", now)
        self.assertEqual(a["state"], "intraday")
        self.assertEqual(a["screen_date"], "2026-12-14")
        self.assertEqual(us["state"], "updated")
        self.assertEqual(us["screen_date"], "2026-12-14")

    def test_screen_contract(self):
        rows = self.world.screen_runs["f1"]["rows"]
        codes = {row["code"] for row in rows}
        self.assertIn("600519", codes)
        self.assertIn("000858", codes)
        self.assertIn("00700", codes)
        self.assertIn("AAPL", codes)
        self.assertNotIn("600104", codes)
        self.assertNotIn("301999", codes)
        for row in rows:
            self.assertTrue(row["hits"])
            self.assertIsNone(row["sentiment"])
        quote = self.world.snapshot()["quotes"]["600519"]
        self.assertEqual(quote["news"], [])
        self.assertIsNone(quote["sentiment"])
        self.assertEqual(self.boot["sims"], [])
        self.assertEqual(self.boot["notifs"], [])

    def test_rank_stays_inside_candidates(self):
        picked = rank_candidates(
            [
                {"code": "600519", "market": "A", "hits": [{"text": "RSI(6) 20.0 < 30", "kind": "p"}], "sentiment": 72},
                {"code": "00700", "market": "HK", "hits": [{"text": "MA5 上穿 MA10", "kind": "p"}], "sentiment": None},
            ]
        )
        self.assertEqual({item["code"] for item in picked}, {"600519", "00700"})
        hk = next(item for item in picked if item["code"] == "00700")
        self.assertIn("MA5 上穿 MA10", hk["reason"])
        self.assertIn("舆情未接入", hk["reason"])
        self.assertNotIn("情绪分 0", hk["reason"])

    def test_qfq_rewrites_history_hfq_does_not(self):
        series = self.world.series["000858"]
        q = series.adjusted("qfq")[3]
        self.assertAlmostEqual(q[-1], series.symbol.last, places=2)
        self.assertEqual(series.adj[0], 1.0)
        self.assertEqual(series.adj[-1], 2.0)
        bumped = series.adj[:-1] + [4.0]
        old_h = hfq_closes(series.raw_close, series.adj)
        new_h = hfq_closes(series.raw_close, bumped)
        old_q = qfq_closes(series.raw_close, series.adj)
        new_q = qfq_closes(series.raw_close, bumped)
        self.assertEqual(old_h[10], new_h[10])
        self.assertNotAlmostEqual(old_q[10], new_q[10])

    def test_version_hash_changes_with_rule(self):
        v3 = self.world.version("v3")
        v2 = self.world.version("v2")
        self.assertNotEqual(v3["hash"], v2["hash"])
        self.assertEqual(len(v3["hash"]), 6)
        again = content_hash({k: v for k, v in v3.items() if k not in ("hash", "market", "initial")})
        self.assertEqual(again, v3["hash"])

    def test_backtest_has_round_trips(self):
        stat = self.world.report_pack["A"]["stat"]
        self.assertGreaterEqual(stat["n_trades"], 8)
        self.assertLess(stat["n_trades"], 200)
        self.assertTrue(all(t["d"] for t in stat["broker_trades"]))
        self.assertLess(stat["mdd"], 0)

    def test_notification_fires_once(self):
        note = self.world._notice(
            "n1",
            "600519",
            "贵州茅台",
            [{"id": "rsi", "n": 6, "op": "<", "value": 30}],
            "启用",
            "自定义",
        )
        self.world.notifications = [note]
        self.world.inbox = []
        self.world._replay_notifications()
        self.assertEqual(note["st"], "已触发")
        self.assertIsNotNone(note["snapshot"])
        before = len(self.world.inbox)
        self.world.set_notify_status("n1", "check")
        self.assertEqual(len(self.world.inbox), before)
        self.world.set_notify_status("n1", "rearm")
        self.assertEqual(note["st"], "已重新武装")
        expired = self.world._notice("n-expired", "601318", "中国平安", [{"id": "rsi", "n": 12, "op": "<", "value": 35}], "失效", "自定义")
        self.world.notifications.append(expired)
        with self.assertRaises(ValueError):
            self.world.set_notify_status("n-expired", "rearm")

    def test_limit_up_rejects_and_fees_reduce_cash(self):
        dates = ["2024-01-02", "2024-01-03", "2024-01-04"]
        symbol = Symbol("600519", "贵州茅台", "A", "白酒", 10, "drift", lot=100)
        limit = _frame(dates, [10, 11, 11], [10.1, 11, 11.2], [9.9, 11, 10.8], [10, 11, 11], [1e6, 1e6, 1e6])
        strategy = {"market": "A", "version": "v3", "initial": 1_000_000, "volume_cap": 0.1, "loss_freeze": (3, 10)}
        broker = Broker(cash=1_000_000)
        _fill_pending(
            broker,
            [{"code": "600519", "side": "buy", "shares": 100, "est_px": 10}],
            {"600519": limit},
            {"600519": symbol},
            strategy,
            dates,
            1,
        )
        self.assertFalse(broker.trades)
        self.assertTrue(any("一字涨停" in row["r"] for row in broker.rejects))

        flat = _frame(dates, [10, 10, 10], [10.2, 10.2, 10.2], [9.8, 9.8, 9.8], [10, 10, 10], [1e6, 1e6, 1e6])
        book = Broker(cash=1_000_000)
        _fill_pending(book, [{"code": "600519", "side": "buy", "shares": 100, "est_px": 10}], {"600519": flat}, {"600519": symbol}, strategy, dates, 1)
        _fill_pending(book, [{"code": "600519", "side": "sell", "shares": 100, "est_px": 10}], {"600519": flat}, {"600519": symbol}, strategy, dates, 2)
        self.assertEqual(len(book.trades), 2)
        self.assertLess(book.cash, 1_000_000)
        self.assertAlmostEqual(book.trades[0]["p"], 10 * (1 + MARKETS["A"].slippage), places=4)
        self.assertAlmostEqual(book.trades[1]["p"], 10 * (1 - MARKETS["A"].slippage), places=4)
        self.assertGreater(trade_cost("A", 1000, "buy"), 0)
        self.assertGreater(trade_cost("A", 1000, "sell"), trade_cost("A", 1000, "buy"))

    def test_volume_ratio_excludes_today_and_cross_uses_neighbors(self):
        ratios = volume_ratio([10, 10, 10, 10, 10, 50], 5)
        self.assertIsNone(ratios[4])
        self.assertAlmostEqual(ratios[5], 5.0)
        fast = [1.0, 1.0, 3.0, 0.0]
        slow = [2.0, 2.0, 2.0, 2.0]
        self.assertFalse(cross_up(fast, slow, 1))
        self.assertTrue(cross_up(fast, slow, 2))
        self.assertFalse(cross_up(fast, slow, 3))

    def test_min_commission_settlement_and_raw_bars(self):
        self.assertEqual(trade_cost("A", 100, "buy"), 5.0)
        self.assertEqual(MARKETS["HK"].settlement, "T+2 交收")
        self.assertEqual(MARKETS["F"].stamp_sell, 0.0)
        self.assertFalse(_sellable("HK", 0, 1))
        self.assertTrue(_sellable("HK", 0, 2))
        self.assertTrue(_sellable("A", 0, 1))
        self.assertTrue(_sellable("F", 0, 1))
        series = self.world.series["000858"]
        raw_close = series.adjusted("raw")[3]
        qfq_close = series.adjusted("qfq")[3]
        self.assertAlmostEqual(raw_close[-1], qfq_close[-1], places=2)
        self.assertNotAlmostEqual(raw_close[10], qfq_close[10], places=2)

    def test_tushare_code_map_and_fallback_without_token(self):
        from backend import tushare_client
        from backend.universe import SYMBOLS

        a = next(s for s in SYMBOLS if s.code == "600519")
        hk = next(s for s in SYMBOLS if s.code == "01810")
        us = next(s for s in SYMBOLS if s.code == "AAPL")
        etf = next(s for s in SYMBOLS if s.code == "510300")
        ofund = next(s for s in SYMBOLS if s.code == "110022")
        self.assertEqual(tushare_client.ts_code(a), "600519.SH")
        self.assertEqual(tushare_client.ts_code(hk), "01810.HK")
        self.assertEqual(tushare_client.ts_code(us), "AAPL")
        self.assertEqual(tushare_client.ts_code(etf), "510300.SH")
        self.assertEqual(tushare_client.ts_code(ofund), "110022.OF")
        self.assertTrue(tushare_client.is_exchange_fund("510300"))
        self.assertFalse(tushare_client.is_exchange_fund("110022"))
        self.assertEqual(self.world.source, "本地研究样本")
        self.assertTrue(any(s.code == "SPCX" for s in SYMBOLS))
        self.assertIn("F", MARKETS)
        self.assertEqual(MARKETS["F"].currency, "CNY")
        self.assertIn("510300", self.world.series)
        self.assertIn("110022", self.world.series)

    def test_sim_detail_lists_every_trade_and_assets(self):
        if not any(row.get("trade_n", 0) > 0 for row in self.world.snapshot()["sims"]):
            dates = self.world._dates("A")
            self.world.sims.append(self.world._make_sim(
                "sim-detail", "明细试跑", "v3", 1_000_000, "A", dates[-80], dates[-1], "运行中", "全市场样本"
            ))
        card = next(row for row in self.world.snapshot()["sims"] if row.get("trade_n", 0) > 0)
        self.assertGreaterEqual(card["trade_n"], 1)
        self.assertEqual(len([row for row in card["orders"] if row["st"] == "已成交"]), card["trade_n"])
        self.assertIn("as_of", card)
        self.assertTrue(card["eq"])
        self.assertTrue(card["cash"])
        self.assertIn("amt", card["orders"][0])
        self.assertIn("fee", card["orders"][0])

    def test_create_sim_with_model_and_costs_and_tick(self):
        from backend.markets import cost_params

        costs = cost_params("A", {"commission": 0.0003, "slippage": 0.001})
        sim = self.world.create_sim("成本试跑", "v2", 200000, "A", "全市场样本", costs)
        self.assertEqual(sim["version"], "v2")
        self.assertAlmostEqual(sim["costs"]["commission"], 0.0003)
        self.assertAlmostEqual(sim["costs"]["slippage"], 0.001)
        card = next(row for row in self.world.snapshot()["sims"] if row["id"] == sim["id"])
        self.assertIn("万3", card["cost_note"])
        # 已是最新交易日时 tick 不强制重建，但应更新 last_run
        before = sim["end"]
        self.world.tick_sims()
        again = next(item for item in self.world.sims if item["id"] == sim["id"])
        self.assertEqual(again["end"], before)
        self.assertTrue(again.get("last_run"))

    def test_model_file_is_rules_not_code(self):
        from backend.modelfile import compile_model, example_model

        model = compile_model(example_model())
        self.assertRegex(model["version"], r"^m[0-9a-f]{6}$")
        self.assertEqual(compile_model(example_model())["version"], model["version"])
        with self.assertRaises(ValueError) as caught:
            compile_model({"entry": [{"id": "exec", "source": "os.system('ls')"}]})
        self.assertIn("不执行代码", str(caught.exception))

    def test_restore_drops_seeded_demo_sims_and_notes(self):
        again = World(datetime(2026, 12, 15, 12, 39, tzinfo=ZoneInfo("Asia/Shanghai")))
        user_note = again.add_notification("600519")
        again.restore_state({
            "watch": again.watch,
            "notifications": [
                {
                    "id": "n1",
                    "code": "600519",
                    "cond": "RSI(6) < 30",
                    "src": "策略 v3",
                    "obj": "600519 贵州茅台",
                    "entry": [{"id": "rsi", "n": 6, "op": "<", "value": 30}],
                    "st": "启用",
                },
                user_note,
            ],
            "inbox": [{"id": "in-n1-2026-12-14", "title": "demo", "detail": "", "time": "", "tag": "已触发", "read": False}],
            "sims": [
                {"id": "sim-01", "name": "金叉超卖 · 全A", "version": "v3", "market": "A", "initial": 1000000, "status": "运行中", "scope": "全市场样本"},
                {"id": "sim-01", "name": "新建模拟盘", "version": "v3", "market": "A", "initial": 1000000, "status": "运行中", "scope": "自选股", "start": again._dates("A")[-40], "end": again._dates("A")[-1]},
            ],
        })
        self.assertEqual([note["id"] for note in again.notifications], [user_note["id"]])
        self.assertEqual(again.notifications[0]["cond"], user_note["cond"])
        self.assertEqual([sim["name"] for sim in again.sims], ["新建模拟盘"])
        self.assertFalse(any(str(item.get("id") or "").startswith("in-n1-") for item in again.inbox))

    def test_watch_survives_a_new_world(self):
        self.world.add_watch("600900", "持久化")
        save_user_state(7, self.world.export_state())
        self.assertIn("600900", load_user_state(7)["watch"])
        again = World(datetime(2026, 12, 15, 12, 39, tzinfo=ZoneInfo("Asia/Shanghai")))
        again.restore_state(load_user_state(7))
        codes = {row["c"] for row in again.snapshot()["watch"]}
        self.assertIn("600900", codes)

    def test_portfolio_buy_sell_pnl_and_curve(self):
        from backend import portfolio as portfolio_lib

        with self.assertRaises(ValueError):
            portfolio_lib.normalize_fill(
                {"side": "buy", "code": "510300", "name": "x", "market": "F", "date": "2099-01-01", "price": 4.0, "qty": 1, "fee": 0},
                fill_id="future",
            )
        fills = [
            portfolio_lib.normalize_fill(
                {"side": "buy", "code": "510300", "name": "沪深300ETF", "market": "F", "date": "2026-01-05", "price": 4.0, "qty": 1000, "fee": 5},
                fill_id="b1",
            ),
            portfolio_lib.normalize_fill(
                {"side": "buy", "code": "510300", "name": "沪深300ETF", "market": "F", "date": "2026-02-05", "price": 4.2, "qty": 500, "fee": 3},
                fill_id="b2",
            ),
            portfolio_lib.normalize_fill(
                {"side": "sell", "code": "510300", "name": "沪深300ETF", "market": "F", "date": "2026-03-05", "price": 4.5, "qty": 800, "fee": 4},
                fill_id="s1",
            ),
        ]
        positions, summary = portfolio_lib.positions_from_fills(fills, marks={"510300": 4.6})
        self.assertEqual(len(positions), 1)
        self.assertAlmostEqual(positions[0]["qty"], 700)
        self.assertGreater(summary["realized"], 0)
        self.assertAlmostEqual(summary["equity"], summary["cash"] + summary["market_value"], places=2)
        with self.assertRaises(ValueError):
            portfolio_lib.positions_from_fills(
                fills
                + [
                    portfolio_lib.normalize_fill(
                        {"side": "sell", "code": "510300", "name": "x", "market": "F", "date": "2026-04-01", "price": 4.6, "qty": 9999, "fee": 0},
                        fill_id="bad",
                    )
                ]
            )
        self.world.add_portfolio_fill(
            {"side": "buy", "code": "600519", "date": "2026-06-02", "price": 1400, "qty": 100, "fee": 5}
        )
        self.world.add_portfolio_fill(
            {"side": "sell", "code": "600519", "date": "2026-07-02", "price": 1500, "qty": 100, "fee": 5}
        )
        view = self.world.portfolio_view()
        self.assertGreaterEqual(view["summary"]["fill_n"], 2)
        self.assertGreater(view["summary"]["realized"], 0)
        self.assertTrue(view["curve"]["dates"])
        self.assertEqual(len(view["curve"]["dates"]), len(view["curve"]["equity"]))
        exported = self.world.export_state()
        self.assertTrue(exported["portfolio_fills"])
        clone = World(datetime(2026, 12, 15, 12, 39, tzinfo=ZoneInfo("Asia/Shanghai")))
        clone.restore_state(exported)
        self.assertEqual(len(clone.portfolio_fills), len(self.world.portfolio_fills))

    def test_portfolio_day_pnl_uses_prior_close(self):
        from backend import portfolio as portfolio_lib

        class _Series:
            def __init__(self, dates, closes):
                self.dates = dates
                self.raw_close = closes

        series = {"510300": _Series(["2026-06-01", "2026-06-02", "2026-06-03"], [4.0, 4.2, 4.5])}
        held = [
            portfolio_lib.normalize_fill(
                {"side": "buy", "code": "510300", "name": "沪深300ETF", "market": "F", "date": "2026-06-01", "price": 4.0, "qty": 1000, "fee": 0},
                fill_id="d1",
            )
        ]
        # 6-02 收盘权益 200，当前按 4.5 盯市，权益 500，今日盈亏 300
        change = portfolio_lib.day_change(held, series_map=series, equity_now=500, as_of="2026-06-03")
        self.assertEqual(change["day_pnl_prev"], "2026-06-02")
        self.assertEqual(change["day_pnl_date"], "2026-06-03")
        self.assertAlmostEqual(change["day_pnl"], 300)
        self.assertAlmostEqual(change["day_pnl_pct"], round(300 / 4200, 6))

        bought_today = held + [
            portfolio_lib.normalize_fill(
                {"side": "buy", "code": "510300", "name": "沪深300ETF", "market": "F", "date": "2026-06-03", "price": 4.4, "qty": 100, "fee": 0},
                fill_id="d2",
            )
        ]
        # 昨日 1000 股按 4.2，权益 200；今日再买 100 股并按 4.5 盯市，权益 510
        added = portfolio_lib.day_change(bought_today, series_map=series, equity_now=510, as_of="2026-06-03")
        self.assertAlmostEqual(added["day_pnl"], 310)

        view = self.world.portfolio_view()
        self.assertIn("day_pnl", view["summary"])

    def test_fx_parse_and_weekend_rate(self):
        from backend import fx as fx_lib

        raw = (
            'v_fxUSDCNY="310~美元人民币~USDCNY~6.7030~0~20261219030456~6.7052~6.7060~6.7093~6.7005~6.7030~6.7063~-0.0022~-0.03~0.32~0.59~0.47~-0.04~-4.06~7.0422~6.6449~2026-12-18";\n'
            'v_fxHKDCNY="310~港币人民币~HKDCNY~0.8553~0~20261219055600~0.8558~0.8558~0.8562~0.8550~0.8553~0.8559~-0.0005~-0.06~0.26~0.59~0.53~0.11~-4.69~0.9048~0.8465~2026-12-18";'
        )
        rates, as_of = fx_lib.parse_tencent(raw.encode("gbk"))
        self.assertAlmostEqual(rates["USD"], 6.7030)
        self.assertAlmostEqual(rates["HKD"], 0.8553)
        self.assertEqual(as_of, "2026-12-18")
        history = {"2026-12-04": 0.85151, "2026-12-07": 0.85087}
        self.assertAlmostEqual(fx_lib.rate_on(history, "2026-12-06", 0.9), 0.85151)
        self.assertAlmostEqual(fx_lib.rate_on({}, "2026-12-06", 0.9), 0.9)

    def test_portfolio_converts_foreign_holdings_to_cny(self):
        from backend import fx as fx_lib
        from backend import portfolio as portfolio_lib

        fills = [
            portfolio_lib.normalize_fill(
                {"side": "buy", "code": "00700", "name": "腾讯控股", "market": "HK", "date": "2026-12-04", "price": 400, "qty": 100, "fee": 50},
                fill_id="hk1",
            ),
            portfolio_lib.normalize_fill(
                {"side": "buy", "code": "AAPL", "name": "苹果", "market": "US", "date": "2026-12-07", "price": 200, "qty": 10, "fee": 1},
                fill_id="us1",
            ),
            portfolio_lib.normalize_fill(
                {"side": "buy", "code": "600519", "name": "贵州茅台", "market": "A", "date": "2026-12-07", "price": 1400, "qty": 1, "fee": 5},
                fill_id="a1",
            ),
        ]
        book = fx_lib.FxBook(
            {"ok": True, "USD": 7.0, "HKD": 0.90, "as_of": "2026-12-18", "source": "test"},
            {"USD": {"2026-12-07": 7.2}, "HKD": {"2026-12-04": 0.85}},
        )
        positions, summary = portfolio_lib.positions_from_fills(
            fills,
            marks={"00700": 420, "AAPL": 210, "600519": 1500},
            fx_of=book.rate,
        )
        by_code = {row["c"]: row for row in positions}
        self.assertAlmostEqual(by_code["00700"]["avg"], 400.5)
        self.assertAlmostEqual(by_code["00700"]["mark"], 420)
        self.assertAlmostEqual(by_code["00700"]["mv_native"], 42000)
        self.assertAlmostEqual(by_code["00700"]["cost"], 40050 * 0.85, places=2)
        self.assertAlmostEqual(by_code["00700"]["mv"], 42000 * 0.90, places=2)
        self.assertAlmostEqual(by_code["AAPL"]["mv"], 2100 * 7.0, places=2)
        self.assertAlmostEqual(by_code["AAPL"]["cost"], 2001 * 7.2, places=2)
        self.assertAlmostEqual(by_code["600519"]["mv"], 1500, places=2)
        self.assertAlmostEqual(by_code["600519"]["avg"], 1405)
        cash = -(40050 * 0.85 + 2001 * 7.2 + 1405)
        self.assertAlmostEqual(summary["cash"], cash, places=2)
        self.assertAlmostEqual(summary["market_value"], 42000 * 0.90 + 2100 * 7.0 + 1500, places=2)
        self.assertAlmostEqual(summary["equity"], summary["cash"] + summary["market_value"], places=2)
        native_positions, native = portfolio_lib.positions_from_fills(fills, marks={"00700": 420, "AAPL": 210, "600519": 1500})
        self.assertAlmostEqual(native["market_value"], 42000 + 2100 + 1500, places=2)
        self.assertNotAlmostEqual(native["market_value"], summary["market_value"], places=2)
        with self.assertRaises(ValueError):
            portfolio_lib.positions_from_fills(fills, fx_of=lambda market, day: None if market == "US" else 1.0)

        fx_lib.set_override(book)
        try:
            self.world.portfolio_fills = []
            self.world.portfolio_marks = {}
            for fill in fills:
                self.world.portfolio_fills.append(fill)
            self.world.portfolio_marks.update({"00700": 420, "AAPL": 210, "600519": 1500})
            view = self.world.portfolio_view()
            self.assertTrue(view["fx"]["needed"])
            self.assertTrue(view["summary"]["converted"])
            self.assertAlmostEqual(view["summary"]["market_value"], summary["market_value"], places=2)
            self.assertEqual(view["positions"][0]["cur"] in ("HKD", "USD", "CNY"), True)
            apple = next(row for row in view["fills"] if row["code"] == "AAPL")
            self.assertEqual(apple["cur"], "USD")
            self.assertAlmostEqual(apple["price"], 200)
        finally:
            fx_lib.set_override(None)
            self.world.portfolio_fills = []
            self.world.portfolio_marks = {}

    def test_portfolio_keeps_cny_when_fx_missing(self):
        from backend import fx as fx_lib

        fx_lib.set_override(fx_lib.FxBook({"ok": False, "USD": None, "HKD": None}, {}))
        try:
            self.world.portfolio_fills = [
                {
                    "id": "usmiss",
                    "side": "buy",
                    "code": "AAPL",
                    "name": "苹果",
                    "market": "US",
                    "date": "2026-12-07",
                    "price": 200,
                    "qty": 2,
                    "fee": 1,
                    "note": "",
                }
            ]
            self.world.portfolio_marks = {"AAPL": 200}
            view = self.world.portfolio_view()
            self.assertFalse(view["fx"]["ok"])
            self.assertFalse(view["summary"]["converted"])
            self.assertAlmostEqual(view["positions"][0]["mark"], 200)
            self.assertAlmostEqual(view["positions"][0]["mv"], 400)
        finally:
            fx_lib.set_override(None)
            self.world.portfolio_fills = []
            self.world.portfolio_marks = {}


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        db.close()
        os.environ["ANALYST_DB"] = db.name
        from fastapi.testclient import TestClient

        from backend.app import app, reset_world

        reset_world()
        cls.client = TestClient(app)
        created = cls.client.post("/api/auth/register", json={"username": "tester", "password": "secret12"})
        if created.status_code != 200:
            raise AssertionError(created.text)

    def test_register_login_and_separate_ledgers(self):
        from fastapi.testclient import TestClient

        from backend.app import app

        anon = TestClient(app)
        self.assertEqual(anon.get("/api/bootstrap").status_code, 401)
        self.assertIsNone(anon.get("/api/auth/me").json()["user"])
        short = anon.post("/api/auth/register", json={"username": "ab", "password": "short"})
        self.assertEqual(short.status_code, 400)
        taken = anon.post("/api/auth/register", json={"username": "Tester", "password": "secret12"})
        self.assertEqual(taken.status_code, 409)
        bad = anon.post("/api/auth/login", json={"username": "nobody", "password": "secret12"})
        self.assertEqual(bad.status_code, 401)
        self.assertEqual(bad.json()["detail"], "用户名或密码不正确")
        logged = anon.post("/api/auth/login", json={"username": "tester", "password": "secret12"})
        self.assertEqual(logged.status_code, 200)
        self.assertEqual(logged.json()["user"]["name"], "tester")
        self.assertNotIn("secret12", logged.text)
        with sqlite3.connect(os.environ["ANALYST_DB"]) as conn:
            stored = conn.execute("SELECT password_hash FROM users").fetchall()
            tokens = [row[0] for row in conn.execute("SELECT token_hash FROM sessions")]
        self.assertTrue(stored)
        self.assertTrue(all("secret12" not in row[0] for row in stored))
        cookie = anon.cookies.get("analyst_session")
        self.assertTrue(cookie)
        self.assertTrue(all(cookie not in token for token in tokens))
        anon.post("/api/auth/logout")
        self.assertEqual(anon.get("/api/bootstrap").status_code, 401)

        alpha = TestClient(app)
        beta = TestClient(app)
        self.assertEqual(alpha.post("/api/auth/register", json={"username": "alpha01", "password": "secret12"}).status_code, 200)
        self.assertEqual(beta.post("/api/auth/register", json={"username": "beta01", "password": "secret12"}).status_code, 200)
        added = alpha.post("/api/watch", json={"code": "600900", "group": "甲"})
        self.assertEqual(added.status_code, 200)
        beta_watch = beta.get("/api/bootstrap").json()["watch"]
        self.assertFalse(any(row["c"] == "600900" for row in beta_watch))
        self.assertTrue(any(row["c"] == "600900" for row in alpha.get("/api/bootstrap").json()["watch"]))

    def test_imported_model_runs_in_backtest_and_sim(self):
        from fastapi.testclient import TestClient

        from backend.app import app
        from backend.modelfile import example_model

        sample = example_model()
        rejected = self.client.post("/api/models", json={"entry": [{"id": "exec", "source": "print(1)"}]})
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("不执行代码", rejected.json()["detail"])
        imported = self.client.post("/api/models", json=sample)
        self.assertEqual(imported.status_code, 200)
        version = imported.json()["imported"]
        self.assertTrue(version.startswith("m"))
        self.assertIn(version, [row["v"] for row in imported.json()["versions"]])
        self.assertEqual(self.client.post("/api/models", json=sample).json()["imported"], version)
        report = self.client.get("/api/report", params={"market": "A", "version": version})
        self.assertEqual(report.status_code, 200, report.text)
        self.assertEqual(report.json()["version"], version)
        self.assertNotIn("12.40", report.json()["ann"])
        self.assertIn("28", str(report.json()["rules"]))
        started = self.client.post("/api/sim", json={"name": "示例超卖", "version": version, "initial": 1000000, "market": "A"})
        self.assertEqual(started.status_code, 200)
        self.assertTrue(any(sim["v"] == version for sim in started.json()["sims"]))
        other = TestClient(app)
        self.assertEqual(other.post("/api/auth/register", json={"username": "modelb", "password": "secret12"}).status_code, 200)
        other_versions = [row["v"] for row in other.get("/api/bootstrap").json()["versions"]]
        self.assertNotIn(version, other_versions)
        mine = [row["v"] for row in self.client.get("/api/bootstrap").json()["versions"]]
        self.assertIn(version, mine)

    def test_quant_production_model_loads_and_runs(self):
        from backend.modelfile import compile_model
        from backend.quant_model import find_quant_root, quant_production_model, quant_status

        status = self.client.get("/api/models/quant")
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.json()["model_file"])
        self.assertEqual(find_quant_root() is not None, status.json()["found"])

        raw = quant_production_model()
        compiled = compile_model(raw)
        self.assertEqual(compiled["hold"], 20)
        self.assertEqual(compiled["stop"], 0)
        self.assertEqual(compiled["take"], 0)
        self.assertEqual(compiled["max_names"], 10)
        self.assertEqual(compiled["price_max"], 10.0)
        self.assertFalse(compiled["exit_cross"])
        self.assertEqual(compiled["rank"], "rsi_asc")
        self.assertEqual(compiled["initial"], 10000)

        loaded = self.client.post("/api/models/quant")
        self.assertEqual(loaded.status_code, 200, loaded.text)
        version = loaded.json()["imported"]
        self.assertTrue(version.startswith("m"))
        self.assertEqual(loaded.json()["imported_name"], "quant LGB Top10")
        self.assertIn(version, [row["v"] for row in loaded.json()["versions"]])
        self.assertEqual(self.client.post("/api/models/quant").json()["imported"], version)

        report = self.client.get("/api/report", params={"market": "A", "version": version})
        self.assertEqual(report.status_code, 200, report.text)
        body = report.json()
        self.assertEqual(body["version"], version)
        self.assertIn("无止损", str(body["rules"]))
        self.assertIn("无止盈", str(body["rules"]))
        self.assertRegex(body["ann"], r"[+\-−]?\d")
        self.assertIn("笔", body["n"])

        started = self.client.post(
            "/api/sim",
            json={
                "name": "quant LGB Top10",
                "version": version,
                "initial": 10000,
                "market": "A",
                "commission": 0.00025,
                "stamp_sell": 0.0005,
                "slippage": 0.0005,
            },
        )
        self.assertEqual(started.status_code, 200, started.text)
        self.assertTrue(any(sim["v"] == version for sim in started.json()["sims"]))
        self.assertIsInstance(quant_status(), dict)

    def test_watch_notify_quote_report_and_export(self):
        added = self.client.post("/api/watch", json={"code": "600900", "group": "测试"})
        self.assertEqual(added.status_code, 200)
        self.assertTrue(any(row["c"] == "600900" for row in added.json()["watch"]))
        removed = self.client.delete("/api/watch/600900")
        self.assertFalse(any(row["c"] == "600900" for row in removed.json()["watch"]))
        created = self.client.post("/api/notify", json={"code": "600519"})
        self.assertEqual(created.status_code, 200)
        self.assertTrue(any("600519" in item["obj"] for item in created.json()["notifs"]))
        raw = self.client.get("/api/quote/000858", params={"adjust": "raw"})
        qfq = self.client.get("/api/quote/000858", params={"adjust": "qfq"})
        self.assertEqual(raw.status_code, 200)
        self.assertAlmostEqual(raw.json()["bars"][-1]["c"], qfq.json()["bars"][-1]["c"], places=2)
        self.assertTrue(any(abs(a["c"] - b["c"]) > 1 for a, b in zip(raw.json()["bars"], qfq.json()["bars"])))
        report = self.client.get("/api/report", params={"market": "A", "version": "v2"})
        self.assertEqual(report.status_code, 200)
        self.assertEqual(report.json()["version"], "v2")
        self.assertNotIn("12.40", report.json()["ann"])
        exported = self.client.get("/api/export/trades.csv", params={"market": "A"})
        self.assertTrue(exported.text.startswith("date,code,name,side"))
        cleared = self.client.post("/api/inbox/read")
        self.assertEqual(cleared.json()["unread"], 0)

    def test_home_omits_klines_until_quote(self):
        from fastapi.testclient import TestClient

        from backend.app import app

        anon = TestClient(app)
        self.assertEqual(anon.get("/api/home").status_code, 401)
        home = self.client.get("/api/home")
        self.assertEqual(home.status_code, 200)
        payload = home.json()
        self.assertIn("home", payload)
        self.assertIn("rows", payload["home"])
        self.assertNotIn("quotes", payload)
        self.assertNotIn("watch", payload)
        self.assertNotIn("portfolio", payload)
        boot = self.client.get("/api/bootstrap")
        self.assertEqual(boot.status_code, 200)
        self.assertIn("watch", boot.json())
        self.assertNotIn("quotes", boot.json())
        quote = self.client.get("/api/quote/600519")
        self.assertEqual(quote.status_code, 200)
        self.assertGreater(len(quote.json()["bars"]), 0)

    def test_symbol_search_runs_sources_together_and_caches(self):
        from fastapi.testclient import TestClient

        from backend import symbol_search
        from backend.app import app

        symbol_search._SEARCH_CACHE.clear()

        def slow(rows):
            def _inner(_query):
                time.sleep(0.25)
                return [dict(row) for row in rows]
            return _inner

        stock = {"c": "600519", "n": "贵州茅台", "m": "A", "ml": "A 股", "quote": "sh600519"}
        fund = {"c": "110022", "n": "易方达消费", "m": "F", "ml": "基金", "quote": "jj110022"}
        with patch.object(symbol_search, "_tencent_hits", side_effect=slow([stock])), patch.object(
            symbol_search, "_fund_hits", side_effect=slow([fund])
        ), patch.object(symbol_search, "search_wealth", side_effect=slow([])):
            started = time.perf_counter()
            hits = symbol_search.search_symbols("600519")
            elapsed = time.perf_counter() - started
            again = symbol_search.search_symbols("600519")
        self.assertLess(elapsed, 0.55)
        self.assertEqual([row["c"] for row in hits], ["600519", "110022"])
        self.assertEqual(again, hits)
        anon = TestClient(app)
        self.assertEqual(anon.get("/api/symbols/search", params={"q": "600519"}).status_code, 401)

    def test_portfolio_api_persists_per_user(self):
        from fastapi.testclient import TestClient

        from backend.app import app

        boot = self.client.get("/api/bootstrap")
        self.assertEqual(boot.status_code, 200)
        self.assertIn("portfolio", boot.json())
        bought = self.client.post(
            "/api/portfolio/fill",
            json={
                "side": "buy",
                "code": "510300",
                "name": "沪深300ETF",
                "market": "F",
                "date": "2026-06-03",
                "price": 4.2,
                "qty": 1000,
                "fee": 5,
            },
        )
        self.assertEqual(bought.status_code, 200, bought.text)
        port = bought.json()["portfolio"]
        self.assertEqual(port["summary"]["position_n"], 1)
        self.assertEqual(port["positions"][0]["c"], "510300")
        sold = self.client.post(
            "/api/portfolio/fill",
            json={
                "side": "sell",
                "code": "510300",
                "market": "F",
                "date": "2026-07-03",
                "price": 4.5,
                "qty": 400,
                "fee": 3,
            },
        )
        self.assertEqual(sold.status_code, 200, sold.text)
        self.assertAlmostEqual(sold.json()["portfolio"]["positions"][0]["qty"], 600)
        marked = self.client.post("/api/portfolio/mark", json={"code": "510300", "price": 4.8})
        self.assertEqual(marked.status_code, 200)
        self.assertAlmostEqual(marked.json()["portfolio"]["positions"][0]["mark"], 4.8)
        fill_id = sold.json()["portfolio"]["fills"][0]["id"]
        other = TestClient(app)
        self.assertEqual(other.post("/api/auth/register", json={"username": "portb", "password": "secret12"}).status_code, 200)
        other_port = other.get("/api/bootstrap").json()["portfolio"]
        self.assertEqual(other_port["summary"]["fill_n"], 0)
        deleted = self.client.delete(f"/api/portfolio/fill/{fill_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertGreaterEqual(deleted.json()["portfolio"]["summary"]["fill_n"], 1)

    def test_qfq_keeps_source_open_high_low(self):
        from backend.live_feed import _parse_tencent_bars
        from backend.universe import BarSeries

        parsed = _parse_tencent_bars([["2026-01-29", "1281.376", "1384.096", "1391.376", "1275.436", "100"]])
        self.assertEqual(parsed["2026-01-29"][:4], (1281.376, 1391.376, 1275.436, 1384.096))
        symbol = Symbol("600519", "贵州茅台", "A", "白酒", 1506.0, "drift")
        series = BarSeries(
            symbol=symbol,
            dates=["2026-01-28", "2026-01-29"],
            raw_open=[1300.0, 1335.0],
            raw_high=[1310.0, 1445.0],
            raw_low=[1290.0, 1329.06],
            raw_close=[1305.0, 1437.72],
            adj=[0.96, 0.9627],
            volume=[1.0, 1.0],
            amount=[1.0, 1.0],
            qfq_open=[1246.376, 1281.376],
            qfq_high=[1256.376, 1391.376],
            qfq_low=[1236.376, 1275.436],
            qfq_close=[1251.376, 1384.096],
        )
        opens, highs, lows, closes = series.adjusted("qfq")
        self.assertEqual((opens[-1], highs[-1], lows[-1], closes[-1]), (1281.376, 1391.376, 1275.436, 1384.096))
        ratio_open = 1335.0 * (1384.096 / 1437.72)
        self.assertGreater(abs(ratio_open - opens[-1]), 1.0)
        raw = series.adjusted("raw")
        self.assertEqual(raw[0][-1], 1335.0)

    def test_symbol_search_parses_all_markets(self):
        from backend.symbol_search import parse_hint

        text = (
            'v_hint="sh~600519~\\u8d35\\u5dde\\u8305\\u53f0~gzmt~GP-A'
            "^hk~00700~\\u817e\\u8baf\\u63a7\\u80a1~txkg~GP"
            "^us~aapl.oq~\\u82f9\\u679c~pg~GP"
            "^us~brk.b.n~\\u4f2f\\u514b\\u5e0c\\u5c14b~bkxeb~GP"
            "^sh~510300~\\u6caa\\u6df1300ETF~hs300~ETF"
            '^jj~006437~\\u6d66\\u94f6\\u4e2d\\u77ed\\u503aC~pyzdzc~KJ";'
        )
        hits = parse_hint(text)
        got = {(row["m"], row["c"]) for row in hits}
        self.assertIn(("A", "600519"), got)
        self.assertIn(("HK", "00700"), got)
        self.assertIn(("US", "AAPL"), got)
        self.assertIn(("US", "BRK.B"), got)
        self.assertIn(("F", "510300"), got)
        self.assertIn(("F", "006437"), got)

    def test_fund_and_wealth_search_parsers(self):
        from backend.symbol_search import parse_fund_hits
        from backend.wealth_feed import parse_cmb_hits

        funds = parse_fund_hits(
            {
                "Datas": [
                    {"CODE": "021399", "NAME": "广发中证红利ETF发起式联接A", "CATEGORY": 700, "CATEGORYDESC": "基金"},
                    {"CODE": "006437", "NAME": "浦银中短债C", "CATEGORY": 700, "CATEGORYDESC": "基金"},
                    {"CODE": "600519", "NAME": "贵州茅台", "CATEGORY": 150, "CATEGORYDESC": "沪市"},
                ]
            }
        )
        self.assertEqual([row["c"] for row in funds], ["021399", "006437"])
        wealth = parse_cmb_hits(
            {
                "body": {
                    "search": {
                        "result": {
                            "finance": [
                                {
                                    "code": "ZX040225",
                                    "title": "信银安盈象固收稳利七天持有期275号B",
                                    "description": "周周宝",
                                    "source": {
                                        "RIP_COD": "ZX040225",
                                        "SAA_COD": "D07",
                                        "SHT_SNM": "安盈象七天275号",
                                        "JJB_TDS": "周周宝",
                                    },
                                },
                                {
                                    "code": "508603",
                                    "title": "招睿嘉盈(红利)随心领三年1号A",
                                    "description": "",
                                    "source": {"RIP_COD": "508603", "SAA_COD": "D07", "SHT_SNM": "嘉盈随心领三年1号", "JJB_TDS": ""},
                                },
                            ]
                        }
                    }
                }
            },
            "周周宝",
        )
        self.assertEqual(len(wealth), 1)
        self.assertEqual(wealth[0]["c"], "ZX040225")
        self.assertEqual(wealth[0]["saa"], "D07")
        self.assertEqual(wealth[0]["ml"], "理财")

    def test_portfolio_auto_fee_and_partial_sell(self):
        from backend.markets import trade_cost

        bought = self.client.post(
            "/api/portfolio/fill",
            json={
                "side": "buy",
                "code": "000858",
                "name": "五粮液",
                "market": "A",
                "date": "2026-06-03",
                "price": 100,
                "qty": 200,
                "auto_fee": True,
            },
        )
        self.assertEqual(bought.status_code, 200, bought.text)
        buy_fee = trade_cost("A", 100 * 200, "buy")
        fills = bought.json()["portfolio"]["fills"]
        buy_row = next(row for row in fills if row["code"] == "000858" and row["side"] == "buy")
        self.assertAlmostEqual(buy_row["fee"], buy_fee)
        sold = self.client.post(
            "/api/portfolio/fill",
            json={
                "side": "sell",
                "code": "000858",
                "market": "A",
                "date": "2026-06-10",
                "price": 110,
                "qty": 50,
                "auto_fee": True,
            },
        )
        self.assertEqual(sold.status_code, 200, sold.text)
        pos = next(row for row in sold.json()["portfolio"]["positions"] if row["c"] == "000858")
        self.assertAlmostEqual(pos["qty"], 150)
        sell_row = next(row for row in sold.json()["portfolio"]["fills"] if row["code"] == "000858" and row["side"] == "sell")
        self.assertAlmostEqual(sell_row["fee"], trade_cost("A", 110 * 50, "sell"))
        fee = self.client.get("/api/portfolio/fee", params={"market": "A", "side": "sell", "price": 110, "qty": 50})
        self.assertEqual(fee.status_code, 200)
        self.assertAlmostEqual(fee.json()["fee"], trade_cost("A", 110 * 50, "sell"))


if __name__ == "__main__":
    unittest.main()
