"""A JSON surface over the game, shared by the FastAPI app and the in-browser demo.

Everything here takes and returns plain dicts, so the same code runs behind HTTP on
Databricks Apps and inside Pyodide in a browser.
"""
from __future__ import annotations

from typing import Optional

from .backends.base import Backend
from .game import ACTIVE, Game, GameOver
from .model import PermissionDenied, QueryResult, roman_year

MAX_ROWS = 200


def table(r: Optional[QueryResult]) -> Optional[dict]:
    if r is None:
        return None
    rows = [[v if isinstance(v, (int, float, str)) or v is None else str(v) for v in row]
            for row in r.rows[:MAX_ROWS]]
    return {"columns": r.columns, "rows": rows, "truncated": len(r.rows) > MAX_ROWS}


class Session:
    def __init__(self, cfg: dict, backend: Backend):
        self.cfg, self.b = cfg, backend
        self._buf: list[str] = []
        self.log: list[dict] = []
        self.game = Game(cfg, backend, chooser=None, say=self._say)
        self._flush()

    # ------------------------------------------------------------------ output
    def _say(self, line: str) -> None:
        for part in line.split("\n"):
            if part.strip():
                self._buf.append(part.rstrip())

    def _flush(self) -> list[str]:
        out, self._buf = self._buf, []
        for line in out:
            self.log.append({"year": self.game.year if hasattr(self, "game") else None, "text": line})
        self.log = self.log[-400:]
        return out

    # ------------------------------------------------------------------ state
    def state(self) -> dict:
        g, p = self.game, self.game.p
        ranks = [r["name"] for r in g.ranks]
        return {
            "year": g.year, "year_label": roman_year(g.year),
            "start_year": self.cfg["start_year"], "end_year": self.cfg["end_year"],
            "player": p.name, "rank": g.rank_name, "rank_index": p.rank, "ranks": ranks,
            "favour": p.favour, "wealth": p.wealth, "status": p.status,
            "flags": sorted(p.flags), "over": g.over, "princeps": g.princeps,
            "thresholds": {k: v for k, v in g.rules.items() if isinstance(v, int)},
            "missions": [{
                "id": m["id"], "key": m["key"], "title": m["title"], "prompt": m["prompt"].strip(),
                "hint": m.get("hint", "").strip(), "lesson": m.get("lesson", ""),
                "kind": "answer" if ("answer_sql" in m or "answer_principal" in m) else "action",
                "repeat": m.get("repeat"),
            } for m in (g.missions() if p.status == ACTIVE and not g.over else [])],
            "done": sorted(p.done),
            "events": [{"title": e["title"], "text": e["text"].strip(),
                        "lesson": (e.get("lesson") or "").strip()} for e in g.current_events],
            "pending": [{"index": i, "prompt": op["prompt"]} for i, op in enumerate(g.pending)],
            "world": self.b.world_view(p.name),
            "last_denied": g.last_denied,
            "log": self.log[-120:],
        }

    # ------------------------------------------------------------------ actions
    def act(self, action: dict) -> dict:
        g = self.game
        g.last_denied = None
        kind = action.get("action")
        result, extra = None, {}
        try:
            if kind == "sql":
                result = table(g.sql(action["statement"]))
            elif kind == "ask":
                out = g.ask(action["space"], action["question"])
                if out:
                    extra["genie"] = out[0]
                    result = table(out[1])
            elif kind == "view":
                out = g.view(action["dashboard"])
                extra["datasets"] = {k: table(v) for k, v in (out or {}).items()}
            elif kind == "publish":
                g.publish(action["dashboard"], bool(action.get("embed")))
            elif kind == "share":
                g.share(action["kind"], action["id"], action["principal"], action.get("level"))
            elif kind == "run":
                result = table(g.run(action["job"]))
            elif kind == "runas":
                g.runas(action["job"], action["principal"])
            elif kind == "petition":
                g.petition(action["privilege"], action["type"], action["name"])
            elif kind == "join":
                g.join(action["group"])
            elif kind == "answer":
                g.answer(action["mission"], str(action["value"]))
            elif kind == "letter":
                g.letter()
            elif kind == "choose":
                g.resolve_choice(int(action.get("index", 0)), bool(action.get("yes")))
            elif kind == "end":
                g.end_year()
            else:
                self._say(f"Unknown action '{kind}'.")
        except GameOver as e:
            self._say(str(e))
        except PermissionDenied as e:
            self._say(str(e))
        except (KeyError, ValueError) as e:
            self._say(f"Could not do that: {e}")
        lines = self._flush()
        return {"output": lines, "result": result, **extra, "state": self.state()}
