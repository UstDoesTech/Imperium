"""The plug: every backend implements this interface.

Game code talks only to `Backend`. `MockBackend` enforces the rules itself in memory;
`DatabricksBackend` forwards each call to a real workspace and lets Unity Catalog,
SCIM and the workspace permission APIs enforce them. A game written against this
interface runs unchanged on either.

Every method takes `actor`: the world name of the principal performing the action.
Backends resolve that to a real identity (or, in the mock, just use it).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from ..model import ObjectPermission, Privilege, QueryResult


class Backend(ABC):
    name = "abstract"

    # ---- data plane -----------------------------------------------------------------
    @abstractmethod
    def sql(self, actor: str, statement: str) -> QueryResult:
        """Run SQL as `actor`. SELECT, GRANT, REVOKE, ALTER ... OWNER TO, DROP/UNDROP TABLE,
        SHOW GRANTS and DESCRIBE HISTORY must all work. Raises PermissionDenied."""

    # ---- Unity Catalog grants (convenience wrappers; default to SQL) -----------------
    def grant(self, actor: str, privilege: Privilege, securable_type: str, full_name: str,
              principal: str) -> None:
        self.sql(actor, f"GRANT {privilege.value} ON {securable_type} {full_name} TO `{principal}`")

    def revoke(self, actor: str, privilege: Privilege, securable_type: str, full_name: str,
               principal: str) -> None:
        self.sql(actor, f"REVOKE {privilege.value} ON {securable_type} {full_name} FROM `{principal}`")

    def transfer_ownership(self, actor: str, securable_type: str, full_name: str,
                           new_owner: str) -> None:
        self.sql(actor, f"ALTER {securable_type} {full_name} OWNER TO `{new_owner}`")

    @abstractmethod
    def revoke_all(self, actor: str, principal: str) -> int:
        """Remove every UC grant held directly by `principal`. Returns count removed."""

    @abstractmethod
    def owned_by(self, principal: str) -> list[tuple[str, str]]:
        """(securable_type, full_name) for every live object owned by `principal`."""

    # ---- identity (SCIM) ------------------------------------------------------------
    @abstractmethod
    def add_member(self, actor: str, group: str, principal: str) -> None: ...

    @abstractmethod
    def remove_member(self, actor: str, group: str, principal: str) -> None: ...

    @abstractmethod
    def groups_of(self, principal: str) -> set[str]: ...

    @abstractmethod
    def set_active(self, actor: str, principal: str, active: bool) -> None: ...

    @abstractmethod
    def delete_principal(self, actor: str, principal: str) -> None: ...

    @abstractmethod
    def is_active(self, principal: str) -> bool: ...

    @abstractmethod
    def set_admin(self, actor: str, principal: str, admin: bool) -> None:
        """Add or remove a metastore admin (the 'imperium')."""

    # ---- Genie, dashboards, jobs ----------------------------------------------------
    @abstractmethod
    def ask_genie(self, actor: str, space_id: str, question: str) -> tuple[str, Optional[QueryResult]]:
        """Ask a Genie agent. Data access uses the asker's own UC permissions."""

    @abstractmethod
    def set_object_permission(self, actor: str, kind: str, object_id: str, principal: str,
                              level: Optional[ObjectPermission]) -> None:
        """kind in {'genie', 'dashboard', 'job'}; level None removes the entry."""

    @abstractmethod
    def publish_dashboard(self, actor: str, dashboard_id: str, embed_credentials: bool) -> None: ...

    @abstractmethod
    def view_dashboard(self, actor: str, dashboard_id: str) -> dict[str, QueryResult]: ...

    @abstractmethod
    def run_job(self, actor: str, job: str) -> QueryResult: ...

    @abstractmethod
    def set_job_run_as(self, actor: str, job: str, principal: str) -> None: ...

    @abstractmethod
    def job_run_as(self, job: str) -> str: ...

    # ---- introspection the game rules need ---------------------------------------------
    @abstractmethod
    def admins(self) -> set[str]: ...

    @abstractmethod
    def principal_kind(self, principal: str) -> str: ...

    @abstractmethod
    def has_grant(self, principal: str, privilege: Privilege, full_name: str) -> bool:
        """Is there a direct grant of `privilege` on `full_name` to `principal`?"""

    @abstractmethod
    def can_select(self, principal: str, full_name: str) -> bool:
        """Could `principal` (user or group) read `full_name`, traversal included?"""

    @abstractmethod
    def table_exists(self, full_name: str) -> bool: ...

    @abstractmethod
    def dashboard_state(self, dashboard_id: str) -> dict:
        """{published, embed_credentials, publisher, acl: {principal: level}, datasets}"""

    @abstractmethod
    def world_view(self, principal: str) -> dict:
        """Everything the map needs: catalogs > schemas > objects, each with what
        `principal` can do there, plus Genie spaces, dashboards and jobs."""

    # ---- game clock -----------------------------------------------------------------
    def set_year(self, year: int) -> None:
        """Backends that keep their own audit stamp it with the game year."""
