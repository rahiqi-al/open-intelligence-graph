-- Day 15: audit log of security events (blocked questions, removed chunks, output redactions).
CREATE TABLE IF NOT EXISTS security_events (
    event_id    BIGSERIAL PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    user_id     TEXT,
    role        TEXT,
    event_type  TEXT NOT NULL,          -- question_blocked | question_warning | chunk_removed | output_redacted | output_blocked | access_denied
    severity    TEXT NOT NULL,          -- info | warning | critical
    question    TEXT,
    details     JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS security_events_created_idx ON security_events (created_at DESC);
CREATE INDEX IF NOT EXISTS security_events_type_idx ON security_events (event_type);