"""Domain model: a deliberately small mirror of Databricks identity and Unity Catalog.

Everything here is backend-agnostic. The mock backend keeps these objects in memory;
the Databricks backend uses them as the *intended* state and lets Unity Catalog do
the real enforcement.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Privilege(str, Enum):
    """Unity Catalog privileges the game uses (subset of the real list)."""
    USE_CATALOG = "USE CATALOG"
    USE_SCHEMA = "USE SCHEMA"
    BROWSE = "BROWSE"
    SELECT = "SELECT"
    MODIFY = "MODIFY"
    CREATE_SCHEMA = "CREATE SCHEMA"
    CREATE_TABLE = "CREATE TABLE"
    EXECUTE = "EXECUTE"
    READ_VOLUME = "READ VOLUME"
    WRITE_VOLUME = "WRITE VOLUME"
    MANAGE = "MANAGE"
    ALL_PRIVILEGES = "ALL PRIVILEGES"

    @classmethod
    def parse(cls, text: str) -> "Privilege":
        norm = " ".join(text.upper().replace("_", " ").split())
        for p in cls:
            if p.value == norm:
                return p
        raise ValueError(f"Unknown privilege: {text}")


# Privileges that flow down the containment tree when granted on a parent.
INHERITABLE = {
    Privilege.SELECT, Privilege.MODIFY, Privilege.USE_SCHEMA, Privilege.EXECUTE,
    Privilege.READ_VOLUME, Privilege.WRITE_VOLUME, Privilege.CREATE_TABLE,
    Privilege.BROWSE, Privilege.ALL_PRIVILEGES,
}


class ObjectPermission(int, Enum):
    """Workspace-object permission levels (Genie spaces, dashboards, jobs). Ordered."""
    CAN_VIEW = 1
    CAN_RUN = 2
    CAN_EDIT = 3
    CAN_MANAGE = 4

    @classmethod
    def parse(cls, text: str) -> "ObjectPermission":
        return cls[text.upper().replace(" ", "_")]


class SecurableType(str, Enum):
    METASTORE = "METASTORE"
    CATALOG = "CATALOG"
    SCHEMA = "SCHEMA"
    TABLE = "TABLE"
    VIEW = "VIEW"
    VOLUME = "VOLUME"
    FUNCTION = "FUNCTION"


class PrincipalKind(str, Enum):
    USER = "user"
    GROUP = "group"
    SERVICE_PRINCIPAL = "service_principal"


@dataclass
class Principal:
    name: str
    kind: PrincipalKind
    display: str = ""
    active: bool = True
    members: set[str] = field(default_factory=set)   # groups only
    deleted: bool = False

    @property
    def label(self) -> str:
        return self.display or self.name


@dataclass
class RowFilter:
    """Boolean SQL expression over the listed columns, evaluated as the *querying* principal.
    On Databricks it becomes `CREATE FUNCTION ... RETURN <expr>` + `SET ROW FILTER`."""
    columns: list[str]
    expr: str


@dataclass
class ColumnMask:
    column: str
    expr: str                       # SQL expression; may reference the column by name
    using: list[str] = field(default_factory=list)


@dataclass
class Column:
    name: str
    type: str = "STRING"            # Databricks SQL type


@dataclass
class Securable:
    type: SecurableType
    full_name: str
    owner: str
    comment: str = ""
    columns: list[Column] = field(default_factory=list)
    row_filter: Optional[RowFilter] = None
    masks: dict[str, ColumnMask] = field(default_factory=dict)
    definition: str = ""            # views: SELECT ... referencing world FQNs
    dropped_in: Optional[int] = None   # game year a managed table was dropped

    @property
    def parent(self) -> Optional[str]:
        if "." not in self.full_name:
            return None
        return self.full_name.rsplit(".", 1)[0]


@dataclass(frozen=True)
class Grant:
    principal: str
    privilege: Privilege
    securable: str


@dataclass
class GenieSpace:
    """A curated Genie agent. Mocked answers come from sample question -> SQL pairs."""
    id: str
    title: str
    owner: str
    tables: list[str]
    instructions: str = ""
    samples: list[dict] = field(default_factory=list)   # {keywords: [...], sql: "..."}
    acl: dict[str, ObjectPermission] = field(default_factory=dict)


@dataclass
class Dashboard:
    """An AI/BI dashboard. When published with embedded credentials, datasets run as the
    publisher; otherwise as the viewer."""
    id: str
    title: str
    owner: str
    datasets: dict[str, str]
    published: bool = False
    embed_credentials: bool = True
    publisher: Optional[str] = None
    acl: dict[str, ObjectPermission] = field(default_factory=dict)


@dataclass
class Job:
    """A Lakeflow job: a statement that runs on a schedule as `run_as`."""
    name: str
    owner: str
    run_as: str
    sql: str
    acl: dict[str, ObjectPermission] = field(default_factory=dict)


@dataclass
class AuditEvent:
    year: int
    actor: str
    action: str
    target: str
    allowed: bool
    detail: str = ""


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[tuple]

    def scalar(self):
        return self.rows[0][0] if self.rows and self.rows[0] else None

    def pretty(self, limit: int = 20) -> str:
        if not self.columns:
            return "(no columns)"
        rows = [[("NULL" if v is None else str(v)) for v in r] for r in self.rows[:limit]]
        widths = [max([len(c)] + [len(r[i]) for r in rows]) for i, c in enumerate(self.columns)]
        line = " | ".join(c.ljust(w) for c, w in zip(self.columns, widths))
        sep = "-+-".join("-" * w for w in widths)
        body = "\n".join(" | ".join(v.ljust(w) for v, w in zip(r, widths)) for r in rows)
        more = f"\n... {len(self.rows) - limit} more rows" if len(self.rows) > limit else ""
        return f"{line}\n{sep}\n{body}{more}"


class PermissionDenied(Exception):
    """Raised with a Unity-Catalog-style message so players learn the real error text."""

    def __init__(self, message: str, missing: Optional[tuple[str, str, str]] = None):
        super().__init__(message)
        self.missing = missing  # (privilege, securable_type, full_name)


class PrincipalInactive(PermissionDenied):
    pass


def roman_year(year: int) -> str:
    """Astronomical-ish game years: negative = BC. There is no year 0."""
    return f"{-year} BC" if year < 0 else f"AD {year}"


def next_year(year: int) -> int:
    return 1 if year == -1 else year + 1
