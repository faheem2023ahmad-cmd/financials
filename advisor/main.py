import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager, closing, suppress
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import accounts, billing, intelligence, model_comparison, store
from .analysis import analyze, explain, plan_check, prices, ticker, valuation
from .history import request_counts
from .market_sources import alpaca_news, portfolio_trades
from .watchlist_suggestions import suggestions, ticker_trend
from .news_review import monitor_reviews, review_history

load_dotenv()
web = Path(__file__).parent / "web"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def mode():
    value = os.getenv("MARKET_MODE", "demo")
    if value not in {"demo", "connected"}:
        raise ValueError("MARKET_MODE must be demo or connected.")
    return value


async def require_user(request: Request):
    user = await run_in_threadpool(accounts.session_user, request.cookies.get(accounts.COOKIE))
    if not user or user["must_change_password"]:
        raise HTTPException(401, "Sign in to the workspace.")
    with store.for_user(user["id"]):
        yield user


def require_admin(user=Depends(require_user)):
    if not user["admin"]:
        raise HTTPException(403, "Administrator access required.")
    return user


def snapshot(symbol, horizon):
    if horizon not in {"trade", "invest"}:
        raise ValueError("Choose trade or invest.")
    result = analyze(symbol, mode(), horizon)
    result["retrieved_at"] = now()
    return result


def run_alerts():
    state, revision = store.read()
    selected_mode = mode()
    if selected_mode == "demo":
        return
    alerts = state.setdefault("alerts", {})
    status = {}
    run_time = now()
    for key, plan in state.get("plans", {}).items():
        if not plan.get("monitor"):
            continue
        try:
            result = snapshot(plan["symbol"], plan["horizon"])
        except ValueError:
            status[key] = "Price data unavailable"
            continue
        status[key] = "Stale price data" if result["stale"] else f"Checked close of {result['as_of']}"
        checks = plan_check(plan, result)
        for check in checks:
            if check["status"] != "Met":
                continue
            event_date = check.get("event_date", result["as_of"])
            alert_id = repr([key, check["label"], check["threshold"], event_date])
            alerts.setdefault(alert_id, {"symbol": plan["symbol"], "horizon": plan["horizon"],
                                       "rule": check, "as_of": event_date, "at": run_time})
    if status:
        state["alert_status"] = {"at": run_time, "plans": status}
        state["alerts"] = dict(list(alerts.items())[-500:])
        store.write(state, revision)


async def monitor():
    interval = max(60, int(os.getenv("ALERT_INTERVAL_SECONDS", "900")))
    while True:
        try:
            for user_id in await run_in_threadpool(store.active_users):
                with store.for_user(user_id):
                    try:
                        await run_in_threadpool(run_alerts)
                    except (store.StoreError, store.Conflict, ValueError):
                        logging.getLogger(__name__).warning("An alert check was deferred for one workspace.")
        except Exception:
            logging.getLogger(__name__).warning("Alert check deferred. Check configuration or retry next interval.")
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app):
    market_mode = mode()
    review_enabled = os.getenv("NEWS_REVIEW_ENABLED", "false").strip().lower() == "true"
    interval = int(os.getenv("NEWS_REVIEW_INTERVAL_MINUTES", "60")) if review_enabled else 60
    if interval < 1:
        raise ValueError("NEWS_REVIEW_INTERVAL_MINUTES must be a positive integer.")
    tasks = [asyncio.create_task(monitor())] if market_mode == "connected" else []
    if review_enabled:
        tasks.append(asyncio.create_task(monitor_reviews(market_mode, interval)))
    if market_mode == "connected" and intelligence.enabled() and os.getenv("HISTORY_INGEST_ENABLED", "").lower() == "true":
        tasks.append(asyncio.create_task(intelligence.monitor_history()))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(title="Financial Advisor", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(accounts.router)
app.mount("/assets", StaticFiles(directory=web), name="assets")


@app.middleware("http")
async def enforce_json(request: Request, call_next):
    if request.method == "POST" and request.url.path.startswith("/api/"):
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"detail": "Expected application/json."}, status_code=415)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    return response


@app.exception_handler(ValueError)
async def invalid(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.exception_handler(store.StoreError)
async def db_unavailable(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=503)


@app.exception_handler(store.Conflict)
async def conflict(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.get("/healthz")
def health():
    return {"status": "up"}


@app.get("/login")
def login_page():
    return FileResponse(web / "login.html")


@app.get("/")
def index(request: Request):
    user = accounts.session_user(request.cookies.get(accounts.COOKIE))
    if not user or user["must_change_password"]:
        return RedirectResponse("/login", status_code=303)
    return FileResponse(web / "index.html")


@app.get("/api/openai-credit", dependencies=[Depends(require_admin)])
def openai_credit():
    return JSONResponse(billing.balance(), headers={"Cache-Control": "no-store"})


@app.get("/api/workspace")
def workspace(user=Depends(require_user)):
    state, _ = store.read()
    return {"state": state, "extended_model": model_comparison.extended_model(), "mode": mode(), "analyst": bool(os.getenv("OPENAI_API_KEY")), "user": user}


@app.get("/api/news", dependencies=[Depends(require_user)])
def news():
    state, _ = store.read()
    holdings = tuple(symbol for symbol, holding in state.get("holdings", {}).items() if holding["shares"] > 0)
    feeds = {}
    for name, symbols in (("market", ()), ("portfolio", holdings)):
        if name == "portfolio" and not symbols:
            feeds[name] = {"articles": [], "message": "Add a stock in My Portfolio to see related headlines."}
            continue
        try:
            articles = alpaca_news(symbols)
        except ValueError as exc:
            feeds[name] = {"articles": [], "message": str(exc)}
        else:
            feeds[name] = {"articles": articles, "message": "No recent headlines found." if not articles else ""}
    return feeds


@app.get("/api/news-reviews", dependencies=[Depends(require_user)])
def news_reviews(symbol: str = "", start: datetime | None = None, end: datetime | None = None, page: int = 1):
    if page < 1 or page > 100000:
        raise ValueError("Invalid page number.")
    if any(bound is not None and bound.tzinfo is not None for bound in (start, end)):
        raise ValueError("Enter dates and times in Eastern Time without an offset.")
    if start and end and start > end:
        raise ValueError("The start must be on or before the end.")
    try:
        exclusive_end = end + timedelta(minutes=1) if end else None
    except OverflowError:
        raise ValueError("Invalid end date.") from None
    return review_history(ticker(symbol) if symbol.strip() else None, start, exclusive_end, page)


@app.post("/api/news-reviews/run", dependencies=[Depends(require_user)])
def start_news_review(extended: bool = False):
    try:
        at = datetime.now(timezone.utc)
        if extended:
            saved = model_comparison.run(at, mode(), ("openai",), extended=True)
        else:
            saved = run_review(at, mode(), trigger="manual")
    except Exception as exc:
        logging.getLogger(__name__).warning("Manual news review could not be saved (%s).", type(exc).__name__)
        raise store.StoreError("The review could not be saved. Check the database and app logs.") from None
    if not saved:
        raise HTTPException(409, "A review is already running or was just started. Try again shortly.")
    return {"saved": True}


def run_review(at, market_mode, trigger):
    return model_comparison.run(at, market_mode, ("openai",), trigger=trigger)


class ComparisonRequest(BaseModel):
    providers: list[str] = Field(min_length=1, max_length=4)


@app.get("/api/model-comparisons", dependencies=[Depends(require_user)])
def model_comparisons(page: int = 1):
    if not 1 <= page <= 100000:
        raise ValueError("Invalid page number.")
    try:
        return model_comparison.history(page)
    except Exception as exc:
        raise store.StoreError("Model comparison history is unavailable. Check the database migration and permissions.") from exc


@app.post("/api/model-comparisons/run", dependencies=[Depends(require_user)])
def run_model_comparison(body: ComparisonRequest):
    if set(body.providers) - model_comparison.PROVIDERS.keys() or len(set(body.providers)) != len(body.providers):
        raise ValueError("Choose distinct supported model providers.")
    try:
        identifier = model_comparison.run(datetime.now(timezone.utc), mode(), body.providers)
    except Exception as exc:
        logging.getLogger(__name__).warning("Model comparison could not be saved (%s).", type(exc).__name__)
        raise store.StoreError("The comparison could not be saved. Check the database migration and permissions.") from None
    if not identifier:
        raise HTTPException(409, "A review is already running. Try again shortly.")
    return {"id": identifier}


@app.get("/api/intelligence/{symbol}", dependencies=[Depends(require_user)])
def intelligence_route(symbol: str, timeframe: str = "1Day", strategy: str = "short"):
    if timeframe not in {"1Day", "1Hour", "15Min", "1Min"} or strategy not in intelligence.HORIZONS:
        raise ValueError("Choose a supported interval and strategy.")
    if mode() != "connected" or not intelligence.enabled():
        return {"enabled": False}
    return {"enabled": True, **intelligence.profile(ticker(symbol), timeframe, strategy)}


@app.get("/api/backtests", dependencies=[Depends(require_user)])
def backtest_history():
    if not intelligence.enabled():
        return {"enabled": False, "results": []}
    gaps = []

    def load():
        with closing(store.connection()) as conn:
            return [{"id": row[0], "created": row[1].replace(tzinfo=timezone.utc), "configuration": json.loads(row[2]),
                     "metrics": json.loads(row[3])}
                    for row in conn.execute("SELECT TOP (25) Id,CreatedAtUtc,Configuration,Metrics FROM dbo.BacktestResult "
                                            "WHERE UserId=? ORDER BY CreatedAtUtc DESC,Id DESC", store.owner_id())]

    return {"enabled": True, "results": intelligence._section("Saved backtests", load, gaps, []), "gaps": gaps}


@app.get("/api/admin/intelligence-health", dependencies=[Depends(require_admin)])
def intelligence_health():
    return {
        "enabled": intelligence.enabled(), "modules": sorted(intelligence.enabled_modules()),
        "configured": {name: bool(os.getenv(setting)) for name, setting in (
            ("alpaca", "ALPACA_API_KEY"), ("sec", "SEC_USER_AGENT"), ("fred", "FRED_API_KEY"),
            ("alpha_vantage", "ALPHA_VANTAGE_API_KEY"), ("finnhub", "FINNHUB_API_KEY"), ("options", "ALPACA_OPTIONS_FEED"),
        )}, "http_attempts_since_startup": request_counts(),
    }


@app.get("/api/analysis/{symbol}", dependencies=[Depends(require_user)])
def analysis_route(symbol: str, horizon: str = "trade"):
    result = snapshot(symbol, horizon)
    state, _ = store.read()
    plan = state.get("plans", {}).get(f"{result['symbol']}:{horizon}")
    return {**result, "checks": plan_check(plan, result) if plan else [], "plan": plan}


@app.get("/api/watchlist/suggestions", dependencies=[Depends(require_user)])
def watchlist_suggestions():
    state, _ = store.read()
    return suggestions(state, mode())


@app.get("/api/watchlist/trend/{symbol}", dependencies=[Depends(require_user)])
def watchlist_trend(symbol: str, period: str = "month"):
    return ticker_trend(ticker(symbol), period, mode())


@app.get("/api/briefing", dependencies=[Depends(require_user)])
def briefing():
    state, _ = store.read()
    output = []
    for symbol in state.get("watchlist", [])[:5]:
        try:
            result = snapshot(symbol, "trade")
        except ValueError:
            output.append({"symbol": symbol, "error": "Market data unavailable"})
            continue
        since = "2025-01-31" if result["mode"] == "demo" else datetime.now(timezone.utc).date().isoformat()
        upcoming = sorted(
            (item for item in result["evidence"] if item["type"] == "earnings" and item["date"] >= since
             and not item["detail"]["reported"]),
            key=lambda item: item["date"],
        )
        output.append({"symbol": symbol, "close": result["price"], "as_of": result["as_of"],
                       "change_pct": result["change_pct"], "stale": result["stale"],
                       "earnings": upcoming[0] if upcoming else None})
    return output


class AnalystQuery(BaseModel):
    symbol: str
    horizon: str
    question: str = Field(min_length=2, max_length=1200)


@app.post("/api/analyst", dependencies=[Depends(require_user)])
def analyst(body: AnalystQuery):
    result = snapshot(body.symbol, body.horizon)
    state, _ = store.read()
    symbol = result["symbol"]
    plan = state.get("plans", {}).get(f"{symbol}:{body.horizon}")
    position = state.get("holdings", {}).get(symbol)
    if position:
        mark = None if result["stale"] else result["price"]
        position = {**position, **valuation(position["shares"], position["cost"], mark)}
    supporting_research = intelligence._section("Authorized research", lambda: intelligence.excerpts(symbol, body.question),
                                                result["gaps"], [])
    result["evidence"] = [*result["evidence"], *supporting_research]
    answer = explain(body.question, result, plan, position)
    return {**answer, "evidence": result["evidence"], "as_of": result["as_of"]}


@app.get("/api/portfolio", dependencies=[Depends(require_user)])
def portfolio():
    state, revision = store.read()
    holdings = state.get("holdings", {})
    market_mode = mode()
    trades = portfolio_trades(tuple(holdings)) if market_mode == "connected" else {}
    output = []
    for symbol, holding in holdings.items():
        trade = trades.get(symbol, {})
        mark, as_of, stale = trade.get("price"), trade.get("time"), trade.get("stale", False)
        if market_mode == "demo":
            try:
                row = prices(symbol, market_mode)[-1]
                mark, as_of = row["close"], row["date"]
            except ValueError:
                pass
        output.append({"symbol": symbol, **holding, "price": mark, "as_of": as_of, "stale": stale,
                       "price_feed": trade.get("feed"),
                       **valuation(holding["shares"], holding["cost"], mark)})
    return {"revision": revision, "rows": output, "cash": state.get("cash"), "mode": market_mode}


@app.get("/api/admin/users", dependencies=[Depends(require_admin)])
def admin_users():
    with closing(store.connection()) as conn:
        rows = conn.execute(
            "SELECT u.UserId, u.Username, u.Email, u.LastName, u.Phone, u.IsAdmin, u.IsEnabled, u.VerifiedAt, "
            "(SELECT COUNT(*) FROM dbo.AdvisorSession s WHERE s.UserId=u.UserId AND s.ExpiresAt>SYSUTCDATETIME()) "
            "FROM dbo.AdvisorUser u ORDER BY u.Username"
        )
        return [{"id": row[0], "username": row[1], "email": row[2], "last_name": row[3], "phone": row[4],
                 "admin": bool(row[5]), "enabled": bool(row[6]), "verified": row[7] is not None,
                 "sessions": row[8]} for row in rows]


@app.get("/api/admin/users/{user_id}/portfolio", dependencies=[Depends(require_admin)])
def admin_portfolio(user_id: int):
    with closing(store.connection()) as conn:
        if not conn.execute("SELECT 1 FROM dbo.AdvisorUser WHERE UserId=?", user_id).fetchone():
            raise HTTPException(404, "Account not found.")
    with store.for_user(user_id):
        return portfolio()


class SecurityAction(BaseModel):
    enabled: bool | None = None
    revoke_sessions: bool = False


@app.post("/api/admin/users/{user_id}/security")
def admin_security(user_id: int, body: SecurityAction, admin=Depends(require_admin)):
    if user_id == admin["id"]:
        raise ValueError("Use Sign out to close your own session.")
    with closing(store.connection()) as conn:
        cursor = conn.execute("SELECT 1 FROM dbo.AdvisorUser WITH (UPDLOCK,HOLDLOCK) WHERE UserId=?", user_id)
        if not cursor.fetchone():
            raise HTTPException(404, "Account not found.")
        if body.enabled is not None:
            conn.execute("UPDATE dbo.AdvisorUser SET IsEnabled=? WHERE UserId=?", body.enabled, user_id)
        if body.revoke_sessions or body.enabled is False:
            conn.execute("DELETE FROM dbo.AdvisorSession WHERE UserId=?", user_id)
        conn.commit()
    return {"saved": True}


class Scenario(BaseModel):
    shares: float = Field(gt=0, le=1e9, allow_inf_nan=False)
    entry: float = Field(gt=0, le=1e9, allow_inf_nan=False)
    exit: float = Field(ge=0, le=1e9, allow_inf_nan=False)


@app.post("/api/scenario", dependencies=[Depends(require_user)])
def scenario(body: Scenario):
    return valuation(body.shares, body.entry, body.exit)


class Holding(BaseModel):
    symbol: str
    shares: float = Field(ge=0, le=1e9, allow_inf_nan=False)
    cost: float = Field(ge=0, le=1e9, allow_inf_nan=False)
    original_symbol: str | None = None
    original_updated_at: str | None = None
    create_only: bool = False


class HoldingRemoval(BaseModel):
    symbol: str
    original_updated_at: str | None = None


@app.get("/api/portfolio/transactions", dependencies=[Depends(require_user)])
def portfolio_transactions(before: int | None = None):
    if before is not None and not 0 < before < 2**63:
        raise ValueError("Invalid transaction cursor.")
    return store.transaction_history(before)


class PortfolioTrade(BaseModel):
    symbol: str
    side: str = Field(pattern="^(buy|sell)$")
    shares: Decimal = Field(gt=0, le=10**9, decimal_places=8)
    price: Decimal = Field(gt=0, le=10**9, decimal_places=8)
    revision: int


@app.post("/api/portfolio/trade", dependencies=[Depends(require_user)])
def record_trade(body: PortfolioTrade):
    symbol = ticker(body.symbol)
    state, revision = store.read()
    if body.revision != revision:
        raise store.Conflict("Portfolio changed. Refresh prices and check the trade again.")
    holdings = state.setdefault("holdings", {})
    position = holdings.get(symbol, {})
    held = Decimal(str(position.get("shares", 0)))
    average = Decimal(str(position.get("cost", 0)))
    cash = Decimal(str(state.get("cash") or 0))
    cash_before = cash
    value = body.price * body.shares
    if body.side == "buy":
        if value > cash:
            raise ValueError("Insufficient buying power. Set your available cash first.")
        if symbol not in holdings and len(holdings) >= 25:
            raise ValueError("The workspace supports up to 25 tracked holdings.")
        shares = held + body.shares
        average = (held * average + value) / shares
        cash -= value
    else:
        if body.shares > held:
            raise ValueError("Cannot sell more shares than you hold.")
        shares = held - body.shares
        cash += value
    if shares > 10**9 or cash > 10**12:
        raise ValueError("Trade exceeds portfolio limits.")
    if shares:
        holdings[symbol] = {"shares": float(shares), "cost": float(average),
                            "updated_at": datetime.now(timezone.utc).isoformat()}
    else:
        del holdings[symbol]
    state["cash"] = float(cash)
    store.write(state, revision, trade={
        "symbol": symbol, "side": body.side, "shares": body.shares, "price": body.price,
        "total": value, "cash_before": cash_before, "cash_after": cash,
        "realized": (body.price - average) * body.shares if body.side == "sell" else None,
    })
    return {"symbol": symbol, "cash": state["cash"], "value": float(value)}


class Cash(BaseModel):
    amount: float | None = Field(default=None, ge=0, le=1e12, allow_inf_nan=False)


class Watch(BaseModel):
    symbol: str
    remove: bool = False


class Plan(BaseModel):
    symbol: str
    horizon: str
    thesis: str = Field(min_length=1, max_length=1500)
    invalidation: str = Field(default="", max_length=1500)
    entry: float | None = Field(default=None, gt=0, le=1e9, allow_inf_nan=False)
    exit: float | None = Field(default=None, gt=0, le=1e9, allow_inf_nan=False)
    earnings_after: date | None = None
    review_date: date | None = None
    monitor: bool = False


class Decision(BaseModel):
    symbol: str
    horizon: str
    action: str
    reason: str = Field(min_length=1, max_length=1200)
    shares: float | None = Field(default=None, gt=0, le=1e9, allow_inf_nan=False)
    fill: float | None = Field(default=None, gt=0, le=1e9, allow_inf_nan=False)


@app.post("/api/holdings", dependencies=[Depends(require_user)])
def holding_write(body: Holding):
    state, revision = store.read()
    key = ticker(body.symbol)
    holdings = state.setdefault("holdings", {})
    original = ticker(body.original_symbol) if body.original_symbol is not None else None
    if original:
        _check_holding_version(holdings, original, body.original_updated_at)
        if key != original and key in holdings:
            raise store.Conflict(f"{key} already exists. Edit that holding or delete the duplicate first.")
        if body.shares == 0:
            raise ValueError("Enter positive shares or use Delete to remove this holding.")
        holdings.pop(original)
    elif body.create_only and key in holdings:
        raise store.Conflict(f"{key} already exists. Use Edit on the existing holding.")
    if body.shares == 0:
        holdings.pop(key, None)
    else:
        if key not in holdings and len(holdings) >= 25:
            raise ValueError("The workspace supports up to 25 tracked holdings.")
        holdings[key] = {"shares": body.shares, "cost": body.cost, "updated_at": datetime.now(timezone.utc).isoformat()}
    store.write(state, revision)
    return {"saved": True}


def _check_holding_version(holdings, symbol, expected):
    holding = holdings.get(symbol)
    if not holding or (expected is not None and holding["updated_at"] != expected):
        raise store.Conflict(f"{symbol} has changed or was removed. Refresh My Portfolio and try again.")


@app.post("/api/holdings/delete", dependencies=[Depends(require_user)])
def holding_delete(body: HoldingRemoval):
    state, revision = store.read()
    symbol = ticker(body.symbol)
    holdings = state.get("holdings", {})
    _check_holding_version(holdings, symbol, body.original_updated_at)
    del holdings[symbol]
    store.write(state, revision)
    return {"saved": True}


@app.post("/api/cash", dependencies=[Depends(require_user)])
def cash_write(body: Cash):
    state, revision = store.read()
    state["cash"] = body.amount
    store.write(state, revision)
    return {"saved": True}


@app.post("/api/watchlist", dependencies=[Depends(require_user)])
def watch_write(body: Watch):
    state, revision = store.read()
    items = set(state.get("watchlist", []))
    symbol = ticker(body.symbol)
    if body.remove:
        items.discard(symbol)
    else:
        items.add(symbol)
        if len(items) > 25:
            raise ValueError("The workspace supports up to 25 watchlist tickers.")
    state["watchlist"] = sorted(items)
    store.write(state, revision)
    return {"saved": True}


@app.post("/api/plans", dependencies=[Depends(require_user)])
def plan_write(body: Plan):
    if body.horizon not in {"trade", "invest"} or not body.thesis.strip():
        raise ValueError("Choose a horizon and enter your thesis.")
    state, revision = store.read()
    symbol = ticker(body.symbol)
    plans = state.setdefault("plans", {})
    key = f"{symbol}:{body.horizon}"
    if key not in plans and len(plans) >= 25:
        raise ValueError("The workspace supports up to 25 plans.")
    plans[key] = {**body.model_dump(mode="json"), "symbol": symbol, "updated_at": now()}
    store.write(state, revision)
    return {"saved": True}


@app.post("/api/journal", dependencies=[Depends(require_user)])
def journal_write(body: Decision):
    if body.action not in {"wait", "skip", "paper_buy", "paper_sell"} or not body.reason.strip():
        raise ValueError("Select a valid decision and enter a reason.")
    state, revision = store.read()
    symbol = ticker(body.symbol)
    paper = state.setdefault("paper", {})
    balance = paper.get(symbol, 0)
    if body.action.startswith("paper_"):
        if body.shares is None or body.fill is None:
            raise ValueError("Enter a positive quantity and simulated fill price.")
        if body.action == "paper_sell" and body.shares > balance:
            raise ValueError("The paper account does not hold enough shares.")
        delta = Decimal(str(body.shares))
        paper[symbol] = float(Decimal(str(balance)) + (delta if body.action == "paper_buy" else -delta))
    result = None
    checks = []
    plan = state.get("plans", {}).get(f"{symbol}:{body.horizon}")
    try:
        result = snapshot(symbol, body.horizon)
        checks = plan_check(plan, result) if plan else []
        result.pop("prices")
    except ValueError:
        if body.horizon not in {"trade", "invest"}:
            raise ValueError("Choose trade or invest.") from None
    state.setdefault("journal", []).append({
        **body.model_dump(), "symbol": symbol, "id": uuid4().hex, "at": now(),
        "snapshot": result, "checks": checks, "plan": plan, "mode": mode(),
    })
    store.write(state, revision)
    return {"saved": True}
