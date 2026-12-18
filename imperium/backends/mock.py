"""In-memory stand-in for a Databricks workspace.

Data lives in SQLite. Each query is authorised by `Authorizer`, then run against
temporary views that apply row filters, column masks and view definitions *as the
calling principal*, the way Unity Catalog does. Players write Databricks-flavoured SQL
against three-part names; the mock rewrites those names to its own storage tables.
"""
from __future__ import annotations

import itertools
import re
import sqlite3
from typing import Optional

from ..authz import Authorizer, State
from ..model import (
    Grant, ObjectPermission, PermissionDenied, PrincipalKind, Privilege, QueryResult,
    SecurableType,
)
from .base import Backend

from ..sqlnames import FQN_RE, IDENT, _strip
PRINCIPAL_RE = r"`([^`]+)`|([\w@.\-]+)"

UNDROP_RETENTION_YEARS = 0   # managed tables can be undropped within the same game year
                             # (Databricks: 7 days by default)


def storage_name(fqn: str) -> str:
    return "t_" + fqn.replace(".", "__")


class MockBackend(Backend):
    name = "mock"

    def __init__(self, state: State):
        self.s = state
        self.az = Authorizer(state)
        self.db = sqlite3.connect(":memory:", check_same_thread=False)   # callers serialise access
        self.history: dict[str, list[tuple[int, int, str, str]]] = {}
        self.sp_users: dict[str, set[str]] = {}     # service principal -> who may run as it
        self.hidden: set[str] = set()                # principals the map should not list
        self._q = itertools.count()

    # =========================================================================== setup
    def create_storage(self, fqn: str, columns: list[str], rows: list[list], creator: str) -> None:
        cols = ", ".join(f'"{c}"' for c in columns)
        self.db.execute(f'CREATE TABLE "{storage_name(fqn)}" ({cols})')
        if rows:
            ph = ", ".join("?" for _ in columns)
            self.db.executemany(f'INSERT INTO "{storage_name(fqn)}" VALUES ({ph})', rows)
        self.history[fqn] = [(0, self.s.year, creator, "CREATE TABLE AS SELECT")]

    def set_year(self, year: int) -> None:
        self.s.year = year

    # ============================================================================= SQL
    def sql(self, actor: str, statement: str) -> QueryResult:
        stmt = statement.strip().rstrip(";").strip()
        head = stmt.split(None, 1)[0].upper() if stmt else ""
        try:
            self.az.require_active(actor)
            handler = {
                "SELECT": self._select, "WITH": self._select, "GRANT": self._grant_sql,
                "REVOKE": self._revoke_sql, "ALTER": self._alter, "DROP": self._drop,
                "UNDROP": self._undrop, "SHOW": self._show, "DESCRIBE": self._describe,
                "INSERT": self._insert,
            }.get(head)
            if handler is None:
                raise PermissionDenied(f"UNSUPPORTED_STATEMENT: the mock does not support '{head}'.")
            result = handler(actor, stmt)
            return result
        except PermissionDenied as e:
            self.az.log(actor, head or "SQL", _first_fqn(stmt), False, str(e))
            raise

    # ---- SELECT -----------------------------------------------------------------------
    def _bind_identity(self, actor: str) -> None:
        self.db.create_function("current_user", 0, lambda: actor)
        self.db.create_function("is_account_group_member", 1,
                                lambda g: 1 if self.az.is_member(actor, g) else 0)
        self.db.create_function("is_member", 1,
                                lambda g: 1 if self.az.is_member(actor, g) else 0)

    def _select(self, actor: str, stmt: str) -> QueryResult:
        refs = {".".join(_strip(p) for p in m.groups()) for m in FQN_RE.finditer(stmt)}
        if not refs:
            raise PermissionDenied("TABLE_OR_VIEW_NOT_FOUND: use three-part names (catalog.schema.object).")
        for fqn in refs:
            self.az.check(actor, Privilege.SELECT, fqn)
        self._bind_identity(actor)
        qid = next(self._q)
        created: list[str] = []
        try:
            names = {fqn: self._materialise(fqn, qid, created, depth=0) for fqn in refs}
            sql = _rewrite(stmt, names)
            cur = self.db.execute(sql)
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = cur.fetchall()
        except sqlite3.Error as e:
            raise PermissionDenied(f"SQL_ERROR: {e}") from None
        finally:
            self._cleanup(created)
        self.az.log(actor, "SELECT", ",".join(sorted(refs)), True)
        return QueryResult(cols, rows)

    def _cleanup(self, created: list[str]) -> None:
        kinds = dict(self.db.execute("SELECT name, type FROM sqlite_temp_master").fetchall())
        for v in reversed(created):
            if v in kinds:
                self.db.execute(f'DROP {kinds[v].upper()} "{v}"')

    def _materialise(self, fqn: str, qid: int, created: list[str], depth: int) -> str:
        """Return a temp object name exposing `fqn` as the current caller should see it."""
        if depth > 8:
            raise PermissionDenied("VIEW_DEPTH_EXCEEDED")
        sec = self.az.securable(fqn)
        tmp = f"q{qid}_{depth}_{storage_name(fqn)}"
        if any(c == tmp for c in created):
            return tmp
        if fqn == "system.access.audit":
            self.db.execute(f'CREATE TEMP TABLE "{tmp}" (event_year, actor, action_name, '
                            'securable, allowed, detail)')
            self.db.executemany(f'INSERT INTO "{tmp}" VALUES (?,?,?,?,?,?)',
                                [(e.year, e.actor, e.action, e.target, int(e.allowed), e.detail)
                                 for e in self.s.audit])
            created.append(tmp)
            return tmp
        if sec.type is SecurableType.VIEW:
            # Definer's rights: the view OWNER must be able to read what the view reads.
            deps = {".".join(_strip(p) for p in m.groups()) for m in FQN_RE.finditer(sec.definition)}
            for d in deps:
                try:
                    self.az.check(sec.owner, Privilege.SELECT, d)
                except PermissionDenied as e:
                    raise PermissionDenied(
                        f"PERMISSION_DENIED: view '{fqn}' is broken for every reader because its "
                        f"owner '{sec.owner}' cannot read '{d}' ({e}).") from None
            names = {d: self._materialise(d, qid, created, depth + 1) for d in deps}
            self.db.execute(f'CREATE TEMP VIEW "{tmp}" AS {_rewrite(sec.definition, names)}')
            created.append(tmp)
            return tmp
        # TABLE: apply masks and row filter as the *caller*.
        cols = []
        for c in sec.columns:
            mask = sec.masks.get(c.name)
            if mask:
                cols.append(f'({self._raw(mask.expr)}) AS "{c.name}"')
            else:
                cols.append(f'"{c.name}"')
        where = f" WHERE ({self._raw(sec.row_filter.expr)})" if sec.row_filter else ""
        self.db.execute(f'CREATE TEMP VIEW "{tmp}" AS SELECT {", ".join(cols)} '
                        f'FROM "{storage_name(fqn)}"{where}')
        created.append(tmp)
        return tmp

    def _raw(self, expr: str) -> str:
        """Filter/mask functions run with their owner's rights: point any table they
        reference straight at storage."""
        return FQN_RE.sub(lambda m: f'"{storage_name(".".join(_strip(p) for p in m.groups()))}"', expr)

    # ---- INSERT -----------------------------------------------------------------------
    def _insert(self, actor: str, stmt: str) -> QueryResult:
        m = re.match(rf"INSERT\s+INTO\s+({IDENT}\.{IDENT}\.{IDENT})\s+(.*)$", stmt, re.I | re.S)
        if not m:
            raise PermissionDenied("PARSE_ERROR: expected INSERT INTO catalog.schema.table VALUES (...)")
        fqn = _fqn(m.group(1))
        self.az.check(actor, Privilege.MODIFY, fqn)
        rest = m.group(2)
        refs = {".".join(_strip(p) for p in r.groups()) for r in FQN_RE.finditer(rest)}
        for ref in refs:
            self.az.check(actor, Privilege.SELECT, ref)
        self._bind_identity(actor)
        qid, created = next(self._q), []
        try:
            names = {ref: self._materialise(ref, qid, created, 0) for ref in refs}
            cur = self.db.execute(f'INSERT INTO "{storage_name(fqn)}" {_rewrite(rest, names)}')
        except sqlite3.Error as e:
            raise PermissionDenied(f"SQL_ERROR: {e}") from None
        finally:
            self._cleanup(created)
        hist = self.history.setdefault(fqn, [])
        hist.append((len(hist), self.s.year, actor, "WRITE"))
        self.az.log(actor, "INSERT", fqn, True, f"{cur.rowcount} rows")
        return QueryResult(["num_inserted_rows"], [(cur.rowcount,)])

    # ---- GRANT / REVOKE ---------------------------------------------------------------
    _GRANT_RE = re.compile(
        rf"(GRANT|REVOKE)\s+(.+?)\s+ON\s+(CATALOG|SCHEMA|TABLE|VIEW|VOLUME|FUNCTION)\s+"
        rf"([\w`.]+)\s+(?:TO|FROM)\s+(?:{PRINCIPAL_RE})\s*$", re.I | re.S)

    def _parse_grant(self, stmt: str):
        m = self._GRANT_RE.match(stmt)
        if not m:
            raise PermissionDenied("PARSE_ERROR: expected GRANT <privs> ON <TYPE> <name> TO `principal`")
        privs = [Privilege.parse(p) for p in m.group(2).split(",")]
        fqn = _fqn(m.group(4))
        principal = m.group(5) or m.group(6)
        return privs, fqn, principal

    def _grant_sql(self, actor: str, stmt: str) -> QueryResult:
        privs, fqn, principal = self._parse_grant(stmt)
        self.az.check_manage(actor, fqn)
        self.az.principal(principal)
        for p in privs:
            self.s.grants.add(Grant(principal, p, fqn))
        self.az.log(actor, "GRANT", fqn, True, f"{','.join(p.value for p in privs)} -> {principal}")
        return QueryResult([], [])

    def _revoke_sql(self, actor: str, stmt: str) -> QueryResult:
        privs, fqn, principal = self._parse_grant(stmt)
        self.az.check_manage(actor, fqn)
        for p in privs:
            self.s.grants.discard(Grant(principal, p, fqn))
        self.az.log(actor, "REVOKE", fqn, True, f"{','.join(p.value for p in privs)} <- {principal}")
        return QueryResult([], [])

    def revoke_all(self, actor: str, principal: str) -> int:
        if not self.az.is_admin(actor):
            raise PermissionDenied("PERMISSION_DENIED: only an admin can strip all grants.")
        mine = {g for g in self.s.grants if g.principal == principal}
        self.s.grants -= mine
        self.az.log(actor, "REVOKE_ALL", principal, True, f"{len(mine)} grants")
        return len(mine)

    # ---- ALTER ... OWNER TO -----------------------------------------------------------
    def _alter(self, actor: str, stmt: str) -> QueryResult:
        m = re.match(rf"ALTER\s+(\w+)\s+([\w`.]+)\s+OWNER\s+TO\s+(?:{PRINCIPAL_RE})\s*$", stmt, re.I)
        if not m:
            raise PermissionDenied("UNSUPPORTED_STATEMENT: the mock supports ALTER <TYPE> <name> OWNER TO.")
        fqn, new_owner = _fqn(m.group(2)), m.group(3) or m.group(4)
        sec = self.az.securable(fqn)
        if not (self.az.is_admin(actor) or sec.owner in self.az.identities(actor)):
            raise PermissionDenied(f"PERMISSION_DENIED: only the owner or a metastore admin can "
                                   f"transfer ownership of '{fqn}'.")
        self.az.principal(new_owner)
        old, sec.owner = sec.owner, new_owner
        self.az.log(actor, "ALTER_OWNER", fqn, True, f"{old} -> {new_owner}")
        return QueryResult([], [])

    def owned_by(self, principal: str) -> list[tuple[str, str]]:
        return [(s.type.value, s.full_name) for s in self.az.owned_by(principal)]

    # ---- DROP / UNDROP ----------------------------------------------------------------
    def _drop(self, actor: str, stmt: str) -> QueryResult:
        m = re.match(r"DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?([\w`.]+)\s*$", stmt, re.I)
        if not m:
            raise PermissionDenied("UNSUPPORTED_STATEMENT: the mock supports DROP TABLE only.")
        fqn = _fqn(m.group(1))
        sec = self.az.securable(fqn)
        if not (sec.owner in self.az.identities(actor) or self.az.can_manage(actor, fqn)):
            raise PermissionDenied(f"PERMISSION_DENIED: cannot drop '{fqn}'.")
        sec.dropped_in = self.s.year
        self.az.log(actor, "DROP_TABLE", fqn, True)
        return QueryResult([], [])

    def _undrop(self, actor: str, stmt: str) -> QueryResult:
        m = re.match(r"UNDROP\s+TABLE\s+([\w`.]+)\s*$", stmt, re.I)
        if not m:
            raise PermissionDenied("PARSE_ERROR: expected UNDROP TABLE catalog.schema.table")
        fqn = _fqn(m.group(1))
        sec = self.az.securable(fqn, include_dropped=True)
        if sec.dropped_in is None:
            raise PermissionDenied(f"TABLE_ALREADY_EXISTS: '{fqn}' is not dropped.")
        self.az.check_manage(actor, fqn)
        if self.s.year - sec.dropped_in > UNDROP_RETENTION_YEARS:
            raise PermissionDenied(
                f"UC_TABLE_NOT_FOUND_FOR_UNDROP: '{fqn}' was dropped beyond the retention window.")
        sec.dropped_in = None
        self.az.log(actor, "UNDROP_TABLE", fqn, True)
        return QueryResult([], [])

    # ---- SHOW GRANTS / DESCRIBE HISTORY -----------------------------------------------
    def _show(self, actor: str, stmt: str) -> QueryResult:
        m = re.match(rf"SHOW\s+GRANTS(?:\s+(?:{PRINCIPAL_RE}))?\s+ON\s+(\w+)\s+([\w`.]+)\s*$", stmt, re.I)
        if not m:
            raise PermissionDenied("UNSUPPORTED_STATEMENT: try SHOW GRANTS [`who`] ON TABLE c.s.t")
        who = m.group(1) or m.group(2)
        fqn = _fqn(m.group(4))
        sec = self.az.securable(fqn)
        if not (self.az.can_manage(actor, fqn) or who == actor
                or (who and who in self.az.groups_of(actor))):
            raise PermissionDenied(f"PERMISSION_DENIED: you may only see grants on '{fqn}' "
                                   "if you can manage it, or your own.")
        rows = []
        targets = self.az.ancestors(fqn) + [fqn]
        for g in sorted(self.s.grants, key=lambda g: (g.securable, g.principal, g.privilege.value)):
            if g.securable in targets and (who is None or g.principal == who):
                rows.append((g.principal, g.privilege.value,
                             self.s.securables[g.securable].type.value, g.securable,
                             None if g.securable == fqn else g.securable))
        self.az.log(actor, "SHOW_GRANTS", fqn, True)
        return QueryResult(["Principal", "ActionType", "ObjectType", "ObjectKey", "InheritedFrom"], rows)

    def _describe(self, actor: str, stmt: str) -> QueryResult:
        m = re.match(r"DESCRIBE\s+HISTORY\s+([\w`.]+)\s*$", stmt, re.I)
        if not m:
            raise PermissionDenied("UNSUPPORTED_STATEMENT: the mock supports DESCRIBE HISTORY only.")
        fqn = _fqn(m.group(1))
        self.az.check(actor, Privilege.SELECT, fqn)
        rows = [(v, y, u, op) for (v, y, u, op) in reversed(self.history.get(fqn, []))]
        self.az.log(actor, "DESCRIBE_HISTORY", fqn, True)
        return QueryResult(["version", "year", "userName", "operation"], rows)

    # ======================================================================== identity
    def _admin_only(self, actor: str, what: str) -> None:
        self.az.require_active(actor)
        if not self.az.is_admin(actor):
            self.az.log(actor, what, "-", False)
            raise PermissionDenied(f"PERMISSION_DENIED: only an admin may {what}.")

    def add_member(self, actor: str, group: str, principal: str) -> None:
        self._admin_only(actor, "change group membership")
        g = self.az.principal(group)
        g.members.add(principal)
        self.az.log(actor, "ADD_MEMBER", group, True, principal)

    def remove_member(self, actor: str, group: str, principal: str) -> None:
        self._admin_only(actor, "change group membership")
        self.az.principal(group).members.discard(principal)
        self.az.log(actor, "REMOVE_MEMBER", group, True, principal)

    def groups_of(self, principal: str) -> set[str]:
        return self.az.groups_of(principal)

    def set_active(self, actor: str, principal: str, active: bool) -> None:
        if actor != principal:
            self._admin_only(actor, "activate or deactivate principals")
        self.az.principal(principal).active = active
        self.az.log(actor, "ACTIVATE" if active else "DEACTIVATE", principal, True)

    def delete_principal(self, actor: str, principal: str) -> None:
        self._admin_only(actor, "delete principals")
        p = self.az.principal(principal)
        p.deleted, p.active = True, False
        for g in self.s.principals.values():
            g.members.discard(principal)
        self.s.admins.discard(principal)
        self.az.log(actor, "DELETE_PRINCIPAL", principal, True)

    def is_active(self, principal: str) -> bool:
        p = self.s.principals.get(principal)
        return bool(p and p.active and not p.deleted)

    def set_admin(self, actor: str, principal: str, admin: bool) -> None:
        self._admin_only(actor, "change metastore admins")
        (self.s.admins.add if admin else self.s.admins.discard)(principal)
        self.az.log(actor, "SET_ADMIN" if admin else "REMOVE_ADMIN", principal, True)

    # ================================================================= workspace objects
    def ask_genie(self, actor: str, space_id: str, question: str):
        space = self.s.genie.get(space_id)
        if space is None:
            raise PermissionDenied(f"RESOURCE_DOES_NOT_EXIST: Genie space '{space_id}'.")
        try:
            self.az.check_object(actor, "Genie space", space, ObjectPermission.CAN_RUN)
        except PermissionDenied:
            self.az.log(actor, "GENIE_ASK", space_id, False, question)
            raise
        q = question.lower()
        best, score = None, 0
        for sample in space.samples:
            kws = [k.lower() for k in sample["keywords"]]
            hits = sum(1 for k in kws if k in q)
            if hits == len(kws) and hits > score:
                best, score = sample, hits
        self.az.log(actor, "GENIE_ASK", space_id, True, question)
        if best is None:
            tips = "; ".join(s.get("question", " ".join(s["keywords"])) for s in space.samples)
            return (f"I can't map that to the tables in '{space.title}'. Try: {tips}", None)
        try:
            result = self.sql(actor, best["sql"])       # runs as the ASKER
        except PermissionDenied as e:
            return (f"[INSUFFICIENT_PERMISSIONS] I wrote the query but you cannot run it: {e}", None)
        return (best.get("answer", "Here is what the records show."), result)

    def set_object_permission(self, actor, kind, object_id, principal, level):
        obj = self._object(kind, object_id)
        self.az.check_object(actor, kind, obj, ObjectPermission.CAN_MANAGE)
        if level is None:
            obj.acl.pop(principal, None)
        else:
            obj.acl[principal] = level
        self.az.log(actor, "SET_PERMISSION", f"{kind}:{object_id}", True,
                    f"{principal}={level.name if level else 'NONE'}")

    def _object(self, kind: str, object_id: str):
        store = {"genie": self.s.genie, "dashboard": self.s.dashboards, "job": self.s.jobs}[kind]
        if object_id not in store:
            raise PermissionDenied(f"RESOURCE_DOES_NOT_EXIST: {kind} '{object_id}'.")
        return store[object_id]

    def publish_dashboard(self, actor, dashboard_id, embed_credentials):
        d = self._object("dashboard", dashboard_id)
        self.az.check_object(actor, "dashboard", d, ObjectPermission.CAN_MANAGE)
        d.published, d.embed_credentials, d.publisher = True, embed_credentials, actor
        self.az.log(actor, "PUBLISH_DASHBOARD", dashboard_id, True,
                    "embedded credentials" if embed_credentials else "viewer credentials")

    def view_dashboard(self, actor, dashboard_id):
        d = self._object("dashboard", dashboard_id)
        self.az.check_object(actor, "dashboard", d, ObjectPermission.CAN_VIEW)
        if not d.published:
            raise PermissionDenied(f"DASHBOARD_NOT_PUBLISHED: '{dashboard_id}'.")
        runner = d.publisher if d.embed_credentials else actor
        out = {}
        for name, sql in d.datasets.items():
            try:
                out[name] = self.sql(runner, sql)
            except PermissionDenied as e:
                out[name] = QueryResult(["error"], [(str(e),)])
        self.az.log(actor, "VIEW_DASHBOARD", dashboard_id, True, f"ran as {runner}")
        return out

    def run_job(self, actor, job):
        j = self._object("job", job)
        self.az.check_object(actor, "job", j, ObjectPermission.CAN_RUN)
        if not self.is_active(j.run_as):
            self.az.log(actor, "RUN_JOB", job, False, f"run_as {j.run_as} inactive")
            raise PermissionDenied(
                f"RUN_FAILED: job '{job}' runs as '{j.run_as}', who can no longer authenticate.")
        return self.sql(j.run_as, j.sql)

    def set_job_run_as(self, actor, job, principal):
        j = self._object("job", job)
        self.az.check_object(actor, "job", j, ObjectPermission.CAN_MANAGE)
        p = self.az.principal(principal)
        if p.kind is PrincipalKind.SERVICE_PRINCIPAL and principal != actor:
            allowed = self.sp_users.get(principal, set())
            if not (self.az.identities(actor) & allowed or self.az.is_admin(actor)):
                raise PermissionDenied(
                    f"PERMISSION_DENIED: you need the Service Principal User role on '{principal}'.")
        j.run_as = principal
        self.az.log(actor, "SET_RUN_AS", job, True, principal)

    def job_run_as(self, job):
        return self._object("job", job).run_as


    # ============================================================ introspection
    def admins(self):
        return {a for a in self.s.admins if self.is_active(a) or
                self.s.principals[a].kind is PrincipalKind.GROUP}

    def principal_kind(self, principal):
        return self.az.principal(principal).kind.value

    def has_grant(self, principal, privilege, full_name):
        return Grant(principal, privilege, full_name.lower()) in self.s.grants

    def can_select(self, principal, full_name):
        try:
            sec = self.az.securable(full_name)
        except PermissionDenied:
            return False
        # For a view this is the whole story: the view's owner reads what lies beneath.
        return self.az.can(principal, Privilege.SELECT, full_name)

    def table_exists(self, full_name):
        sec = self.s.securables.get(full_name.lower())
        return sec is not None and sec.dropped_in is None

    def world_view(self, principal):
        az, me = self.az, principal
        mine = az.identities(me) if me in self.s.principals else {me}
        alive = self.is_active(me)

        def ok(priv, fqn):
            return alive and az.can(me, priv, fqn)

        cats = []
        for c in sorted((x for x in self.s.securables.values() if x.type is SecurableType.CATALOG), key=lambda x: x.full_name):
            schemas = []
            for sc in sorted((x for x in self.s.securables.values()
                              if x.type is SecurableType.SCHEMA and x.parent == c.full_name),
                             key=lambda x: x.full_name):
                objs = []
                for o in sorted((x for x in self.s.securables.values()
                                 if x.parent == sc.full_name and x.dropped_in is None),
                                key=lambda x: x.full_name):
                    objs.append({
                        "name": o.full_name.rsplit(".", 1)[1], "fqn": o.full_name,
                        "type": o.type.value, "owner": o.owner, "comment": o.comment,
                        "owned": o.owner in mine, "can_select": ok(Privilege.SELECT, o.full_name),
                        "can_modify": ok(Privilege.MODIFY, o.full_name),
                        "can_manage": alive and az.can_manage(me, o.full_name),
                        "row_filter": o.row_filter is not None, "masks": sorted(o.masks),
                        "columns": [col.name for col in o.columns],
                    })
                schemas.append({"name": sc.full_name.split(".")[1], "fqn": sc.full_name,
                                "owner": sc.owner, "owned": sc.owner in mine,
                                "can_use": ok(Privilege.USE_SCHEMA, sc.full_name), "objects": objs})
            cats.append({"name": c.full_name, "owner": c.owner, "comment": c.comment,
                         "owned": c.owner in mine, "can_use": ok(Privilege.USE_CATALOG, c.full_name),
                         "schemas": schemas})
        lvl = lambda obj: az.object_level(me, obj.acl, obj.owner) if alive else 0
        return {
            "catalogs": cats,
            "genie": [{"id": g.id, "title": g.title, "tables": g.tables, "level": int(lvl(g)),
                       "samples": [x.get("question", " ".join(x["keywords"])) for x in g.samples]}
                      for g in self.s.genie.values()],
            "dashboards": [{"id": d.id, "title": d.title, "published": d.published,
                            "embed_credentials": d.embed_credentials, "publisher": d.publisher,
                            "acl": {k: v.name for k, v in d.acl.items()}, "level": int(lvl(d)),
                            "datasets": d.datasets} for d in self.s.dashboards.values()],
            "jobs": [{"name": j.name, "run_as": j.run_as,
                      "run_as_kind": self.s.principals[j.run_as].kind.value,
                      "run_as_active": self.is_active(j.run_as), "level": int(lvl(j))}
                     for j in self.s.jobs.values()],
            "groups": sorted(az.groups_of(me)) if me in self.s.principals else [],
            "admins": sorted(self.admins() - self.hidden),
            "principals": sorted(n for n, p in self.s.principals.items()
                                 if not p.deleted and n not in self.hidden),
            "group_names": sorted(n for n, p in self.s.principals.items()
                                  if p.kind is PrincipalKind.GROUP and not p.deleted),
            "service_principals": sorted(n for n, p in self.s.principals.items()
                                         if p.kind is PrincipalKind.SERVICE_PRINCIPAL and not p.deleted
                                         and n not in self.hidden),
        }

    def dashboard_state(self, dashboard_id):
        d = self._object("dashboard", dashboard_id)
        return {"published": d.published, "embed_credentials": d.embed_credentials,
                "publisher": d.publisher, "acl": dict(d.acl), "datasets": dict(d.datasets)}


# ----------------------------------------------------------------------------- helpers
def _fqn(text: str) -> str:
    return ".".join(_strip(p) for p in text.split("."))


def _first_fqn(stmt: str) -> str:
    m = FQN_RE.search(stmt)
    return ".".join(_strip(p) for p in m.groups()) if m else "-"


def _rewrite(sql: str, names: dict[str, str]) -> str:
    def sub(m):
        fqn = ".".join(_strip(p) for p in m.groups())
        return f'"{names[fqn]}"' if fqn in names else m.group(0)
    return FQN_RE.sub(sub, sql)
