BEGIN IMMEDIATE;
ALTER TABLE auto_run_sessions ADD COLUMN resume_context_pending INTEGER NOT NULL DEFAULT 0 CHECK (resume_context_pending IN (0, 1));
ALTER TABLE auto_run_execution_requests ADD COLUMN is_resume INTEGER NOT NULL DEFAULT 0 CHECK (is_resume IN (0, 1));
PRAGMA user_version = 4;
COMMIT;
