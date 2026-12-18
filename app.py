"""Imperium as a Databricks App (FastAPI + the React/three.js front end in app_static/).

Modes (env IMPERIUM_BACKEND):
  mock        default. Every signed-in user gets their own in-memory Rome. Good for workshops.
  databricks  one shared world provisioned in this workspace. The player acts with their own
              identity (on-behalf-of-user token); the game master and Augustus act as the app's
              service principal. Only IMPERIUM_PLAYER_EMAIL may play; others may watch.

Run locally:  uvicorn app:app --reload   (then open http://localhost:8000)
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from imperium.api import Session
from imperium.world import build_mock, load_config

ROOT = Path(__file__).parent
WORLD = Path(os.environ.get("IMPERIUM_WORLD", ROOT / "worlds" / "rome_27bc.yaml"))
MODE = os.environ.get("IMPERIUM_BACKEND", "mock")
STATIC = ROOT / "app_static"
MAX_SESSIONS = int(os.environ.get("IMPERIUM_MAX_SESSIONS", "200"))

app = FastAPI(title="Imperium")
_lock = threading.Lock()
_sessions: dict[str, Session] = {}


def _who(request: Request) -> str:
    return (request.headers.get("x-forwarded-email")
            or request.headers.get("x-forwarded-preferred-username") or "local")


def _new_session(user: str) -> Session:
    cfg = load_config(WORLD)
    if MODE == "databricks":
        from imperium.backends.databricks import Bindings, DatabricksBackend
        raw = yaml.safe_load(Path(os.environ["IMPERIUM_BINDINGS"]).read_text())
        player = os.environ.get("IMPERIUM_PLAYER_EMAIL") or raw["personas"]["player"].get("user_name")
        raw["personas"]["player"] = {"kind": "user", "user_name": player, "auth": "obo"}
        raw["personas"].setdefault(cfg["gamemaster"], {}).update({"auth": "app"})
        return Session(cfg, DatabricksBackend(cfg, Bindings(cfg, raw)))
    return Session(cfg, build_mock(cfg))


def _session(request: Request, create: bool = True) -> tuple[str, Session]:
    user = _who(request)
    key = "world" if MODE == "databricks" else user
    with _lock:
        if key not in _sessions:
            if not create:
                raise HTTPException(404, "No game yet.")
            if len(_sessions) >= MAX_SESSIONS:
                _sessions.pop(next(iter(_sessions)))
            _sessions[key] = _new_session(user)
        return user, _sessions[key]


def _may_play(request: Request, user: str) -> None:
    if MODE != "databricks":
        return
    allowed = os.environ.get("IMPERIUM_PLAYER_EMAIL")
    if allowed and user.lower() != allowed.lower():
        raise HTTPException(403, f"This world belongs to {allowed}. You may watch.")
    from imperium.backends.databricks import USER_TOKEN
    USER_TOKEN.set(request.headers.get("x-forwarded-access-token"))


@app.get("/api/state")
def state(request: Request):
    user, s = _session(request)
    with _lock:
        return {"user": user, "mode": MODE, **s.state()}


@app.post("/api/act")
async def act(request: Request):
    user, s = _session(request)
    _may_play(request, user)
    body = await request.json()
    with _lock:
        out = s.act(body)
    out["state"].update({"user": user, "mode": MODE})
    return JSONResponse(out)


@app.post("/api/new")
def new_game(request: Request):
    user = _who(request)
    if MODE == "databricks":
        raise HTTPException(400, "A provisioned world cannot be restarted from the app: "
                                 "tear it down and provision again.")
    with _lock:
        _sessions[user] = _new_session(user)
        return {"user": user, "mode": MODE, **_sessions[user].state()}


@app.get("/api/health")
def health():
    return {"ok": True, "mode": MODE, "sessions": len(_sessions)}


if STATIC.exists():
    app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

    @app.get("/{path:path}")
    def spa(path: str):
        target = STATIC / path
        if path and target.is_file() and STATIC in target.resolve().parents:
            return FileResponse(target)
        return FileResponse(STATIC / "index.html")
