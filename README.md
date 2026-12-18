# Imperium

Learn the Unity Catalog permissions model through Augustus' Rome.

Augustan Rome, 27 BC to AD 14. Your favour with Augustus decides your rank, your rank
decides your groups, and your groups decide what you can read. Every rule the game
enforces is a Unity Catalog or Databricks identity rule.

## Play (mock backend, no workspace needed)

```bash
pip install -e .            # or just: pip install pyyaml
python -m imperium.cli
python -m imperium.cli --script playthrough.txt --choices no   # watch a full run
```

Type `help` in the game. Ordinary Databricks SQL works: `SELECT`, `GRANT`, `REVOKE`,
`ALTER ... OWNER TO`, `SHOW GRANTS`, `DESCRIBE HISTORY`, `DROP TABLE`, `UNDROP TABLE`.

## Play in the browser (Databricks App or local)

The web front end (React, three.js city, 2D plan, SQL console, Genie, dashboards, petitions)
lives in `web/`; the FastAPI app in `app.py` serves it and the game API.

```bash
cd web && npm install && npm run build && cd ..   # builds into app_static/
pip install -r requirements.txt
uvicorn app:app --reload                         # http://localhost:8000
```

Deploy as a Databricks App (mock mode by default: each signed-in user gets their own Rome):

```bash
databricks bundle deploy -t dev --var warehouse_id=<id>
databricks bundle run imperium -t dev
```

For a live world, provision it (below), then set `IMPERIUM_BACKEND=databricks`,
`IMPERIUM_BINDINGS` and `IMPERIUM_PLAYER_EMAIL` in `app.yaml`. The player's SQL and Genie
questions run with their own identity (on-behalf-of-user, scopes `sql` and `genie`); the game
master and Augustus act as the app's service principal. Dashboard and job changes have no
user scope, so the engine checks the player's permission and the app's service principal
makes the call. One live world has one player; mock mode supports many.

### Browser-only demo

`npm run build:demo` builds `demo_static/`, which runs the same Python engine in the browser
with Pyodide (loaded from cdn.jsdelivr.net). `npm run build:demo-local` self-hosts Pyodide
instead; see `web/public-demo/README.txt` for the files to drop in.

## Play against a real workspace

```bash
pip install -e ".[databricks]"
cp bindings/example.yaml bindings/mine.yaml        # fill in profiles, warehouse, prefixes
python -m imperium.provision --bindings bindings/mine.yaml --create-service-principals
python -m imperium.provision --bindings bindings/mine.yaml --dry-run   # read the SQL first
python -m imperium.provision --bindings bindings/mine.yaml
python -m imperium.cli --backend databricks --bindings bindings/mine.yaml
python -m imperium.provision --bindings bindings/mine.yaml --teardown
```

Use a sandbox workspace. Everything is prefixed (`imperium_` by default). Human users are
never deleted; deportatio and death are simulated for them.

## Layout

| Path | What it is |
|---|---|
| `worlds/rome_27bc.yaml` | The whole world: principals, groups, catalogs, rows, filters, masks, views, grants, Genie spaces, dashboard, job, ranks, favour rules, missions, events |
| `imperium/model.py` | Principals, securables, privileges, Genie spaces, dashboards, jobs |
| `imperium/authz.py` | The privilege evaluator (traversal, inheritance, ownership, MANAGE, no DENY) |
| `imperium/backends/base.py` | The plug: the interface every backend implements |
| `imperium/backends/mock.py` | In-memory workspace on SQLite: row filters, masks and views run as the caller |
| `imperium/backends/databricks.py` | The same interface on a real workspace via the Databricks SDK |
| `imperium/game.py` | Favour, ranks, fates, missions, the event interpreter |
| `imperium/provision.py` | Creates the world in a workspace from the YAML |
| `imperium/api.py` | JSON session API shared by the web app and the in-browser demo |
| `app.py`, `app.yaml`, `databricks.yml` | The Databricks App: FastAPI, runtime config, bundle |
| `web/` | React + three.js front end (`City.tsx` is the 3D city, `Plan.tsx` the 2D plan) |
| `tests/` | Engine behaviour, game rules, the adapter against fake SDK clients, and the web API |

## Writing your own world

Copy `worlds/rome_27bc.yaml`. Nothing Roman is hard-coded in the engine: ranks, groups,
favour thresholds, missions and events are all data. Event steps are a small vocabulary
(`deactivate`, `activate`, `delete`, `confiscate`, `add_member`, `remove_member`,
`set_admin`, `grant`, `revoke`, `transfer`, `sql`, `run_job`, `choice`, `if_grant`,
`favour`, `flag`, `succession`, `message`) that maps onto backend calls.
