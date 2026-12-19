"""唯一指标实现。页面、筛选、回测、模拟盘都调用这里，禁止另写一套。

口径：
- SMA：窗口内简单平均，样本不足为 None
- EMA：以前 n 根 SMA 为种子，之后按 2/(n+1) 递推
- MACD：DIF = EMA(fast) - EMA(slow)，DEA = EMA(DIF, signal)，柱 = (DIF-DEA)*2
- RSI：Wilder 平滑（涨跌分别递推），样本不足为 None；损失为 0 时记 100
- 量比：当日量 / 此前 n 日均量（不含当日）
"""

from __future__ import annotations


def sma(values: list[float], window: int) -> list[float | None]:
    if window <= 0:
        raise ValueError("window must be positive")
    out: list[float | None] = []
    total = 0.0
    for i, value in enumerate(values):
        total += value
        if i >= window:
            total -= values[i - window]
        out.append(total / window if i >= window - 1 else None)
    return out


def ema(values: list[float], window: int) -> list[float | None]:
    if window <= 0:
        raise ValueError("window must be positive")
    out: list[float | None] = [None] * len(values)
    if len(values) < window:
        return out
    seed = sum(values[:window]) / window
    out[window - 1] = seed
    k = 2.0 / (window + 1)
    prev = seed
    for i in range(window, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def macd(
    closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    fast_ema = ema(closes, fast)
    slow_ema = ema(closes, slow)
    dif: list[float | None] = [None] * len(closes)
    for i in range(len(closes)):
        if fast_ema[i] is None or slow_ema[i] is None:
            continue
        dif[i] = fast_ema[i] - slow_ema[i]
    # DEA 只在 DIF 已经连续有效之后种子化，避免把空值当 0。
    dea: list[float | None] = [None] * len(closes)
    hist: list[float | None] = [None] * len(closes)
    valid_idx = [i for i, value in enumerate(dif) if value is not None]
    if len(valid_idx) >= signal:
        seed_at = valid_idx[signal - 1]
        seed = sum(dif[i] for i in valid_idx[:signal]) / signal
        dea[seed_at] = seed
        k = 2.0 / (signal + 1)
        prev = seed
        started = False
        for i in valid_idx:
            if i < seed_at:
                continue
            if not started:
                started = True
                hist[i] = (dif[i] - dea[i]) * 2
                continue
            prev = dif[i] * k + prev * (1 - k)
            dea[i] = prev
            hist[i] = (dif[i] - prev) * 2
    return dif, dea, hist


def rsi(closes: list[float], window: int) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if window <= 0 or len(closes) <= window:
        return out
    gain_sum = 0.0
    loss_sum = 0.0
    for i in range(1, window + 1):
        change = closes[i] - closes[i - 1]
        gain_sum += max(change, 0.0)
        loss_sum += max(-change, 0.0)
    avg_gain = gain_sum / window
    avg_loss = loss_sum / window
    out[window] = _rsi_value(avg_gain, avg_loss)
    for i in range(window + 1, len(closes)):
        change = closes[i] - closes[i - 1]
        gain = max(change, 0.0)
        loss = max(-change, 0.0)
        avg_gain = (avg_gain * (window - 1) + gain) / window
        avg_loss = (avg_loss * (window - 1) + loss) / window
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def volume_ratio(volumes: list[float], window: int = 5) -> list[float | None]:
    out: list[float | None] = [None] * len(volumes)
    if window <= 0:
        raise ValueError("window must be positive")
    for i in range(window, len(volumes)):
        base = volumes[i - window : i]
        avg = sum(base) / window
        out[i] = None if avg <= 0 else volumes[i] / avg
    return out


def cross_up(fast: list[float | None], slow: list[float | None], i: int) -> bool:
    """fast 在 i 根上穿 slow。只用 i 与 i-1，不看未来。"""
    if i <= 0:
        return False
    a0, b0, a1, b1 = fast[i - 1], slow[i - 1], fast[i], slow[i]
    if None in (a0, b0, a1, b1):
        return False
    return a0 <= b0 and a1 > b1


def cross_down(fast: list[float | None], slow: list[float | None], i: int) -> bool:
    if i <= 0:
        return False
    a0, b0, a1, b1 = fast[i - 1], slow[i - 1], fast[i], slow[i]
    if None in (a0, b0, a1, b1):
        return False
    return a0 >= b0 and a1 < b1
