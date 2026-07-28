-- IDC-POC: AI Project & Employee Management — full schema
-- Postgres 16 + pgvector

CREATE EXTENSION IF NOT EXISTS vector;

-- 1. Employee -----------------------------------------------------------
CREATE TABLE IF NOT EXISTS employee (
    employee_id     SERIAL PRIMARY KEY,
    name            VARCHAR(120) NOT NULL,
    email           VARCHAR(160) NOT NULL UNIQUE,
    designation     VARCHAR(80),
    department      VARCHAR(80),
    manager_id      INTEGER REFERENCES employee(employee_id),
    experience_years NUMERIC(4,1) DEFAULT 0,
    status          VARCHAR(10) NOT NULL DEFAULT 'Active' CHECK (status IN ('Active','Inactive')),
    joining_date    DATE NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. Skill + Employee_Skill ---------------------------------------------
CREATE TABLE IF NOT EXISTS skill (
    skill_id    SERIAL PRIMARY KEY,
    name        VARCHAR(80) NOT NULL UNIQUE,
    category    VARCHAR(60)
);

CREATE TABLE IF NOT EXISTS employee_skill (
    employee_id   INTEGER NOT NULL REFERENCES employee(employee_id) ON DELETE CASCADE,
    skill_id      INTEGER NOT NULL REFERENCES skill(skill_id) ON DELETE CASCADE,
    proficiency   SMALLINT NOT NULL CHECK (proficiency BETWEEN 1 AND 5),
    last_used     DATE,
    source        VARCHAR(20) NOT NULL DEFAULT 'self-declared' CHECK (source IN ('self-declared','inferred')),
    PRIMARY KEY (employee_id, skill_id)
);

-- 3. Client --------------------------------------------------------------
CREATE TABLE IF NOT EXISTS client (
    client_id   SERIAL PRIMARY KEY,
    name        VARCHAR(120) NOT NULL UNIQUE,
    contact     VARCHAR(160)
);

-- 4. Project --------------------------------------------------------------
CREATE TABLE IF NOT EXISTS project (
    project_id      SERIAL PRIMARY KEY,
    project_name    VARCHAR(160) NOT NULL,
    client_id       INTEGER REFERENCES client(client_id),
    description     TEXT,
    priority        VARCHAR(10) NOT NULL DEFAULT 'Medium' CHECK (priority IN ('High','Medium','Low')),
    status          VARCHAR(15) NOT NULL DEFAULT 'Not Started'
                    CHECK (status IN ('Not Started','In Progress','Completed','On Hold')),
    start_date      DATE,
    end_date        DATE,
    actual_end_date DATE,
    project_manager_id INTEGER REFERENCES employee(employee_id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 5. Employee–Project Assignment ------------------------------------------
CREATE TABLE IF NOT EXISTS assignment (
    assignment_id  SERIAL PRIMARY KEY,
    employee_id    INTEGER NOT NULL REFERENCES employee(employee_id) ON DELETE CASCADE,
    project_id     INTEGER NOT NULL REFERENCES project(project_id) ON DELETE CASCADE,
    role           VARCHAR(60),
    allocation_pct SMALLINT NOT NULL CHECK (allocation_pct BETWEEN 5 AND 100),
    assigned_date  DATE NOT NULL,
    released_date  DATE,
    current_status VARCHAR(12) NOT NULL DEFAULT 'Active' CHECK (current_status IN ('Active','Completed'))
);

-- 6. Task -------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS task (
    task_id          SERIAL PRIMARY KEY,
    project_id       INTEGER NOT NULL REFERENCES project(project_id) ON DELETE CASCADE,
    assigned_employee_id INTEGER REFERENCES employee(employee_id),
    task_name        VARCHAR(200) NOT NULL,
    description      TEXT,
    priority         VARCHAR(10) NOT NULL DEFAULT 'Medium' CHECK (priority IN ('High','Medium','Low')),
    status           VARCHAR(15) NOT NULL DEFAULT 'Todo' CHECK (status IN ('Todo','In Progress','Review','Done')),
    planned_start    DATE,
    planned_end      DATE,
    actual_start     DATE,
    actual_end       DATE,
    estimated_days   NUMERIC(6,1),
    actual_days      NUMERIC(6,1),
    delay_days       NUMERIC(6,1) GENERATED ALWAYS AS (COALESCE(actual_days,0) - COALESCE(estimated_days,0)) STORED,
    complexity       VARCHAR(10) NOT NULL DEFAULT 'Medium' CHECK (complexity IN ('Easy','Medium','Hard')),
    embedding        vector(768),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 7. Task skill requirement ---------------------------------------------------
CREATE TABLE IF NOT EXISTS task_skill_requirement (
    task_id         INTEGER NOT NULL REFERENCES task(task_id) ON DELETE CASCADE,
    skill_id        INTEGER NOT NULL REFERENCES skill(skill_id) ON DELETE CASCADE,
    min_proficiency SMALLINT NOT NULL DEFAULT 1 CHECK (min_proficiency BETWEEN 1 AND 5),
    PRIMARY KEY (task_id, skill_id)
);

-- 8. Task dependency ----------------------------------------------------------
CREATE TABLE IF NOT EXISTS task_dependency (
    task_id            INTEGER NOT NULL REFERENCES task(task_id) ON DELETE CASCADE,
    depends_on_task_id INTEGER NOT NULL REFERENCES task(task_id) ON DELETE CASCADE,
    dep_type           VARCHAR(10) NOT NULL DEFAULT 'blocks' CHECK (dep_type IN ('blocks','relates')),
    PRIMARY KEY (task_id, depends_on_task_id),
    CHECK (task_id <> depends_on_task_id)
);

-- 9. Task status history -------------------------------------------------------
CREATE TABLE IF NOT EXISTS task_status_history (
    history_id  SERIAL PRIMARY KEY,
    task_id     INTEGER NOT NULL REFERENCES task(task_id) ON DELETE CASCADE,
    old_status  VARCHAR(15),
    new_status  VARCHAR(15) NOT NULL,
    changed_by  INTEGER REFERENCES employee(employee_id),
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 10. Research & learning log ----------------------------------------------------
CREATE TABLE IF NOT EXISTS research_log (
    research_id  SERIAL PRIMARY KEY,
    task_id      INTEGER REFERENCES task(task_id) ON DELETE SET NULL,
    employee_id  INTEGER NOT NULL REFERENCES employee(employee_id) ON DELETE CASCADE,
    research_date DATE NOT NULL,
    topic        VARCHAR(160) NOT NULL,
    description  TEXT,
    findings     TEXT,
    "references" TEXT,
    time_spent_hours NUMERIC(5,1),
    ai_tools_used VARCHAR(160),
    impact       TEXT,
    embedding    vector(768)
);

-- 11. Daily progress ----------------------------------------------------------------
CREATE TABLE IF NOT EXISTS daily_progress (
    progress_id  SERIAL PRIMARY KEY,
    work_date    DATE NOT NULL,
    employee_id  INTEGER NOT NULL REFERENCES employee(employee_id) ON DELETE CASCADE,
    project_id   INTEGER REFERENCES project(project_id) ON DELETE SET NULL,
    task_id      INTEGER REFERENCES task(task_id) ON DELETE SET NULL,
    work_done    TEXT,
    hours_worked NUMERIC(4,1),
    blockers     TEXT,
    tomorrow_plan TEXT,
    status       VARCHAR(12) NOT NULL DEFAULT 'Submitted'
);

-- 12. Comments -------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS task_comment (
    comment_id  SERIAL PRIMARY KEY,
    task_id     INTEGER NOT NULL REFERENCES task(task_id) ON DELETE CASCADE,
    employee_id INTEGER NOT NULL REFERENCES employee(employee_id) ON DELETE CASCADE,
    comment     TEXT NOT NULL,
    attachment  VARCHAR(300),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 13. Time tracking (task-level timers) --------------------------------------------------
CREATE TABLE IF NOT EXISTS time_entry (
    entry_id    SERIAL PRIMARY KEY,
    employee_id INTEGER NOT NULL REFERENCES employee(employee_id) ON DELETE CASCADE,
    task_id     INTEGER NOT NULL REFERENCES task(task_id) ON DELETE CASCADE,
    start_time  TIMESTAMPTZ NOT NULL,
    stop_time   TIMESTAMPTZ,
    hours_worked NUMERIC(5,2) GENERATED ALWAYS AS
        (EXTRACT(EPOCH FROM (stop_time - start_time)) / 3600.0) STORED
);

-- 14. Leave / holiday ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS leave_holiday (
    leave_id    SERIAL PRIMARY KEY,
    employee_id INTEGER NOT NULL REFERENCES employee(employee_id) ON DELETE CASCADE,
    from_date   DATE NOT NULL,
    to_date     DATE NOT NULL,
    leave_type  VARCHAR(12) NOT NULL DEFAULT 'Leave' CHECK (leave_type IN ('Leave','Holiday','Half-day')),
    CHECK (to_date >= from_date)
);

-- 15. Employee velocity metrics (derived) -----------------------------------------------------
CREATE TABLE IF NOT EXISTS employee_velocity (
    employee_id           INTEGER PRIMARY KEY REFERENCES employee(employee_id) ON DELETE CASCADE,
    avg_estimate_accuracy NUMERIC(5,2),
    avg_delay_easy        NUMERIC(5,2),
    avg_delay_medium      NUMERIC(5,2),
    avg_delay_hard        NUMERIC(5,2),
    throughput_per_month  NUMERIC(5,2),
    balance_score         NUMERIC(5,2),
    computed_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Indexes ------------------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_task_project      ON task(project_id);
CREATE INDEX IF NOT EXISTS idx_task_employee     ON task(assigned_employee_id);
CREATE INDEX IF NOT EXISTS idx_task_status       ON task(status);
CREATE INDEX IF NOT EXISTS idx_assignment_emp    ON assignment(employee_id) WHERE current_status = 'Active';
CREATE INDEX IF NOT EXISTS idx_assignment_proj   ON assignment(project_id);
CREATE INDEX IF NOT EXISTS idx_research_emp      ON research_log(employee_id);
CREATE INDEX IF NOT EXISTS idx_progress_emp_date ON daily_progress(employee_id, work_date);
CREATE INDEX IF NOT EXISTS idx_leave_emp         ON leave_holiday(employee_id, from_date, to_date);

-- Vector similarity indexes (cosine)
CREATE INDEX IF NOT EXISTS idx_task_embedding     ON task USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_research_embedding ON research_log USING hnsw (embedding vector_cosine_ops);

-- Helper view: current free capacity per employee ------------------------------------------------
CREATE OR REPLACE VIEW employee_capacity AS
SELECT
    e.employee_id,
    e.name,
    e.department,
    COALESCE(SUM(a.allocation_pct) FILTER (WHERE a.current_status = 'Active'), 0) AS allocated_pct,
    100 - COALESCE(SUM(a.allocation_pct) FILTER (WHERE a.current_status = 'Active'), 0) AS free_pct
FROM employee e
LEFT JOIN assignment a ON a.employee_id = e.employee_id
WHERE e.status = 'Active'
GROUP BY e.employee_id, e.name, e.department;
