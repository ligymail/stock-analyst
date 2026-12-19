"""策略模型文件。只接受 JSON 规则，交给现有回测引擎执行，不运行文件里的代码。"""

from __future__ import annotations

import hashlib
import json
import re

MA_WINDOWS = {3, 4, 5, 6, 7, 8, 10, 12, 14, 16, 20, 60}
RSI_WINDOWS = {6, 12, 14, 24}
_NAME = re.compile(r"[<>&]")


def _hash(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:6]


def example_model() -> dict:
    return {
        "_comment": "策略模型文件。回测和模拟盘读取 entry、止损、止盈和持仓上限，不执行代码。",
        "name": "示例超卖",
        "note": "RSI(6)<28 且 MA5 上穿 MA10",
        "entry": [
            {"id": "rsi", "n": 6, "op": "<", "value": 28},
            {"id": "cross", "fast": 5, "slow": 10, "op": "up"},
        ],
        "stop": 0.06,
        "take": 0.18,
        "hold": 15,
        "max_names": 5,
        "max_weight": 0.2,
        "loss_freeze": [3, 10],
        "volume_cap": 0.1,
    }


def compile_model(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("模型文件应该是一个 JSON 对象")
    entry = _entry(raw.get("entry"))
    stop = _optional_fraction(raw.get("stop", 0.08), "止损", 0.0, 0.5)
    take = _optional_fraction(raw.get("take", 0.20), "止盈", 0.0, 2.0)
    rules = {
        "entry": entry,
        "stop": stop,
        "take": take,
        "hold": _whole(raw.get("hold", 20), "持有天数", 1, 120),
        "max_names": _whole(raw.get("max_names", 5), "持仓只数", 1, 10),
        "max_weight": _fraction(raw.get("max_weight", 0.20), "单票仓位", 0.05, 1.0),
        "loss_freeze": _freeze(raw.get("loss_freeze", [3, 10])),
        "volume_cap": _fraction(raw.get("volume_cap", 0.10), "成交量上限", 0.01, 1.0),
        "note": _text(raw.get("note"), 120) or _note(entry),
        "exit_cross": bool(raw.get("exit_cross", True)),
        "rank": _rank(raw.get("rank")),
        "price_min": _optional_price(raw.get("price_min")),
        "price_max": _optional_price(raw.get("price_max")),
    }
    if rules["price_min"] is not None and rules["price_max"] is not None and rules["price_min"] > rules["price_max"]:
        raise ValueError("最低价不能高于最高价")
    digest = _hash(rules)
    rules["version"] = "m" + digest
    rules["hash"] = digest
    rules["name"] = _text(raw.get("name"), 40) or "导入模型"
    rules["market"] = "A"
    rules["initial"] = _whole(raw.get("initial", 1_000_000), "初始资金", 1_000, 100_000_000)
    source = _text(raw.get("source"), 40)
    if source:
        rules["source"] = source
    source_ref = _text(raw.get("source_ref"), 80)
    if source_ref:
        rules["source_ref"] = source_ref
    source_path = _text(raw.get("source_path"), 200)
    if source_path:
        rules["source_path"] = source_path
    when = raw.get("imported_at")
    if isinstance(when, str) and when.strip():
        rules["imported_at"] = when.strip()[:32]
    return rules


def _entry(value) -> list[dict]:
    if not isinstance(value, list) or not value:
        raise ValueError("模型至少要有一条入场条件")
    if len(value) > 8:
        raise ValueError("入场条件最多 8 条")
    return [_condition(item) for item in value]


def _condition(item) -> dict:
    if not isinstance(item, dict) or "id" not in item:
        raise ValueError("入场条件格式不正确")
    kind = item["id"]
    if kind == "rsi":
        return {"id": "rsi", "n": _choice(item.get("n"), RSI_WINDOWS, "RSI 周期"), "op": "<", "value": _fraction(item.get("value"), "RSI 阈值", 1, 99)}
    if kind == "cross":
        op = item.get("op", "up")
        if op not in ("up", "down"):
            raise ValueError("均线交叉只接受 up 或 down")
        fast = _choice(item.get("fast"), MA_WINDOWS, "快均线")
        slow = _choice(item.get("slow"), MA_WINDOWS, "慢均线")
        if fast >= slow:
            raise ValueError("快均线周期要小于慢均线")
        return {"id": "cross", "fast": fast, "slow": slow, "op": op}
    if kind == "vr":
        return {"id": "vr", "n": 5, "op": ">", "value": _fraction(item.get("value"), "量比", 0.1, 20)}
    if kind == "above_ma":
        return {"id": "above_ma", "n": _choice(item.get("n"), MA_WINDOWS, "均线")}
    if kind == "macd_cross":
        return {"id": "macd_cross"}
    if kind == "ma_up":
        return {"id": "ma_up", "n": _choice(item.get("n"), MA_WINDOWS, "均线")}
    if kind == "sentiment":
        return {"id": "sentiment", "op": ">", "value": _fraction(item.get("value"), "情绪分", 0, 100)}
    raise ValueError("不认识的条件 " + _text(kind, 24) + "。模型文件只描述指标规则，不执行代码")


def _note(entry: list[dict]) -> str:
    parts = []
    for cond in entry:
        kind = cond["id"]
        if kind == "rsi":
            parts.append(f"RSI({cond['n']})<{cond['value']:g}")
        elif kind == "cross":
            parts.append(f"MA{cond['fast']} {'上穿' if cond['op'] == 'up' else '下穿'} MA{cond['slow']}")
        elif kind == "vr":
            parts.append(f"量比>{cond['value']:g}")
        elif kind == "above_ma":
            parts.append(f"收盘>MA{cond['n']}")
        elif kind == "macd_cross":
            parts.append("MACD 金叉")
        elif kind == "ma_up":
            parts.append(f"MA{cond['n']} 上行")
        elif kind == "sentiment":
            parts.append(f"情绪分>{cond['value']:g}")
    return " 且 ".join(parts)[:80]


def _choice(value, allowed: set[int], label: str) -> int:
    number = _whole(value, label, 1, 240)
    if number not in allowed:
        raise ValueError(label + "不在可用周期里")
    return number


def _whole(value, label: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
        raise ValueError(label + "需要整数")
    number = int(value)
    if not low <= number <= high:
        raise ValueError(f"{label}要在 {low} 到 {high} 之间")
    return number


def _fraction(value, label: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(label + "需要数字")
    number = float(value)
    if not low <= number <= high:
        raise ValueError(f"{label}要在 {low:g} 到 {high:g} 之间")
    return number


def _optional_fraction(value, label: str, low: float, high: float) -> float:
    """0 表示关闭（无止损 / 无止盈），与 quant 持有到期口径一致。"""
    if value is None:
        return 0.0
    return _fraction(value, label, low, high)


def _optional_price(value) -> float | None:
    if value is None or value == "":
        return None
    return _fraction(value, "价格过滤", 0.01, 10000.0)


def _rank(value) -> str:
    if value in (None, "", "none"):
        return "none"
    if value not in ("none", "rsi_asc", "rsi_desc"):
        raise ValueError("排序方式只接受 none / rsi_asc / rsi_desc")
    return str(value)


def _freeze(value) -> list[int]:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("连亏冻结要写成 [次数, 天数]")
    return [
        _whole(value[0], "连亏次数", 1, 10),
        _whole(value[1], "冻结天数", 1, 60),
    ]


def _text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return _NAME.sub("", value).strip()[:limit]
