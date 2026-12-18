"""The Databricks adapter against fake SDK clients: name mapping, mirroring, safe deletion."""
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import yaml

from imperium.backends import databricks as dbx
from imperium.model import PermissionDenied
from imperium.world import load_config

WORLD = Path(__file__).parent.parent / "worlds" / "rome_27bc.yaml"


class FakeStatements:
    def __init__(self, log, who):
        self.log, self.who = log, who

    def execute_statement(self, statement, warehouse_id, wait_timeout=None):
        from databricks.sdk.service.sql import StatementState
        self.log.append((self.who, statement))
        if "imperium_palatium" in statement and self.who != "fatum":
            return NS(status=NS(state=StatementState.FAILED,
                                error=NS(message="[INSUFFICIENT_PERMISSIONS] User does not have USE CATALOG on Catalog 'imperium_palatium'.")),
                      manifest=None, result=None)
        return NS(status=NS(state=StatementState.SUCCEEDED, error=None),
                  manifest=NS(schema=NS(columns=[NS(name="userName")])),
                  result=NS(data_array=[["app-sp_licinus"]]))


class FakeSCIM:
    def __init__(self, log, kind):
        self.log, self.kind = log, kind

    def list(self, filter):
        quoted = filter.split('"')[1]
        return [NS(id=f"id:{quoted}")]

    def patch(self, id, operations, schemas):
        self.log.append((self.kind, id, [(o.op.value, o.path, o.value) for o in operations]))

    def delete(self, id):
        self.log.append((self.kind, "DELETE", id))


@pytest.fixture
def backend(monkeypatch):
    cfg = load_config(WORLD)
    raw = yaml.safe_load((WORLD.parent.parent / "bindings" / "example.yaml").read_text())
    for p in cfg["principals"]:
        raw["personas"].setdefault(p["name"], {"kind": "service_principal",
                                               "application_id": f"app-{p['name']}",
                                               "profile": p["name"]})
    raw["account_profile"] = "acct"
    sql_log, scim_log = [], []
    monkeypatch.setattr("databricks.sdk.WorkspaceClient",
                        lambda profile: NS(statement_execution=FakeStatements(sql_log, profile)))
    monkeypatch.setattr("databricks.sdk.AccountClient",
                        lambda profile: NS(groups=FakeSCIM(scim_log, "group"),
                                           users=FakeSCIM(scim_log, "user"),
                                           service_principals=FakeSCIM(scim_log, "sp")))
    b = dbx.DatabricksBackend(cfg, dbx.Bindings(cfg, raw))
    return b, sql_log, scim_log


def test_names_are_mapped_both_ways(backend):
    b, sql_log, _ = backend
    r = b.sql("player", "DESCRIBE HISTORY provinciae.gallia.tributum")
    assert sql_log[-1] == ("DEFAULT", "DESCRIBE HISTORY imperium_provinciae.gallia.tributum")
    assert r.rows == [("sp_licinus",)]
    b.sql("player", "GRANT SELECT ON TABLE roma.annona.horrea TO `murena`")
    assert sql_log[-1][1] == "GRANT SELECT ON TABLE imperium_roma.annona.horrea TO `app-murena`"
    b.sql("augustus", "GRANT USE SCHEMA ON SCHEMA roma.acta TO `ordo_equester`")
    assert sql_log[-1][1] == "GRANT USE SCHEMA ON SCHEMA imperium_roma.acta TO `imperium_ordo_equester`"


def test_grants_are_mirrored_into_the_shadow(backend):
    b, _, _ = backend
    from imperium.model import Privilege
    b.sql("player", "GRANT SELECT ON TABLE roma.annona.horrea TO `murena`")
    assert b.has_grant("murena", Privilege.SELECT, "roma.annona.horrea")


def test_real_denials_come_back_in_world_names(backend):
    b, _, _ = backend
    with pytest.raises(PermissionDenied, match="Catalog 'palatium'"):
        b.sql("player", "SELECT * FROM palatium.fiscus.rationes")


def test_deleting_a_human_is_simulated(backend):
    b, sql_log, scim_log = backend
    b.bind.personas["ovid"] = {"kind": "user", "user_name": "ovid@example.com", "profile": "ovid"}
    b.delete_principal("augustus", "ovid")
    assert not any(e[1] == "DELETE" for e in scim_log)
    assert any(e[0] == "user" and ("replace", "active", False) in e[2] for e in scim_log)
    assert any(e[0] == "group" and e[2][0][0] == "remove" for e in scim_log)
    assert not b.is_active("ovid")
