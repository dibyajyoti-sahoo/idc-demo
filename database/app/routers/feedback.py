"""Feedback loop: research log, daily progress, and velocity recomputation.

This is what turns fixed seed data into compounding data:
  - research entries grow the knowledge base that hybrid search reads
  - daily progress feeds burnout signals and manager visibility
  - velocity metrics are recomputed from real completed tasks, so AI estimates
    and the assignment engine keep improving
"""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..auth import current_user_required
from ..db import get_db

router = APIRouter(tags=["Feedback loop"])


def rows(db: Session, sql: str, params: dict | None = None) -> list[dict]:
    return [dict(r) for r in db.execute(text(sql), params or {}).mappings()]


def my_employee_id(db: Session, username: str) -> int | None:
    return db.execute(text("SELECT employee_id FROM app_user WHERE username=:u"),
                      {"u": username}).scalar()


# ==================== research & learning log ====================
class ResearchIn(BaseModel):
    topic: str
    description: str | None = None
    findings: str | None = None
    references: str | None = None
    time_spent_hours: float | None = None
    ai_tools_used: str | None = None
    impact: str | None = None
    task_id: int | None = None
    employee_id: int | None = None
    research_date: date | None = None


@router.get("/research-logs")
def list_research(limit: int = 50, employee_id: int | None = None, q: str | None = None,
                  db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    sql = """SELECT r.research_id, r.topic, r.description, r.findings, r."references",
                    r.time_spent_hours, r.ai_tools_used, r.impact, r.research_date,
                    r.employee_id, e.name AS employee_name, r.task_id, t.task_name,
                    (r.embedding IS NOT NULL) AS indexed
             FROM research_log r
             JOIN employee e USING (employee_id)
             LEFT JOIN task t ON t.task_id = r.task_id
             WHERE 1=1"""
    p: dict = {"l": min(limit, 200)}
    if employee_id:
        sql += " AND r.employee_id = :e"; p["e"] = employee_id
    if q:
        sql += """ AND to_tsvector('english', coalesce(r.topic,'') || ' ' ||
                   coalesce(r.description,'') || ' ' || coalesce(r.findings,''))
                   @@ plainto_tsquery('english', :q)"""
        p["q"] = q
    sql += " ORDER BY r.research_date DESC, r.research_id DESC LIMIT :l"
    return rows(db, sql, p)


@router.post("/research-logs", status_code=201)
def add_research(body: ResearchIn, db: Session = Depends(get_db),
                 username: str = Depends(current_user_required)):
    emp = body.employee_id or my_employee_id(db, username)
    if not emp:
        raise HTTPException(400, "no employee linked to your account — pass employee_id")
    rid = db.execute(text("""
        INSERT INTO research_log (task_id, employee_id, research_date, topic, description,
                                  findings, "references", time_spent_hours, ai_tools_used, impact)
        VALUES (:task,:emp,:d,:topic,:desc,:find,:ref,:hrs,:tools,:impact)
        RETURNING research_id"""),
        {"task": body.task_id, "emp": emp, "d": body.research_date or date.today(),
         "topic": body.topic, "desc": body.description, "find": body.findings,
         "ref": body.references, "hrs": body.time_spent_hours,
         "tools": body.ai_tools_used, "impact": body.impact}).scalar()
    db.execute(text("""INSERT INTO audit_log (username, action, table_name, record_id, details)
                       VALUES (:u,'insert','research_log',:id, CAST(:d AS jsonb))"""),
               {"u": username, "id": rid, "d": f'{{"topic": {body.topic!r}}}'.replace("'", '"')})
    db.commit()
    return {"research_id": rid, "indexed": False,
            "hint": "call POST /embed/pending on the agent service to make it searchable"}


# ==================== daily progress ====================
class ProgressIn(BaseModel):
    work_done: str
    hours_worked: float | None = None
    blockers: str | None = None
    tomorrow_plan: str | None = None
    project_id: int | None = None
    task_id: int | None = None
    work_date: date | None = None
    employee_id: int | None = None


@router.get("/daily-progress")
def list_progress(days: int = 7, employee_id: int | None = None,
                  db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    p = {"d": days}
    sql = """SELECT dp.progress_id, dp.work_date, dp.work_done, dp.hours_worked, dp.blockers,
                    dp.tomorrow_plan, dp.employee_id, e.name AS employee_name,
                    dp.project_id, pr.project_name, dp.task_id, t.task_name
             FROM daily_progress dp JOIN employee e USING (employee_id)
             LEFT JOIN project pr ON pr.project_id = dp.project_id
             LEFT JOIN task t ON t.task_id = dp.task_id
             WHERE dp.work_date >= CURRENT_DATE - :d"""
    if employee_id:
        sql += " AND dp.employee_id = :e"; p["e"] = employee_id
    sql += " ORDER BY dp.work_date DESC, dp.progress_id DESC LIMIT 200"
    return rows(db, sql, p)


@router.get("/daily-progress/draft")
def draft_progress(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    """Auto-draft today's update from real activity (status changes, time entries, comments)."""
    emp = my_employee_id(db, username)
    if not emp:
        return {"employee_id": None, "work_done": "", "hours_worked": None,
                "active_tasks": [], "note": "link your account to an employee in Administration"}
    moved = rows(db, """SELECT DISTINCT t.task_id, t.task_name, h.new_status
                        FROM task_status_history h JOIN task t USING (task_id)
                        WHERE h.changed_by = :e AND h.changed_at::date = CURRENT_DATE""", {"e": emp})
    hours = db.execute(text("""SELECT COALESCE(sum(hours_worked),0) FROM time_entry
                               WHERE employee_id=:e AND start_time::date = CURRENT_DATE"""),
                       {"e": emp}).scalar()
    active = rows(db, """SELECT task_id, task_name, status, project_id FROM task
                         WHERE assigned_employee_id=:e AND status IN ('In Progress','Review')
                           AND delete_status=FALSE ORDER BY priority LIMIT 10""", {"e": emp})
    lines = [f"{m['task_name']} → {m['new_status']}" for m in moved]
    if not lines:
        lines = [f"Worked on {a['task_name']} ({a['status']})" for a in active[:3]]
    return {"employee_id": emp, "work_date": str(date.today()),
            "work_done": "\n".join(f"- {l}" for l in lines),
            "hours_worked": round(float(hours or 0), 1) or None,
            "active_tasks": active,
            "tomorrow_plan": "\n".join(f"- Continue {a['task_name']}" for a in active[:2])}


@router.post("/daily-progress", status_code=201)
def add_progress(body: ProgressIn, db: Session = Depends(get_db),
                 username: str = Depends(current_user_required)):
    emp = body.employee_id or my_employee_id(db, username)
    if not emp:
        raise HTTPException(400, "no employee linked to your account — pass employee_id")
    pid = db.execute(text("""
        INSERT INTO daily_progress (work_date, employee_id, project_id, task_id,
                                    work_done, hours_worked, blockers, tomorrow_plan, status)
        VALUES (:d,:e,:proj,:task,:done,:hrs,:blk,:plan,'Submitted')
        RETURNING progress_id"""),
        {"d": body.work_date or date.today(), "e": emp, "proj": body.project_id,
         "task": body.task_id, "done": body.work_done, "hrs": body.hours_worked,
         "blk": body.blockers, "plan": body.tomorrow_plan}).scalar()

    # blockers notify managers
    if body.blockers:
        from ..notify import admins, push
        emp_name = db.execute(text("SELECT name FROM employee WHERE employee_id=:e"), {"e": emp}).scalar()
        push(db, admins(db), "warning", f"Blocker reported by {emp_name}", body.blockers[:300], "reports")
    db.commit()
    return {"progress_id": pid, "submitted": True}


# ==================== velocity recomputation ====================
def _recompute(db: Session, employee_id: int | None = None) -> int:
    """Recompute velocity metrics from actually completed tasks."""
    where = "AND t.assigned_employee_id = :e" if employee_id else ""
    params = {"e": employee_id} if employee_id else {}
    sql = f"""
    INSERT INTO employee_velocity (employee_id, avg_estimate_accuracy, avg_delay_easy,
        avg_delay_medium, avg_delay_hard, throughput_per_month, balance_score, computed_at)
    SELECT s.employee_id,
           round(s.accuracy, 2), round(s.d_easy, 2), round(s.d_med, 2), round(s.d_hard, 2),
           round(s.throughput, 2), round(s.balance, 2), now()
    FROM (
      SELECT t.assigned_employee_id AS employee_id,
             avg(100.0 * LEAST(t.estimated_days, t.actual_days)
                       / NULLIF(GREATEST(t.estimated_days, t.actual_days),0)) AS accuracy,
             avg(t.delay_days) FILTER (WHERE t.complexity='Easy')   AS d_easy,
             avg(t.delay_days) FILTER (WHERE t.complexity='Medium') AS d_med,
             avg(t.delay_days) FILTER (WHERE t.complexity='Hard')   AS d_hard,
             count(*) / GREATEST(1, (CURRENT_DATE - min(t.actual_start))/30.0) AS throughput,
             GREATEST(0, LEAST(100,
               100 - 4 * COALESCE(avg(t.delay_days) FILTER (WHERE t.delay_days > 0), 0)
                   - COALESCE((SELECT (avg(dp.hours_worked) - 8) * 6 FROM daily_progress dp
                               WHERE dp.employee_id = t.assigned_employee_id
                                 AND dp.work_date >= CURRENT_DATE - 30), 0)
             )) AS balance
      FROM task t
      WHERE t.status='Done' AND t.delete_status=FALSE
        AND t.assigned_employee_id IS NOT NULL
        AND t.actual_days IS NOT NULL AND t.estimated_days IS NOT NULL
        {where}
      GROUP BY t.assigned_employee_id
    ) s
    ON CONFLICT (employee_id) DO UPDATE SET
      avg_estimate_accuracy = EXCLUDED.avg_estimate_accuracy,
      avg_delay_easy = EXCLUDED.avg_delay_easy,
      avg_delay_medium = EXCLUDED.avg_delay_medium,
      avg_delay_hard = EXCLUDED.avg_delay_hard,
      throughput_per_month = EXCLUDED.throughput_per_month,
      balance_score = EXCLUDED.balance_score,
      computed_at = now()"""
    res = db.execute(text(sql), params)
    return res.rowcount or 0


@router.post("/velocity/recompute")
def recompute_velocity(employee_id: int | None = None, db: Session = Depends(get_db),
                       username: str = Depends(current_user_required)):
    """Recompute velocity from completed tasks. Runs automatically when a task is
    marked Done; call manually to refresh everyone."""
    n = _recompute(db, employee_id)
    db.commit()
    return {"recomputed": n, "scope": employee_id or "all employees"}


@router.get("/velocity")
def velocity_table(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    return rows(db, """SELECT v.*, e.name, e.department FROM employee_velocity v
                       JOIN employee e USING (employee_id)
                       WHERE e.delete_status = FALSE
                       ORDER BY v.throughput_per_month DESC NULLS LAST""")


@router.post("/notifications/scan")
def scan(db: Session = Depends(get_db), username: str = Depends(current_user_required)):
    """Generate deadline notifications for tasks due within 2 days."""
    from ..notify import deadline_soon
    n = deadline_soon(db)
    db.commit()
    return {"created": n}
