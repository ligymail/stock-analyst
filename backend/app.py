"""股票分析家 HTTP 入口。页面只读这一层，指标不在这里重算。"""

from __future__ import annotations

import copy
import os
import re
import threading
import time
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend.auth import COOKIE, SESSION_SECONDS, authenticate, close_session, open_session, register_user, user_from_token
from backend.markets import MARKETS, cost_params
from backend.symbol_search import QUOTE_KEY, last_quote, search_symbols
from backend.service import World, _demo_note, _demo_sim, instrument_fee
from backend.store import has_user_state, list_user_ids, load_state, load_user_state, save_user_state

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
CODE = re.compile(r"^[A-Z0-9.]{1,12}$")

_world: World | None = None
_books: dict[int, dict] = {}
_user_lock = threading.Lock()
_scheduler_stop = threading.Event()
TICK_SECONDS = 60


def _tick_all_ledgers() -> int:
    """后台定时：推进每个账号里运行中的模拟盘。"""
    total = 0
    with _user_lock:
        engine = world()
        # 先推进内存里已加载的账本
        seen: set[int] = set()
        for user_id, book in list(_books.items()):
            engine.watch = book["watch"]
            engine.notifications = book["notifications"]
            engine.inbox = book["inbox"]
            engine.sims = book["sims"]
            engine.models = book.get("models") or []
            engine.portfolio_fills = book.get("portfolio_fills") or []
            engine.portfolio_marks = book.get("portfolio_marks") or {}
            changed = engine.tick_sims()
            if changed:
                save_user_state(user_id, engine.export_state())
                book["sims"] = engine.sims
                total += changed
            seen.add(user_id)
        for user_id in list_user_ids():
            if user_id in seen:
                continue
            state = load_user_state(user_id)
            if not state:
                continue
            engine.restore_state(state)
            changed = engine.tick_sims()
            if changed:
                save_user_state(user_id, engine.export_state())
                total += changed
            _books[user_id] = {
                "watch": engine.watch,
                "notifications": engine.notifications,
                "inbox": engine.inbox,
                "sims": engine.sims,
                "models": engine.models,
                "portfolio_fills": engine.portfolio_fills,
                "portfolio_marks": engine.portfolio_marks,
            }
    return total


def _scheduler_loop() -> None:
    ticks = 0
    while not _scheduler_stop.wait(TICK_SECONDS):
        ticks += 1
        try:
            _tick_all_ledgers()
        except Exception:
            pass
        if ticks % 5 == 0:
            try:
                engine = world()
                if os.environ.get("ANALYST_FEED", "auto").strip().lower() not in ("sample", "local", "0", "off"):
                    engine.refresh_live(persist=True)
            except Exception:
                continue


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _scheduler_stop.clear()
    worker = threading.Thread(target=_scheduler_loop, name="sim-scheduler", daemon=True)
    worker.start()
    try:
        yield
    finally:
        _scheduler_stop.set()


app = FastAPI(title="股票分析家", lifespan=lifespan)


def world() -> World:
    global _world
    if _world is None:
        _world = World()
    return _world


def reset_world() -> None:
    global _world
    _world = None
    _books.clear()


def bind_user(user_id: int) -> None:
    """把当前账号的账本换到进程里的研究引擎上。调用方要持有 _user_lock。"""
    book = _books.get(user_id)
    engine = world()
    if book is None:
        state = load_user_state(user_id)
        if state is None:
            legacy = load_state() if not has_user_state() else None
            state = legacy if legacy is not None else copy.deepcopy(engine.template)
            save_user_state(user_id, state)
        engine.restore_state(state)
        had_demo = any(_demo_sim(item) for item in (state.get("sims") or []) if isinstance(item, dict)) or any(
            _demo_note(item) for item in (state.get("notifications") or []) if isinstance(item, dict)
        )
        if had_demo:
            save_user_state(user_id, engine.export_state())
        book = {
            "watch": engine.watch,
            "notifications": engine.notifications,
            "inbox": engine.inbox,
            "sims": engine.sims,
            "models": engine.models,
            "portfolio_fills": engine.portfolio_fills,
            "portfolio_marks": engine.portfolio_marks,
        }
        _books[user_id] = book
    else:
        engine.watch = book["watch"]
        engine.notifications = book["notifications"]
        engine.inbox = book["inbox"]
        engine.sims = book["sims"]
        engine.models = book.setdefault("models", [])
        engine.portfolio_fills = book.setdefault("portfolio_fills", [])
        engine.portfolio_marks = book.setdefault("portfolio_marks", {})


def require_login(request: Request) -> dict:
    user = user_from_token(request.cookies.get(COOKIE))
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    request.state.user = user
    return user


def require_user(request: Request) -> Iterator[dict]:
    user = require_login(request)
    _user_lock.acquire()
    try:
        bind_user(user["id"])
        yield user
    finally:
        _user_lock.release()


api = APIRouter(dependencies=[Depends(require_user)])


def _sync_book(user_id: int) -> None:
    engine = world()
    _books[user_id] = {
        "watch": engine.watch,
        "notifications": engine.notifications,
        "inbox": engine.inbox,
        "sims": engine.sims,
        "models": engine.models,
        "portfolio_fills": engine.portfolio_fills,
        "portfolio_marks": engine.portfolio_marks,
    }


def _page_snap(market: str, username: str) -> dict:
    if market not in MARKETS:
        market = "A"
    snap = world().snapshot(market)
    snap.pop("quotes", None)
    snap["user"] = {"name": username}
    return snap


def _commit(request: Request, market: str = "A") -> dict:
    user = request.state.user
    save_user_state(user["id"], world().export_state())
    _sync_book(user["id"])
    return _page_snap(market, user["username"])


def _cookie_secure(request: Request) -> bool:
    """仅在 HTTPS（含反代 X-Forwarded-Proto）时打 Secure，避免本地/TestClient 丢 Cookie。"""
    forced = (os.environ.get("ANALYST_COOKIE_SECURE") or "").strip().lower()
    if forced in ("1", "true", "yes"):
        return True
    if forced in ("0", "false", "no"):
        return False
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").lower()
    return proto == "https"


def _set_session(response: Response, user: dict, request: Request) -> dict:
    token = open_session(user["id"])
    response.set_cookie(
        COOKIE,
        token,
        max_age=SESSION_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
        path="/",
    )
    return {"user": {"name": user["username"]}}


def _code(value: str) -> str:
    code = value.strip().upper()
    if not CODE.match(code):
        raise HTTPException(status_code=400, detail="代码格式不正确")
    return code


class WatchIn(BaseModel):
    code: str
    group: str = "观察池"


class PortfolioFillIn(BaseModel):
    side: str
    code: str
    name: str = ""
    market: str = "A"
    date: str
    price: float
    qty: float
    fee: float | None = None
    auto_fee: bool = False
    note: str = ""


class PortfolioMarkIn(BaseModel):
    code: str
    price: float


class AnalyzeIn(BaseModel):
    code: str


class SimIn(BaseModel):
    name: str = Field(default="未命名", max_length=40)
    version: str = "v3"
    initial: float = 1_000_000
    market: str = "A"
    scope: str = "全市场样本"
    commission: float | None = None
    min_commission: float | None = None
    stamp_buy: float | None = None
    stamp_sell: float | None = None
    slippage: float | None = None


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


@app.get("/favicon.ico")
def favicon():
    # 避免浏览器默认请求刷 404；无单独图标文件时返回空图标。
    return Response(content=b"", media_type="image/x-icon", status_code=204)


@app.get("/live.js")
def live_js():
    return FileResponse(FRONTEND / "live.js", media_type="text/javascript")


@app.get("/kline.js")
def kline_js():
    return FileResponse(FRONTEND / "kline.js", media_type="text/javascript")


@app.get("/vendor/{name}")
def vendor_asset(name: str):
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        raise HTTPException(status_code=404, detail="没有这个文件")
    path = FRONTEND / "vendor" / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="没有这个文件")
    media = "text/javascript" if name.endswith(".js") else "application/octet-stream"
    return FileResponse(path, media_type=media)


class AuthIn(BaseModel):
    username: str = ""
    password: str = ""


@app.post("/api/auth/register")
def register(body: AuthIn, request: Request, response: Response):
    try:
        user = register_user(body.username, body.password)
    except ValueError as exc:
        status = 409 if "已经注册" in str(exc) else 400
        raise HTTPException(status_code=status, detail=str(exc)) from None
    except Exception:
        raise HTTPException(status_code=503, detail="账号服务暂时不可用，请稍后再试") from None
    return _set_session(response, user, request)


@app.post("/api/auth/login")
def login(body: AuthIn, request: Request, response: Response):
    try:
        user = authenticate(body.username, body.password)
    except Exception:
        raise HTTPException(status_code=503, detail="账号服务暂时不可用，请稍后再试") from None
    if user is None:
        raise HTTPException(status_code=401, detail="用户名或密码不正确")
    try:
        return _set_session(response, user, request)
    except Exception:
        raise HTTPException(status_code=503, detail="账号服务暂时不可用，请稍后再试") from None


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    close_session(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def me(request: Request):
    user = user_from_token(request.cookies.get(COOKIE))
    if user is None:
        return {"user": None}
    return {"user": {"name": user["username"]}}


@api.get("/api/home")
def home(request: Request, market: str = "A"):
    if market not in MARKETS:
        market = "A"
    engine = world()
    return {
        "health": engine._health_view(),
        "home": engine._home_view(engine.screen_runs["f1"]),
        "symbols": engine._symbol_rows(),
        "source": engine.source,
        "feed_errors": engine.feed_errors[:12],
        "has_token": engine.has_token,
        "unread": sum(1 for item in engine.inbox if not item["read"]),
        "user": {"name": request.state.user["username"]},
    }


@api.get("/api/bootstrap")
def bootstrap(request: Request, market: str = "A"):
    return _page_snap(market, request.state.user["username"])


@api.post("/api/watch")
def add_watch(body: WatchIn, request: Request):
    code = _code(body.code)
    group = re.sub(r"[<>&\"'`]", "", body.group or "").strip()[:20] or "观察池"
    try:
        world().ensure_instrument(code)
    except KeyError:
        pass
    try:
        world().add_watch(code, group)
    except KeyError:
        raise HTTPException(status_code=404, detail="没有这只标的的真实行情") from None
    return _commit(request)


@api.delete("/api/watch/{code}")
def remove_watch(code: str, request: Request):
    world().remove_watch(_code(code))
    return _commit(request)


@api.post("/api/portfolio/fill")
def add_portfolio_fill(body: PortfolioFillIn, request: Request):
    try:
        fill = world().add_portfolio_fill(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    snap = _commit(request)
    snap["fill"] = fill
    return snap


@api.delete("/api/portfolio/fill/{fill_id}")
def remove_portfolio_fill(fill_id: str, request: Request):
    try:
        world().remove_portfolio_fill(fill_id.strip()[:24])
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc) if str(exc) else "无法删除该成交") from None
    return _commit(request)


@api.post("/api/portfolio/mark")
def set_portfolio_mark(body: PortfolioMarkIn, request: Request):
    try:
        world().set_portfolio_mark(_code(body.code), float(body.price))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return _commit(request)


@api.post("/api/analyze")
def analyze(body: AnalyzeIn):
    code = _code(body.code)
    try:
        world().ensure_instrument(code)
    except KeyError:
        pass
    if code not in world().symbols or code not in world().series:
        raise HTTPException(status_code=404, detail="没有这只标的的真实行情")
    return world().analyze(code)


@api.post("/api/notify/{nid}/rearm")
def rearm(nid: str, request: Request):
    if not re.match(r"^n[0-9]+$", nid):
        raise HTTPException(status_code=400, detail="通知编号不正确")
    try:
        world().set_notify_status(nid, "rearm")
    except StopIteration:
        raise HTTPException(status_code=404, detail="没有这条通知") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return _commit(request)


@api.post("/api/notify/{nid}/pause")
def pause_notify(nid: str, request: Request):
    if not re.match(r"^n[0-9]+$", nid):
        raise HTTPException(status_code=400, detail="通知编号不正确")
    try:
        world().set_notify_status(nid, "pause")
    except StopIteration:
        raise HTTPException(status_code=404, detail="没有这条通知") from None
    return _commit(request)


@api.post("/api/models")
def import_model(request: Request, payload: dict = Body(...)):
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="模型文件应该是一个 JSON 对象")
    try:
        model = world().import_model(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    snap = _commit(request)
    snap["imported"] = model["version"]
    snap["imported_name"] = model["name"]
    return snap


@api.get("/api/models/example")
def model_example():
    from backend.modelfile import example_model

    return example_model()


@api.get("/api/models/quant")
def quant_model_status():
    from backend.quant_model import quant_production_model, quant_status

    status = quant_status()
    try:
        status["preview"] = {
            "name": quant_production_model().get("name"),
            "note": quant_production_model().get("note"),
            "source": quant_production_model().get("source"),
        }
    except Exception as exc:  # noqa: BLE001
        status["preview_error"] = str(exc)
    return status


@api.post("/api/models/quant")
def load_quant_model(request: Request):
    """加载 ligymail/quant 首个生产模型（规则层）并写入当前账号。"""
    try:
        model, status = world().load_quant_model()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    snap = _commit(request)
    snap["imported"] = model["version"]
    snap["imported_name"] = model["name"]
    snap["quant"] = status
    return snap


@api.post("/api/sim")
def create_sim(body: SimIn, request: Request):
    if body.market not in MARKETS:
        raise HTTPException(status_code=400, detail="市场或版本不正确")
    try:
        world().version(body.version)
    except KeyError:
        raise HTTPException(status_code=400, detail="没有这个模型") from None
    name = re.sub(r"[<>&]", "", body.name).strip() or "未命名"
    base = cost_params(body.market)
    costs = {
        "commission": body.commission if body.commission is not None else base["commission"],
        "min_commission": body.min_commission if body.min_commission is not None else base["min_commission"],
        "stamp_buy": body.stamp_buy if body.stamp_buy is not None else base["stamp_buy"],
        "stamp_sell": body.stamp_sell if body.stamp_sell is not None else base["stamp_sell"],
        "slippage": body.slippage if body.slippage is not None else base["slippage"],
    }
    if not 0 <= costs["commission"] <= 0.01:
        raise HTTPException(status_code=400, detail="佣金比例不正确")
    if not 0 <= costs["slippage"] <= 0.01:
        raise HTTPException(status_code=400, detail="滑点不正确")
    if not 0 <= costs["min_commission"] <= 500:
        raise HTTPException(status_code=400, detail="最低佣金不正确")
    try:
        world().create_sim(name, body.version, float(body.initial), body.market, body.scope, costs)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return _commit(request, body.market)


@api.post("/api/sim/tick")
def tick_sims(request: Request):
    """手动或定时触发：把当前账号运行中的模拟盘推进到最新交易日。"""
    changed = world().tick_sims()
    snap = _commit(request)
    snap["ticked"] = changed
    return snap


@api.post("/api/sim/{sid}/{action}")
def sim_action(sid: str, action: str, request: Request):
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
    return _commit(request, found["market"])


class NotifyIn(BaseModel):
    code: str


@api.post("/api/notify")
def create_notify(body: NotifyIn, request: Request):
    code = _code(body.code)
    try:
        world().ensure_instrument(code)
    except KeyError:
        pass
    if code not in world().symbols or code not in world().series:
        raise HTTPException(status_code=404, detail="没有这只标的的真实行情")
    world().add_notification(code)
    return _commit(request, world().symbols[code].market)


@api.post("/api/screen/refresh")
def refresh_screen(request: Request):
    engine = world()
    if os.environ.get("ANALYST_FEED", "auto").strip().lower() not in ("sample", "local", "0", "off"):
        engine.refresh_live(persist=True)
    else:
        engine.refresh_screens()
    return _page_snap("A", request.state.user["username"])


@api.get("/api/report")
def report(market: str = "A", version: str = "v3"):
    if market not in MARKETS:
        raise HTTPException(status_code=400, detail="市场或版本不正确")
    try:
        world().version(version)
    except KeyError:
        raise HTTPException(status_code=400, detail="没有这个模型") from None
    return world().report_view(market, version)


@app.get("/api/symbols/search")
def symbol_search(q: str = "", _user: dict = Depends(require_login)):
    return {"q": q, "hits": search_symbols(q)}


class OpenIn(BaseModel):
    code: str
    name: str = ""
    market: str = ""
    saa: str = ""


@api.post("/api/symbols/open")
def symbol_open(body: OpenIn):
    code = _code(body.code)
    try:
        symbol = world().ensure_instrument(code, body.name, body.market, body.saa)
    except KeyError:
        raise HTTPException(status_code=404, detail="没有这只标的的真实行情") from None
    return {"c": symbol.code, "n": symbol.name, "m": symbol.market}


@api.get("/api/symbols/last")
def symbol_last(code: str, market: str = "A", quote: str = "", saa: str = ""):
    code = _code(code)
    market = (market or "A").strip().upper()
    if market not in MARKETS:
        raise HTTPException(status_code=400, detail="市场不正确")
    quote = (quote or "").strip()
    if quote and not QUOTE_KEY.match(quote):
        raise HTTPException(status_code=400, detail="行情代码不正确")
    try:
        return last_quote(code, market, quote, saa)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail="最新价暂时取不到") from exc


def _fee_text(market: str, side: str) -> str:
    rule = MARKETS[market]
    unit = {"CNY": "元", "HKD": "港币", "USD": "美元"}.get(rule.currency, rule.currency)
    commission = f"佣金万{rule.commission * 10000:g}，最低 {rule.min_commission:g} {unit}"
    stamp = rule.stamp_buy if side == "buy" else rule.stamp_sell
    if stamp:
        return commission + f"，印花税 {stamp * 100:g}%"
    return commission + "，无印花税"


@api.get("/api/portfolio/fee")
def portfolio_fee(market: str = "A", side: str = "buy", price: float = 0, qty: float = 0, code: str = ""):
    market = (market or "A").strip().upper()
    side = (side or "buy").strip().lower()
    if market not in MARKETS:
        raise HTTPException(status_code=400, detail="市场不正确")
    if side not in ("buy", "sell"):
        raise HTTPException(status_code=400, detail="方向只能是买入或卖出")
    code = (code or "").strip().upper()
    if code and not CODE.match(code):
        raise HTTPException(status_code=400, detail="代码格式不正确")
    if price <= 0 or qty <= 0:
        return {"fee": 0.0, "market": market, "side": side}
    try:
        symbol = world().symbols.get(code)
        fee_market = market
        if symbol is not None and symbol.industry == "银行理财":
            fee, text = 0.0, "银行理财申赎费以产品说明书为准，此处按 0 计"
        else:
            fee, text = instrument_fee(code, fee_market, side, float(price) * float(qty))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    rule = MARKETS[market]
    return {
        "fee": fee,
        "market": market,
        "side": side,
        "text": text or _fee_text(market, side),
        "commission": rule.commission,
        "min_commission": rule.min_commission,
    }


@api.get("/api/quote/{code}")
def quote(code: str, adjust: str = "qfq"):
    code = _code(code)
    if code not in world().series:
        try:
            world().ensure_instrument(code)
        except KeyError:
            raise HTTPException(status_code=404, detail="没有这只标的的真实行情") from None
    if code not in world().series:
        raise HTTPException(status_code=404, detail="没有这只标的的真实行情")
    if adjust not in ("qfq", "raw"):
        raise HTTPException(status_code=400, detail="复权口径不正确")
    return world().quote_bars(code, adjust)


@api.post("/api/inbox/read")
def read_inbox(request: Request):
    world().mark_inbox_read()
    return _commit(request)


@api.get("/api/export/watch.csv")
def export_watch():
    body = world().watch_csv()
    return Response(content=body, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=watch.csv"})


@api.get("/api/export/trades.csv")
def export_trades(market: str = "A"):
    if market not in MARKETS:
        market = "A"
    body = world().trades_csv(market)
    return Response(content=body, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=trades.csv"})


app.include_router(api)
