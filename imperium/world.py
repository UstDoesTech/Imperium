"""Load a world definition (YAML) into engine state.

The same file drives three things:
  * the mock backend (`build_mock`),
  * the provisioner that creates the world in a real workspace (`provision.py`),
  * the game rules (ranks, favour, missions, events) read by `game.py`.
"""
from __future__ import annotations

import random
from pathlib import Path
from typing import Callable, Optional

import yaml

from .authz import State
from .model import (
    Column, ColumnMask, Dashboard, GenieSpace, Grant, Job, ObjectPermission, Principal,
    PrincipalKind, Privilege, RowFilter, Securable, SecurableType,
)


def load_config(path: str | Path) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def generated_rows(name: str) -> list[list]:
    """Deterministic seed data too long to write out by hand."""
    if name == "grain":
        # The Epitome de Caesaribus puts Egypt's annual grain for Rome under Augustus at
        # 20 million modii. Four convoys a year, with some year-to-year variation.
        rng = random.Random(27)
        rows = []
        for year in [y for y in range(-28, 15) if y != 0]:
            for i, port in enumerate(["Alexandria", "Alexandria", "Pelusium", "Alexandria"]):
                rows.append([year, f"classis {['I', 'II', 'III', 'IV'][i]}",
                             rng.randint(45, 55) * 100_000, port])
        return rows
    raise ValueError(f"Unknown generator {name}")


def resolve_rows(rows, resolve: Callable[[str], str]) -> list[list]:
    if isinstance(rows, str) and rows.startswith("generated:"):
        rows = generated_rows(rows.split(":", 1)[1])
    out = []
    for r in rows or []:
        out.append([resolve(v[1:]) if isinstance(v, str) and v.startswith("@") else v for v in r])
    return out


def iter_objects(cfg: dict):
    """Yield (type, full_name, owner, spec) for every securable, parents first."""
    for cname, cat in cfg["catalogs"].items():
        cowner = cat.get("owner", cfg["princeps"])
        yield SecurableType.CATALOG, cname, cowner, cat
        for sname, sch in (cat.get("schemas") or {}).items():
            sowner = sch.get("owner", cowner)
            yield SecurableType.SCHEMA, f"{cname}.{sname}", sowner, sch
            for tname, t in (sch.get("tables") or {}).items():
                yield SecurableType.TABLE, f"{cname}.{sname}.{tname}", t.get("owner", sowner), t
            for vname, v in (sch.get("views") or {}).items():
                yield SecurableType.VIEW, f"{cname}.{sname}.{vname}", v.get("owner", sowner), v


def build_state(cfg: dict) -> State:
    s = State(metastore=cfg["metastore"], year=cfg["start_year"])
    for p in cfg["principals"]:
        s.principals[p["name"]] = Principal(p["name"], PrincipalKind(p["kind"]), p.get("display", ""))
    for g, members in cfg["groups"].items():
        s.principals[g] = Principal(g, PrincipalKind.GROUP, members=set(members or []))
    s.admins = set(cfg.get("admins", [cfg["princeps"]]))
    for typ, fqn, owner, spec in iter_objects(cfg):
        sec = Securable(typ, fqn, owner, comment=spec.get("comment", ""))
        if typ is SecurableType.TABLE:
            if spec.get("system"):
                sec.columns = [Column(c) for c in
                               ["event_year", "actor", "action_name", "securable", "allowed", "detail"]]
            else:
                sec.columns = [Column(c["name"], c.get("type", "STRING")) for c in spec["columns"]]
            if spec.get("row_filter"):
                rf = spec["row_filter"]
                sec.row_filter = RowFilter(rf["columns"], rf["expr"])
            for col, m in (spec.get("masks") or {}).items():
                sec.masks[col] = ColumnMask(col, m["expr"], m.get("using", []))
        if typ is SecurableType.VIEW:
            sec.definition = spec["definition"]
        s.securables[fqn] = sec
    for principal, priv, _typ, obj in cfg.get("grants", []):
        s.grants.add(Grant(principal, Privilege.parse(priv), obj.lower()))
    for sid, g in (cfg.get("genie") or {}).items():
        s.genie[sid] = GenieSpace(sid, g["title"], g["owner"], g["tables"], g.get("instructions", ""),
                                  g.get("samples", []),
                                  {k: ObjectPermission.parse(v) for k, v in (g.get("acl") or {}).items()})
    for did, d in (cfg.get("dashboards") or {}).items():
        s.dashboards[did] = Dashboard(did, d["title"], d["owner"], d["datasets"],
                                      acl={k: ObjectPermission.parse(v) for k, v in (d.get("acl") or {}).items()})
    for jname, j in (cfg.get("jobs") or {}).items():
        s.jobs[jname] = Job(jname, j["owner"], j["run_as"], j["sql"],
                            {k: ObjectPermission.parse(v) for k, v in (j.get("acl") or {}).items()})
    return s


def build_mock(cfg: dict):
    from .backends.mock import MockBackend
    state = build_state(cfg)
    backend = MockBackend(state)
    for typ, fqn, owner, spec in iter_objects(cfg):
        if typ is SecurableType.TABLE and not spec.get("system"):
            cols = [c["name"] for c in spec["columns"]]
            backend.create_storage(fqn, cols, resolve_rows(spec.get("rows"), lambda n: n), owner)
    backend.hidden = {cfg["gamemaster"]}
    for sp, users in (cfg.get("service_principal_users") or {}).items():
        backend.sp_users[sp] = set(users)
    return backend
