-- Session-scoped Codex quota protection; existing sessions keep their behavior.
BEGIN IMMEDIATE;
ALTER TABLE auto_run_sessions ADD COLUMN usage_guard_enabled INTEGER NOT NULL DEFAULT 0 CHECK (usage_guard_enabled IN (0, 1));
ALTER TABLE auto_run_sessions ADD COLUMN five_hour_min_remaining INTEGER NOT NULL DEFAULT 10 CHECK (five_hour_min_remaining BETWEEN 1 AND 99);
ALTER TABLE auto_run_sessions ADD COLUMN weekly_min_remaining INTEGER NOT NULL DEFAULT 10 CHECK (weekly_min_remaining BETWEEN 1 AND 99);
PRAGMA user_version = 3;
COMMIT;
