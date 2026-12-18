"""Play Imperium against a real Databricks workspace.

Enforcement is real: every SELECT, GRANT, REVOKE, ALTER OWNER, DROP and UNDROP is sent
to a SQL warehouse *with the acting persona's own credentials*, so Unity Catalog decides.
Genie questions go to real Genie spaces as the asker; dashboards are really published;
jobs really run as their run_as principal.

What the engine still keeps locally, in a shadow copy of the world (a MockBackend):
  * who is an in-game admin (the princeps), because the game never touches the real
    metastore owner;
  * questions the rules need answered instantly (who owns what, which grants exist,
    could group X read table Y), so a turn does not wait on information_schema.

Safety
  * Human users are never deleted. Deletion of a persona is simulated (deactivate,
    revoke every grant, remove from every game group) unless the persona is a service
    principal the provisioner created *and* `allow_delete: true` is set in the bindings.
  * SCIM changes (group membership, activation) run with the account profile in the
    bindings, on behalf of the in-game princeps, after the engine has checked that the
    actor is allowed to do it in the game.
  * Every object the game touches lives under `catalog_prefix` and `group_prefix`.
"""
from __future__ import annotations

import contextvars
import os
import re
from pathlib import Path
from typing import Optional

import yaml

from ..model import ObjectPermission, PermissionDenied, Privilege, QueryResult
from ..sqlnames import FQN_RE, _strip
from ..world import build_mock
from .base import Backend

DENIAL = re.compile(r"PERMISSION_DENIED|INSUFFICIENT_PERMISSIONS|does not have|UNAUTHENTICATED|"
                    r"not authorized|User is not an owner", re.I)
# Set per request by the Databricks App: the signed-in user's own access token.
USER_TOKEN: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("imperium_user_token", default=None)
OBJECT_TYPES = {"genie": "genie", "dashboard": "dashboards", "job": "jobs"}
JOB_LEVELS = {"CAN_VIEW": "CAN_VIEW", "CAN_RUN": "CAN_MANAGE_RUN", "CAN_EDIT": "CAN_MANAGE",
              "CAN_MANAGE": "CAN_MANAGE"}


class Bindings:
    """World names <-> real identities and objects."""

    def __init__(self, cfg: dict, raw: dict):
        self.raw = raw
        self.catalog_prefix = raw.get("catalog_prefix", "imperium_")
        self.group_prefix = raw.get("group_prefix", "imperium_")
        self.unprefixed = set(raw.get("unprefixed_catalogs", ["system"]))
        self.personas: dict[str, dict] = raw.get("personas", {})
        self.groups = set(cfg["groups"])
        self.catalogs = set(cfg["catalogs"])
        self.genie: dict[str, str] = raw.get("genie_spaces", {})
        self.dashboards: dict[str, str] = raw.get("dashboards", {})
        self.jobs: dict[str, int] = raw.get("jobs", {})

    # principals
    def principal(self, name: str) -> str:
        if name in self.groups:
            return self.group_prefix + name
        p = self.personas.get(name)
        if p is None:
            raise PermissionDenied(f"BINDING_MISSING: no real identity bound for '{name}'.")
        return p.get("application_id") or p["user_name"]

    def kind(self, name: str) -> str:
        if name in self.groups:
            return "group"
        return self.personas[name]["kind"]

    def world_name(self, real: str) -> str:
        for name, p in self.personas.items():
            if real in (p.get("application_id"), p.get("user_name")):
                return name
        if real.startswith(self.group_prefix) and real[len(self.group_prefix):] in self.groups:
            return real[len(self.group_prefix):]
        return real

    # catalogs
    def catalog(self, name: str) -> str:
        return name if name in self.unprefixed else self.catalog_prefix + name

    def to_real_sql(self, sql: str) -> str:
        def fqn(m):
            cat, sch, obj = (_strip(p) for p in m.groups())
            if cat not in self.catalogs:
                return m.group(0)
            return f"{self.catalog(cat)}.{sch}.{obj}"
        sql = FQN_RE.sub(fqn, sql)
        # ON CATALOG roma / ON SCHEMA roma.x / OWNER TO etc.
        sql = re.sub(r"\b(CATALOG)\s+`?(\w+)`?", lambda m: f"{m.group(1)} {self.catalog(m.group(2).lower())}"
                     if m.group(2).lower() in self.catalogs else m.group(0), sql, flags=re.I)
        sql = re.sub(r"\b(SCHEMA)\s+`?(\w+)`?\.", lambda m: f"{m.group(1)} {self.catalog(m.group(2).lower())}."
                     if m.group(2).lower() in self.catalogs else m.group(0), sql, flags=re.I)
        # principals in backticks after TO / FROM
        return re.sub(r"\b(TO|FROM)\s+`([^`]+)`",
                      lambda m: f"{m.group(1)} `{self.principal(m.group(2)) if m.group(2) in self.personas or m.group(2) in self.groups else m.group(2)}`",
                      sql, flags=re.I)

    def to_world_text(self, text: str) -> str:
        for cat in self.catalogs - self.unprefixed:
            text = re.sub(rf"\b{re.escape(self.catalog_prefix + cat)}\b", cat, text)
        for name in self.personas:
            real = self.principal(name)
            text = text.replace(real, name)
        return text.replace(self.group_prefix, "")


class DatabricksBackend(Backend):
    name = "databricks"

    def __init__(self, cfg: dict, bindings: Bindings):
        from databricks.sdk import AccountClient, WorkspaceClient
        self.cfg, self.bind = cfg, bindings
        raw = bindings.raw
        self.warehouse_id = raw.get("warehouse_id") or os.environ.get("DATABRICKS_WAREHOUSE_ID")
        self.allow_delete = bool(raw.get("allow_delete", False))
        self._clients: dict[str, object] = {}
        self._WorkspaceClient = WorkspaceClient
        self.account = AccountClient(profile=raw["account_profile"]) if raw.get("account_profile") else None
        self.shadow = build_mock(cfg)     # intended state, for rules and instant answers
        self.gm = cfg["gamemaster"]

    @classmethod
    def from_files(cls, cfg: dict, bindings_path: str | Path) -> "DatabricksBackend":
        with open(bindings_path) as f:
            return cls(cfg, Bindings(cfg, yaml.safe_load(f)))

    # ------------------------------------------------------------------ plumbing
    def client(self, actor: str):
        """A WorkspaceClient that acts as `actor`. Persona `auth` modes:
          obo     the signed-in app user's own token (the player, in a Databricks App)
          app     the app's own service principal from the environment (the game master)
          m2m     client_id + a secret read from the env var named in client_secret_env
          profile a ~/.databrickscfg profile (default; for the CLI)"""
        persona = self.bind.personas.get(actor) or {}
        mode = persona.get("auth", "profile")
        if mode == "obo":
            token = USER_TOKEN.get()
            if not token:
                raise PermissionDenied("UNAUTHENTICATED: no signed-in user token on this request.")
            from databricks.sdk.core import Config
            host = Config().host
            return self._WorkspaceClient(host=host, token=token, auth_type="pat")
        if actor not in self._clients:
            if mode == "app":
                self._clients[actor] = self._WorkspaceClient()
            elif mode == "m2m":
                secret = os.environ.get(persona.get("client_secret_env", ""))
                if not secret:
                    raise PermissionDenied(f"BINDING_MISSING: no secret in env for persona '{actor}'.")
                from databricks.sdk.core import Config
                self._clients[actor] = self._WorkspaceClient(
                    host=Config().host, client_id=persona["application_id"], client_secret=secret)
            elif persona.get("profile"):
                self._clients[actor] = self._WorkspaceClient(profile=persona["profile"])
            else:
                raise PermissionDenied(f"BINDING_MISSING: persona '{actor}' has no way to authenticate.")
        return self._clients[actor]

    def _object_client(self, actor: str, kind: str, object_id: str, needed: ObjectPermission):
        """Dashboards and jobs have no on-behalf-of-user scope. For an OBO persona the
        engine checks the permission itself, then the game master makes the call."""
        if (self.bind.personas.get(actor) or {}).get("auth") == "obo":
            store = {"dashboard": self.shadow.s.dashboards, "job": self.shadow.s.jobs}[kind]
            self.shadow.az.check_object(actor, kind, store[object_id], needed)
            return self.client(self.gm)
        return self.client(actor)

    def _admin_fallback(self, actor: str) -> bool:
        return self.shadow.az.is_admin(actor) if actor in self.shadow.s.principals else False

    def _execute(self, actor: str, statement: str) -> QueryResult:
        from databricks.sdk.service.sql import StatementState
        if not self.shadow.is_active(actor):
            raise PermissionDenied(f"UNAUTHENTICATED: '{actor}' is deactivated in the game.")
        real = self.bind.to_real_sql(statement)
        resp = self.client(actor).statement_execution.execute_statement(
            statement=real, warehouse_id=self.warehouse_id, wait_timeout="50s")
        state = resp.status.state if resp.status else None
        if state != StatementState.SUCCEEDED:
            msg = (resp.status.error.message if resp.status and resp.status.error else str(state))
            msg = self.bind.to_world_text(msg)
            if DENIAL.search(msg):
                raise PermissionDenied(msg)
            raise PermissionDenied(f"SQL_ERROR: {msg}")
        cols = [c.name for c in (resp.manifest.schema.columns or [])] if resp.manifest and resp.manifest.schema else []
        rows = [tuple(self.bind.world_name(v) if isinstance(v, str) else v for v in r)
                for r in ((resp.result.data_array if resp.result else None) or [])]
        return QueryResult(cols, rows)

    # ------------------------------------------------------------------ SQL
    def sql(self, actor: str, statement: str) -> QueryResult:
        head = statement.strip().split(None, 1)[0].upper()
        try:
            result = self._execute(actor, statement)
        except PermissionDenied:
            if head in {"GRANT", "REVOKE", "ALTER", "DROP", "UNDROP"} and self._admin_fallback(actor) \
                    and actor != self.gm:
                # The in-game princeps acts with the game master's real authority.
                result = self._execute(self.gm, statement)
            else:
                self.shadow.az.log(actor, head, "-", False)
                raise
        self._mirror(actor, statement, head)
        return result

    def _mirror(self, actor: str, statement: str, head: str) -> None:
        if head in {"GRANT", "REVOKE", "ALTER", "DROP", "UNDROP", "INSERT"}:
            try:
                self.shadow.sql(actor, statement)
            except PermissionDenied:
                self.shadow.sql(self.gm, statement)   # real side succeeded; keep shadow in step
        else:
            self.shadow.az.log(actor, head, "-", True)

    def revoke_all(self, actor: str, principal: str) -> int:
        grants = [g for g in self.shadow.s.grants if g.principal == principal]
        for g in grants:
            typ = self.shadow.s.securables[g.securable].type.value
            self._execute(self.gm, f"REVOKE {g.privilege.value} ON {typ} {g.securable} FROM `{principal}`")
        return self.shadow.revoke_all(self.shadow_admin(actor), principal)

    def shadow_admin(self, actor: str) -> str:
        return actor if self.shadow.az.is_admin(actor) else self.gm

    def owned_by(self, principal: str):
        return self.shadow.owned_by(principal)

    # ------------------------------------------------------------------ SCIM
    def _require_account(self):
        if self.account is None:
            raise PermissionDenied("BINDING_MISSING: set account_profile in the bindings for SCIM changes.")
        return self.account

    def _scim_id(self, name: str) -> tuple[str, str]:
        a = self._require_account()
        kind, real = self.bind.kind(name), self.bind.principal(name)
        if kind == "group":
            found = list(a.groups.list(filter=f'displayName eq "{real}"'))
        elif kind == "service_principal":
            found = list(a.service_principals.list(filter=f'applicationId eq "{real}"'))
        else:
            found = list(a.users.list(filter=f'userName eq "{real}"'))
        if not found:
            raise PermissionDenied(f"PRINCIPAL_DOES_NOT_EXIST: {real} (world name {name}).")
        return kind, found[0].id

    def _patch_members(self, actor: str, group: str, principal: str, add: bool) -> None:
        from databricks.sdk.service import iam
        if not self.shadow.az.is_admin(actor):
            raise PermissionDenied("PERMISSION_DENIED: only an admin may change group membership.")
        _, gid = self._scim_id(group)
        _, pid = self._scim_id(principal)
        op = iam.Patch(op=iam.PatchOp.ADD, path="members", value=[{"value": pid}]) if add else \
            iam.Patch(op=iam.PatchOp.REMOVE, path=f'members[value eq "{pid}"]')
        self._require_account().groups.patch(
            gid, operations=[op], schemas=[iam.PatchSchema.URN_IETF_PARAMS_SCIM_API_MESSAGES_2_0_PATCH_OP])

    def add_member(self, actor, group, principal):
        self._patch_members(actor, group, principal, True)
        self.shadow.add_member(self.shadow_admin(actor), group, principal)

    def remove_member(self, actor, group, principal):
        self._patch_members(actor, group, principal, False)
        self.shadow.remove_member(self.shadow_admin(actor), group, principal)

    def groups_of(self, principal):
        return self.shadow.groups_of(principal)

    def set_active(self, actor, principal, active):
        from databricks.sdk.service import iam
        if actor != principal and not self.shadow.az.is_admin(actor):
            raise PermissionDenied("PERMISSION_DENIED: only an admin may deactivate principals.")
        kind, pid = self._scim_id(principal)
        api = self._require_account().service_principals if kind == "service_principal" \
            else self._require_account().users
        api.patch(pid, operations=[iam.Patch(op=iam.PatchOp.REPLACE, path="active", value=active)],
                  schemas=[iam.PatchSchema.URN_IETF_PARAMS_SCIM_API_MESSAGES_2_0_PATCH_OP])
        self.shadow.set_active(self.shadow_admin(actor) if actor != principal else actor, principal, active)

    def delete_principal(self, actor, principal):
        if not self.shadow.az.is_admin(actor):
            raise PermissionDenied("PERMISSION_DENIED: only an admin may delete principals.")
        persona = self.bind.personas.get(principal, {})
        if self.allow_delete and persona.get("kind") == "service_principal" and persona.get("managed"):
            _, pid = self._scim_id(principal)
            self._require_account().service_principals.delete(pid)
        else:
            # Simulated deletion: nothing irreversible happens to a real identity.
            if self.shadow.is_active(principal):
                self.set_active(actor, principal, False)
            self.revoke_all(actor, principal)
            for g in sorted(self.shadow.groups_of(principal)):
                if principal in self.shadow.s.principals[g].members:
                    self._patch_members(actor, g, principal, False)
        self.shadow.delete_principal(self.shadow_admin(actor), principal)

    def is_active(self, principal):
        return self.shadow.is_active(principal)

    def set_admin(self, actor, principal, admin):
        # The real metastore owner is never changed. In-game admins act through the game
        # master's credentials for UC (see sql) and the account profile for SCIM.
        self.shadow.set_admin(self.shadow_admin(actor), principal, admin)

    # ------------------------------------------------------------------ workspace objects
    def ask_genie(self, actor, space_id, question):
        self.shadow.az.check_object(actor, "Genie space", self.shadow.s.genie[space_id], ObjectPermission.CAN_RUN)
        w = self.client(actor)
        msg = w.genie.start_conversation_and_wait(self.bind.genie[space_id], question)
        if msg.error:
            text = self.bind.to_world_text(str(msg.error.error if hasattr(msg.error, "error") else msg.error))
            if DENIAL.search(text):
                return (f"[INSUFFICIENT_PERMISSIONS] {text}", None)
            return (text, None)
        text, result = "", None
        for att in msg.attachments or []:
            if att.text and att.text.content:
                text = att.text.content
            if att.query:
                text = text or (att.query.description or "")
                res = w.genie.get_message_attachment_query_result(
                    msg.space_id, msg.conversation_id, msg.message_id or msg.id, att.attachment_id)
                sr = res.statement_response
                cols = [c.name for c in sr.manifest.schema.columns] if sr and sr.manifest else []
                rows = [tuple(r) for r in ((sr.result.data_array if sr and sr.result else None) or [])]
                result = QueryResult(cols, rows)
        return (self.bind.to_world_text(text) or "Genie answered.", result)

    def set_object_permission(self, actor, kind, object_id, principal, level):
        from databricks.sdk.service import iam
        real_id = {"genie": self.bind.genie, "dashboard": self.bind.dashboards,
                   "job": self.bind.jobs}[kind][object_id]
        otype = OBJECT_TYPES[kind]
        w = self.client(actor) if kind == "genie" else \
            self._object_client(actor, kind, object_id, ObjectPermission.CAN_MANAGE)
        pkind, real = self.bind.kind(principal), self.bind.principal(principal)

        def acr(lvl: str):
            field = {"group": "group_name", "service_principal": "service_principal_name"}.get(pkind, "user_name")
            return iam.AccessControlRequest(**{field: real}, permission_level=iam.PermissionLevel(lvl))

        if level is None:
            current = w.permissions.get(otype, str(real_id))
            keep = []
            for e in current.access_control_list or []:
                who = e.group_name or e.service_principal_name or e.user_name
                if who == real:
                    continue
                for p in e.all_permissions or []:
                    if not p.inherited:
                        keep.append(iam.AccessControlRequest(
                            group_name=e.group_name, user_name=e.user_name,
                            service_principal_name=e.service_principal_name,
                            permission_level=p.permission_level))
            w.permissions.set(otype, str(real_id), access_control_list=keep)
        else:
            lvl = JOB_LEVELS[level.name] if kind == "job" else level.name
            w.permissions.update(otype, str(real_id), access_control_list=[acr(lvl)])
        self.shadow.set_object_permission(self.shadow_admin(actor) if self.shadow.az.is_admin(actor) else actor,
                                          kind, object_id, principal, level)

    def publish_dashboard(self, actor, dashboard_id, embed_credentials):
        w = self._object_client(actor, "dashboard", dashboard_id, ObjectPermission.CAN_MANAGE)
        w.lakeview.publish(self.bind.dashboards[dashboard_id],
                                            embed_credentials=embed_credentials,
                                            warehouse_id=self.warehouse_id)
        self.shadow.publish_dashboard(actor, dashboard_id, embed_credentials)

    def view_dashboard(self, actor, dashboard_id):
        # The real published dashboard is what people open in the UI. In the terminal we
        # run its datasets under the same identity the published dashboard would use.
        d = self.shadow.dashboard_state(dashboard_id)
        self.shadow.az.check_object(actor, "dashboard", self.shadow.s.dashboards[dashboard_id],
                                    ObjectPermission.CAN_VIEW)
        runner = d["publisher"] if d["embed_credentials"] else actor
        out = {}
        for name, sql in d["datasets"].items():
            try:
                out[name] = self.sql(runner, sql)
            except PermissionDenied as e:
                out[name] = QueryResult(["error"], [(str(e),)])
        return out

    def run_job(self, actor, job):
        from databricks.sdk.service.jobs import RunResultState
        w = self._object_client(actor, "job", job, ObjectPermission.CAN_RUN)
        run = w.jobs.run_now_and_wait(int(self.bind.jobs[job]))
        state = run.state.result_state if run.state else None
        if state != RunResultState.SUCCESS:
            raise PermissionDenied(self.bind.to_world_text(
                f"RUN_FAILED: job '{job}' ended {state}: {run.state.state_message if run.state else ''}"))
        return QueryResult(["result_state"], [(str(state),)])

    def set_job_run_as(self, actor, job, principal):
        from databricks.sdk.service.jobs import JobRunAs, JobSettings
        kind, real = self.bind.kind(principal), self.bind.principal(principal)
        run_as = JobRunAs(service_principal_name=real) if kind == "service_principal" else JobRunAs(user_name=real)
        w = self._object_client(actor, "job", job, ObjectPermission.CAN_MANAGE)
        w.jobs.update(int(self.bind.jobs[job]), new_settings=JobSettings(run_as=run_as))
        self.shadow.set_job_run_as(self.gm, job, principal)

    def job_run_as(self, job):
        return self.shadow.job_run_as(job)

    # ------------------------------------------------------------------ introspection
    def admins(self):
        return self.shadow.admins()

    def principal_kind(self, principal):
        return self.shadow.principal_kind(principal)

    def has_grant(self, principal, privilege, full_name):
        return self.shadow.has_grant(principal, privilege, full_name)

    def can_select(self, principal, full_name):
        return self.shadow.can_select(principal, full_name)

    def table_exists(self, full_name):
        return self.shadow.table_exists(full_name)

    def dashboard_state(self, dashboard_id):
        return self.shadow.dashboard_state(dashboard_id)

    def world_view(self, principal):
        return self.shadow.world_view(principal)

    def set_year(self, year):
        self.shadow.set_year(year)
