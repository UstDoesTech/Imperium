"""Build the world in a real Databricks workspace from the same YAML the mock uses.

    python -m imperium.provision --bindings bindings/my_workspace.yaml --dry-run
    python -m imperium.provision --bindings bindings/my_workspace.yaml
    python -m imperium.provision --bindings bindings/my_workspace.yaml --create-service-principals
    python -m imperium.provision --bindings bindings/my_workspace.yaml --teardown

Steps, in order (each is idempotent where Databricks allows it):
  1. personas: optionally create a service principal per NPC, with an OAuth secret, and
     write a .databrickscfg fragment so the engine can act as each of them;
  2. account groups (prefixed) and their memberships, nested groups included;
  3. workspace assignment for every group and persona;
  4. catalogs, schemas, tables and seed rows;
  5. row filter and column mask functions, attached to their tables;
  6. views;
  7. grants, then MANAGE for the game master, then ownership;
  8. Genie spaces, the dashboard and the job, with their permissions;
  9. the bindings file is rewritten with the ids of everything created.
"""
from __future__ import annotations

import argparse
import json
import re
import uuid
from pathlib import Path

import yaml

from .backends.databricks import JOB_LEVELS, OBJECT_TYPES, Bindings
from .model import SecurableType
from .world import iter_objects, load_config, resolve_rows

SQL_LIT = lambda v: "NULL" if v is None else (str(v) if isinstance(v, (int, float)) else
                                             "'" + str(v).replace("'", "''") + "'")


class Plan:
    def __init__(self, cfg: dict, bind: Bindings):
        self.cfg, self.bind = cfg, bind
        self.sql: list[str] = []

    def groups_in_expr(self, expr: str) -> str:
        return re.sub(r"is_account_group_member\('(\w+)'\)",
                      lambda m: f"is_account_group_member('{self.bind.group_prefix}{m.group(1)}')"
                      if m.group(1) in self.bind.groups else m.group(0), expr)

    def real(self, sql: str) -> str:
        return self.bind.to_real_sql(self.groups_in_expr(sql))

    def build_sql(self) -> list[str]:
        b, cfg = self.bind, self.cfg
        location = b.raw.get("managed_location")       # some metastores need one per catalog
        views, filters, owners = [], [], []
        for typ, fqn, owner, spec in iter_objects(cfg):
            cat = fqn.split(".")[0]
            if cat in b.unprefixed:
                continue
            if typ is SecurableType.CATALOG:
                loc = f" MANAGED LOCATION '{location.rstrip('/')}/{cat}'" if location else ""
                self.sql.append(f"CREATE CATALOG IF NOT EXISTS {b.catalog(cat)}{loc}")
            elif typ is SecurableType.SCHEMA:
                self.sql.append(f"CREATE SCHEMA IF NOT EXISTS {self.real(fqn + '.x').rsplit('.', 1)[0]}")
            elif typ is SecurableType.TABLE:
                real = self.real(fqn)
                cols = ", ".join(f"`{c['name']}` {c.get('type', 'STRING')}" for c in spec["columns"])
                comment = f" COMMENT {SQL_LIT(spec['comment'])}" if spec.get("comment") else ""
                self.sql.append(f"CREATE OR REPLACE TABLE {real} ({cols}){comment}")
                rows = resolve_rows(spec.get("rows"), b.principal)
                for i in range(0, len(rows), 200):
                    vals = ", ".join("(" + ", ".join(SQL_LIT(v) for v in r) + ")" for r in rows[i:i + 200])
                    self.sql.append(f"INSERT INTO {real} VALUES {vals}")
                filters.extend(self._policies(fqn, spec))
            elif typ is SecurableType.VIEW:
                views.append(f"CREATE OR REPLACE VIEW {self.real(fqn)} AS {self.real(spec['definition'])}")
            owners.append((typ, fqn, owner))
        self.sql += filters + views
        for principal, priv, typ, obj in cfg.get("grants", []):
            self.sql.append(self.real(f"GRANT {priv} ON {typ} {obj} TO `{principal}`"))
        gm = cfg["gamemaster"]
        for cat in cfg["catalogs"]:
            if cat not in b.unprefixed:
                self.sql.append(self.real(f"GRANT MANAGE ON CATALOG {cat} TO `{gm}`"))
        # Bottom-up, so the game master owns each parent until its children are handed over.
        for typ, fqn, owner in reversed(owners):
            if fqn.split(".")[0] in b.unprefixed:
                continue
            kind = "VIEW" if typ is SecurableType.VIEW else typ.value
            self.sql.append(self.real(f"ALTER {kind} {fqn} OWNER TO `{owner}`"))
        return self.sql

    def _policies(self, fqn: str, spec: dict) -> list[str]:
        out = []
        cat_sch, table = fqn.rsplit(".", 1)
        types = {c["name"]: c.get("type", "STRING") for c in spec["columns"]}
        if spec.get("row_filter"):
            rf = spec["row_filter"]
            fn = f"{cat_sch}.rf_{table}"
            params = ", ".join(f"{c} {types[c]}" for c in rf["columns"])
            out.append(self.real(f"CREATE OR REPLACE FUNCTION {fn}({params}) RETURNS BOOLEAN RETURN {rf['expr']}"))
            out.append(self.real(f"ALTER TABLE {fqn} SET ROW FILTER {fn} ON ({', '.join(rf['columns'])})"))
        for col, m in (spec.get("masks") or {}).items():
            fn = f"{cat_sch}.mask_{table}_{col}"
            using = m.get("using", [])
            params = ", ".join(f"{c} {types[c]}" for c in [col] + using)
            out.append(self.real(f"CREATE OR REPLACE FUNCTION {fn}({params}) RETURNS {types[col]} RETURN {m['expr']}"))
            tail = f" USING COLUMNS ({', '.join(using)})" if using else ""
            out.append(self.real(f"ALTER TABLE {fqn} ALTER COLUMN {col} SET MASK {fn}{tail}"))
        return out

    # ---- Genie --------------------------------------------------------------------------
    def genie_payload(self, space: dict) -> str:
        hexid = lambda: uuid.uuid4().hex
        samples = sorted(({"id": hexid(), "question": [s.get("question", " ".join(s["keywords"]))]}
                          for s in space.get("samples", [])), key=lambda x: x["id"])
        examples = sorted(({"id": hexid(), "question": [s.get("question", " ".join(s["keywords"]))],
                            "sql": [self.real(s["sql"])]} for s in space.get("samples", [])),
                          key=lambda x: x["id"])
        payload = {"version": 2,
                   "config": {"sample_questions": samples},
                   "data_sources": {"tables": sorted(({"identifier": self.real(t)} for t in space["tables"]),
                                                     key=lambda x: x["identifier"])},
                   "instructions": {"example_question_sqls": examples}}
        if space.get("instructions"):
            payload["instructions"]["text_instructions"] = [{"id": hexid(), "content": [space["instructions"]]}]
        return json.dumps(payload)

    def dashboard_payload(self, dash: dict) -> str:
        datasets = [{"name": n, "displayName": n, "queryLines": [self.real(q)]}
                    for n, q in dash["datasets"].items()]
        return json.dumps({"datasets": datasets,
                           "pages": [{"name": "acta", "displayName": dash["title"], "layout": []}]})


def run(args) -> int:
    cfg = load_config(args.world)
    raw = yaml.safe_load(Path(args.bindings).read_text())
    bind = Bindings(cfg, raw)
    plan = Plan(cfg, bind)

    if args.dry_run:
        print("-- groups:", ", ".join(bind.group_prefix + g for g in cfg["groups"]))
        for stmt in plan.build_sql():
            print(stmt + ";")
        for sid, space in (cfg.get("genie") or {}).items():
            print(f"-- genie space {sid}: {plan.genie_payload(space)[:200]}...")
        for did, dash in (cfg.get("dashboards") or {}).items():
            print(f"-- dashboard {did}: {plan.dashboard_payload(dash)[:200]}...")
        return 0

    from databricks.sdk import AccountClient, WorkspaceClient
    from databricks.sdk.service import iam, jobs, workspace
    from databricks.sdk.service.dashboards import Dashboard

    gm_profile = bind.personas[cfg["gamemaster"]]["profile"]
    w = WorkspaceClient(profile=gm_profile)
    a = AccountClient(profile=raw["account_profile"])
    wh = raw["warehouse_id"]

    if args.teardown:
        for cat in cfg["catalogs"]:
            if cat not in bind.unprefixed:
                _exec(w, wh, f"DROP CATALOG IF EXISTS {bind.catalog(cat)} CASCADE")
        for g in cfg["groups"]:
            for found in a.groups.list(filter=f'displayName eq "{bind.group_prefix + g}"'):
                a.groups.delete(found.id)
        print("Torn down catalogs and groups. Service principals, Genie spaces, the dashboard "
              "and the job are left for you to delete by hand.")
        return 0

    # 1. personas
    if args.create_service_principals:
        cfg_lines = []
        for p in cfg["principals"]:
            name = p["name"]
            persona = raw.setdefault("personas", {}).setdefault(name, {})
            if persona.get("user_name") or persona.get("application_id"):
                continue
            sp = a.service_principals.create(display_name=f"{bind.group_prefix}{name}", active=True)
            secret = a.service_principal_secrets.create(service_principal_id=sp.id)
            persona.update({"kind": "service_principal", "application_id": sp.application_id,
                            "profile": f"{bind.group_prefix}{name}", "managed": True})
            cfg_lines += [f"[{bind.group_prefix}{name}]", f"host = {w.config.host}",
                          f"client_id = {sp.application_id}", f"client_secret = {secret.secret}", ""]
            print(f"created service principal for {name}")
        frag = Path(args.bindings).with_suffix(".databrickscfg")
        frag.write_text("\n".join(cfg_lines))
        frag.chmod(0o600)
        print(f"Wrote {frag}: append it to ~/.databrickscfg. It holds secrets; never commit it.")
        Path(args.bindings).write_text(yaml.safe_dump(raw, sort_keys=False))
        bind = Bindings(cfg, raw)
        plan = Plan(cfg, bind)

    # 2. groups and memberships
    ids: dict[str, str] = {}

    def scim_id(name: str) -> str:
        if name in ids:
            return ids[name]
        real, kind = bind.principal(name), bind.kind(name)
        if kind == "group":
            found = list(a.groups.list(filter=f'displayName eq "{real}"'))
            ids[name] = found[0].id if found else a.groups.create(display_name=real).id
        elif kind == "service_principal":
            ids[name] = next(iter(a.service_principals.list(filter=f'applicationId eq "{real}"'))).id
        else:
            ids[name] = next(iter(a.users.list(filter=f'userName eq "{real}"'))).id
        return ids[name]

    for g, members in cfg["groups"].items():
        gid = scim_id(g)
        values = [{"value": scim_id(m)} for m in members or [] if m in bind.groups or m in bind.personas]
        if values:
            a.groups.patch(gid, operations=[iam.Patch(op=iam.PatchOp.ADD, path="members", value=values)],
                           schemas=[iam.PatchSchema.URN_IETF_PARAMS_SCIM_API_MESSAGES_2_0_PATCH_OP])
        print(f"group {bind.principal(g)}: {len(values)} members")

    # 3. workspace assignment
    if raw.get("workspace_id"):
        for name in list(cfg["groups"]) + list(bind.personas):
            a.workspace_assignment.update(int(raw["workspace_id"]), int(scim_id(name)),
                                          permissions=[iam.WorkspacePermission.USER])

    # 4-7. Unity Catalog
    for stmt in plan.build_sql():
        _exec(w, wh, stmt)
    print(f"ran {len(plan.sql)} SQL statements")

    # 8. Genie, dashboards, jobs
    def acl(kind: str, oid: str, entries: dict):
        reqs = []
        for who, level in entries.items():
            lvl = JOB_LEVELS[level] if kind == "job" else level
            field = {"group": "group_name", "service_principal": "service_principal_name"}.get(
                bind.kind(who), "user_name")
            reqs.append(iam.AccessControlRequest(**{field: bind.principal(who)},
                                                 permission_level=iam.PermissionLevel(lvl)))
        if reqs:
            w.permissions.update(OBJECT_TYPES[kind], str(oid), access_control_list=reqs)

    for sid, space in (cfg.get("genie") or {}).items():
        if sid not in raw.setdefault("genie_spaces", {}):
            created = w.genie.create_space(wh, plan.genie_payload(space), title=space["title"])
            raw["genie_spaces"][sid] = created.space_id
        acl("genie", raw["genie_spaces"][sid], {space["owner"]: "CAN_MANAGE", **(space.get("acl") or {})})
        print(f"genie {sid}: {raw['genie_spaces'][sid]}")

    for did, dash in (cfg.get("dashboards") or {}).items():
        if did not in raw.setdefault("dashboards", {}):
            created = w.lakeview.create(Dashboard(display_name=dash["title"], warehouse_id=wh,
                                                  serialized_dashboard=plan.dashboard_payload(dash)))
            raw["dashboards"][did] = created.dashboard_id
        acl("dashboard", raw["dashboards"][did], {dash["owner"]: "CAN_MANAGE", **(dash.get("acl") or {})})
        print(f"dashboard {did}: {raw['dashboards'][did]}")

    folder = raw.get("workspace_folder", "/Workspace/Shared/imperium")
    w.workspace.mkdirs(folder)
    for jname, job in (cfg.get("jobs") or {}).items():
        path = f"{folder}/{jname}.sql"
        w.workspace.upload(path, plan.real(job["sql"]).encode(), format=workspace.ImportFormat.AUTO,
                           overwrite=True)
        kind, real = bind.kind(job["run_as"]), bind.principal(job["run_as"])
        run_as = jobs.JobRunAs(service_principal_name=real) if kind == "service_principal" \
            else jobs.JobRunAs(user_name=real)
        task = jobs.Task(task_key=jname, sql_task=jobs.SqlTask(
            warehouse_id=wh, file=jobs.SqlTaskFile(path=path, source=jobs.Source.WORKSPACE)))
        if jname not in raw.setdefault("jobs", {}):
            raw["jobs"][jname] = w.jobs.create(name=f"{bind.group_prefix}{jname}", tasks=[task],
                                               run_as=run_as).job_id
        acl("job", raw["jobs"][jname], {job["owner"]: "CAN_MANAGE", **(job.get("acl") or {})})
        print(f"job {jname}: {raw['jobs'][jname]}")

    # 9. remember what we made
    Path(args.bindings).write_text(yaml.safe_dump(raw, sort_keys=False))
    print(f"Updated {args.bindings}. Play with: python -m imperium.cli --backend databricks "
          f"--bindings {args.bindings}")
    return 0


def _exec(w, warehouse_id: str, statement: str) -> None:
    from databricks.sdk.service.sql import StatementState
    resp = w.statement_execution.execute_statement(statement=statement, warehouse_id=warehouse_id,
                                                   wait_timeout="50s")
    if resp.status.state != StatementState.SUCCEEDED:
        msg = resp.status.error.message if resp.status.error else resp.status.state
        raise RuntimeError(f"{statement[:120]}...\n  -> {msg}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Provision the Imperium world in Databricks")
    ap.add_argument("--world", default=str(Path(__file__).parent.parent / "worlds" / "rome_27bc.yaml"))
    ap.add_argument("--bindings", required=True)
    ap.add_argument("--dry-run", action="store_true", help="print the SQL and payloads only")
    ap.add_argument("--create-service-principals", action="store_true",
                    help="create a service principal persona for every world principal not bound yet")
    ap.add_argument("--teardown", action="store_true")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
