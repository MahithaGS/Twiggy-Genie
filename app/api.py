"""FastAPI app: REST commerce API, auth, Genie chat (SSE), MCP gateway and the static web app."""
import asyncio
import contextlib
import json
from pathlib import Path

import anyio
from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from . import auth, config, db as dbm, services as S
from .errors import AppError
from .mcp_server import McpGateway, mcp
from .models import User

STATIC = Path(__file__).parent / "static"


def get_db():
    with dbm.SessionLocal() as db:
        yield db


def _bearer(authorization: str | None) -> str | None:
    return authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None


def get_auth(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> tuple[User, str]:
    found = auth.resolve_token(db, _bearer(authorization))
    if not found:
        raise AppError("UNAUTHENTICATED", "Sign in first.", 401)
    return found


def get_user(a: tuple[User, str] = Depends(get_auth)) -> User:
    return a[0]


def web_user(a: tuple[User, str] = Depends(get_auth)) -> User:
    """Profile changes need a real login. Assistant and test tokens cannot loosen anybody's diet or allergens."""
    if a[1] != "web":
        raise AppError("FORBIDDEN", "Assistant tokens cannot change the profile. Use the Twiggy app.", 403)
    return a[0]


class Profile(BaseModel):
    name: str | None = None
    address: str | None = None
    city: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    budget: float | None = None


class SignupBody(Profile):
    email: str
    password: str


class LoginBody(BaseModel):
    email: str
    password: str


class EvalProfile(Profile):
    pass


class AddBody(BaseModel):
    dish_id: str
    quantity: int = 1
    replace_cart: bool = False


class QtyBody(BaseModel):
    quantity: int


class ConfirmBody(BaseModel):
    confirmation_id: str


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


def user_json(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name, "address": u.address, "city": u.city, "diet": u.diet,
            "allergens": u.allergens, "budget": u.budget}


async def _simulator():
    def tick():
        with dbm.SessionLocal() as db:
            S.advance_all_due(db)
    while True:
        await asyncio.sleep(1)
        with contextlib.suppress(Exception):
            await anyio.to_thread.run_sync(tick)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    from .seed import seed
    dbm.init_db()
    with dbm.SessionLocal() as db:
        seed(db)
        if config.DEMO_LOGIN:
            auth.ensure_demo_user(db)
    sim = asyncio.create_task(_simulator())
    async with mcp.session_manager.run():
        yield
    sim.cancel()


def create_app() -> FastAPI:
    app = FastAPI(title="Twiggy", lifespan=lifespan)
    mcp_app = mcp.streamable_http_app()  # also creates mcp.session_manager

    @app.exception_handler(AppError)
    async def _app_error(_: Request, e: AppError):
        return JSONResponse(e.to_dict(), status_code=e.status)

    @app.get("/healthz")
    def healthz(db: Session = Depends(get_db)):
        db.execute(text("select 1"))
        return {"ok": True, "llm_configured": bool(config.LLM_API_KEY), "model": config.LLM_MODEL if config.LLM_API_KEY else None}

    # ---- auth and profile
    @app.post("/api/auth/signup")
    def signup(b: SignupBody, db: Session = Depends(get_db)):
        u, token = auth.signup(db, b.email, b.password, b.model_dump(exclude={"email", "password"}, exclude_none=True))
        return {"token": token, "user": user_json(u)}

    @app.post("/api/auth/login")
    def login(b: LoginBody, db: Session = Depends(get_db)):
        u, token = auth.login(db, b.email, b.password)
        return {"token": token, "user": user_json(u)}

    @app.get("/api/me")
    def me(u: User = Depends(get_user)):
        return user_json(u)

    @app.patch("/api/me")
    def patch_me(b: Profile, u: User = Depends(web_user), db: Session = Depends(get_db)):
        return user_json(auth.update_profile(db, u, b.model_dump(exclude_none=True)))

    @app.post("/api/mcp-token")
    def mcp_token(u: User = Depends(web_user), db: Session = Depends(get_db)):
        """For connecting Claude Desktop, Cursor and others to this user's account."""
        return {"token": auth.issue_token(db, u.id, "mcp"), "mcp_url": "/mcp"}

    @app.post("/api/eval/token")
    def eval_token(b: EvalProfile, db: Session = Depends(get_db)):
        if not config.EVAL_TOKENS_ENABLED:
            raise AppError("DISABLED", "Eval tokens are turned off on this server.", 404)
        u, token = auth.create_eval_user(db, b.model_dump(exclude_none=True))
        return {"token": token, "profile": {"diet": u.diet, "allergens": u.allergens, "city": u.city, "budget": u.budget}}

    # ---- commerce
    @app.get("/api/restaurants")
    def restaurants(request: Request, u: User = Depends(get_user), db: Session = Depends(get_db)):
        q = dict(request.query_params)
        ints = {k: int(q[k]) for k in ("max_price", "max_eta_minutes", "min_spice", "max_spice", "limit") if k in q}
        floats = {"min_rating": float(q["min_rating"])} if "min_rating" in q else {}
        return S.search_restaurants(db, u, query=q.get("query"), cuisine=q.get("cuisine"), veg_only=q.get("veg_only") == "true",
                                    include_closed=q.get("include_closed") == "true", sort=q.get("sort", "rating"), **ints, **floats)

    @app.get("/api/restaurants/{rid}/menu")
    def menu(rid: str, u: User = Depends(get_user), db: Session = Depends(get_db)):
        return S.get_menu(db, u, rid)

    @app.get("/api/cart")
    def cart(u: User = Depends(get_user), db: Session = Depends(get_db)):
        return S.view_cart(db, u)

    @app.post("/api/cart/items")
    def cart_add(b: AddBody, u: User = Depends(get_user), db: Session = Depends(get_db)):
        return S.add_to_cart(db, u, b.dish_id, b.quantity, replace_cart=b.replace_cart)

    @app.patch("/api/cart/items/{dish_id}")
    def cart_qty(dish_id: str, b: QtyBody, u: User = Depends(get_user), db: Session = Depends(get_db)):
        return S.set_quantity(db, u, dish_id, b.quantity)

    @app.delete("/api/cart")
    def cart_clear(u: User = Depends(get_user), db: Session = Depends(get_db)):
        return S.clear_cart(db, u)

    @app.post("/api/cart/preview")
    def preview(u: User = Depends(get_user), db: Session = Depends(get_db)):
        return S.preview_order(db, u)

    @app.post("/api/orders", status_code=201)
    def place(b: ConfirmBody, u: User = Depends(get_user), db: Session = Depends(get_db)):
        return S.place_order(db, u, b.confirmation_id)

    @app.get("/api/orders")
    def orders(u: User = Depends(get_user), db: Session = Depends(get_db)):
        return S.list_orders(db, u, 20)

    @app.get("/api/orders/{oid}")
    def order(oid: str, u: User = Depends(get_user), db: Session = Depends(get_db)):
        return S.track_order(db, u, oid)

    @app.post("/api/orders/{oid}/cancel")
    def cancel(oid: str, u: User = Depends(get_user), db: Session = Depends(get_db)):
        return S.cancel_order(db, u, oid)

    @app.get("/api/orders/{oid}/stream")
    async def order_stream(oid: str, u: User = Depends(get_user)):
        """Server-sent events: one message each time the order's status changes (live tracking)."""
        def read():
            with dbm.SessionLocal() as db:
                return S.track_order(db, u, oid)

        async def gen():
            last = None
            while True:
                data = await anyio.to_thread.run_sync(read)
                if data["status"] != last:
                    last = data["status"]
                    yield f"event: status\ndata: {json.dumps(data)}\n\n"
                if last in ("DELIVERED", "CANCELLED"):
                    return
                await asyncio.sleep(1)
        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    # ---- Genie
    @app.post("/api/chat")
    async def chat(b: ChatBody, u: User = Depends(get_user)):
        from .agent.genie import chat_stream
        return StreamingResponse(chat_stream(u.id, b.message), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/chat/reset")
    def chat_reset(u: User = Depends(get_user), db: Session = Depends(get_db)):
        from .models import Chat
        row = db.get(Chat, u.id)
        if row:
            db.delete(row)
            db.commit()
        return {"ok": True}

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    return McpGateway(app, mcp_app)


app = create_app()
