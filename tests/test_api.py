"""The JSON API and the FastAPI app, in mock mode."""
from fastapi.testclient import TestClient

import app as webapp


def client():
    webapp._sessions.clear()
    return TestClient(webapp.app)


def test_state_has_world_and_missions():
    c = client()
    st = c.get("/api/state", headers={"x-forwarded-email": "a@x"}).json()
    assert st["year_label"] == "27 BC" and st["rank"] == "eques"
    roma = next(cat for cat in st["world"]["catalogs"] if cat["name"] == "roma")
    assert roma["can_use"]
    aeg = next(cat for cat in st["world"]["catalogs"] if cat["name"] == "aegyptus")
    assert not aeg["can_use"]


def test_each_user_gets_their_own_rome():
    c = client()
    c.post("/api/act", json={"action": "end"}, headers={"x-forwarded-email": "a@x"})
    a = c.get("/api/state", headers={"x-forwarded-email": "a@x"}).json()
    b = c.get("/api/state", headers={"x-forwarded-email": "b@x"}).json()
    assert a["year"] == -26 and b["year"] == -27


def test_denial_marks_the_target_and_choices_wait():
    c = client()
    h = {"x-forwarded-email": "a@x"}
    r = c.post("/api/act", json={"action": "sql", "statement": "SELECT * FROM aegyptus.frumentum.naves"}, headers=h).json()
    assert r["state"]["last_denied"] == "aegyptus" and r["state"]["favour"] == 47
    for _ in range(3):
        r = c.post("/api/act", json={"action": "end"}, headers=h).json()
    assert r["state"]["pending"][0]["prompt"].startswith("Grant Murena")
    r = c.post("/api/act", json={"action": "choose", "index": 0, "yes": False}, headers=h).json()
    assert r["state"]["pending"] == []


def test_sql_result_is_a_table():
    c = client()
    r = c.post("/api/act", json={"action": "sql", "statement": "SELECT COUNT(*) AS n FROM roma.census.cives"},
               headers={"x-forwarded-email": "a@x"}).json()
    assert r["result"] == {"columns": ["n"], "rows": [[8]], "truncated": False}
