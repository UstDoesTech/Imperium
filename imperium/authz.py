"""The privilege evaluator: the bit of Unity Catalog the game is really teaching.

Rules modelled (see the design doc for the simplifications):
  * Containment: metastore > catalog > schema > table/view/volume/function.
  * To touch an object you need USE CATALOG and USE SCHEMA on its ancestors plus the
    action privilege on the object (directly or inherited from a parent).
  * Privileges reach a principal directly or through any group it belongs to,
    including nested groups.
  * The owner of an object holds every privilege on that object.
  * Grants can be managed by: metastore admins, the object's owner, the owner of any
    ancestor, or anyone holding MANAGE on the object or an ancestor.
  * Metastore admins manage everything but do not read data without a grant.
  * There is no DENY. Absence of a grant is the only "no".
  * Deactivated or deleted principals can do nothing.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .model import (
    INHERITABLE, AuditEvent, Dashboard, GenieSpace, Grant, Job, ObjectPermission,
    PermissionDenied, Principal, PrincipalInactive, PrincipalKind, Privilege,
    Securable, SecurableType,
)


@dataclass
class State:
    metastore: str
    principals: dict[str, Principal] = field(default_factory=dict)
    securables: dict[str, Securable] = field(default_factory=dict)
    grants: set[Grant] = field(default_factory=set)
    admins: set[str] = field(default_factory=set)        # metastore admins (principals or groups)
    genie: dict[str, GenieSpace] = field(default_factory=dict)
    dashboards: dict[str, Dashboard] = field(default_factory=dict)
    jobs: dict[str, Job] = field(default_factory=dict)
    audit: list[AuditEvent] = field(default_factory=list)
    year: int = -27


_TYPE_LABEL = {
    SecurableType.CATALOG: "Catalog", SecurableType.SCHEMA: "Schema",
    SecurableType.TABLE: "Table", SecurableType.VIEW: "View",
    SecurableType.VOLUME: "Volume", SecurableType.FUNCTION: "Function",
}


class Authorizer:
    def __init__(self, state: State):
        self.s = state

    # ---- identity -------------------------------------------------------------------
    def principal(self, name: str) -> Principal:
        p = self.s.principals.get(name)
        if p is None or p.deleted:
            raise PermissionDenied(f"PRINCIPAL_DOES_NOT_EXIST: Could not find principal with name {name}.")
        return p

    def require_active(self, name: str) -> Principal:
        p = self.principal(name)
        if not p.active:
            raise PrincipalInactive(
                f"UNAUTHENTICATED: {p.kind.value} '{name}' is deactivated and cannot sign in.")
        return p

    def groups_of(self, name: str) -> set[str]:
        """All groups `name` belongs to, following nesting."""
        found: set[str] = set()
        frontier = {name}
        while frontier:
            nxt = set()
            for g in self.s.principals.values():
                if g.kind is PrincipalKind.GROUP and not g.deleted and g.name not in found:
                    if g.members & frontier:
                        found.add(g.name)
                        nxt.add(g.name)
            frontier = nxt
        return found

    def identities(self, name: str) -> set[str]:
        return {name} | self.groups_of(name)

    def is_member(self, name: str, group: str) -> bool:
        return group in self.groups_of(name)

    def is_admin(self, name: str) -> bool:
        return bool(self.identities(name) & self.s.admins)

    # ---- tree -----------------------------------------------------------------------
    def securable(self, full_name: str, include_dropped: bool = False) -> Securable:
        sec = self.s.securables.get(full_name.lower())
        if sec is None or (sec.dropped_in is not None and not include_dropped):
            kind = {1: "CATALOG", 2: "SCHEMA"}.get(full_name.count(".") + 1, "TABLE_OR_VIEW")
            raise PermissionDenied(f"{kind}_NOT_FOUND: '{full_name}' cannot be found.")
        return sec

    def ancestors(self, full_name: str) -> list[str]:
        parts = full_name.split(".")
        return [".".join(parts[:i]) for i in range(1, len(parts))]

    def _owns(self, ids: set[str], full_name: str) -> bool:
        sec = self.s.securables.get(full_name)
        return sec is not None and sec.owner in ids

    def _has_direct(self, ids: set[str], priv: Privilege, full_name: str) -> bool:
        return any(Grant(i, p, full_name) in self.s.grants
                   for i in ids for p in (priv, Privilege.ALL_PRIVILEGES))

    def holds(self, name: str, priv: Privilege, full_name: str) -> bool:
        """Does `name` hold `priv` on the object itself (ownership, direct or inherited)?
        Traversal of ancestors is checked separately by `check`."""
        ids = self.identities(name)
        if self._owns(ids, full_name):
            return True
        if self._has_direct(ids, priv, full_name):
            return True
        if priv in INHERITABLE:
            return any(self._has_direct(ids, priv, a) for a in self.ancestors(full_name))
        return False

    def check(self, name: str, priv: Privilege, full_name: str) -> None:
        """Raise PermissionDenied with a UC-shaped message if `name` cannot do `priv`."""
        self.require_active(name)
        sec = self.securable(full_name)
        chain = self.ancestors(sec.full_name)
        # Traversal: USE CATALOG then USE SCHEMA.
        if chain:
            cat = chain[0]
            if not (self.holds(name, Privilege.USE_CATALOG, cat)):
                raise self._deny(name, Privilege.USE_CATALOG, cat)
        if len(chain) >= 2:
            sch = chain[1]
            if not self.holds(name, Privilege.USE_SCHEMA, sch):
                raise self._deny(name, Privilege.USE_SCHEMA, sch)
        if priv in (Privilege.USE_CATALOG, Privilege.USE_SCHEMA) and sec.type in (
                SecurableType.CATALOG, SecurableType.SCHEMA):
            if not self.holds(name, priv, sec.full_name):
                raise self._deny(name, priv, sec.full_name)
            return
        if not self.holds(name, priv, sec.full_name):
            raise self._deny(name, priv, sec.full_name)

    def can(self, name: str, priv: Privilege, full_name: str) -> bool:
        try:
            self.check(name, priv, full_name)
            return True
        except PermissionDenied:
            return False

    def _deny(self, name: str, priv: Privilege, full_name: str) -> PermissionDenied:
        sec = self.s.securables[full_name]
        kind = self.s.principals[name].kind.value.replace("_", " ").capitalize()
        label = _TYPE_LABEL.get(sec.type, sec.type.value.title())
        return PermissionDenied(
            f"PERMISSION_DENIED: {kind} does not have {priv.value} on {label} '{full_name}'.",
            missing=(priv.value, sec.type.value, full_name))

    def can_manage(self, name: str, full_name: str) -> bool:
        self.require_active(name)
        if self.is_admin(name):
            return True
        ids = self.identities(name)
        for target in self.ancestors(full_name) + [full_name]:
            if self._owns(ids, target) or self._has_direct(ids, Privilege.MANAGE, target):
                return True
        return False

    def check_manage(self, name: str, full_name: str) -> None:
        self.securable(full_name, include_dropped=True)
        if not self.can_manage(name, full_name):
            raise PermissionDenied(
                f"PERMISSION_DENIED: {name} is not an owner of '{full_name}' and lacks MANAGE on it "
                "or any parent.")

    # ---- workspace objects ----------------------------------------------------------
    def object_level(self, name: str, acl: dict[str, ObjectPermission], owner: str) -> int:
        ids = self.identities(name)
        if owner in ids or self.is_admin(name):
            return ObjectPermission.CAN_MANAGE
        return max([acl[i] for i in ids if i in acl], default=0)

    def check_object(self, name: str, kind: str, obj: GenieSpace | Dashboard | Job,
                     needed: ObjectPermission) -> None:
        self.require_active(name)
        ident = getattr(obj, "id", None) or obj.name
        if self.object_level(name, obj.acl, obj.owner) < needed:
            raise PermissionDenied(
                f"PERMISSION_DENIED: {name} needs {needed.name} on {kind} '{ident}'.")

    # ---- inspection -----------------------------------------------------------------
    def effective_grants(self, name: str, full_name: str) -> list[tuple[str, str, str]]:
        """(privilege, via_identity, inherited_from) rows, like information_schema."""
        ids = self.identities(name)
        rows = []
        for target in self.ancestors(full_name) + [full_name]:
            if self._owns(ids, target):
                rows.append(("OWNER", self.s.securables[target].owner, target))
            for g in self.s.grants:
                if g.securable == target and g.principal in ids:
                    rows.append((g.privilege.value, g.principal, target))
        return rows

    def owned_by(self, name: str) -> list[Securable]:
        return [s for s in self.s.securables.values() if s.owner == name and s.dropped_in is None]

    def log(self, actor: str, action: str, target: str, allowed: bool, detail: str = "") -> None:
        self.s.audit.append(AuditEvent(self.s.year, actor, action, target, allowed, detail))
