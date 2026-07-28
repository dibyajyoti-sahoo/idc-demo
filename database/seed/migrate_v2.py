"""Migration v2: auth, audit trail, soft delete, chat threads & rolling summary memory.

Run:  docker compose exec api python -m seed.migrate_v2
Idempotent — safe to run multiple times.
"""

from sqlalchemy import text

from app.db import engine

SQL = """
-- users
CREATE TABLE IF NOT EXISTS app_user (
    user_id       SERIAL PRIMARY KEY,
    username      VARCHAR(60) NOT NULL UNIQUE,
    email         VARCHAR(160),
    password_hash VARCHAR(200) NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- audit trail (proof of who did what)
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id   SERIAL PRIMARY KEY,
    username   VARCHAR(60),
    action     VARCHAR(12) NOT NULL,          -- insert / update / delete / assign
    table_name VARCHAR(60) NOT NULL,
    record_id  INTEGER,
    details    JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_audit_table ON audit_log(table_name, record_id);
CREATE INDEX IF NOT EXISTS idx_audit_user  ON audit_log(username);

-- soft delete + proof columns on core tables
ALTER TABLE employee
  ADD COLUMN IF NOT EXISTS created_by VARCHAR(60),
  ADD COLUMN IF NOT EXISTS updated_by VARCHAR(60),
  ADD COLUMN IF NOT EXISTS delete_status BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS deleted_by VARCHAR(60);
ALTER TABLE project
  ADD COLUMN IF NOT EXISTS created_by VARCHAR(60),
  ADD COLUMN IF NOT EXISTS updated_by VARCHAR(60),
  ADD COLUMN IF NOT EXISTS delete_status BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS deleted_by VARCHAR(60);
ALTER TABLE task
  ADD COLUMN IF NOT EXISTS created_by VARCHAR(60),
  ADD COLUMN IF NOT EXISTS updated_by VARCHAR(60),
  ADD COLUMN IF NOT EXISTS assigned_by VARCHAR(60),
  ADD COLUMN IF NOT EXISTS delete_status BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS deleted_by VARCHAR(60);
ALTER TABLE assignment
  ADD COLUMN IF NOT EXISTS created_by VARCHAR(60),
  ADD COLUMN IF NOT EXISTS updated_by VARCHAR(60),
  ADD COLUMN IF NOT EXISTS delete_status BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS deleted_by VARCHAR(60);
ALTER TABLE skill
  ADD COLUMN IF NOT EXISTS created_by VARCHAR(60),
  ADD COLUMN IF NOT EXISTS updated_by VARCHAR(60),
  ADD COLUMN IF NOT EXISTS delete_status BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS deleted_by VARCHAR(60);

-- chat threads per user + rolling summary memory
CREATE TABLE IF NOT EXISTS chat_thread (
    thread_id  VARCHAR(64) PRIMARY KEY,
    username   VARCHAR(60) NOT NULL,
    title      VARCHAR(200),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_thread_user ON chat_thread(username, last_at DESC);

CREATE TABLE IF NOT EXISTS chat_message (
    message_id SERIAL PRIMARY KEY,
    thread_id  VARCHAR(64) NOT NULL REFERENCES chat_thread(thread_id) ON DELETE CASCADE,
    role       VARCHAR(12) NOT NULL,          -- user / assistant
    content    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_msg_thread ON chat_message(thread_id, message_id);

CREATE TABLE IF NOT EXISTS thread_memory (
    thread_id       VARCHAR(64) PRIMARY KEY REFERENCES chat_thread(thread_id) ON DELETE CASCADE,
    summary         TEXT,
    summarized_upto INTEGER NOT NULL DEFAULT 0,   -- last chat_message.message_id folded into summary
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- project-scoped AI thread + versioned AI summaries (independent of user chatbot)
ALTER TABLE project ADD COLUMN IF NOT EXISTS ai_thread_id VARCHAR(64);

CREATE TABLE IF NOT EXISTS project_ai_summary (
    summary_id      SERIAL PRIMARY KEY,
    project_id      INTEGER NOT NULL REFERENCES project(project_id) ON DELETE CASCADE,
    thread_id       VARCHAR(64) NOT NULL,
    version         INTEGER NOT NULL,
    summary_content TEXT NOT NULL,
    generated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    generated_by    VARCHAR(60),
    UNIQUE (project_id, version)
);
CREATE INDEX IF NOT EXISTS idx_pai_project ON project_ai_summary(project_id, version DESC);

-- RBAC: role on app_user (Super Admin / Admin / Manager / Lead / Employee / Viewer)
ALTER TABLE app_user
  ADD COLUMN IF NOT EXISTS role VARCHAR(20) NOT NULL DEFAULT 'Employee',
  ADD COLUMN IF NOT EXISTS full_name VARCHAR(120),
  ADD COLUMN IF NOT EXISTS employee_id INTEGER REFERENCES employee(employee_id),
  ADD COLUMN IF NOT EXISTS active BOOLEAN NOT NULL DEFAULT TRUE,
  ADD COLUMN IF NOT EXISTS last_login TIMESTAMPTZ;

-- notifications (assigned task, mention, deadline, approval, review)
CREATE TABLE IF NOT EXISTS notification (
    notification_id SERIAL PRIMARY KEY,
    username   VARCHAR(60) NOT NULL,
    kind       VARCHAR(20) NOT NULL DEFAULT 'info',
    title      VARCHAR(200) NOT NULL,
    body       TEXT,
    link       VARCHAR(200),
    read       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_notif_user ON notification(username, read, created_at DESC);

-- password reset tokens (forgot-password flow)
CREATE TABLE IF NOT EXISTS password_reset (
    token      VARCHAR(64) PRIMARY KEY,
    username   VARCHAR(60) NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    used       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_reset_user ON password_reset(username);

-- full-text indexes for hybrid RAG (sparse half of dense+sparse retrieval)
CREATE INDEX IF NOT EXISTS idx_research_fts ON research_log
  USING GIN (to_tsvector('english',
    coalesce(topic,'') || ' ' || coalesce(description,'') || ' ' ||
    coalesce(findings,'') || ' ' || coalesce(impact,'')));
CREATE INDEX IF NOT EXISTS idx_task_fts ON task
  USING GIN (to_tsvector('english', coalesce(task_name,'') || ' ' || coalesce(description,'')));

-- capacity view must ignore soft-deleted employees and assignments
CREATE OR REPLACE VIEW employee_capacity AS
SELECT
    e.employee_id,
    e.name,
    e.department,
    COALESCE(SUM(a.allocation_pct) FILTER (
        WHERE a.current_status = 'Active' AND a.delete_status = FALSE), 0) AS allocated_pct,
    100 - COALESCE(SUM(a.allocation_pct) FILTER (
        WHERE a.current_status = 'Active' AND a.delete_status = FALSE), 0) AS free_pct
FROM employee e
LEFT JOIN assignment a ON a.employee_id = e.employee_id
WHERE e.status = 'Active' AND e.delete_status = FALSE
GROUP BY e.employee_id, e.name, e.department;
"""


def migrate():
    with engine.begin() as conn:
        for stmt in SQL.split(";"):
            if stmt.strip():
                conn.execute(text(stmt))

        # new signups default to Employee
        conn.execute(text("ALTER TABLE app_user ALTER COLUMN role SET DEFAULT 'Employee'"))

        # One-time bootstrap: the very first registered account becomes Super Admin,
        # everyone else Employee. Skipped once a Super Admin exists, so roles assigned
        # later through Administration are never overwritten.
        has_super = conn.execute(
            text("SELECT count(*) FROM app_user WHERE role = 'Super Admin'")).scalar()
        if not has_super:
            conn.execute(text("UPDATE app_user SET role = 'Employee'"))
            conn.execute(text("""UPDATE app_user SET role = 'Super Admin'
                                 WHERE user_id = (SELECT min(user_id) FROM app_user)"""))
            owner = conn.execute(
                text("SELECT username FROM app_user WHERE role='Super Admin'")).scalar()
            print(f"bootstrap roles: {owner} → Super Admin, all other users → Employee")

    print("migration v2 applied: app_user, audit_log, soft-delete columns, chat memory tables")


if __name__ == "__main__":
    migrate()
