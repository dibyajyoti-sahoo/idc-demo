"""LangChain tools exposed to the deep agent."""

import json

from langchain_core.tools import tool

from . import assignment as engine
from . import estimator, generator
from .db import q, q1


def _j(x) -> str:
    return json.dumps(x, default=str)


@tool
def workspace_overview() -> str:
    """Get a snapshot of the workspace: employee/project/task counts, departments, and top skills."""
    return _j({
        "counts": q("""SELECT 'employees' k, count(*) n FROM employee WHERE status='Active'
                       UNION ALL SELECT 'projects', count(*) FROM project
                       UNION ALL SELECT 'tasks', count(*) FROM task"""),
        "departments": q("SELECT department, count(*) n FROM employee WHERE status='Active' GROUP BY department"),
        "top_skills": q("""SELECT s.name, count(*) n FROM employee_skill es JOIN skill s USING (skill_id)
                           GROUP BY s.name ORDER BY n DESC LIMIT 15"""),
    })


@tool
def list_projects(status: str = "") -> str:
    """List projects, optionally filtered by status (Not Started, In Progress, Completed, On Hold)."""
    if status:
        return _j(q("SELECT project_id, project_name, priority, status, start_date, end_date FROM project WHERE status=%s ORDER BY project_id DESC LIMIT 50", (status,)))
    return _j(q("SELECT project_id, project_name, priority, status, start_date, end_date FROM project ORDER BY project_id DESC LIMIT 50"))


@tool
def list_project_tasks(project_id: int) -> str:
    """List all tasks of a project with assignee, status, estimates."""
    return _j(q("""SELECT t.task_id, t.task_name, t.status, t.priority, t.complexity,
                          t.estimated_days, t.actual_days, e.name AS assignee
                   FROM task t LEFT JOIN employee e ON e.employee_id=t.assigned_employee_id
                   WHERE t.project_id=%s ORDER BY t.task_id""", (project_id,)))


@tool
def generate_project(prompt: str, client_name: str = "") -> str:
    """Generate a full project (tasks, subtasks, descriptions, checklists, skill requirements,
    AI time estimates) from a natural-language prompt and save it to the database.
    Returns the created project with per-task estimate references."""
    return _j(generator.generate_and_persist(prompt, client_name or None))


@tool
def estimate_task_time(task_name: str, description: str = "", complexity: str = "Medium") -> str:
    """Estimate how many days a task will take, based on embedding similarity to past
    completed tasks. Returns the estimate plus the matched reference tasks."""
    return _j(estimator.estimate_days(task_name, description, complexity))


@tool
def recommend_assignees(task_id: int, top_n: int = 5) -> str:
    """Recommend the best employees for a task. Scores capacity, skill match, past
    performance, research familiarity, deadline safety, and burnout risk (work-life
    guardrails). Includes embedding-match evidence: which research logs and which
    similar past tasks matched, with similarity scores."""
    return _j(engine.recommend_assignees(task_id, top_n))


@tool
def assign_task(task_id: int, employee_id: int, allocation_pct: int = 25) -> str:
    """Assign a task to an employee (and create a project assignment if needed).
    Refuses if it would violate the capacity cap. Always call recommend_assignees first
    and prefer its top candidates unless the user overrides."""
    return _j(engine.assign_task(task_id, employee_id, allocation_pct))


@tool
def employee_capacity(min_free_pct: int = 0) -> str:
    """List active employees with allocated % and free % (sorted most-free first)."""
    return _j(q("""SELECT * FROM employee_capacity WHERE free_pct >= %s
                   ORDER BY free_pct DESC LIMIT 100""", (min_free_pct,)))


@tool
def unassigned_tasks(project_id: int = 0) -> str:
    """List tasks that have no assignee yet (optionally within one project)."""
    if project_id:
        return _j(q("""SELECT task_id, task_name, priority, complexity, estimated_days
                       FROM task WHERE assigned_employee_id IS NULL AND status='Todo' AND project_id=%s
                       ORDER BY priority, task_id LIMIT 100""", (project_id,)))
    return _j(q("""SELECT task_id, project_id, task_name, priority, complexity, estimated_days
                   FROM task WHERE assigned_employee_id IS NULL AND status='Todo'
                   ORDER BY priority, task_id LIMIT 100"""))


# ---------- guarded write tools (audited, soft delete only) ----------

UPDATABLE = {
    "employee":   {"status", "designation", "department", "experience_years", "manager_id"},
    "task":       {"status", "priority", "complexity", "planned_end", "estimated_days"},
    "project":    {"status", "priority", "end_date"},
    "assignment": {"allocation_pct", "current_status", "released_date"},
}
PK = {"employee": "employee_id", "task": "task_id", "project": "project_id",
      "assignment": "assignment_id"}


def _audit(action: str, table: str, record_id: int, details: str):
    from .debug_ctx import get_user
    q("""INSERT INTO audit_log (username, action, table_name, record_id, details)
         VALUES (%s,%s,%s,%s,%s::jsonb) RETURNING audit_id""",
      (get_user(), action, table, record_id, details))


@tool
def find_employee(name: str) -> str:
    """Find employees by (partial) name — returns id, name, designation, department, status.
    Use this to resolve a name to employee_id before updating."""
    return _j(q("""SELECT employee_id, name, designation, department, status
                   FROM employee WHERE name ILIKE %s AND delete_status = FALSE
                   LIMIT 10""", (f"%{name}%",)))


@tool
def employee_profile(name_or_id: str) -> str:
    """EVERYTHING about one person, in a single call: identity, designation, department,
    manager, experience, Active/Inactive status, current workload and free capacity,
    the projects they are on, their open tasks, upcoming leave and their skills.

    THIS is the tool for "who is X", "tell me about X", "what is X working on",
    "is X free", "X's tasks/projects/workload/designation/status".

    Accepts a name (partial is fine) or a numeric employee_id. If several people
    match a name, it returns the list of matches instead of guessing — ask the user
    which one they meant.

    Do NOT use search_knowledge for this: that searches research notes, so it finds
    people only by accident and misses everyone who never wrote one up.
    """
    key = (name_or_id or "").strip()
    if not key:
        return _j({"error": "give a name or an employee_id"})

    if key.isdigit():
        rows = q("""SELECT * FROM employee WHERE employee_id = %s AND delete_status = FALSE""",
                 (int(key),))
    else:
        rows = q("""SELECT * FROM employee
                    WHERE name ILIKE %s AND delete_status = FALSE
                    ORDER BY CASE WHEN lower(name) = lower(%s) THEN 0 ELSE 1 END, name
                    LIMIT 10""", (f"%{key}%", key))

    if not rows:
        return _j({"found": False, "searched_for": key,
                   "hint": "no active employee matches that name — they may be soft-deleted; "
                           "try find_employee or check the spelling"})
    if len(rows) > 1:
        exact = [r for r in rows if r["name"].lower() == key.lower()]
        if len(exact) != 1:
            return _j({"multiple_matches": [
                {"employee_id": r["employee_id"], "name": r["name"],
                 "designation": r["designation"], "department": r["department"],
                 "status": r["status"]} for r in rows],
                "hint": "ask the user which one they mean, then call again with the employee_id"})
        rows = exact

    e = rows[0]
    eid = e["employee_id"]

    load = q1("""SELECT COALESCE(SUM(allocation_pct),0) AS allocated
                 FROM assignment WHERE employee_id=%s AND current_status='Active'
                   AND delete_status = FALSE
                   AND (released_date IS NULL OR released_date >= CURRENT_DATE)""", (eid,))
    allocated = int((load or {}).get("allocated") or 0)

    projects = q("""SELECT p.project_id, p.project_name, p.status, a.role,
                           a.allocation_pct, a.assigned_date
                    FROM assignment a JOIN project p ON p.project_id = a.project_id
                    WHERE a.employee_id=%s AND a.current_status='Active'
                      AND a.delete_status = FALSE AND p.delete_status = FALSE
                    ORDER BY a.allocation_pct DESC""", (eid,))

    tasks = q("""SELECT task_id, task_name, status, priority, planned_end, estimated_days,
                        project_id
                 FROM task
                 WHERE assigned_employee_id=%s AND status <> 'Done' AND delete_status = FALSE
                 ORDER BY planned_end NULLS LAST LIMIT 15""", (eid,))
    counts = q1("""SELECT count(*) FILTER (WHERE status <> 'Done') AS open,
                          count(*) FILTER (WHERE status = 'Done')  AS done,
                          count(*) FILTER (WHERE status <> 'Done'
                                       AND planned_end < CURRENT_DATE) AS overdue
                   FROM task WHERE assigned_employee_id=%s AND delete_status = FALSE""", (eid,))

    leave = q("""SELECT from_date, to_date, leave_type FROM leave_holiday
                 WHERE employee_id=%s AND to_date >= CURRENT_DATE
                 ORDER BY from_date LIMIT 5""", (eid,))

    skills = q("""SELECT s.name, es.proficiency FROM employee_skill es
                  JOIN skill s ON s.skill_id = es.skill_id
                  WHERE es.employee_id=%s ORDER BY es.proficiency DESC LIMIT 15""", (eid,))

    manager = q1("SELECT name FROM employee WHERE employee_id=%s", (e.get("manager_id"),)) \
        if e.get("manager_id") else None

    return _j({
        "found": True,
        "employee": {
            "employee_id": eid, "name": e["name"], "email": e.get("email"),
            "designation": e.get("designation"), "department": e.get("department"),
            "status": e.get("status"),
            "experience_years": float(e.get("experience_years") or 0),
            "joining_date": str(e.get("joining_date") or ""),
            "manager": (manager or {}).get("name"),
        },
        "workload": {"allocated_pct": allocated, "free_pct": max(0, 100 - allocated),
                     "on_leave_soon": bool(leave)},
        "projects": projects,
        "tasks": {"open": (counts or {}).get("open", 0),
                  "done": (counts or {}).get("done", 0),
                  "overdue": (counts or {}).get("overdue", 0),
                  "next": tasks},
        "upcoming_leave": leave,
        "skills": skills,
    })


@tool
def update_record(table: str, record_id: int, column: str, value: str) -> str:
    """Update ONE whitelisted column on a record (employee/task/project/assignment).
    Allowed: employee(status, designation, department, experience_years, manager_id),
    task(status, priority, complexity, planned_end, estimated_days),
    project(status, priority, end_date), assignment(allocation_pct, current_status, released_date).
    Every update is audit-logged with the logged-in username. Confirm with the user before
    changing anything."""
    table = table.lower().strip()
    column = column.lower().strip()
    if table not in UPDATABLE:
        return _j({"error": f"table '{table}' not updatable, allowed: {list(UPDATABLE)}"})
    if column not in UPDATABLE[table]:
        return _j({"error": f"column '{column}' not allowed for {table}, allowed: {sorted(UPDATABLE[table])}"})
    from .debug_ctx import get_user
    rows = q(f"""UPDATE {table} SET {column} = %s, updated_by = %s
                 WHERE {PK[table]} = %s AND delete_status = FALSE
                 RETURNING {PK[table]}""", (value, get_user(), record_id))
    if not rows:
        return _j({"error": f"{table} {record_id} not found (or deleted)"})
    _audit("update", table, record_id, f'{{"column": "{column}", "new_value": "{value}"}}')
    return _j({"updated": True, "table": table, "record_id": record_id,
               "column": column, "new_value": value, "updated_by": get_user()})


@tool
def soft_delete_record(table: str, record_id: int) -> str:
    """Soft-delete a record (employee/task/project/assignment): sets delete_status=true
    and deleted_by=<logged-in user>. Data is never physically removed. Confirm with the
    user before deleting."""
    table = table.lower().strip()
    if table not in PK:
        return _j({"error": f"table '{table}' not deletable, allowed: {list(PK)}"})
    from .debug_ctx import get_user
    rows = q(f"""UPDATE {table} SET delete_status = TRUE, deleted_by = %s
                 WHERE {PK[table]} = %s AND delete_status = FALSE
                 RETURNING {PK[table]}""", (get_user(), record_id))
    if not rows:
        return _j({"error": f"{table} {record_id} not found (or already deleted)"})
    _audit("delete", table, record_id, '{"soft_delete": true}')
    return _j({"deleted": True, "soft": True, "table": table,
               "record_id": record_id, "deleted_by": get_user()})


# ---------- hybrid RAG (dense + sparse, RRF-fused) ----------

@tool
def search_knowledge(query: str, top_k: int = 5) -> str:
    """Hybrid semantic + keyword search over the RESEARCH & LEARNING LOG.
    Use for knowledge questions: "what did we learn about pgvector tuning?",
    "any findings on LangGraph memory?", "how did we solve OAuth token refresh?".
    Returns topics, findings, who researched it, when, and AI tools used."""
    from . import hybrid_rag
    return _j({"query": query, "results": hybrid_rag.search_research(query, top_k)})


@tool
def search_similar_work(query: str, top_k: int = 5, done_only: bool = True) -> str:
    """Hybrid semantic + keyword search over TASKS — find past work like this
    description, with estimated vs actual days and who did it. Use for
    "have we built something like X before?" or to ground an estimate."""
    from . import hybrid_rag
    return _j({"query": query, "results": hybrid_rag.search_tasks(query, top_k, done_only)})


@tool
def who_knows_about(topic: str, top_k: int = 5) -> str:
    """Find people with real evidence of experience in a topic, ranked by fused
    signals: research-log entries, similar completed tasks, and declared skills.
    Use for "who knows LangGraph?", "who has done Kafka work?"."""
    from . import hybrid_rag
    return _j({"topic": topic, "people": hybrid_rag.who_knows(topic, top_k)})


# ---------- bulk + feedback-loop tools ----------

@tool
def bulk_assign_tasks(pairs: str) -> str:
    """Assign MANY tasks at once. `pairs` is a comma-separated list of
    task_id:employee_id, e.g. "101:5,102:5,103:12". Enforces the 20% free-capacity
    guardrail per person and skips (with reason) anyone who fails it.
    Use this instead of calling assign_task repeatedly."""
    from .debug_ctx import get_user
    by = get_user()
    done, skipped = [], []
    for part in pairs.split(","):
        if ":" not in part:
            continue
        tid, eid = part.split(":", 1)
        try:
            tid, eid = int(tid.strip()), int(eid.strip())
        except ValueError:
            continue
        free = q("""SELECT 100 - COALESCE(SUM(allocation_pct)
                      FILTER (WHERE current_status='Active' AND delete_status=FALSE),0) AS f
                    FROM assignment WHERE employee_id=%s""", (eid,))
        f = free[0]["f"] if free else 100
        if f is not None and f < 20:
            skipped.append({"task_id": tid, "employee_id": eid,
                            "reason": f"only {f}% free (20% guardrail)"})
            continue
        r = q("""UPDATE task SET assigned_employee_id=%s, assigned_by=%s, updated_by=%s
                 WHERE task_id=%s AND delete_status=FALSE
                 RETURNING task_id, task_name""", (eid, by, by, tid))
        if r:
            done.append({**r[0], "employee_id": eid})
        else:
            skipped.append({"task_id": tid, "reason": "not found"})
    _audit("update", "task", 0, json.dumps({"bulk_assign": True, "assigned": len(done)}))
    return _j({"assigned": len(done), "skipped": len(skipped),
               "details": done, "skipped_details": skipped})


@tool
def bulk_update_tasks(task_ids: str, column: str, value: str) -> str:
    """Update ONE column on MANY tasks. `task_ids` is comma-separated ids, e.g.
    "101,102,103". Allowed columns: status, priority, complexity, planned_end,
    estimated_days. Audited. Confirm with the user before running."""
    allowed = {"status", "priority", "complexity", "planned_end", "estimated_days"}
    column = column.lower().strip()
    if column not in allowed:
        return _j({"error": f"column not allowed; use one of {sorted(allowed)}"})
    try:
        ids = [int(x) for x in task_ids.split(",") if x.strip()]
    except ValueError:
        return _j({"error": "task_ids must be comma-separated integers"})
    if not ids:
        return _j({"error": "no task ids given"})
    from .debug_ctx import get_user
    by = get_user()
    rows_ = q(f"""UPDATE task SET {column}=%s, updated_by=%s
                  WHERE task_id = ANY(%s) AND delete_status=FALSE
                  RETURNING task_id, task_name""", (value, by, ids))
    _audit("update", "task", 0,
           json.dumps({"bulk": True, "column": column, "value": value, "count": len(rows_)}))
    return _j({"updated": len(rows_), "column": column, "value": value, "tasks": rows_})


@tool
def log_research(topic: str, findings: str, employee_id: int, task_id: int = 0,
                 time_spent_hours: float = 1.0, ai_tools_used: str = "") -> str:
    """Record what someone learned into the research & learning log, so it becomes
    searchable team knowledge. Use when the user says "log that we learned X" or
    after solving something noteworthy."""
    rid = q("""INSERT INTO research_log (task_id, employee_id, research_date, topic,
                                          findings, time_spent_hours, ai_tools_used)
               VALUES (%s,%s,CURRENT_DATE,%s,%s,%s,%s) RETURNING research_id""",
            (task_id or None, employee_id, topic, findings, time_spent_hours, ai_tools_used or None))[0]
    # embed immediately so it is searchable right away
    try:
        from .embeddings import embed, to_pgvector
        vec = to_pgvector(embed(f"{topic} | {findings}"))
        q("UPDATE research_log SET embedding=%s::vector WHERE research_id=%s RETURNING research_id",
          (vec, rid["research_id"]))
        indexed = True
    except Exception:
        indexed = False
    _audit("insert", "research_log", rid["research_id"], json.dumps({"topic": topic[:80]}))
    return _j({"research_id": rid["research_id"], "indexed": indexed, "topic": topic})


@tool
def recompute_velocity() -> str:
    """Recompute velocity metrics (estimate accuracy, delay by complexity, throughput,
    balance score) from actually completed tasks. Run after a batch of completions so
    future estimates and assignment scoring use fresh numbers."""
    n = q("""
      INSERT INTO employee_velocity (employee_id, avg_estimate_accuracy, avg_delay_easy,
          avg_delay_medium, avg_delay_hard, throughput_per_month, balance_score, computed_at)
      SELECT s.employee_id, round(s.accuracy,2), round(s.d_easy,2), round(s.d_med,2),
             round(s.d_hard,2), round(s.throughput,2), round(s.balance,2), now()
      FROM (
        SELECT t.assigned_employee_id AS employee_id,
               avg(100.0*LEAST(t.estimated_days,t.actual_days)
                        /NULLIF(GREATEST(t.estimated_days,t.actual_days),0)) AS accuracy,
               avg(t.delay_days) FILTER (WHERE t.complexity='Easy') AS d_easy,
               avg(t.delay_days) FILTER (WHERE t.complexity='Medium') AS d_med,
               avg(t.delay_days) FILTER (WHERE t.complexity='Hard') AS d_hard,
               count(*)/GREATEST(1,(CURRENT_DATE - min(t.actual_start))/30.0) AS throughput,
               GREATEST(0, LEAST(100, 100 - 4*COALESCE(avg(t.delay_days) FILTER (WHERE t.delay_days>0),0))) AS balance
        FROM task t
        WHERE t.status='Done' AND t.delete_status=FALSE AND t.assigned_employee_id IS NOT NULL
          AND t.actual_days IS NOT NULL AND t.estimated_days IS NOT NULL
        GROUP BY t.assigned_employee_id) s
      ON CONFLICT (employee_id) DO UPDATE SET
        avg_estimate_accuracy=EXCLUDED.avg_estimate_accuracy,
        avg_delay_easy=EXCLUDED.avg_delay_easy, avg_delay_medium=EXCLUDED.avg_delay_medium,
        avg_delay_hard=EXCLUDED.avg_delay_hard, throughput_per_month=EXCLUDED.throughput_per_month,
        balance_score=EXCLUDED.balance_score, computed_at=now()
      RETURNING employee_id""")
    return _j({"recomputed": len(n)})


@tool
def propose_project(prompt: str, client_name: str = "") -> str:
    """PROPOSE a full delivery plan for the user to review — scope, objectives,
    milestones, tasks with subtasks and acceptance criteria, dependencies, estimates
    grounded in past work, timeline, and recommended people. Creates NOTHING in the
    project/task tables. ALWAYS use this for "create a project for X" requests, then
    show the plan and ask the user to approve, request changes, or reject."""
    from . import proposal
    from .debug_ctx import get_user
    return _j(proposal.create(prompt, client_name or None, get_user(), True))


@tool
def refine_proposal(proposal_id: int, feedback: str) -> str:
    """Apply the user's natural-language change requests to a proposal
    ("reduce the timeline to 6 weeks", "add a QA phase", "split the backend work",
    "assign someone else"). Produces a NEW revision for review — still creates nothing."""
    from . import proposal
    from .debug_ctx import get_user
    return _j(proposal.refine(proposal_id, feedback, get_user()))


@tool
def approve_proposal(proposal_id: int) -> str:
    """Approve a proposal — ONLY NOW are the project, tasks, skill requirements,
    dependencies and assignments created. Never call this without the user's explicit
    approval in the conversation."""
    from . import proposal
    from .debug_ctx import get_user
    return _j(proposal.approve(proposal_id, get_user()))


@tool
def reject_proposal(proposal_id: int, reason: str = "") -> str:
    """Reject a proposal — nothing is created; the proposal is kept for the record."""
    from . import proposal
    from .debug_ctx import get_user
    return _j(proposal.reject(proposal_id, reason, get_user()))


@tool
def hold_proposal(proposal_id: int) -> str:
    """Park a proposal as Pending Approval when the user is unsure — they will be
    reminded until they approve or reject it."""
    from . import proposal
    from .debug_ctx import get_user
    return _j(proposal.set_pending(proposal_id, get_user()))


@tool
def list_proposals(status: str = "") -> str:
    """List delivery proposals, optionally filtered by status
    (Draft / Pending Approval / Approved / Rejected)."""
    from . import proposal
    return _j(proposal.list_proposals(status))


@tool
def check_requirements(brief: str, answers: str = "") -> str:
    """FIRST STEP for any project-creation request. Checks whether the brief covers
    objective, scope, features, timeline, technology, team, constraints and
    dependencies. Returns ready_to_plan plus follow-up QUESTIONS WITH OPTIONS to ask.
    Never propose a plan until this returns ready_to_plan = true.
    `answers` is optional "topic: answer" lines already collected."""
    from . import intake
    from .debug_ctx import get_user
    parsed = {}
    for line in (answers or "").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            parsed[k.strip().lower()] = v.strip()
    return _j(intake.assess(brief, parsed or None, "", get_user()))


@tool
def build_blueprint(brief: str, answers: str = "") -> str:
    """SECOND STEP, after check_requirements says ready_to_plan. Works out project
    COMPLEXITY (Small/Medium/Large/Enterprise), the TECHNOLOGY STACK, the MODULES and
    the FEATURES in each, and the ROLES the work needs — with headcount. Names no
    people and creates nothing. Run this before proposing a plan so tasks map to real
    features. `answers` is optional "topic: answer" lines from the intake."""
    from . import blueprint
    from .debug_ctx import get_user
    parsed = {}
    for line in (answers or "").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            parsed[k.strip().lower()] = v.strip()
    return _j(blueprint.analyze(brief, parsed or None, "", get_user()))


@tool
def recommend_leadership(blueprint_json: str = "", client_id: int = 0,
                         preferred_pm_id: int = 0, has_documents: bool = False) -> str:
    """THIRD STEP. Recommends the leadership team — Business Analyst, Delivery Manager,
    Project Manager, Solution Architect and Team Leads — scored on skills, role fit,
    domain experience, past projects, availability, workload, leave, performance and
    team continuity. A `preferred_pm_id` the user picked is honoured and any conflict
    is flagged. Read-only: nothing is assigned until the proposal is approved.
    Pass the JSON returned by build_blueprint as `blueprint_json`."""
    import json as _json

    from . import leadership
    bp = None
    if blueprint_json:
        try:
            bp = _json.loads(blueprint_json)
        except Exception:
            bp = None
    return _j(leadership.build_slate(bp, client_id or None, preferred_pm_id or None,
                                     has_documents=has_documents))


@tool
def plan_sprints(proposal_id: int, sprint_days: int = 0) -> str:
    """Lay a proposal's tasks across sprints, respecting dependencies, priority and
    team capacity at the 80% cap. Returns Sprint 1..N with dates, person-days,
    utilisation and any over-capacity warnings.

    Leave `sprint_days` at 0 and the cadence is worked out from the project's shape
    (features, complexity, team size, effort, dependencies, timeline, milestones) —
    never ask the user for a sprint length, decide it and explain the reasoning.
    Pass a value (7, 14, 21 or 30) only when the user explicitly asks to change it,
    which also saves the new plan onto the proposal."""
    from . import proposal, sprints
    from .debug_ctx import get_user
    p = proposal.get(proposal_id)
    if not p:
        return _j({"error": f"proposal {proposal_id} not found"})
    if sprint_days:
        return _j(proposal.replan_sprints(proposal_id, sprint_days, get_user()))
    data = p["proposal"]
    team = max(1, data["totals"].get("people_involved", 1))
    rec = sprints.recommend_length(data.get("tasks", []), data["timeline"]["weeks"], team,
                                   (data.get("blueprint") or {}).get("complexity", "Medium"),
                                   (data.get("blueprint") or {}).get("totals", {}).get("features", 0),
                                   len(data.get("milestones") or []))
    out = sprints.build(data.get("tasks", []), data["timeline"]["start_date"],
                        rec["sprint_days"], team_size=team)
    out["sprint_length"] = rec
    return _j(out)


@tool
def list_clients() -> str:
    """All clients with how many projects each has — use before proposing a project so
    the plan is attached to the right client. A client name that does not exist yet is
    created automatically when the proposal is drafted."""
    from . import master
    return _j(master.list_clients())


@tool
def check_timeline(start_date: str = "", end_date: str = "", release_date: str = "",
                   estimated_person_days: float = 0, team_size: int = 0,
                   sprint_days: int = 14) -> str:
    """Validate dates BEFORE planning: end before start, release before completion,
    weekends, booked leave in the window, and whether the work fits the calendar at
    healthy utilisation. Returns issues, warnings and working-day maths."""
    from . import intake
    return _j(intake.validate_timeline(start_date or None, end_date or None,
                                       release_date or None, sprint_days,
                                       estimated_person_days, team_size))


@tool
def list_project_managers(start_date: str = "") -> str:
    """Every active Project Manager with their live load, leave and warnings — use when
    offering the user a choice of PM. Fully-allocated and on-leave PMs ARE included:
    show them with their state and the warning, never hide them. The user always has
    the final say; if they leave it to you, pick on workload, availability, leave,
    skills, domain experience, past projects and client familiarity."""
    from .main import project_managers
    return _j(project_managers(start_date))


@tool
def list_documents(proposal_id: int = 0, project_id: int = 0) -> str:
    """List uploaded supporting documents (PRD/BRD/SRS) and how much text was extracted."""
    from . import documents
    return _j(documents.listing(proposal_id or None, project_id or None))


@tool
def propose_tasks(project_id: int, requirements: str) -> str:
    """PROPOSE a task hierarchy for an EXISTING project — tasks, subtasks, checklists,
    acceptance criteria, dependencies, priorities, estimates and suggested timeline.
    Creates nothing; the user reviews and approves. Use for "add tasks for X",
    "break this requirement into tasks", "we need a QA phase"."""
    from . import proposal
    from .debug_ctx import get_user
    return _j(proposal.create_tasks(project_id, requirements, get_user(), True))


@tool
def split_task(task_id: int, parts: str) -> str:
    """Split one task into several smaller ones. `parts` is a comma-separated list of
    new task names. The original becomes a blocker-free parent (kept as-is) and each
    new task is created in the same project with a proportional estimate."""
    from .debug_ctx import get_user
    t = q("SELECT * FROM task WHERE task_id=%s AND delete_status=FALSE", (task_id,))
    if not t:
        return _j({"error": f"task {task_id} not found"})
    t = t[0]
    names = [n.strip() for n in parts.split(",") if n.strip()]
    if len(names) < 2:
        return _j({"error": "give at least two part names"})
    est = float(t["estimated_days"] or 3) / len(names)
    created = []
    for n in names:
        r = q("""INSERT INTO task (project_id, task_name, description, priority, status,
                                   planned_start, planned_end, estimated_days, complexity, created_by)
                 VALUES (%s,%s,%s,%s,'Todo',%s,%s,%s,%s,%s) RETURNING task_id, task_name""",
              (t["project_id"], n, f"Split from #{task_id}: {t['task_name']}", t["priority"],
               t["planned_start"], t["planned_end"], round(est, 1), t["complexity"], get_user()))[0]
        created.append(r)
    _audit("insert", "task", task_id, json.dumps({"split_into": [c["task_name"] for c in created]}))
    return _j({"split": True, "source_task": t["task_name"], "created": created,
               "each_estimated_days": round(est, 1)})


@tool
def add_task_dependency(task_id: int, depends_on_task_id: int) -> str:
    """Record that one task blocks another (task_id waits for depends_on_task_id)."""
    if task_id == depends_on_task_id:
        return _j({"error": "a task cannot depend on itself"})
    q("""INSERT INTO task_dependency (task_id, depends_on_task_id, dep_type)
         VALUES (%s,%s,'blocks') ON CONFLICT DO NOTHING RETURNING task_id""",
      (task_id, depends_on_task_id))
    return _j({"linked": True, "task_id": task_id, "depends_on": depends_on_task_id})


@tool
def recommend_assignees_batch(project_id: int = 0, task_ids: str = "") -> str:
    """Recommend owners for MANY tasks at once, with reasoning and alternatives per task.
    Spreads work (repeat picks are penalised) and respects the work-life guardrails.
    Pass project_id, or task_ids as "101,102,103". Nothing is applied — present the
    recommendations and let the user approve or modify first."""
    from . import analysis
    ids = [int(x) for x in task_ids.split(",") if x.strip().isdigit()] if task_ids else None
    return _j(analysis.recommend_batch(ids, project_id))


@tool
def analyze_risks(project_id: int = 0) -> str:
    """Identify risks: overdue tasks, blocked dependency chains, overloaded people,
    single points of failure, unstaffed work, slippage and burnout signals — with a
    risk level and concrete mitigations. Pass project_id or 0 for the whole workspace."""
    from . import analysis
    return _j(analysis.project_risks(project_id))


@tool
def workspace_metrics() -> str:
    """Portfolio KPIs: headcount, projects, task counts, overdue, utilization,
    delivery over the last 30 days, per-department load and projects most at risk."""
    from . import analysis
    return _j(analysis.workspace_metrics())


@tool
def generate_project_summary(project_id: int) -> str:
    """Generate the next version of a project's status summary on its own persistent
    AI thread (status, progress, risks, next steps). Older versions are kept as history."""
    from . import project_summary
    from .debug_ctx import get_user
    return _j(project_summary.generate(project_id, get_user()))


@tool
def list_project_summaries(project_id: int) -> str:
    """Latest summary plus the version history for a project."""
    from . import project_summary as ps
    return _j({"latest": ps.latest(project_id), "history": ps.history(project_id)})


@tool
def create_delivery_plan(prompt: str, client_name: str = "", auto_assign: bool = True) -> str:
    """END-TO-END project setup in ONE call: generates the scope and tasks, estimates
    each task from embedding-matched completed work, lays out the timeline, and
    (by default) recommends and assigns the best-fit people within the work-life
    guardrails. Everything is recorded on the PROJECT's own AI thread and stored as
    version 1 of that project's summary history.

    Use this for "create a project for X and staff it" / "plan and assign" requests —
    prefer it over calling generate_project + recommend_assignees separately."""
    from . import planner
    from .debug_ctx import get_user
    return _j(planner.create_delivery_plan(prompt, client_name or None, auto_assign, get_user()))


ALL_TOOLS = [workspace_overview, list_projects, list_project_tasks, generate_project,
             estimate_task_time, recommend_assignees, assign_task, employee_capacity,
             unassigned_tasks, find_employee, employee_profile,
             update_record, soft_delete_record,
             search_knowledge, search_similar_work, who_knows_about,
             bulk_assign_tasks, bulk_update_tasks, log_research, recompute_velocity,
             propose_project, refine_proposal, approve_proposal, reject_proposal,
             hold_proposal, list_proposals, propose_tasks, split_task, add_task_dependency,
             check_requirements, check_timeline, list_project_managers, list_documents,
             build_blueprint, recommend_leadership, plan_sprints, list_clients,
             recommend_assignees_batch, analyze_risks, workspace_metrics,
             generate_project_summary, list_project_summaries]
