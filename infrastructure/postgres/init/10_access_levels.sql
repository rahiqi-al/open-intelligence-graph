-- Day 15: access levels used by RBAC (config/settings.yaml security.access_levels).
-- Day 1 had public/restricted; restricted becomes internal.
ALTER TABLE papers DROP CONSTRAINT IF EXISTS papers_access_level_check;
UPDATE papers SET access_level = 'internal' WHERE access_level = 'restricted';
ALTER TABLE papers ADD CONSTRAINT papers_access_level_check
    CHECK (access_level IN ('public', 'internal', 'confidential'));