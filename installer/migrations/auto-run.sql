BEGIN;

-- The last column matches SQLite's ALTER TABLE ADD COLUMN representation.
CREATE TABLE IF NOT EXISTS auto_run_sessions (
  id TEXT PRIMARY KEY,
  status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'pause_requested', 'paused', 'completed', 'cancelled')),
  worktree_path TEXT NOT NULL,
  branch_name TEXT,
  source_path TEXT,
  worker_pid INTEGER,
  worker_process_started_at TEXT,
  pause_reason TEXT,
  publish_status TEXT NOT NULL DEFAULT 'pending' CHECK (publish_status IN ('pending', 'publishing', 'published', 'failed', 'skipped')),
  pr_url TEXT,
  publish_error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
, name TEXT CHECK (name IS NULL OR length(trim(name)) BETWEEN 1 AND 100));

CREATE TABLE IF NOT EXISTS auto_run_session_items (
  session_id TEXT NOT NULL REFERENCES auto_run_sessions(id),
  work_item_id TEXT NOT NULL REFERENCES work_items(id),
  sort_order INTEGER NOT NULL CHECK (sort_order >= 1),
  model TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'completed')),
  base_head TEXT,
  commit_id TEXT,
  codex_thread_id TEXT,
  last_run_id TEXT REFERENCES runs(id),
  final_check_run_id TEXT REFERENCES runs(id),
  updated_at TEXT NOT NULL, reasoning_effort TEXT CHECK (reasoning_effort IS NULL OR length(trim(reasoning_effort)) BETWEEN 1 AND 40),
  PRIMARY KEY (session_id, work_item_id),
  UNIQUE (session_id, sort_order)
);

CREATE TABLE IF NOT EXISTS auto_run_execution_requests (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  work_item_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('work', 'final_check')),
  status TEXT NOT NULL CHECK (status IN ('pending', 'claimed', 'closed', 'cancelled')),
  run_id TEXT UNIQUE REFERENCES runs(id),
  review_tree TEXT,
  codex_pid INTEGER,
  codex_process_started_at TEXT,
  codex_session_id TEXT,
  codex_turn_id TEXT,
  created_at TEXT NOT NULL,
  claimed_at TEXT,
  ended_at TEXT,
  FOREIGN KEY (session_id, work_item_id)
    REFERENCES auto_run_session_items(session_id, work_item_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS auto_run_open_request_idx
  ON auto_run_execution_requests(work_item_id) WHERE status IN ('pending', 'claimed');

CREATE UNIQUE INDEX IF NOT EXISTS auto_run_claimed_turn_idx
  ON auto_run_execution_requests(codex_session_id, codex_turn_id)
  WHERE codex_turn_id IS NOT NULL;

PRAGMA user_version = 2;
COMMIT;
