import asyncio
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
import unicodedata
from collections import defaultdict, deque
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from random import Random
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .ai import MatchAI, recorded_facts
from .cricket import DEMO, DEMO_OPENING
from .live import Hub
from .store import Problem, Store, pack


logger = logging.getLogger(__name__)
PROJECT = Path(__file__).resolve().parents[1]
SESSION_SECONDS = 7 * 24 * 60 * 60
MAX_SEQ = 2**53 - 1


@dataclass(frozen=True)
class Settings:
    db_path: str = str(PROJECT / "data" / "krikbuzz.sqlite3")
    interval: float = 2.5
    simulator: bool = True
    seed_demo: bool = True
    admin_email: str = ""
    admin_password: str = ""
    llm_url: str = ""
    llm_model: str = ""
    llm_key: str = ""

    @classmethod
    def from_env(cls):
        return cls(
            db_path=os.getenv("DATABASE_PATH", cls.db_path),
            interval=max(0.1, min(3.0, float(os.getenv("BALL_INTERVAL_SECONDS", "2.5")))),
            simulator=os.getenv("RUN_SIMULATOR", "1") != "0",
            seed_demo=os.getenv("SEED_DEMO", "1") != "0",
            admin_email=os.getenv("ADMIN_EMAIL", "").strip(),
            admin_password=os.getenv("ADMIN_PASSWORD", ""),
            llm_url=os.getenv("LLM_API_URL", "").strip(),
            llm_model=os.getenv("LLM_MODEL", "").strip(),
            llm_key=os.getenv("LLM_API_KEY", ""),
        )


class BoundedAPI:
    """Limit JSON request size before validation and apply same-origin asset rules."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def with_headers(message):
            if message["type"] == "http.response.start":
                headers = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"same-origin"),
                    (b"content-security-policy",
                     b"default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                     b"form-action 'self'; img-src 'self' data:; connect-src 'self' ws: wss:"),
                ]
                if scope["path"].startswith("/api/"):
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": [*message.get("headers", ()), *headers]}
            await send(message)

        if scope["method"] != "POST" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, with_headers)
        body = bytearray()
        while True:
            event = await receive()
            if event["type"] != "http.request":
                return
            body.extend(event.get("body", b""))
            if len(body) > 8_192:
                return await JSONResponse({"error": "Request body is too large."}, 413)(scope, receive, with_headers)
            if not event.get("more_body", False):
                break
        buffered = {"type": "http.request", "body": bytes(body), "more_body": False}

        async def receive_buffered():
            nonlocal buffered
            if buffered is not None:
                event, buffered = buffered, None
                return event
            return await receive()

        return await self.app(scope, receive_buffered, with_headers)


class SlidingWindow:
    def __init__(self, limit, period):
        self.limit = limit
        self.period = period
        self.entries = defaultdict(deque)
        self.last_cleanup = time.monotonic()

    def check(self, key):
        now = time.monotonic()
        if now - self.last_cleanup > self.period:
            self.entries = defaultdict(deque, {
                ip: timestamps for ip, timestamps in self.entries.items() if timestamps[-1] > now - self.period
            })
            self.last_cleanup = now
        timestamps = self.entries[key]
        while timestamps and timestamps[0] <= now - self.period:
            timestamps.popleft()
        if len(timestamps) >= self.limit:
            wait = max(1, int(timestamps[0] + self.period - now + 0.999))
            raise Problem(429, "Too many requests. Try again shortly.", {"Retry-After": str(wait)})
        timestamps.append(now)


class Login(BaseModel):
    email: Annotated[str, Field(min_length=3, max_length=254)]
    password: Annotated[str, Field(min_length=1, max_length=128)]


class Signup(Login):
    name: Annotated[str, Field(min_length=1, max_length=40)]
    password: Annotated[str, Field(min_length=8, max_length=128)]


class Prediction(BaseModel):
    innings: Annotated[int, Field(strict=True, ge=1, le=MAX_SEQ)]
    over: Annotated[int, Field(strict=True, ge=1, le=20)]
    bucket: Literal["0-5", "6-10", "11+"]


class ChatPost(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=280)]


class Question(BaseModel):
    question: Annotated[str, Field(min_length=1, max_length=300)]


def clean_email(email):
    email = email.strip().casefold()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise Problem(422, "Enter a valid email address.")
    return email


def clean_text(value):
    value = unicodedata.normalize("NFKC", value)
    value = "".join(char for char in value if unicodedata.category(char) not in ("Cf", "Cc", "Cs") or char.isspace())
    value = " ".join(value.split())
    if not value:
        raise Problem(422, "Enter some text first.")
    return value


def password_hash(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    value = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"{salt.hex()}:{value.hex()}"


def password_matches(value, encoded):
    salt, _ = encoded.split(":")
    return hmac.compare_digest(password_hash(value, bytes.fromhex(salt)), encoded)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def bearer(request):
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        raise Problem(401, "Sign in to continue.", {"WWW-Authenticate": "Bearer"})
    return value


def user_from(request, admin=False):
    user = request.app.state.runtime.store.session_user(token_hash(bearer(request)))
    if user is None:
        raise Problem(401, "Your session has expired. Sign in again.", {"WWW-Authenticate": "Bearer"})
    if admin and user["role"] != "admin":
        raise Problem(403, "An admin account is required.")
    return user


def cursor_from(value, default=0):
    if value is None:
        return default
    if not re.fullmatch(r"[0-9]{1,16}", value) or int(value) > MAX_SEQ:
        raise Problem(422, "since must be a non-negative integer.")
    return int(value)


def client_ip(request):
    return request.client.host if request.client else "unknown"


class Runtime:
    def __init__(self, config, store, ai):
        self.config = config
        self.store = store
        self.ai = ai
        self.hub = Hub(store)
        self.rng = Random()
        self.ai_available = asyncio.Event()
        self.auth_limit = SlidingWindow(30, 60)
        self.ask_limit = SlidingWindow(24, 60)
        self.dummy_hash = None

    def session(self, user):
        token = secrets.token_urlsafe(32)
        self.store.create_session(user["id"], token_hash(token), int(time.time()) + SESSION_SECONDS)
        return {"token": token, "user": {key: user[key] for key in ("id", "email", "name", "role")}}

    async def prepare(self):
        self.dummy_hash = await asyncio.to_thread(password_hash, secrets.token_urlsafe(24))
        if self.config.admin_email or self.config.admin_password:
            if not self.config.admin_email or not 12 <= len(self.config.admin_password) <= 128:
                raise RuntimeError("Set ADMIN_EMAIL and an ADMIN_PASSWORD of 12 to 128 characters.")
            email = clean_email(self.config.admin_email)
            existing = self.store.user_by_email(email)
            if existing and existing["role"] != "admin":
                raise RuntimeError("ADMIN_EMAIL already belongs to a fan. Use a different email.")
            if not existing:
                encoded = await asyncio.to_thread(password_hash, self.config.admin_password)
                self.store.create_user(email, "Match Admin", encoded, "admin")
        if self.config.seed_demo and self.store.match_row("demo")["seq"] == 0:
            for kind in DEMO_OPENING:
                self.store.deliver("demo", self.rng, model_enabled=self.ai.enabled, forced_kind=kind)

    def deliver(self, match_id):
        ball, scored, highlights = self.store.deliver(match_id, self.rng, self.ai.enabled)
        self.hub.publish(match_id, ball)
        if scored:
            self.hub.publish(match_id, {"type": "leaderboard", "leaderboard": self.store.leaderboard(match_id)})
        if highlights:
            self.hub.publish(match_id, {
                "type": "innings_summary", "innings": ball["innings"], "highlights": highlights,
            })
        if self.ai.enabled:
            self.ai_available.set()
        return ball

    async def simulate_forever(self):
        deadline = time.monotonic()
        while True:
            try:
                self.deliver("demo")
            except Exception:
                logger.exception("A demo delivery failed. The simulator will retry.")
            deadline = max(deadline + self.config.interval, time.monotonic())
            await asyncio.sleep(max(0, deadline - time.monotonic()))

    async def generate_commentary(self):
        while True:
            self.ai_available.clear()
            pending = self.store.pending_commentary()
            if pending:
                results = await asyncio.gather(*(self.ai.comment(ball) for ball in pending))
                for ball, (line, source) in zip(pending, results):
                    if self.store.save_commentary(ball, line, source):
                        self.hub.publish(ball["matchId"], {
                            "type": "commentary", "seq": ball["seq"], "commentary": line, "commentarySource": source,
                        })
            if summary := self.store.pending_highlights():
                match_id, card = summary
                highlights = await self.ai.arrange_highlights(card["highlights"])
                if self.store.save_highlights(match_id, card, highlights):
                    self.hub.publish(match_id, {
                        "type": "innings_summary", "innings": card["innings"], "highlights": highlights,
                    })
            if not pending and not summary:
                await self.ai_available.wait()


def create_app(settings=None):
    @asynccontextmanager
    async def lifespan(instance):
        config = settings or Settings.from_env()
        store = Store(config.db_path)
        tasks = []
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(3.0), limits=httpx.Limits(max_connections=16)) as client:
                ai = MatchAI(client, config.llm_url, config.llm_model, config.llm_key)
                runtime = Runtime(config, store, ai)
                instance.state.runtime = runtime
                await runtime.prepare()
                if config.simulator:
                    tasks.append(asyncio.create_task(runtime.simulate_forever()))
                if ai.enabled:
                    tasks.append(asyncio.create_task(runtime.generate_commentary()))
                try:
                    yield
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            store.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(BoundedAPI)

    @app.exception_handler(Problem)
    async def problem_handler(_request, exc):
        return JSONResponse({"error": exc.message}, status_code=exc.status, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request, exc):
        issue = exc.errors()[0]
        field = issue["loc"][-1]
        return JSONResponse({"error": f"Invalid {field}. {issue['msg']}."}, status_code=422)

    @app.get("/api/health")
    async def health(request: Request):
        request.app.state.runtime.store.db.execute("SELECT 1")
        return {"status": "ok"}

    @app.post("/api/auth/signup", status_code=201)
    async def signup(body: Signup, request: Request):
        runtime = request.app.state.runtime
        runtime.auth_limit.check(client_ip(request))
        email, name = clean_email(body.email), clean_text(body.name)
        if len(name) > 40 or await runtime.ai.moderate(name) is False:
            raise Problem(422, "Choose a different display name.")
        encoded = await asyncio.to_thread(password_hash, body.password)
        return runtime.session(runtime.store.create_user(email, name, encoded))

    @app.post("/api/auth/login")
    async def login(body: Login, request: Request):
        runtime = request.app.state.runtime
        runtime.auth_limit.check(client_ip(request))
        user = runtime.store.user_by_email(clean_email(body.email))
        valid = await asyncio.to_thread(
            password_matches, body.password, user["password_hash"] if user else runtime.dummy_hash,
        )
        if user is None or not valid:
            raise Problem(401, "Email or password is incorrect.")
        return runtime.session(user)

    @app.get("/api/auth/me")
    async def me(request: Request):
        return {"user": dict(user_from(request))}

    @app.post("/api/auth/logout")
    async def logout(request: Request):
        request.app.state.runtime.store.revoke_session(token_hash(bearer(request)))
        return {"status": "ok"}

    @app.get("/api/matches")
    async def matches(request: Request):
        return {"matches": [request.app.state.runtime.store.match_info(DEMO["id"])]}

    @app.get("/api/matches/{match_id}")
    async def match(match_id: str, request: Request):
        return request.app.state.runtime.store.snapshot(match_id)

    @app.get("/api/matches/{match_id}/balls")
    async def balls(match_id: str, request: Request, since: str | None = None):
        store = request.app.state.runtime.store
        head = store.match_row(match_id)["seq"]
        cursor = cursor_from(since)

        async def body():
            nonlocal cursor
            yield '{"balls":['
            has_rows = False
            while cursor < head:
                page = [ball for ball in store.balls_after(match_id, cursor, limit=256) if ball["seq"] <= head]
                if not page:
                    break
                yield ("," if has_rows else "") + ",".join(pack(ball) for ball in page)
                cursor = page[-1]["seq"]
                has_rows = True
            yield "]}"

        return StreamingResponse(body(), media_type="application/json")

    @app.get("/api/matches/{match_id}/scorecard")
    async def scorecard(match_id: str, request: Request):
        store = request.app.state.runtime.store
        info = store.match_info(match_id)
        return {
            "match": store.match(match_id), "lastSeq": info["lastSeq"],
            "innings": store.scorecards(match_id, info["innings"]),
        }

    @app.post("/api/matches/{match_id}/predictions", status_code=201)
    async def predict(match_id: str, body: Prediction, request: Request):
        store = request.app.state.runtime.store
        user = user_from(request)
        prediction = store.predict(match_id, user["id"], body.innings, body.over, body.bucket)
        return {"prediction": prediction}

    @app.get("/api/matches/{match_id}/predictions")
    async def my_predictions(match_id: str, request: Request):
        user = user_from(request)
        return {"predictions": request.app.state.runtime.store.predictions(match_id, user["id"])}

    @app.get("/api/matches/{match_id}/leaderboard")
    async def leaderboard(match_id: str, request: Request):
        return {"leaderboard": request.app.state.runtime.store.leaderboard(match_id)}

    @app.get("/api/matches/{match_id}/chat")
    async def chat_history(match_id: str, request: Request):
        return {"messages": request.app.state.runtime.store.chat(match_id)}

    @app.post("/api/matches/{match_id}/chat", status_code=201)
    async def chat(match_id: str, body: ChatPost, request: Request):
        runtime = request.app.state.runtime
        runtime.store.match(match_id)
        user = user_from(request)
        message = clean_text(body.text)
        if len(message) > 280:
            raise Problem(422, "Chat messages can contain at most 280 characters.")
        runtime.store.reserve_chat(user["id"])
        if not await runtime.ai.moderate(message):
            raise Problem(422, "That message was blocked. Keep the chat respectful.")
        saved = runtime.store.add_chat(match_id, user, message)
        runtime.hub.publish(match_id, {"type": "chat", "message": saved})
        return {"message": saved}

    @app.post("/api/matches/{match_id}/ask")
    async def ask(match_id: str, body: Question, request: Request):
        runtime = request.app.state.runtime
        runtime.ask_limit.check(client_ip(request))
        question = clean_text(body.question)
        info = runtime.store.match_info(match_id)
        latest = runtime.store.ball(match_id, info["lastSeq"])
        cards = runtime.store.scorecards(match_id, info["innings"])
        last_over = runtime.store.last_over(match_id, info["innings"])
        facts = recorded_facts(runtime.store.match(match_id), latest, cards, last_over)
        return {"answer": await runtime.ai.answer(question, facts)}

    @app.post("/api/matches/{match_id}/simulate")
    async def simulate(match_id: str, request: Request):
        user_from(request, admin=True)
        return {"ball": request.app.state.runtime.deliver(match_id)}

    @app.websocket("/ws")
    async def stream(socket: WebSocket):
        runtime = socket.app.state.runtime
        match_id = socket.query_params.get("matchId", "")
        origin = socket.headers.get("origin")
        if origin and urlsplit(origin).netloc.lower() != socket.headers.get("host", "").lower():
            await socket.close(code=1008)
            return
        with suppress(WebSocketDisconnect):
            try:
                head = runtime.store.match_row(match_id)["seq"]
                since = cursor_from(socket.query_params.get("since"), default=head)
            except Problem as exc:
                await socket.accept()
                await socket.close(code=4404 if exc.status == 404 else 4400, reason=exc.message)
                return
            if since > head:
                await socket.accept()
                await socket.close(code=4400, reason="Replay cursor is ahead of the match.")
                return
            await runtime.hub.stream(socket, match_id, since)

    app.mount("/", StaticFiles(directory=PROJECT / "public", html=True), name="public")
    return app


app = create_app()
