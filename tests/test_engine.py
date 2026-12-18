"""Unity Catalog behaviours the mock must get right, because they are what the game teaches."""
from pathlib import Path

import pytest

from imperium.game import Game
from imperium.model import ObjectPermission, PermissionDenied, Privilege
from imperium.world import build_mock, load_config

WORLD = Path(__file__).parent.parent / "worlds" / "rome_27bc.yaml"


@pytest.fixture
def b():
    return build_mock(load_config(WORLD))


def denied(fn, *a, match=None):
    with pytest.raises(PermissionDenied, match=match):
        fn(*a)


def test_traversal_is_needed_before_select(b):
    b.sql("augustus", "GRANT SELECT ON TABLE aegyptus.frumentum.naves TO `player`")
    denied(b.sql, "player", "SELECT * FROM aegyptus.frumentum.naves", match="USE CATALOG")
    b.sql("augustus", "GRANT USE CATALOG ON CATALOG aegyptus TO `player`")
    denied(b.sql, "player", "SELECT * FROM aegyptus.frumentum.naves", match="USE SCHEMA")
    b.sql("augustus", "GRANT USE SCHEMA ON SCHEMA aegyptus.frumentum TO `player`")
    assert b.sql("player", "SELECT COUNT(*) FROM aegyptus.frumentum.naves").scalar() > 0


def test_schema_grant_reaches_future_tables(b):
    assert b.sql("player", "SELECT COUNT(*) FROM roma.acta.lustra").scalar() == 3


def test_there_is_no_deny(b):
    # Revoking on the table changes nothing while the schema-level grant stands.
    b.sql("augustus", "REVOKE SELECT ON TABLE roma.acta.lustra FROM `cives_romani`")
    assert b.sql("player", "SELECT COUNT(*) FROM roma.acta.lustra").scalar() == 3


def test_row_filter_and_mask_run_as_the_reader(b):
    assert b.sql("player", "SELECT COUNT(*) FROM roma.census.cives").scalar() == 8
    assert b.sql("piso", "SELECT COUNT(*) FROM roma.census.cives").scalar() == 4
    assert b.sql("fatum", "SELECT COUNT(*) FROM roma.census.cives").scalar() == 20
    rows = b.sql("player", "SELECT civis, census_value FROM roma.census.cives").rows
    visible = [r for r in rows if r[1] is not None]
    assert visible == [("player", 420000)]


def test_view_uses_owner_rights_and_breaks_with_them(b):
    denied(b.sql, "player", "SELECT * FROM aegyptus.frumentum.naves")
    assert b.sql("player", "SELECT SUM(modii) FROM roma.acta.annona_publica").scalar() > 0
    b.sql("augustus", "ALTER TABLE aegyptus.frumentum.naves OWNER TO `sp_fiscus`")
    denied(b.sql, "player", "SELECT * FROM roma.acta.annona_publica", match="broken for every reader")


def test_genie_needs_space_permission_and_data_permission(b):
    with pytest.raises(PermissionDenied, match="CAN_RUN"):
        b.ask_genie("player", "sibylla", "secular games")
    text, result = b.ask_genie("piso", "sibylla", "secular games")
    assert text.startswith("[INSUFFICIENT_PERMISSIONS]") and result is None
    b.add_member("augustus", "quindecimviri", "piso")
    text, result = b.ask_genie("piso", "sibylla", "secular games")
    assert result.scalar() == 1


def test_embedded_credentials_show_viewers_what_the_publisher_sees(b):
    b.add_member("augustus", "ordo_senatorius", "player")
    b.set_object_permission("player", "dashboard", "acta_diurna", "plebs_romana", ObjectPermission.CAN_VIEW)
    b.s.principals["plebs_romana"].members.add("pleb")
    from imperium.model import Principal, PrincipalKind
    b.s.principals["pleb"] = Principal("pleb", PrincipalKind.USER)
    b.publish_dashboard("player", "acta_diurna", embed_credentials=True)
    assert b.view_dashboard("pleb", "acta_diurna")["treasury"].columns == ["year", "income", "expense"]
    b.publish_dashboard("player", "acta_diurna", embed_credentials=False)
    assert b.view_dashboard("pleb", "acta_diurna")["treasury"].columns == ["error"]


def test_deactivation_keeps_grants_deletion_orphans_ownership(b):
    b.set_active("augustus", "player", False)
    denied(b.sql, "player", "SELECT * FROM roma.acta.lustra", match="deactivated")
    b.set_active("augustus", "player", True)
    assert b.sql("player", "SELECT COUNT(*) FROM roma.acta.lustra").scalar() == 3
    b.delete_principal("augustus", "player")
    assert ("TABLE", "roma.annona.horrea") in b.owned_by("player")


def test_job_fails_when_its_run_as_user_is_gone(b):
    b.set_active("augustus", "cornelius_gallus", False)
    denied(b.run_job, "augustus", "classis_frumentaria", match="can no longer authenticate")
    b.set_job_run_as("player", "classis_frumentaria", "sp_classis")
    assert b.run_job("augustus", "classis_frumentaria").scalar() == 1


def test_service_principal_user_role_is_required(b):
    b.add_member("augustus", "ordo_senatorius", "player")
    b.remove_member("augustus", "ordo_equester", "player")
    denied(b.set_job_run_as, "player", "classis_frumentaria", "sp_classis",
           match="Service Principal User")


def test_only_owners_and_managers_grant(b):
    denied(b.sql, "player", "GRANT SELECT ON TABLE roma.acta.lustra TO `ovid`", match="not an owner")
    b.sql("player", "GRANT SELECT ON TABLE roma.annona.horrea TO `ovid`")   # player owns this


def test_undrop_inside_and_outside_retention(b):
    b.sql("augustus", "DROP TABLE castra.germania.legiones_varianae")
    b.sql("augustus", "UNDROP TABLE castra.germania.legiones_varianae")
    b.sql("augustus", "DROP TABLE castra.germania.legiones_varianae")
    b.set_year(b.s.year + 1)
    denied(b.sql, "augustus", "UNDROP TABLE castra.germania.legiones_varianae", match="retention")


def test_failed_attempts_are_audited(b):
    with pytest.raises(PermissionDenied):
        b.sql("player", "SELECT * FROM palatium.fiscus.rationes")
    rows = b.sql("fatum", "SELECT actor, allowed FROM system.access.audit WHERE actor = 'player'").rows
    assert ("player", 0) in rows


# ------------------------------------------------------------------ game rules
def quiet_game(chooser=lambda p: False):
    cfg = load_config(WORLD)
    lines = []
    return Game(cfg, build_mock(cfg), chooser=chooser, say=lines.append), lines


def test_murena_grant_leads_to_ruin():
    g, lines = quiet_game(chooser=lambda p: True)
    while g.year < -22:
        g.end_year()
    assert "maiestas" in g.p.flags
    g.p.favour = 3
    g.end_year()
    assert g.p.status == "mortuus" and g.over
    assert ("TABLE", "roma.annona.horrea") not in g.b.owned_by("player")
    assert g.b.s.securables["roma.annona.horrea"].owner == "augustus"
    # damnatio memoriae fails: the audit log still has the player's lines
    assert any(e.actor == "player" for e in g.b.s.audit)


def test_relegatio_and_recall():
    g, _ = quiet_game()
    g.p.favour = 10
    g.end_year()
    assert g.p.status == "relegatus" and not g.b.is_active("player")
    for _ in range(20):
        g.letter()
        g.end_year()
        if g.p.status == "active":
            break
    assert g.p.status == "active"
    assert g.b.sql("player", "SELECT COUNT(*) FROM roma.acta.lustra").scalar() == 3


def test_promotion_to_senator_loses_equestrian_grants():
    g, _ = quiet_game()
    g.p.favour, g.p.wealth = 80, 2_000_000
    g.end_year()
    assert g.rank_name == "senator"
    assert "ordo_equester" not in g.b.groups_of("player")
    assert g.b.sql("player", "SELECT COUNT(*) FROM roma.aerarium.rationes").scalar() == 3


def test_scripted_playthrough_finishes_all_missions(capsys):
    from imperium.cli import main
    main(["--script", str(WORLD.parent.parent / "playthrough.txt"), "--choices", "no"])
    out = capsys.readouterr().out
    assert "Missions completed: 8/8" in out
