"""Three-part name handling shared by the mock, the game and the Databricks adapter."""
import re

IDENT = r"`?[A-Za-z_][\w]*`?"
FQN_RE = re.compile(rf"(?<![\w.`])({IDENT})\.({IDENT})\.({IDENT})(?![\w`])")


def _strip(ident: str) -> str:
    return ident.strip("`").lower()


def references(sql: str) -> set[str]:
    """Every catalog.schema.object referenced in `sql`."""
    return {".".join(_strip(p) for p in m.groups()) for m in FQN_RE.finditer(sql)}
