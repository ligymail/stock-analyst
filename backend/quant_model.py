"""从 ligymail/quant 加载首个量化生产模型的规则层。

仓库通常不入库 LightGBM / BiTCN 权重与日线缓存；本工作台只加载
docs/PROFITABLE_MODEL.md 与 trading.py 冻结下来的可执行交易规则，
交给现有回测/模拟引擎跑通。不 import、不执行 quant 仓库里的任意代码。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = ROOT / "models" / "quant_lgb_v1.json"
QUANT_MARKERS = (
    "docs/PROFITABLE_MODEL.md",
    "trading.py",
    "predict_lgb.py",
    "AGENTS.md",
)


def quant_roots() -> list[Path]:
    roots: list[Path] = []
    env = os.environ.get("QUANT_ROOT", "").strip()
    if env:
        roots.append(Path(env).expanduser())
    roots.extend(
        [
            Path("/agent/repos/quant"),
            ROOT.parent / "quant",
            Path.home() / "quant",
        ]
    )
    seen: set[str] = set()
    out: list[Path] = []
    for path in roots:
        key = str(path.resolve()) if path.exists() else str(path)
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
    return out


def find_quant_root() -> Path | None:
    for root in quant_roots():
        if not root.is_dir():
            continue
        if any((root / marker).is_file() for marker in QUANT_MARKERS):
            return root
    return None


def quant_production_model() -> dict:
    """返回可 import_model 的 JSON 规则对象。"""
    if not DEFAULT_MODEL.is_file():
        raise FileNotFoundError("缺少内置模型 models/quant_lgb_v1.json")
    raw = json.loads(DEFAULT_MODEL.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("quant 模型文件格式不正确")
    root = find_quant_root()
    if root is not None:
        raw = dict(raw)
        raw["source_path"] = str(root)
        # 与 trading.py / 文档对齐的硬约束（防止内置文件被改坏）
        raw.setdefault("source", "ligymail/quant")
        raw["hold"] = 20
        raw["stop"] = 0
        raw["take"] = 0
        raw["max_names"] = 10
        raw["max_weight"] = 0.1
        raw["price_min"] = float(raw.get("price_min") or 1.0)
        raw["price_max"] = float(raw.get("price_max") or 10.0)
        raw["exit_cross"] = False
        raw["rank"] = raw.get("rank") or "rsi_asc"
        raw["initial"] = int(raw.get("initial") or 10000)
        if (root / "docs" / "PROFITABLE_MODEL.md").is_file():
            raw["source_ref"] = "docs/PROFITABLE_MODEL.md + trading.py"
    return raw


def quant_status() -> dict:
    root = find_quant_root()
    model_dir = (root / "stock_models") if root else None
    cache = (root / "_ts_cache_v3") if root else None
    has_lgb = False
    if model_dir and model_dir.is_dir():
        has_lgb = any(model_dir.glob("lgb_*")) or (model_dir / "lgb_meta.json").is_file()
    return {
        "found": root is not None,
        "root": str(root) if root else None,
        "weights": bool(has_lgb),
        "cache": bool(cache and cache.is_dir() and any(cache.iterdir())),
        "mode": "rules" if not has_lgb else "rules+weights",
        "model_file": str(DEFAULT_MODEL) if DEFAULT_MODEL.is_file() else None,
    }
