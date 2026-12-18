"""Role-based access control: a role decides which access levels a user may read.

Deny by default: an unknown role gets nothing. The access levels are enforced in the database queries
(Qdrant and Neo4j filters) AND checked again on the results (defence in depth).
"""
import logging
from dataclasses import dataclass

from open_intelligence import settings

logger = logging.getLogger(__name__)


class AccessDenied(PermissionError):
    """The role is unknown or may not read anything."""


@dataclass(frozen=True)
class User:
    user_id: str
    role: str


def get_config() -> dict:
    return settings.load_config()["security"]


def allowed_levels(role: str, cfg: dict) -> list[str]:
    levels = cfg["roles"].get(role)
    if not levels:
        raise AccessDenied(f"unknown role: {role!r}")
    unknown = set(levels) - set(cfg["access_levels"])
    if unknown:  # a typo in settings.yaml must not silently open or close access
        raise AccessDenied(f"role {role!r} has unknown access levels {sorted(unknown)}")
    return list(levels)


def enforce(chunks: list, levels: list[str]) -> tuple[list, list]:
    """Keep only chunks the user may read. Returns (kept, removed). A chunk without a level is removed."""
    kept, removed = [], []
    for chunk in chunks:
        (kept if chunk.access_level in levels else removed).append(chunk)
    if removed:
        logger.error("access filter leak: %d chunk(s) above the user's level were returned by retrieval",
                     len(removed))
    return kept, removed