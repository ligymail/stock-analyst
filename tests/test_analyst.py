"""指标、交易日、复权、筛选契约和撮合的回归。"""

from __future__ import annotations

import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from backend.engines import Broker, Frame, _fill_pending, rank_candidates
from backend.indicators import rsi, sma
from backend.markets import resolve_trading_day, trade_cost
from backend.service import World, content_hash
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
            if row["market"] != "A":
                self.assertIsNone(row["sentiment"])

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
        note = next(item for item in self.world.notifications if item["id"] == "n1")
        self.assertEqual(note["st"], "已触发")
        self.assertIsNotNone(note["snapshot"])
        before = len(self.world.inbox)
        self.world.set_notify_status("n1", "check")
        self.assertEqual(len(self.world.inbox), before)
        self.world.set_notify_status("n1", "rearm")
        self.assertEqual(note["st"], "已重新武装")
        with self.assertRaises(ValueError):
            self.world.set_notify_status("n5", "rearm")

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
        self.assertGreater(trade_cost("A", 1000, "buy"), 0)
        self.assertGreater(trade_cost("A", 1000, "sell"), trade_cost("A", 1000, "buy"))


if __name__ == "__main__":
    unittest.main()
