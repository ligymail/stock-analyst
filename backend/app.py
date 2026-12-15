"""股票分析家 HTTP 入口。页面只读这一层，指标不在这里重算。"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from backend.service import World
from backend.store import save_state

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
CODE = re.compile(r"^[A-Z0-9.]{1,12}$")

app = FastAPI(title="股票分析家")
_world: World | None = None


def world() -> World:
    global _world
    if _world is None:
        _world = World()
    return _world


def reset_world() -> None:
    global _world
    _world = None


def _commit(market: str = "A") -> dict:
    save_state(world().export_state())
    if market not in ("A", "HK", "US"):
        market = "A"
    return world().snapshot(market)


def _code(value: str) -> str:
    code = value.strip().upper()
    if not CODE.match(code):
        raise HTTPException(status_code=400, detail="代码格式不正确")
    return code


class WatchIn(BaseModel):
    code: str
    group: str = "观察池"


class AnalyzeIn(BaseModel):
    code: str


class SimIn(BaseModel):
    name: str = Field(default="未命名", max_length=40)
    version: str = "v3"
    initial: float = 1_000_000
    market: str = "A"


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


@app.get("/live.js")
def live_js():
    return FileResponse(FRONTEND / "live.js", media_type="text/javascript")


@app.get("/api/bootstrap")
def bootstrap(market: str = "A"):
    if market not in ("A", "HK", "US"):
        market = "A"
    return world().snapshot(market)


@app.post("/api/watch")
def add_watch(body: WatchIn):
    code = _code(body.code)
    try:
        world().add_watch(code, body.group[:20])
    except KeyError:
        raise HTTPException(status_code=404, detail="样本中没有这只股票") from None
    return _commit()


@app.delete("/api/watch/{code}")
def remove_watch(code: str):
    world().remove_watch(_code(code))
    return _commit()


@app.post("/api/analyze")
def analyze(body: AnalyzeIn):
    code = _code(body.code)
    if code not in world().symbols:
        raise HTTPException(status_code=404, detail="样本中没有这只股票")
    return world().analyze(code)


@app.post("/api/notify/{nid}/rearm")
def rearm(nid: str):
    if not re.match(r"^n[0-9]+$", nid):
        raise HTTPException(status_code=400, detail="通知编号不正确")
    try:
        world().set_notify_status(nid, "rearm")
    except StopIteration:
        raise HTTPException(status_code=404, detail="没有这条通知") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return _commit()


@app.post("/api/notify/{nid}/pause")
def pause_notify(nid: str):
    if not re.match(r"^n[0-9]+$", nid):
        raise HTTPException(status_code=400, detail="通知编号不正确")
    try:
        world().set_notify_status(nid, "pause")
    except StopIteration:
        raise HTTPException(status_code=404, detail="没有这条通知") from None
    return _commit()


@app.post("/api/sim")
def create_sim(body: SimIn):
    if body.market not in ("A", "HK", "US") or body.version not in ("v1", "v2", "v3"):
        raise HTTPException(status_code=400, detail="市场或版本不正确")
    name = re.sub(r"[<>&]", "", body.name).strip() or "未命名"
    try:
        world().create_sim(name, body.version, float(body.initial), body.market)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return _commit(body.market)


@app.post("/api/sim/{sid}/{action}")
def sim_action(sid: str, action: str):
    if action not in ("pause", "resume", "stop") or not re.match(r"^sim-[0-9]+$", sid):
        raise HTTPException(status_code=400, detail="操作不正确")
    found = None
    for sim in world().sims:
        if sim["id"] == sid:
            found = sim
            break
    if found is None:
        raise HTTPException(status_code=404, detail="没有这个模拟盘")
    if action == "pause":
        found["status"] = "已暂停"
    elif action == "resume":
        running = sum(1 for sim in world().sims if sim["status"] == "运行中")
        if running >= 5:
            raise HTTPException(status_code=409, detail="运行中的模拟盘已达 5 个上限")
        found["status"] = "运行中"
    else:
        found["status"] = "已停止"
    return _commit(found["market"])


class NotifyIn(BaseModel):
    code: str


@app.post("/api/notify")
def create_notify(body: NotifyIn):
    code = _code(body.code)
    if code not in world().symbols:
        raise HTTPException(status_code=404, detail="样本中没有这只股票")
    world().add_notification(code)
    return _commit(world().symbols[code].market)


@app.post("/api/screen/refresh")
def refresh_screen():
    world().refresh_screens()
    return world().snapshot()


@app.get("/api/report")
def report(market: str = "A", version: str = "v3"):
    if market not in ("A", "HK", "US") or version not in ("v1", "v2", "v3"):
        raise HTTPException(status_code=400, detail="市场或版本不正确")
    return world().report_view(market, version)


@app.get("/api/quote/{code}")
def quote(code: str, adjust: str = "qfq"):
    code = _code(code)
    if code not in world().symbols:
        raise HTTPException(status_code=404, detail="样本中没有这只股票")
    if adjust not in ("qfq", "raw"):
        raise HTTPException(status_code=400, detail="复权口径不正确")
    return world().quote_bars(code, adjust)


@app.post("/api/inbox/read")
def read_inbox():
    world().mark_inbox_read()
    return _commit()


@app.get("/api/export/watch.csv")
def export_watch():
    body = world().watch_csv()
    return Response(content=body, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=watch.csv"})


@app.get("/api/export/trades.csv")
def export_trades(market: str = "A"):
    if market not in ("A", "HK", "US"):
        market = "A"
    body = world().trades_csv(market)
    return Response(content=body, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=trades.csv"})
