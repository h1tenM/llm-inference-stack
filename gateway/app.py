"""Gateway: web pages (sign up, log in, manage API keys) and the chat API (chat.py).

Run locally from the repo root:
    docker compose up --build -d          (Redis + gateway on http://localhost:8000)
"""

import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from gateway import auth, chat, keys
from gateway.db import r
from shared import metrics, schema
from shared.schema import RequestEvent

HERE = Path(__file__).parent
POD = os.environ.get("HOSTNAME", "gateway")   # Kubernetes sets HOSTNAME to the pod name
# Where the chat page's "Live metrics" link points: a full URL, or just a port (":30090")
# for a dashboard on the same host as the gateway. Empty hides the link.
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "")


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await r.aclose()


app = FastAPI(title="llm-inference-stack gateway", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
app.include_router(chat.router)   # /v1/chat and /v1/conversations
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["date"] = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.gmtime(float(ts))) + " UTC"


async def current_user(request: Request) -> str | None:
    return await auth.get_session_user(r, request.cookies.get(auth.SESSION_COOKIE))


def page(request: Request, name: str, status_code: int = 200, **context):
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def logged_in_redirect(token: str) -> RedirectResponse:
    resp = RedirectResponse("/keys", status_code=303)
    resp.set_cookie(
        auth.SESSION_COOKIE, token,
        max_age=schema.SESSION_TTL_S, httponly=True, samesite="lax",
    )
    return resp


# ---- Metrics -------------------------------------------------------------

@app.middleware("http")
async def record_request(request: Request, call_next):
    """Write one request event per /v1/... call; the metrics sidecar ships it to Redis.
    Web pages and /healthz (probed every few seconds by Kubernetes) aren't recorded."""
    started = time.time()
    status = 500   # stays 500 if the handler crashes
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        if request.url.path.startswith("/v1/"):
            key = getattr(request.state, "key", None) or {}   # set by chat.api_key()
            route = request.scope.get("route")
            metrics.emit(RequestEvent(
                ts=time.time(), pod=POD, method=request.method,
                endpoint=getattr(route, "path", request.url.path),   # e.g. /v1/conversations/{conv_id}
                status=status, latency_ms=int((time.time() - started) * 1000),
                user=key.get("user"), key_name=key.get("name"), model=key.get("model"),
                conversation_id=getattr(request.state, "conversation_id", None)
                or request.scope.get("path_params", {}).get("conv_id"),
            ))


# ---- Health --------------------------------------------------------------

@app.get("/healthz")
async def healthz():
    await r.ping()
    return {"ok": True}


# ---- Pages ---------------------------------------------------------------

@app.get("/")
async def home(request: Request):
    user = await current_user(request)
    return RedirectResponse("/keys" if user else "/login", status_code=303)


@app.get("/chat")
async def chat_page(request: Request):
    """A browser page to try an API key. It calls /v1/chat like any other client."""
    return page(request, "chat.html", dashboard_url=DASHBOARD_URL)


@app.get("/signup")
async def signup_form(request: Request):
    return page(request, "signup.html")


@app.post("/signup")
async def signup(request: Request, username: str = Form(...), password: str = Form(...)):
    username = username.strip().lower()
    if not auth.USERNAME_RE.match(username):
        return page(request, "signup.html", 400, username=username,
                    error="Username must be 3-32 characters: a-z, 0-9, _ or -.")
    if len(password) < auth.MIN_PASSWORD_LEN:
        return page(request, "signup.html", 400, username=username,
                    error=f"Password must be at least {auth.MIN_PASSWORD_LEN} characters.")

    # HSETNX only sets the field if it doesn't exist yet, so two people can't
    # grab the same username at the same moment.
    created = await r.hsetnx(schema.user_key(username), "password_hash", auth.hash_password(password))
    if not created:
        return page(request, "signup.html", 400, username=username, error="That username is taken.")
    await r.hset(schema.user_key(username), "created_at", time.time())

    return logged_in_redirect(await auth.create_session(r, username))


@app.get("/login")
async def login_form(request: Request):
    return page(request, "login.html")


@app.post("/login")
async def login(request: Request, username: str = Form(...), password: str = Form(...)):
    username = username.strip().lower()
    stored = await r.hget(schema.user_key(username), "password_hash")
    if not stored or not auth.check_password(password, stored):
        return page(request, "login.html", 401, username=username, error="Wrong username or password.")
    return logged_in_redirect(await auth.create_session(r, username))


@app.post("/logout")
async def logout(request: Request):
    await auth.delete_session(r, request.cookies.get(auth.SESSION_COOKIE))
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.SESSION_COOKIE)
    return resp


# ---- API key pages -------------------------------------------------------
# HTML forms can only send GET and POST, so edit and delete are POSTs.

def check_key_form(name: str, model: str) -> str | None:
    """Returns an error message, or None if the form is fine."""
    if not name or len(name) > keys.MAX_NAME_LEN:
        return f"Key name must be 1-{keys.MAX_NAME_LEN} characters."
    if model not in schema.MODELS:
        return "Unknown model."
    return None


async def keys_page_response(request: Request, user: str, status_code: int = 200, **context):
    return page(request, "keys.html", status_code, user=user,
                keys=await keys.list_keys(r, user), models=schema.MODELS,
                default_model=schema.DEFAULT_MODEL, **context)


@app.get("/keys")
async def keys_page(request: Request):
    user = await current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    return await keys_page_response(request, user)


@app.post("/keys")
async def create_key(request: Request, name: str = Form(...), model: str = Form(...)):
    user = await current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    name = name.strip()
    error = check_key_form(name, model)
    if not error and await keys.count_keys(r, user) >= schema.MAX_KEYS_PER_USER:
        error = f"You can have at most {schema.MAX_KEYS_PER_USER} keys. Delete one first."
    if error:
        return await keys_page_response(request, user, 400, error=error)

    secret = await keys.create_key(r, user, name, model)
    # Rendered directly (not a redirect) so the secret never appears in a URL.
    return await keys_page_response(request, user, new_key=secret, new_key_name=name)


@app.post("/keys/{key_id}/edit")
async def edit_key(request: Request, key_id: str, name: str = Form(...), model: str = Form(...)):
    user = await current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if not await keys.owns_key(r, user, key_id):
        return await keys_page_response(request, user, 404, error="Key not found.")
    name = name.strip()
    error = check_key_form(name, model)
    if error:
        return await keys_page_response(request, user, 400, error=error)
    await keys.update_key(r, key_id, name, model)
    return RedirectResponse("/keys", status_code=303)


@app.post("/keys/{key_id}/delete")
async def delete_key(request: Request, key_id: str):
    user = await current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if await keys.owns_key(r, user, key_id):
        await keys.delete_key(r, user, key_id)
    return RedirectResponse("/keys", status_code=303)


# ---- API -----------------------------------------------------------------

@app.get("/v1/models")
async def list_models():
    """Public list of the models a key can use."""
    return {"models": [{"id": name, "hf_model": hf_id} for name, hf_id in schema.MODELS.items()]}
