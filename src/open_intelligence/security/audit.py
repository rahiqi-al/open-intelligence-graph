"""Security audit log: every event goes to the Python log, and to Postgres table security_events.

Writing the audit row must never break answering: a database error is logged and ignored.
"""
import json
import logging

from open_intelligence.database import postgres

logger = logging.getLogger("open_intelligence.security")

INSERT_SQL = """INSERT INTO security_events (user_id, role, event_type, severity, question, details)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb)"""


def log_event(event_type: str, severity: str, user, question: str | None, details: dict,
              to_postgres: bool = True) -> None:
    log = logger.warning if severity in ("warning", "critical") else logger.info
    log("security %s (%s) user=%s role=%s details=%s", event_type, severity,
        getattr(user, "user_id", None), getattr(user, "role", None), details)
    if not to_postgres:
        return
    try:
        with postgres.connect() as conn:
            conn.execute(INSERT_SQL, (getattr(user, "user_id", None), getattr(user, "role", None), event_type,
                                      severity, (question or "")[:2000], json.dumps(details, default=str)))
    except Exception as e:  # the audit table may be missing on an old database
        logger.error("could not write security event to Postgres: %r", e)